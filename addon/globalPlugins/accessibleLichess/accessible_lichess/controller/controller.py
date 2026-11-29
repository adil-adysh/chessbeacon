from collections.abc import Callable
from enum import Enum

from ..chess_core.board import BoardState, MoveRecord, parse_square
from ..chess_core.pgn import PGNReview
from ..policies.capabilities import Capability, GameContext, PolicyError, capability_allowed
from ..sessions.models import SessionSnapshot


class AppMode(str, Enum):
	OFFLINE_BOARD = "offlineBoard"
	PGN_REVIEW = "pgnReview"
	LIVE_BROADCAST = "liveBroadcast"
	ONLINE_GAME = "onlineGame"
	ANALYSIS = "analysis"
	PUZZLE = "puzzle"


class ChessController:
	"""Coordinates chess state and navigation without importing NVDA or HTTP code."""

	def __init__(self, context: GameContext | str = GameContext.OFFLINE_ANALYSIS):
		self._board = BoardState()
		self._pgn: PGNReview | None = None
		self._selected_square = "a1"
		self._move_origin: str | None = None
		self._white_at_bottom = True
		self._context = GameContext(context)
		self._mode = AppMode.OFFLINE_BOARD
		self._position_revision = 0
		self._session_snapshot_key: tuple[object, ...] | None = None
		self._change_listeners: list[Callable[[], None]] = []
		self._online_game_id: str | None = None

	@property
	def mode(self) -> AppMode:
		return self._mode

	@property
	def context(self) -> GameContext:
		return self._context

	@property
	def selected_square(self) -> str:
		return self._selected_square

	@property
	def focused_square(self) -> str:
		return self._selected_square

	@property
	def move_origin(self) -> str | None:
		return self._move_origin

	@property
	def legal_destinations(self) -> tuple[str, ...]:
		if self._move_origin is None:
			return ()
		return tuple(dict.fromkeys(move.to_square for move in self._board.legal_moves(self._move_origin)))

	@property
	def white_at_bottom(self) -> bool:
		return self._white_at_bottom

	@property
	def fen(self) -> str:
		return self._board.fen

	@property
	def board(self) -> BoardState:
		return self._board

	@property
	def position_id(self) -> str:
		return f"{self._position_revision}:{self._board.fen}"

	def subscribe_position_changes(self, listener: Callable[[], None]) -> Callable[[], None]:
		self._change_listeners.append(listener)

		def unsubscribe() -> None:
			if listener in self._change_listeners:
				self._change_listeners.remove(listener)

		return unsubscribe

	def set_context(self, context: GameContext | str) -> None:
		new_context = GameContext(context)
		if self._online_game_id is not None and new_context is not GameContext.ACTIVE_COMPETITIVE_GAME:
			raise PolicyError("Game context cannot change during an active online game")
		if new_context is self._context:
			return
		self._context = new_context
		self._notify_position_changed()

	def begin_online_game(self, game_id: str) -> None:
		if not game_id:
			raise ValueError("game_id must not be empty")
		if self._online_game_id is not None and self._online_game_id != game_id:
			raise ValueError("Another online game is already active")
		self._online_game_id = game_id
		self._context = GameContext.ACTIVE_COMPETITIVE_GAME
		self._mode = AppMode.ONLINE_GAME
		self._pgn = None
		self._move_origin = None
		self._notify_position_changed()

	def set_online_position(self, fen: str) -> None:
		if self._online_game_id is None or self._mode is not AppMode.ONLINE_GAME:
			raise ValueError("Online position updates require an active online game")
		self._board = BoardState(fen)
		self._move_origin = None
		self._notify_position_changed()

	def finish_online_game(self, game_id: str, server_status: str) -> None:
		if self._online_game_id != game_id:
			raise ValueError("game_id does not match the active online game")
		if not server_status or server_status == "started":
			raise ValueError("Online game can finish only after a server terminal status")
		self._online_game_id = None
		self._context = GameContext.COMPLETED_GAME_REVIEW
		self._mode = AppMode.OFFLINE_BOARD
		self._move_origin = None
		self._session_snapshot_key = None
		self._notify_position_changed()

	def set_position_snapshot(
		self,
		snapshot: SessionSnapshot,
		*,
		context: GameContext | str | None = None,
		preserve_focus: bool = False,
	) -> None:
		"""Render one authoritative session snapshot while retaining board navigation state."""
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
	def last_move(self) -> MoveRecord | None:
		return self._board.last_move

	def select_square(self, coordinate: str) -> str:
		parse_square(coordinate)
		self._selected_square = coordinate
		return coordinate

	def select_move_origin(self, coordinate: str) -> tuple[str, ...]:
		parse_square(coordinate)
		moves = self._board.legal_moves(coordinate)
		if not moves:
			raise ValueError(f"No legal moves from {coordinate}.")
		self._selected_square = coordinate
		self._move_origin = coordinate
		return tuple(dict.fromkeys(move.to_square for move in moves))

	def cancel_move_selection(self) -> None:
		self._move_origin = None

	def play_selected_destination(self, coordinate: str, promotion: str | None = None) -> MoveRecord:
		if self._move_origin is None:
			raise ValueError("Select a piece before choosing a destination.")
		return self.play_move(self._move_origin, coordinate, promotion)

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

	def squares_on_rank(self, rank: int) -> list[str]:
		if not isinstance(rank, int) or isinstance(rank, bool) or rank not in range(1, 9):
			raise ValueError("Rank must be an integer from 1 to 8")
		return [square for square in self.ordered_squares() if int(square[1]) == rank]

	def squares_on_file(self, file_letter: str) -> list[str]:
		if not isinstance(file_letter, str) or len(file_letter) != 1 or file_letter.lower() not in "abcdefgh":
			raise ValueError("File must be a letter from a to h")
		file_letter = file_letter.lower()
		return [square for square in self.ordered_squares() if square[0] == file_letter]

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

	def play_move(self, from_square: str, to_square: str, promotion: str | None = None) -> MoveRecord:
		self._require_offline_move_context()
		if promotion is not None and promotion not in ("q", "r", "b", "n"):
			raise ValueError("Promotion must be q, r, b, or n")
		move = self._board.push_uci(from_square + to_square + (promotion or ""))
		self._finish_local_move(move)
		return move

	def play_notation(self, notation: str) -> MoveRecord:
		self._require_offline_move_context()
		is_uci = len(notation) in (4, 5) and all(character in "abcdefgh12345678" for character in notation[:4].lower())
		if is_uci:
			move = self._board.push_uci(notation.lower())
		else:
			move = self._board.push_san(notation)
		self._finish_local_move(move)
		return move

	def _require_offline_move_context(self) -> None:
		if self._mode is AppMode.PGN_REVIEW:
			raise ValueError("Moves are disabled during PGN review")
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

	def set_orientation(self, white_at_bottom: bool) -> None:
		self._white_at_bottom = white_at_bottom

	def toggle_orientation(self) -> bool:
		self._white_at_bottom = not self._white_at_bottom
		return self._white_at_bottom

	def ordered_squares(self) -> list[str]:
		return self._board.ordered_squares(self._white_at_bottom)

	def board_items(self) -> list[str]:
		return [f"{square}: {self._board.describe_square(square).piece or 'empty'}" for square in self.ordered_squares()]

	def legal_moves(self, coordinate: str | None = None) -> list[MoveRecord]:
		return self._board.legal_moves(coordinate or self._selected_square)

	def read_rank(self, rank: int) -> list[str]:
		return [
			f"{square.coordinate}: {square.piece or 'empty'}"
			for square in self._board.read_rank(rank)
		]

	def load_pgn(self, text: str) -> None:
		if self._online_game_id is not None:
			raise ValueError("Cannot replace the board during an active online game")
		review = PGNReview.from_text(text)
		self.load_review(review)

	def load_review(self, review: PGNReview) -> None:
		if not isinstance(review, PGNReview):
			raise TypeError("Review must be a PGNReview")
		self._pgn = review
		self._board = review.board
		self._session_snapshot_key = None
		self._context = GameContext.COMPLETED_GAME_REVIEW
		self._mode = AppMode.PGN_REVIEW
		self._selected_square = "a1"
		self._move_origin = None
		self._notify_position_changed()

	def next_move(self) -> MoveRecord | None:
		if self._pgn is None:
			return None
		move = self._pgn.next_move()
		if move is not None:
			self._board = self._pgn.board
			self._selected_square = move.to_square
			self._move_origin = None
			self._notify_position_changed()
		return move

	def previous_move(self) -> MoveRecord | None:
		if self._pgn is None:
			return None
		move = self._pgn.previous_move()
		if move is not None:
			self._board = self._pgn.board
			self._selected_square = move.from_square
			self._move_origin = None
			self._notify_position_changed()
		return move

	def get_move_history(self) -> list[MoveRecord]:
		return self._pgn.move_history if self._pgn is not None else []

	def navigate_move_history(self, ply: int) -> str:
		if self._pgn is None:
			raise ValueError("Move history navigation requires a loaded PGN")
		self._pgn.seek(ply)
		self._board = self._pgn.board
		self._selected_square = self._pgn.move_history[ply - 1].to_square if ply else "a1"
		self._move_origin = None
		self._notify_position_changed()
		return self._board.fen

	def capability_allowed(self, capability: Capability) -> bool:
		return capability_allowed(self._context, capability)

	def require_capability(self, capability: Capability) -> None:
		if not self.capability_allowed(capability):
			raise PolicyError(f"{capability.value} is disabled during an active competitive game")
