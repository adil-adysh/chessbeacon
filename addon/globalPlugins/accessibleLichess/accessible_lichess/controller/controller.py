import threading
from collections.abc import Callable
from enum import Enum
from functools import wraps

import chess

from ..application.command_reference import available_command_topics
from ..application.interaction_mode import InteractionMode, InteractionModeState
from ..chess_core.board import BoardState, MoveRecord, parse_square, resolve_move_notation
from ..chess_core.pgn import PGNReview
from ..policies.capabilities import Capability, GameContext, PolicyAction, PolicyError
from ..policies.service import PolicyRequest, PolicyService
from ..sessions.models import SessionSnapshot


class AppMode(str, Enum):
	OFFLINE_BOARD = "offlineBoard"
	PGN_REVIEW = "pgnReview"
	LIVE_BROADCAST = "liveBroadcast"
	ONLINE_GAME = "onlineGame"
	ANALYSIS = "analysis"
	PUZZLE = "puzzle"


def _controller_locked(method):
	@wraps(method)
	def wrapped(self, *args, **kwargs):
		with self._state_lock:
			return method(self, *args, **kwargs)
	return wrapped


class ChessController:
	"""Coordinates chess state and navigation without importing NVDA or HTTP code."""

	def __init__(
		self,
		context: GameContext | str = GameContext.OFFLINE_ANALYSIS,
		*,
		policy_service: PolicyService | None = None,
	):
		self._state_lock = threading.RLock()
		self._policy_service = policy_service or PolicyService()
		self._board = BoardState()
		self._pgn: PGNReview | None = None
		self._selected_square = "a1"
		self._move_origin: str | None = None
		self._white_at_bottom = True
		self._context = GameContext(context)
		initial_interaction_mode = (
			InteractionMode.ANALYZE
			if self._context is GameContext.OFFLINE_ANALYSIS
			else InteractionMode.PLAY
			if self._context is GameContext.ACTIVE_COMPETITIVE_GAME
			else InteractionMode.VIEW
		)
		self._interaction_mode = InteractionModeState(initial_interaction_mode)
		self._mode = AppMode.OFFLINE_BOARD
		self._position_revision = 0
		self._session_snapshot_key: tuple[object, ...] | None = None
		self._change_listeners: list[Callable[[], None]] = []
		self._online_game_id: str | None = None
		self._online_game_terminal = False
		self._online_revision = -1
		self._online_history_game_id: str | None = None
		self._online_moves: tuple[str, ...] = ()
		self._online_initial_fen: str | None = None

	@property
	@_controller_locked
	def mode(self) -> AppMode:
		return self._mode

	@property
	@_controller_locked
	def interaction_mode(self) -> InteractionMode:
		return self._interaction_mode.mode

	@property
	@_controller_locked
	def interaction_mode_state(self) -> InteractionModeState:
		return self._interaction_mode

	@_controller_locked
	def set_interaction_mode(
		self,
		mode: InteractionMode | str,
		*,
		can_analyze: Callable[[], bool],
		can_play: Callable[[], bool],
	) -> InteractionMode:
		mode = InteractionMode(mode)
		if mode is InteractionMode.ANALYZE:
			self._policy_service.require(
				PolicyRequest(
					action=PolicyAction.HYPOTHETICAL_BRANCH_EDITING,
					context=self._context,
					source_capabilities=frozenset({Capability.HYPOTHETICAL_BRANCH_EDITING}),
				)
			)
		if mode is InteractionMode.VIEW:
			self._move_origin = None
		return self._interaction_mode.set_mode(
			mode,
			can_analyze=can_analyze,
			can_play=can_play,
		)

	@property
	@_controller_locked
	def context(self) -> GameContext:
		return self._context

	@property
	def policy_service(self) -> PolicyService:
		return self._policy_service

	@property
	@_controller_locked
	def selected_square(self) -> str:
		return self._selected_square

	@property
	@_controller_locked
	def focused_square(self) -> str:
		return self._selected_square

	@property
	@_controller_locked
	def move_origin(self) -> str | None:
		return self._move_origin

	@property
	@_controller_locked
	def legal_destinations(self) -> tuple[str, ...]:
		if self._move_origin is None:
			return ()
		return tuple(dict.fromkeys(move.to_square for move in self._board.legal_moves(self._move_origin)))

	@property
	@_controller_locked
	def white_at_bottom(self) -> bool:
		return self._white_at_bottom

	@property
	@_controller_locked
	def fen(self) -> str:
		return self._board.fen

	@property
	@_controller_locked
	def board(self) -> BoardState:
		return self._board

	@property
	@_controller_locked
	def position_id(self) -> str:
		return f"{self._position_revision}:{self._board.fen}"

	@property
	@_controller_locked
	def workspace_revision(self) -> int:
		return self._position_revision

	@_controller_locked
	def engine_position_snapshot(self) -> tuple[str, str]:
		self.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		return self._board.fen, f"{self._position_revision}:{self._board.fen}"

	@_controller_locked
	def analysis_prefetch_positions(self) -> tuple[tuple[chess.Board, str], ...]:
		"""Return adjacent recorded positions, never guessed game continuations."""
		if self._pgn is not None:
			current = self._pgn.index
			return tuple(
				(self._pgn.board_at(ply), f"pgn:{self._position_revision}:prefetch:{ply}")
				for ply in (current + 1, current - 1)
				if 0 <= ply <= self._pgn.move_count
			)
		if not self._online_moves:
			return ()
		initial = chess.Board(self._online_initial_fen) if self._online_initial_fen else chess.Board()
		boards = [initial]
		for uci in self._online_moves:
			board = boards[-1].copy(stack=True)
			board.push_uci(uci)
			boards.append(board)
		matching = [ply for ply, board in enumerate(boards) if board.fen() == self._board.fen]
		if not matching:
			return ()
		current = matching[-1]
		return tuple(
			(boards[ply].copy(stack=True), f"online:{self._online_game_id}:prefetch:{ply}")
			for ply in (current + 1, current - 1)
			if 0 <= ply < len(boards)
		)

	@_controller_locked
	def engine_position_is_current(self, position_id: str) -> bool:
		return (
			self.capability_allowed(Capability.ENGINE_RECOMMENDATIONS)
			and position_id == f"{self._position_revision}:{self._board.fen}"
		)

	@_controller_locked
	def subscribe_position_changes(self, listener: Callable[[], None]) -> Callable[[], None]:
		self._change_listeners.append(listener)

		def unsubscribe() -> None:
			with self._state_lock:
				if listener in self._change_listeners:
					self._change_listeners.remove(listener)

		return unsubscribe

	@_controller_locked
	def set_context(self, context: GameContext | str) -> None:
		new_context = GameContext(context)
		if (
			self._context is GameContext.ACTIVE_COMPETITIVE_GAME and self._policy_service.active_competitive_game_ids
			and new_context is not GameContext.ACTIVE_COMPETITIVE_GAME
		):
			raise PolicyError("Game context cannot change during an active online game or account game")
		if new_context is self._context:
			return
		self._context = new_context
		if new_context in {GameContext.ACTIVE_COMPETITIVE_GAME, GameContext.CORRESPONDENCE_GAME}:
			self._interaction_mode.set_mode(
				InteractionMode.VIEW,
				can_analyze=lambda: False,
				can_play=lambda: False,
			)
		self._notify_position_changed()

	@_controller_locked
	def begin_online_game(self, game_id: str) -> None:
		if not game_id:
			raise ValueError("game_id must not be empty")
		self._policy_service.register_active_competitive_game(game_id)
		if self._online_history_game_id != game_id:
			self._online_moves = ()
			self._online_initial_fen = None
		self._online_history_game_id = game_id
		self._online_game_id = game_id
		self._online_game_terminal = False
		self._online_revision = -1
		self._context = GameContext.ACTIVE_COMPETITIVE_GAME
		self._interaction_mode.set_mode(
			InteractionMode.PLAY,
			can_analyze=lambda: False,
			can_play=lambda: True,
		)
		self._mode = AppMode.ONLINE_GAME
		self._pgn = None
		self._move_origin = None
		self._notify_position_changed()

	@_controller_locked
	def register_active_competitive_game(self, game_id: str) -> None:
		if not isinstance(game_id, str) or not game_id:
			raise ValueError("game_id must not be empty")
		if game_id in self._policy_service.active_competitive_game_ids:
			return
		self._policy_service.register_active_competitive_game(game_id)
		self._context = GameContext.ACTIVE_COMPETITIVE_GAME
		self._interaction_mode.set_mode(
			InteractionMode.VIEW,
			can_analyze=lambda: False,
			can_play=lambda: False,
		)
		self._notify_position_changed()

	@property
	@_controller_locked
	def active_competitive_game_ids(self) -> frozenset[str]:
		return self._policy_service.active_competitive_game_ids

	@property
	@_controller_locked
	def has_online_history(self) -> bool:
		return bool(self._online_moves)

	@_controller_locked
	def reconcile_active_competitive_games(self, game_ids) -> tuple[str, ...]:
		"""Replace account activity from an authoritative /account/playing result."""
		current = set(game_ids)
		if any(not isinstance(game_id, str) or not game_id for game_id in current):
			raise ValueError("active game ids must be nonempty strings")
		# Keep the currently owned stream protected until its terminal snapshot is
		# processed. /account/playing can update before the game stream delivers it.
		if (
			self._mode is AppMode.ONLINE_GAME
			and self._online_game_id is not None
			and not self._online_game_terminal
		):
			current.add(self._online_game_id)
		previous = self._policy_service.active_competitive_game_ids
		removed = self._policy_service.reconcile_active_competitive_games(current)
		if current and self._online_game_id not in current:
			self._interaction_mode.set_mode(
				InteractionMode.VIEW,
				can_analyze=lambda: False,
				can_play=lambda: False,
			)
		if self._online_game_id not in current and not self._online_game_terminal:
			self._online_game_id = None
			if self._mode is AppMode.ONLINE_GAME:
				self._mode = AppMode.OFFLINE_BOARD
				self._move_origin = None
		if current:
			self._context = GameContext.ACTIVE_COMPETITIVE_GAME
		elif previous:
			self._context = GameContext.COMPLETED_GAME_REVIEW
		self._notify_position_changed()
		return removed

	@_controller_locked
	def set_online_position(self, fen: str) -> None:
		if self._online_game_id is None or self._mode is not AppMode.ONLINE_GAME:
			raise ValueError("Online position updates require an active online game")
		self._board = self._online_board_for_fen(fen)
		self._move_origin = None
		self._notify_position_changed()

	@_controller_locked
	def apply_online_snapshot(self, snapshot, *, displayed_fen: str | None = None) -> bool:
		"""Apply a server snapshot on the controller's owning (UI) thread."""
		if self._online_game_id != snapshot.game_id or self._mode is not AppMode.ONLINE_GAME:
			return False
		if snapshot.revision <= self._online_revision:
			return False
		initial_fen = snapshot.initial_fen
		previous_fen = self._board.fen
		if snapshot.moves == self._online_moves and initial_fen == self._online_initial_fen:
			self._online_revision = snapshot.revision
			target_fen = displayed_fen or snapshot.fen
			if previous_fen != target_fen:
				self._board = self._online_board_for_fen(target_fen)
				self._move_origin = None
				self._notify_position_changed()
			return True
		try:
			board = chess.Board(initial_fen) if initial_fen else chess.Board()
			for uci in snapshot.moves:
				board.push_uci(uci)
		except (ValueError, chess.InvalidMoveError, chess.IllegalMoveError) as error:
			raise ValueError("Online snapshot contains an invalid server move history") from error
		if board.fen() != snapshot.fen:
			raise ValueError("Online snapshot FEN does not match its server move history")
		target_fen = displayed_fen or snapshot.fen
		self._online_moves = tuple(snapshot.moves)
		self._online_initial_fen = initial_fen
		self._online_history_game_id = snapshot.game_id
		self._board = self._online_board_for_fen(target_fen)
		self._online_revision = snapshot.revision
		if previous_fen != self._board.fen:
			self._move_origin = None
			self._notify_position_changed()
		return True

	def _online_board_for_fen(self, fen: str) -> BoardState:
		board = chess.Board(self._online_initial_fen) if self._online_initial_fen else chess.Board()
		if board.fen() == fen:
			return BoardState(board)
		for uci in self._online_moves:
			board.push_uci(uci)
			if board.fen() == fen:
				return BoardState(board)
		raise ValueError("Displayed online position is not in the confirmed server history")

	@_controller_locked
	def finish_online_game(self, game_id: str, server_status: str) -> None:
		if self._online_game_id != game_id and game_id not in self._policy_service.active_competitive_game_ids:
			raise ValueError("game_id is not tracked as active")
		if not server_status or server_status == "started":
			raise ValueError("Online game can finish only after a server terminal status")
		self._policy_service.remove_active_competitive_game(game_id)
		if self._online_game_id == game_id:
			self._online_game_terminal = True
			self._move_origin = None
			self._session_snapshot_key = None
			self._interaction_mode.set_mode(
				InteractionMode.VIEW,
				can_analyze=lambda: False,
				can_play=lambda: False,
			)
		self._context = (
			GameContext.ACTIVE_COMPETITIVE_GAME
			if self._policy_service.active_competitive_game_ids
			else GameContext.COMPLETED_GAME_REVIEW
		)
		self._notify_position_changed()

	@_controller_locked
	def set_position_snapshot(
		self,
		snapshot: SessionSnapshot,
		*,
		context: GameContext | str | None = None,
		preserve_focus: bool = False,
	) -> None:
		"""Render one authoritative session snapshot while retaining board navigation state."""
		if self._context is GameContext.ACTIVE_COMPETITIVE_GAME and self._policy_service.active_competitive_game_ids:
			raise PolicyError("Cannot replace the board while an online or account game is active")
		new_context = self._context if context is None else GameContext(context)
		key = (
			snapshot.session_id,
			snapshot.position_revision,
			snapshot.fen,
			snapshot.status,
			snapshot.result,
			new_context,
		)
		if key == self._session_snapshot_key:
			return
		session_changed = (
			self._session_snapshot_key is not None
			and self._session_snapshot_key[0] != snapshot.session_id
		)
		old_fen = self._board.fen
		self._pgn = None
		self._board = snapshot.to_board_state()
		self._context = new_context
		if old_fen != snapshot.fen and snapshot.move_history and not preserve_focus:
			self._selected_square = snapshot.move_history[-1].to_square
			self._move_origin = None
		elif preserve_focus or session_changed:
			self._move_origin = None
		self._mode = AppMode.OFFLINE_BOARD
		self._session_snapshot_key = key
		self._notify_position_changed()

	@property
	@_controller_locked
	def last_move(self) -> MoveRecord | None:
		return self._board.last_move

	@_controller_locked
	def select_square(self, coordinate: str) -> str:
		parse_square(coordinate)
		self._selected_square = coordinate
		return coordinate

	@_controller_locked
	def select_move_origin(self, coordinate: str) -> tuple[str, ...]:
		parse_square(coordinate)
		moves = self._board.legal_moves(coordinate)
		if not moves:
			raise ValueError(f"No legal moves from {coordinate}.")
		self._selected_square = coordinate
		self._move_origin = coordinate
		return tuple(dict.fromkeys(move.to_square for move in moves))

	@_controller_locked
	def cancel_move_selection(self) -> None:
		self._move_origin = None

	@_controller_locked
	def play_selected_destination(self, coordinate: str, promotion: str | None = None) -> MoveRecord:
		if self._move_origin is None:
			raise ValueError("Select a piece before choosing a destination.")
		return self.play_move(self._move_origin, coordinate, promotion)

	@_controller_locked
	def move_selection(self, file_delta: int, rank_delta: int) -> str:
		file_index = ord(self._selected_square[0]) - ord("a")
		rank_index = int(self._selected_square[1]) - 1
		if not self._white_at_bottom:
			file_delta *= -1
			rank_delta *= -1
		file_index = min(7, max(0, file_index + file_delta))
		rank_index = min(7, max(0, rank_index + rank_delta))
		self._selected_square = f"{chr(ord('a') + file_index)}{rank_index + 1}"
		return self._selected_square

	@_controller_locked
	def cycle_piece(self, piece_symbol: str, reverse: bool = False) -> str | None:
		if not isinstance(piece_symbol, str) or len(piece_symbol) != 1 or piece_symbol.lower() not in "kqrbnp":
			raise ValueError("Piece symbol must be one of k, q, r, b, n, or p")
		squares = self.ordered_squares()
		start = squares.index(self._selected_square)
		step = -1 if reverse else 1
		for offset in range(1, len(squares) + 1):
			coordinate = squares[(start + step * offset) % len(squares)]
			piece = self._board.board.piece_at(parse_square(coordinate))
			if piece is not None and piece.symbol().lower() == piece_symbol.lower():
				self._selected_square = coordinate
				return coordinate
		return None

	@_controller_locked
	def squares_on_rank(self, rank: int) -> list[str]:
		if not isinstance(rank, int) or isinstance(rank, bool) or rank not in range(1, 9):
			raise ValueError("Rank must be an integer from 1 to 8")
		return [square for square in self.ordered_squares() if int(square[1]) == rank]

	@_controller_locked
	def squares_on_file(self, file_letter: str) -> list[str]:
		if not isinstance(file_letter, str) or len(file_letter) != 1 or file_letter.lower() not in "abcdefgh":
			raise ValueError("File must be a letter from a to h")
		file_letter = file_letter.lower()
		return [square for square in self.ordered_squares() if square[0] == file_letter]

	@_controller_locked
	def scan_ray(self, diagonal: bool, reverse: bool = False) -> list[list[str]]:
		file_index = ord(self._selected_square[0]) - ord("a")
		rank_index = int(self._selected_square[1]) - 1
		directions = [(1, 1), (1, -1), (-1, -1), (-1, 1)] if diagonal else [(0, 1), (1, 0), (0, -1), (-1, 0)]
		if not self._white_at_bottom:
			directions = [(-file_delta, -rank_delta) for file_delta, rank_delta in directions]
		if reverse:
			directions.reverse()
		rays: list[list[str]] = []
		for file_delta, rank_delta in directions:
			ray: list[str] = []
			file_pos, rank_pos = file_index + file_delta, rank_index + rank_delta
			while 0 <= file_pos < 8 and 0 <= rank_pos < 8:
				ray.append(f"{chr(ord('a') + file_pos)}{rank_pos + 1}")
				file_pos += file_delta
				rank_pos += rank_delta
			rays.append(ray)
		return rays

	@_controller_locked
	def play_move(self, from_square: str, to_square: str, promotion: str | None = None) -> MoveRecord:
		self._require_offline_move_context()
		if promotion is not None and promotion not in ("q", "r", "b", "n"):
			raise ValueError("Promotion must be q, r, b, or n")
		move = self._board.push_uci(from_square + to_square + (promotion or ""))
		self._finish_local_move(move)
		return move

	@_controller_locked
	def play_notation(self, notation: str) -> MoveRecord:
		self._require_offline_move_context()
		move = self._board.push_uci(resolve_move_notation(self._board.board, notation).uci())
		self._finish_local_move(move)
		return move

	def _require_offline_move_context(self) -> None:
		if self._mode is AppMode.PGN_REVIEW:
			raise ValueError("Moves are disabled during PGN review")
		if self._interaction_mode.mode is InteractionMode.VIEW:
			raise ValueError("Moves are disabled in View mode")
		if self._interaction_mode.mode is InteractionMode.PLAY:
			raise ValueError("Play moves must be submitted through the owning game session")
		if self._mode not in (AppMode.OFFLINE_BOARD, AppMode.ANALYSIS) or self._context is not GameContext.OFFLINE_ANALYSIS:
			raise ValueError("Local moves are only available on the offline analysis board")

	def _finish_local_move(self, move: MoveRecord) -> None:
		self._mode = AppMode.ANALYSIS
		self._selected_square = move.to_square
		self._move_origin = None
		self._notify_position_changed()

	def _notify_position_changed(self) -> None:
		self._position_revision += 1
		for listener in tuple(self._change_listeners):
			listener()

	@_controller_locked
	def set_orientation(self, white_at_bottom: bool) -> None:
		self._white_at_bottom = white_at_bottom

	@_controller_locked
	def toggle_orientation(self) -> bool:
		self._white_at_bottom = not self._white_at_bottom
		return self._white_at_bottom

	@_controller_locked
	def ordered_squares(self) -> list[str]:
		return self._board.ordered_squares(self._white_at_bottom)

	@_controller_locked
	def board_items(self) -> list[str]:
		return [f"{square}: {self._board.describe_square(square).piece or 'empty'}" for square in self.ordered_squares()]

	@_controller_locked
	def legal_moves(self, coordinate: str | None = None) -> list[MoveRecord]:
		return self._board.legal_moves(coordinate or self._selected_square)

	@_controller_locked
	def read_rank(self, rank: int) -> list[str]:
		return [
			f"{square.coordinate}: {square.piece or 'empty'}"
			for square in self._board.read_rank(rank)
		]

	@_controller_locked
	def load_pgn(self, text: str) -> None:
		if self._context is GameContext.ACTIVE_COMPETITIVE_GAME and self._policy_service.active_competitive_game_ids:
			raise ValueError("Cannot replace the board during an active online game")
		review = PGNReview.from_text(text)
		self.load_review(review)

	@_controller_locked
	def load_review(self, review: PGNReview) -> None:
		if self._context is GameContext.ACTIVE_COMPETITIVE_GAME and self._policy_service.active_competitive_game_ids:
			raise PolicyError("Cannot open PGN review while an online or account game is active")
		if not isinstance(review, PGNReview):
			raise TypeError("Review must be a PGNReview")
		self._pgn = review
		self._board = review.board
		self._session_snapshot_key = None
		self._context = GameContext.COMPLETED_GAME_REVIEW
		self._mode = AppMode.PGN_REVIEW
		self._interaction_mode.set_mode(
			InteractionMode.VIEW,
			can_analyze=lambda: False,
			can_play=lambda: False,
		)
		self._selected_square = "a1"
		self._move_origin = None
		self._notify_position_changed()

	@_controller_locked
	def next_move(self) -> MoveRecord | None:
		if self._pgn is None:
			return self._navigate_online_history(1)
		move = self._pgn.next_move()
		if move is not None:
			self._board = self._pgn.board
			self._selected_square = move.to_square
			self._move_origin = None
			self._notify_position_changed()
		return move

	@_controller_locked
	def previous_move(self) -> MoveRecord | None:
		if self._pgn is None:
			return self._navigate_online_history(-1)
		move = self._pgn.previous_move()
		if move is not None:
			self._board = self._pgn.board
			self._selected_square = move.from_square
			self._move_origin = None
			self._notify_position_changed()
		return move

	def _navigate_online_history(self, delta: int) -> MoveRecord | None:
		"""Online navigation belongs to OnlineGamePositionSource, never the controller."""
		return None

	@_controller_locked
	def get_move_history(self) -> list[MoveRecord]:
		return self._pgn.move_history if self._pgn is not None else []

	@_controller_locked
	def navigate_move_history(self, ply: int) -> str:
		if self._pgn is None:
			raise ValueError("Move history navigation requires a loaded PGN")
		self._pgn.seek(ply)
		self._board = self._pgn.board
		self._selected_square = self._pgn.move_history[ply - 1].to_square if ply else "a1"
		self._move_origin = None
		self._notify_position_changed()
		return self._board.fen

	@_controller_locked
	def capability_allowed(self, capability: Capability) -> bool:
		return self._policy_service.evaluate(
			PolicyRequest(
				action=PolicyAction.CAPABILITY_ACCESS,
				context=self._context,
				source_capabilities=frozenset({
					Capability.ENGINE_RECOMMENDATIONS,
					Capability.HYPOTHETICAL_BRANCH_EDITING,
					Capability.BOARD_INSPECTION,
					Capability.SOURCE_HISTORY_NAVIGATION,
				}),
				capability=capability,
			),
			# A query, not an attempt: the UI asks this on every render.
			record_denial=False,
		).allowed

	@_controller_locked
	def command_help_topics(self, *, move_available: bool) -> frozenset[str]:
		"""Expose help topics using the same capability policy as command execution."""
		return available_command_topics(
			move_available=move_available,
			engine_allowed=self.capability_allowed(Capability.ENGINE_RECOMMENDATIONS),
			hypothetical_allowed=self.capability_allowed(Capability.HYPOTHETICAL_BRANCH_EDITING),
		)

	@_controller_locked
	def require_capability(self, capability: Capability) -> None:
		self._policy_service.require(
			PolicyRequest(
				action=PolicyAction.CAPABILITY_ACCESS,
				context=self._context,
				source_capabilities=frozenset({
					Capability.ENGINE_RECOMMENDATIONS,
					Capability.HYPOTHETICAL_BRANCH_EDITING,
					Capability.BOARD_INSPECTION,
					Capability.SOURCE_HISTORY_NAVIGATION,
				}),
				capability=capability,
			)
		)
