"""Per-position deterministic chess facts built from python-chess without mutating the source."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import chess

from .board import MoveRecord, record_move, resolve_move_notation
from .piece_activity import PieceActivity, capture_exchanges

_RANK_FILE_SLIDERS = frozenset({chess.ROOK, chess.QUEEN})
_DIAGONAL_SLIDERS = frozenset({chess.BISHOP, chess.QUEEN})
_ALL_SLIDERS = frozenset({chess.BISHOP, chess.ROOK, chess.QUEEN})


@dataclass(frozen=True)
class ControllerInfo:
	square: chess.Square
	piece: chess.Piece
	pinned: bool


@dataclass(frozen=True)
class SquareControl:
	square: chess.Square
	occupant: chess.Piece | None
	white_controllers: tuple[ControllerInfo, ...]
	black_controllers: tuple[ControllerInfo, ...]


@dataclass(frozen=True)
class SquareAccess:
	square: chess.Square
	occupant: chess.Piece | None
	turn: chess.Color
	legal_moves: tuple[str, ...]
	legal_captures: tuple[str, ...]
	legal_non_captures: tuple[str, ...]
	en_passant_moves: tuple[str, ...]
	promotions: tuple[str, ...]
	restricted_attackers: tuple[ControllerInfo, ...]
	opponent_controllers: tuple[ControllerInfo, ...]


@dataclass(frozen=True)
class UncontrolledSquares:
	color: chess.Color | None
	squares: tuple[chess.Square, ...]


class FileStatus(StrEnum):
	OPEN = "open"
	HALF_OPEN_WHITE = "half-open for white"
	HALF_OPEN_BLACK = "half-open for black"
	CLOSED = "closed"


@dataclass(frozen=True)
class RayReach:
	square: chess.Square
	piece: chess.Piece | None
	direction: str
	open_squares: tuple[chess.Square, ...]
	blocked_by: tuple[chess.Square, chess.Piece] | None


@dataclass(frozen=True)
class LineInspection:
	kind: str
	label: str
	squares: tuple[chess.Square, ...]
	occupants: tuple[tuple[chess.Square, chess.Piece], ...]
	white_pawns: tuple[chess.Square, ...]
	black_pawns: tuple[chess.Square, ...]
	file_status: FileStatus | None
	rays: tuple[RayReach, ...]
	legal_slider_moves: tuple[str, ...] = ()
	has_turn_slider: bool = False
	square_controls: tuple[SquareControl, ...] = ()


@dataclass(frozen=True)
class FilesOverview:
	files: tuple[LineInspection, ...]


@dataclass(frozen=True)
class DiagonalEntry:
	span: str
	color_complex: str
	line: LineInspection
	from_square_rays: tuple[RayReach, ...] = ()


@dataclass(frozen=True)
class DiagonalInspection:
	square: chess.Square
	occupant: chess.Piece | None
	square_color: str
	diagonals: tuple[DiagonalEntry, ...]


@dataclass(frozen=True)
class PieceStateChange:
	square: chess.Square
	piece: chess.Piece


@dataclass(frozen=True)
class PinChange:
	square: chess.Square
	piece: chess.Piece
	pinned: bool


@dataclass(frozen=True)
class FileStatusChange:
	file_letter: str
	before: FileStatus
	after: FileStatus


@dataclass(frozen=True)
class RayChange:
	square: chess.Square
	piece: chess.Piece
	gained: tuple[chess.Square, ...]
	lost: tuple[chess.Square, ...]


@dataclass(frozen=True)
class WhatIfDiff:
	move: MoveRecord
	check_given: bool
	checkmate: bool
	stalemate: bool
	check_resolved: bool
	white_gained_control: tuple[chess.Square, ...]
	white_lost_control: tuple[chess.Square, ...]
	black_gained_control: tuple[chess.Square, ...]
	black_lost_control: tuple[chess.Square, ...]
	mover_newly_defended: tuple[PieceStateChange, ...]
	mover_became_undefended: tuple[PieceStateChange, ...]
	mover_became_exposed: tuple[PieceStateChange, ...]
	mover_no_longer_exposed: tuple[PieceStateChange, ...]
	opponent_newly_attacked: tuple[PieceStateChange, ...]
	opponent_lost_defense: tuple[PieceStateChange, ...]
	pins_created: tuple[PinChange, ...]
	pins_resolved: tuple[PinChange, ...]
	file_changes: tuple[FileStatusChange, ...]
	slider_ray_changes: tuple[RayChange, ...]


def square_color_name(square: chess.Square) -> str:
	return "light" if (chess.square_file(square) + chess.square_rank(square)) % 2 == 1 else "dark"


def _move_square_mapping(
	board: chess.Board, move: chess.Move,
) -> tuple[set[chess.Square], list[tuple[chess.Square, chess.Square]]]:
	changed = {move.from_square, move.to_square}
	moved_pairs: list[tuple[chess.Square, chess.Square]] = [(move.from_square, move.to_square)]
	if board.is_en_passant(move):
		changed.add(chess.square(chess.square_file(move.to_square), chess.square_rank(move.from_square)))
	if board.is_castling(move):
		rank = chess.square_rank(move.from_square)
		rook_from = chess.square(7 if move.to_square > move.from_square else 0, rank)
		rook_to = chess.square(chess.square_file(move.from_square) + (1 if move.to_square > move.from_square else -1), rank)
		changed.update((rook_from, rook_to))
		moved_pairs.append((rook_from, rook_to))
	return changed, moved_pairs


class PositionFacts:
	"""Per-position deterministic chess facts, generating legal moves at most once."""

	def __init__(self, board: chess.Board) -> None:
		self._board = board.copy(stack=True)
		self._legal_moves: tuple[chess.Move, ...] | None = None
		self._legal_sans: dict[chess.Move, str] | None = None
		self._attackers_cache: dict[tuple[chess.Color, chess.Square], tuple[chess.Square, ...]] = {}
		self._attacks_cache: dict[chess.Square, tuple[chess.Square, ...]] = {}
		self._pinned_cache: dict[chess.Square, bool] = {}

	@classmethod
	def from_fen(cls, fen: str) -> PositionFacts:
		return cls(chess.Board(fen))

	@property
	def turn(self) -> chess.Color:
		return self._board.turn

	@property
	def in_check(self) -> bool:
		return self._board.is_check()

	@property
	def is_checkmate(self) -> bool:
		return self._board.is_checkmate()

	@property
	def is_stalemate(self) -> bool:
		return self._board.is_stalemate()

	@property
	def checkers(self) -> tuple[ControllerInfo, ...]:
		return self.controllers_for_squares(tuple(self._board.checkers()))

	@property
	def fen(self) -> str:
		return self._board.fen()

	@property
	def legal_moves(self) -> tuple[chess.Move, ...]:
		if self._legal_moves is None:
			self._legal_moves = tuple(self._board.legal_moves)
		return self._legal_moves

	def _san(self, move: chess.Move) -> str:
		if self._legal_sans is None:
			self._legal_sans = {}
		san = self._legal_sans.get(move)
		if san is None:
			san = self._board.san(move)
			self._legal_sans[move] = san
		return san

	def piece_at(self, square: chess.Square) -> chess.Piece | None:
		return self._board.piece_at(square)

	def attacks(self, square: chess.Square) -> tuple[chess.Square, ...]:
		cached = self._attacks_cache.get(square)
		if cached is None:
			cached = tuple(self._board.attacks(square))
			self._attacks_cache[square] = cached
		return cached

	def attackers(self, color: chess.Color, square: chess.Square) -> tuple[chess.Square, ...]:
		key = (color, square)
		cached = self._attackers_cache.get(key)
		if cached is None:
			cached = tuple(self._board.attackers(color, square))
			self._attackers_cache[key] = cached
		return cached

	def is_pinned(self, square: chess.Square) -> bool:
		cached = self._pinned_cache.get(square)
		if cached is None:
			piece = self._board.piece_at(square)
			cached = False if piece is None else self._board.is_pinned(piece.color, square)
			self._pinned_cache[square] = cached
		return cached

	def controllers_for_squares(self, squares: tuple[chess.Square, ...]) -> tuple[ControllerInfo, ...]:
		result: list[ControllerInfo] = []
		for attacker_square in squares:
			piece = self._board.piece_at(attacker_square)
			if piece is not None:
				result.append(ControllerInfo(attacker_square, piece, self.is_pinned(attacker_square)))
		return tuple(result)

	def controllers(self, color: chess.Color, square: chess.Square) -> tuple[ControllerInfo, ...]:
		return self.controllers_for_squares(self.attackers(color, square))

	def legal_king_destinations(self, square: chess.Square) -> tuple[str, ...] | None:
		"""Return legal destination squares only when this king belongs to the side to move."""
		piece = self._board.piece_at(square)
		if piece is None or piece.piece_type != chess.KING:
			raise ValueError(f"No king on {chess.square_name(square)}.")
		if piece.color != self._board.turn:
			return None
		return tuple(
			chess.square_name(move.to_square)
			for move in self.legal_moves
			if move.from_square == square
		)

	def piece_activity(
		self,
		square: chess.Square,
		*,
		include_exchanges: bool = False,
		include_legal_moves: bool = True,
	) -> PieceActivity:
		piece = self._board.piece_at(square)
		if piece is None:
			raise ValueError(f"No piece on {chess.square_name(square)}.")
		need_moves = (include_legal_moves and piece.color == self._board.turn) or (
			include_exchanges and piece.color != self._board.turn
		)
		legal_moves = self.legal_moves if need_moves else ()
		piece_moves = (
			tuple(self._san(move) for move in legal_moves if move.from_square == square)
			if include_legal_moves and piece.color == self._board.turn
			else None
		)
		exchanges = (
			capture_exchanges(self._board, square, legal_moves)
			if include_exchanges and piece.color != self._board.turn
			else ()
		)
		return PieceActivity(
			square,
			piece,
			self.attacks(square),
			self.attackers(not piece.color, square),
			self.attackers(piece.color, square),
			piece_moves,
			exchanges,
			self.is_pinned(square),
		)

	def all_piece_activities(self, *, include_legal_moves: bool = False) -> tuple[PieceActivity, ...]:
		return tuple(
			self.piece_activity(square, include_legal_moves=include_legal_moves)
			for square in sorted(self._board.piece_map())
		)

	def square_control(self, square: chess.Square) -> SquareControl:
		return SquareControl(
			square=square,
			occupant=self._board.piece_at(square),
			white_controllers=self.controllers(chess.WHITE, square),
			black_controllers=self.controllers(chess.BLACK, square),
		)

	def square_access(self, square: chess.Square) -> SquareAccess:
		matching_moves = tuple(move for move in self.legal_moves if move.to_square == square)
		legal_sans: list[str] = []
		captures: list[str] = []
		non_captures: list[str] = []
		en_passant: list[str] = []
		promotions: list[str] = []
		legal_origins: set[chess.Square] = set()
		for move in matching_moves:
			san = self._san(move)
			legal_sans.append(san)
			legal_origins.add(move.from_square)
			if self._board.is_capture(move):
				captures.append(san)
			else:
				non_captures.append(san)
			if self._board.is_en_passant(move):
				en_passant.append(san)
			if move.promotion is not None:
				promotions.append(san)
		restricted = tuple(
			ctrl for ctrl in self.controllers(self._board.turn, square) if ctrl.square not in legal_origins
		)
		return SquareAccess(
			square=square,
			occupant=self._board.piece_at(square),
			turn=self._board.turn,
			legal_moves=tuple(legal_sans),
			legal_captures=tuple(captures),
			legal_non_captures=tuple(non_captures),
			en_passant_moves=tuple(en_passant),
			promotions=tuple(promotions),
			restricted_attackers=restricted,
			opponent_controllers=self.controllers(not self._board.turn, square),
		)

	def uncontrolled_squares(self, color: chess.Color | None = None) -> UncontrolledSquares:
		squares: list[chess.Square] = []
		for square in chess.SQUARES:
			if color is None:
				controlled = bool(self.attackers(chess.WHITE, square) or self.attackers(chess.BLACK, square))
			else:
				controlled = bool(self.attackers(color, square))
			if not controlled:
				squares.append(square)
		return UncontrolledSquares(color=color, squares=tuple(squares))

	def _walk_ray(
		self,
		squares: tuple[chess.Square, ...],
		start_idx: int,
		step: int,
		direction: str,
		piece: chess.Piece | None,
	) -> RayReach | None:
		pos = start_idx + step
		if not (0 <= pos < len(squares)):
			return None
		open_sq: list[chess.Square] = []
		blocked_by: tuple[chess.Square, chess.Piece] | None = None
		while 0 <= pos < len(squares):
			target = squares[pos]
			blocker = self._board.piece_at(target)
			if blocker is not None:
				blocked_by = (target, blocker)
				break
			open_sq.append(target)
			pos += step
		return RayReach(squares[start_idx], piece, direction, tuple(open_sq), blocked_by)

	def _line_rays(
		self,
		squares: tuple[chess.Square, ...],
		occupants: list[tuple[chess.Square, chess.Piece]],
		slider_types: frozenset[chess.PieceType],
	) -> tuple[RayReach, ...]:
		if len(squares) < 2:
			return ()
		index_by_square = {square: idx for idx, square in enumerate(squares)}
		start_label = chess.square_name(squares[0])
		end_label = chess.square_name(squares[-1])
		rays: list[RayReach] = []
		for square, piece in occupants:
			if piece.piece_type not in slider_types:
				continue
			idx = index_by_square[square]
			for step, direction in ((1, f"toward {end_label}"), (-1, f"toward {start_label}")):
				ray = self._walk_ray(squares, idx, step, direction, piece)
				if ray is not None:
					rays.append(ray)
		return tuple(rays)

	def _from_square_rays(
		self,
		squares: tuple[chess.Square, ...],
		square: chess.Square,
	) -> tuple[RayReach, ...]:
		idx = squares.index(square)
		piece = self._board.piece_at(square)
		start_label = chess.square_name(squares[0])
		end_label = chess.square_name(squares[-1])
		rays: list[RayReach] = []
		for step, direction in ((1, f"toward {end_label}"), (-1, f"toward {start_label}")):
			ray = self._walk_ray(squares, idx, step, direction, piece)
			if ray is not None:
				rays.append(ray)
		return tuple(rays)

	def _line_legal_slider_moves(
		self,
		squares: tuple[chess.Square, ...],
		occupants: list[tuple[chess.Square, chess.Piece]],
		slider_types: frozenset[chess.PieceType],
	) -> tuple[bool, tuple[str, ...]]:
		turn_sliders = {
			sq for sq, piece in occupants
			if piece.color == self._board.turn and piece.piece_type in slider_types
		}
		if not turn_sliders:
			return False, ()
		square_set = set(squares)
		moves = tuple(
			self._san(move)
			for move in self.legal_moves
			if move.from_square in turn_sliders and move.to_square in square_set
		)
		return True, moves

	def _inspect_line(
		self,
		kind: str,
		label: str,
		squares: tuple[chess.Square, ...],
		slider_types: frozenset[chess.PieceType],
		*,
		include_file_status: bool = False,
		include_legal_moves: bool = False,
		include_controls: bool = False,
	) -> LineInspection:
		occupants: list[tuple[chess.Square, chess.Piece]] = []
		white_pawns: list[chess.Square] = []
		black_pawns: list[chess.Square] = []
		for square in squares:
			piece = self._board.piece_at(square)
			if piece is not None:
				occupants.append((square, piece))
				if piece.piece_type == chess.PAWN:
					if piece.color == chess.WHITE:
						white_pawns.append(square)
					else:
						black_pawns.append(square)
		file_status: FileStatus | None = None
		if include_file_status:
			if not white_pawns and not black_pawns:
				file_status = FileStatus.OPEN
			elif not white_pawns:
				file_status = FileStatus.HALF_OPEN_WHITE
			elif not black_pawns:
				file_status = FileStatus.HALF_OPEN_BLACK
			else:
				file_status = FileStatus.CLOSED
		rays = self._line_rays(squares, occupants, slider_types)
		has_turn_slider, legal_slider_moves = (
			self._line_legal_slider_moves(squares, occupants, slider_types)
			if include_legal_moves
			else (False, ())
		)
		controls = (
			tuple(self.square_control(sq) for sq in squares)
			if include_controls
			else ()
		)
		return LineInspection(
			kind=kind,
			label=label,
			squares=squares,
			occupants=tuple(occupants),
			white_pawns=tuple(white_pawns),
			black_pawns=tuple(black_pawns),
			file_status=file_status,
			rays=rays,
			legal_slider_moves=legal_slider_moves,
			has_turn_slider=has_turn_slider,
			square_controls=controls,
		)

	def inspect_file(self, file_letter_or_index: str | int, *, include_legal_moves: bool = True) -> LineInspection:
		if isinstance(file_letter_or_index, int) and not isinstance(file_letter_or_index, bool):
			if file_letter_or_index not in range(8):
				raise ValueError(f"Invalid file index: {file_letter_or_index!r}")
			file_idx = file_letter_or_index
			normalized = chess.FILE_NAMES[file_idx]
		else:
			normalized = str(file_letter_or_index).strip().lower()
			if len(normalized) != 1 or normalized not in chess.FILE_NAMES:
				raise ValueError(f"Invalid file: {file_letter_or_index!r}")
			file_idx = chess.FILE_NAMES.index(normalized)
		squares = tuple(chess.square(file_idx, rank_idx) for rank_idx in range(8))
		return self._inspect_line(
			"file",
			normalized,
			squares,
			_RANK_FILE_SLIDERS,
			include_file_status=True,
			include_legal_moves=include_legal_moves,
		)

	def inspect_rank(self, rank_number_or_index: int, *, is_zero_based: bool = False) -> LineInspection:
		if not isinstance(rank_number_or_index, int) or isinstance(rank_number_or_index, bool):
			raise TypeError(f"Invalid rank: {rank_number_or_index!r}")
		rank_idx = rank_number_or_index if is_zero_based else rank_number_or_index - 1
		if rank_idx not in range(8):
			raise ValueError(f"Invalid rank: {rank_number_or_index!r}")
		squares = tuple(chess.square(file_idx, rank_idx) for file_idx in range(8))
		return self._inspect_line(
			"rank",
			str(rank_idx + 1),
			squares,
			_RANK_FILE_SLIDERS,
			include_legal_moves=True,
			include_controls=True,
		)

	def files_overview(self) -> FilesOverview:
		return FilesOverview(
			tuple(self.inspect_file(idx, include_legal_moves=False) for idx in range(8))
		)

	def inspect_diagonal(self, square: chess.Square) -> DiagonalInspection:
		file_idx = chess.square_file(square)
		rank_idx = chess.square_rank(square)
		entries: list[DiagonalEntry] = []
		for step_file, step_rank in ((1, 1), (1, -1)):
			f, r = file_idx, rank_idx
			while 0 <= f - step_file < 8 and 0 <= r - step_rank < 8:
				f -= step_file
				r -= step_rank
			squares: list[chess.Square] = []
			while 0 <= f < 8 and 0 <= r < 8:
				squares.append(chess.square(f, r))
				f += step_file
				r += step_rank
			if len(squares) < 2:
				continue
			sq_tuple = tuple(squares)
			span = f"{chess.square_name(sq_tuple[0])}-{chess.square_name(sq_tuple[-1])}"
			line = self._inspect_line(
				"diagonal",
				span,
				sq_tuple,
				_DIAGONAL_SLIDERS,
				include_legal_moves=True,
			)
			entries.append(
				DiagonalEntry(
					span=span,
					color_complex=square_color_name(sq_tuple[0]),
					line=line,
					from_square_rays=self._from_square_rays(sq_tuple, square),
				)
			)
		return DiagonalInspection(
			square=square,
			occupant=self._board.piece_at(square),
			square_color=square_color_name(square),
			diagonals=tuple(entries),
		)

	def whatif(self, notation: str) -> WhatIfDiff:
		after_board = self._board.copy(stack=False)
		move = resolve_move_notation(after_board, notation)
		record = record_move(after_board, move)
		changed, moved_pairs = _move_square_mapping(after_board, move)
		mover_color = after_board.turn
		was_in_check = after_board.is_check()
		after_board.push(move)
		after = PositionFacts(after_board)

		check_given = after_board.is_check()
		checkmate = check_given and after_board.is_checkmate()
		stalemate = (not check_given) and after_board.is_stalemate()
		# A legal move from check always resolves the mover's check, even if it gives countercheck.
		check_resolved = was_in_check

		white_gained: list[chess.Square] = []
		white_lost: list[chess.Square] = []
		black_gained: list[chess.Square] = []
		black_lost: list[chess.Square] = []
		for sq in chess.SQUARES:
			w_before = bool(self.attackers(chess.WHITE, sq))
			w_after = bool(after.attackers(chess.WHITE, sq))
			if not w_before and w_after:
				white_gained.append(sq)
			elif w_before and not w_after:
				white_lost.append(sq)
			b_before = bool(self.attackers(chess.BLACK, sq))
			b_after = bool(after.attackers(chess.BLACK, sq))
			if not b_before and b_after:
				black_gained.append(sq)
			elif b_before and not b_after:
				black_lost.append(sq)

		mover_newly_defended: list[PieceStateChange] = []
		mover_became_undefended: list[PieceStateChange] = []
		mover_became_exposed: list[PieceStateChange] = []
		mover_no_longer_exposed: list[PieceStateChange] = []
		opponent_newly_attacked: list[PieceStateChange] = []
		opponent_lost_defense: list[PieceStateChange] = []
		pins_created: list[PinChange] = []
		pins_resolved: list[PinChange] = []
		slider_ray_changes: list[RayChange] = []

		tracked_pairs: list[tuple[chess.Square, chess.Square, bool]] = [
			(sq, sq, True) for sq in chess.SQUARES if sq not in changed
		]
		tracked_pairs.extend((before_sq, after_sq, False) for before_sq, after_sq in moved_pairs)

		for before_sq, after_sq, stationary in tracked_pairs:
			before_piece = self.piece_at(before_sq)
			after_piece = after.piece_at(after_sq)
			if before_piece is None or after_piece is None or before_piece.color != after_piece.color:
				continue
			if stationary and before_piece.piece_type != after_piece.piece_type:
				continue
			before_def = len(self.attackers(before_piece.color, before_sq))
			after_def = len(after.attackers(after_piece.color, after_sq))
			before_att = len(self.attackers(not before_piece.color, before_sq))
			after_att = len(after.attackers(not after_piece.color, after_sq))
			if before_piece.color == mover_color:
				if before_def == 0 and after_def > 0:
					mover_newly_defended.append(PieceStateChange(after_sq, after_piece))
				elif before_def > 0 and after_def == 0:
					mover_became_undefended.append(PieceStateChange(after_sq, after_piece))
				was_exp = before_piece.piece_type != chess.KING and before_att > 0 and before_def == 0
				is_exp = after_piece.piece_type != chess.KING and after_att > 0 and after_def == 0
				if not was_exp and is_exp:
					mover_became_exposed.append(PieceStateChange(after_sq, after_piece))
				elif was_exp and not is_exp:
					mover_no_longer_exposed.append(PieceStateChange(after_sq, after_piece))
			else:
				if before_att == 0 and after_att > 0:
					opponent_newly_attacked.append(PieceStateChange(after_sq, after_piece))
				if before_def > 0 and after_def == 0:
					opponent_lost_defense.append(PieceStateChange(after_sq, after_piece))
			was_pinned = self.is_pinned(before_sq)
			is_pinned = after.is_pinned(after_sq)
			if not was_pinned and is_pinned:
				pins_created.append(PinChange(after_sq, after_piece, True))
			elif was_pinned and not is_pinned:
				pins_resolved.append(PinChange(after_sq, after_piece, False))
			if stationary and before_piece.piece_type in _ALL_SLIDERS:
				before_rays = set(self.attacks(before_sq))
				after_rays = set(after.attacks(after_sq))
				gained_rays = tuple(sorted(after_rays - before_rays))
				lost_rays = tuple(sorted(before_rays - after_rays))
				if gained_rays or lost_rays:
					slider_ray_changes.append(RayChange(after_sq, after_piece, gained_rays, lost_rays))

		before_files = self.files_overview().files
		after_files = after.files_overview().files
		file_changes = tuple(
			FileStatusChange(b.label, b.file_status, a.file_status)
			for b, a in zip(before_files, after_files, strict=True)
			if b.file_status is not None and a.file_status is not None and b.file_status != a.file_status
		)

		return WhatIfDiff(
			move=record,
			check_given=check_given,
			checkmate=checkmate,
			stalemate=stalemate,
			check_resolved=check_resolved,
			white_gained_control=tuple(white_gained),
			white_lost_control=tuple(white_lost),
			black_gained_control=tuple(black_gained),
			black_lost_control=tuple(black_lost),
			mover_newly_defended=tuple(mover_newly_defended),
			mover_became_undefended=tuple(mover_became_undefended),
			mover_became_exposed=tuple(mover_became_exposed),
			mover_no_longer_exposed=tuple(mover_no_longer_exposed),
			opponent_newly_attacked=tuple(opponent_newly_attacked),
			opponent_lost_defense=tuple(opponent_lost_defense),
			pins_created=tuple(pins_created),
			pins_resolved=tuple(pins_resolved),
			file_changes=file_changes,
			slider_ray_changes=tuple(slider_ray_changes),
		)
