import threading
from collections.abc import Callable
from enum import Enum
from functools import wraps

import chess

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
		self._online_revision = -1
		self._online_history_game_id: str | None = None
		self._online_history: list[BoardState] = []
		self._online_moves: tuple[str, ...] = ()
		self._online_initial_fen: str | None = None
		self._online_history_cursor: int | None = None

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

	@_controller_locked
	def engine_position_snapshot(self) -> tuple[str, str]:
		self.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		return self._board.fen, f"{self._position_revision}:{self._board.fen}"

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
			self._online_history = []
			self._online_moves = ()
			self._online_initial_fen = None
			self._online_history_cursor = None
		self._online_history_game_id = game_id
		self._online_game_id = game_id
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
	def is_live_online_position(self) -> bool:
		return self._online_game_id is not None and self._online_history_cursor is None

	@property
	@_controller_locked
	def has_online_history(self) -> bool:
		return bool(self._online_history)

	@_controller_locked
	def reconcile_active_competitive_games(self, game_ids) -> tuple[str, ...]:
		"""Replace account activity from an authoritative /account/playing result."""
		current = set(game_ids)
		if any(not isinstance(game_id, str) or not game_id for game_id in current):
			raise ValueError("active game ids must be nonempty strings")
		previous = self._policy_service.active_competitive_game_ids
		removed = self._policy_service.reconcile_active_competitive_games(current)
		if current and self._online_game_id not in current:
			self._interaction_mode.set_mode(
				InteractionMode.VIEW,
				can_analyze=lambda: False,
				can_play=lambda: False,
			)
		if self._online_game_id not in current:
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
		self._board = BoardState(fen)
		self._move_origin = None
		self._notify_position_changed()

	@_controller_locked
	def apply_online_snapshot(self, snapshot) -> bool:
		"""Apply a server snapshot on the controller's owning (UI) thread."""
		if self._online_game_id != snapshot.game_id or self._mode is not AppMode.ONLINE_GAME:
			return False
		if snapshot.revision <= self._online_revision:
			return False
		initial_fen = snapshot.initial_fen
		if (
			snapshot.moves == self._online_moves
			and initial_fen == self._online_initial_fen
			and self._online_history
			and self._online_history[-1].fen == snapshot.fen
		):
			self._online_revision = snapshot.revision
			return True
		try:
			board = chess.Board(initial_fen) if initial_fen else chess.Board()
			history = [BoardState(board)]
			for uci in snapshot.moves:
				board.push_uci(uci)
				history.append(BoardState(board))
		except (ValueError, chess.InvalidMoveError, chess.IllegalMoveError) as error:
			raise ValueError("Online snapshot contains an invalid server move history") from error
		if board.fen() != snapshot.fen:
			raise ValueError("Online snapshot FEN does not match its server move history")
		previous_index = (
			len(self._online_history) - 1
			if self._online_history_cursor is None
			else self._online_history_cursor
		)
		previous_prefix = self._online_moves[:previous_index]
		previous_fen = self._board.fen
		self._online_history = history
		self._online_moves = tuple(snapshot.moves)
		self._online_initial_fen = initial_fen
		self._online_history_game_id = snapshot.game_id
		if self._online_history_cursor is not None:
			self._online_history_cursor = min(self._online_history_cursor, len(history) - 1)
			self._board = history[self._online_history_cursor]
		else:
			self._board = history[-1]
		displayed_index = (
			len(history) - 1
			if self._online_history_cursor is None
			else self._online_history_cursor
		)
		displayed_changed = (
			previous_index != displayed_index
			or previous_fen != self._board.fen
			or previous_prefix != self._online_moves[:displayed_index]
		)
		self._online_revision = snapshot.revision
		if displayed_changed:
			self._move_origin = None
			self._notify_position_changed()
		return True

	@_controller_locked
	def finish_online_game(self, game_id: str, server_status: str) -> None:
		if game_id not in self._policy_service.active_competitive_game_ids:
			raise ValueError("game_id is not tracked as active")
		if not server_status or server_status == "started":
			raise ValueError("Online game can finish only after a server terminal status")
		self._policy_service.remove_active_competitive_game(game_id)
		if self._online_game_id == game_id:
			self._online_game_id = None
			self._online_revision = -1
			self._mode = AppMode.OFFLINE_BOARD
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
		if not self._online_history:
			return None
		current = (
			len(self._online_history) - 1
			if self._online_history_cursor is None
			else self._online_history_cursor
		)
		target = min(len(self._online_history) - 1, max(0, current + delta))
		if target == current:
			return None
		if delta < 0:
			move = self._online_history[current].last_move
			self._online_history_cursor = target
		else:
			move = self._online_history[target].last_move
			self._online_history_cursor = None if target == len(self._online_history) - 1 else target
		self._board = self._online_history[target]
		if move is not None:
			self._selected_square = move.from_square if delta < 0 else move.to_square
		self._move_origin = None
		self._notify_position_changed()
		return move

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
			)
		).allowed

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
