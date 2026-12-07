from __future__ import annotations

import re
from dataclasses import dataclass

import chess


class InvalidSquareError(ValueError):
	"""Raised when a square is not a lowercase algebraic board coordinate."""


def parse_square(coordinate: str) -> chess.Square:
	if not isinstance(coordinate, str) or len(coordinate) != 2 or coordinate[0] not in "abcdefgh" or coordinate[1] not in "12345678":
		raise InvalidSquareError(f"Invalid chess square: {coordinate!r}")
	return chess.parse_square(coordinate)


@dataclass(frozen=True)
class SquareInfo:
	coordinate: str
	piece: str | None


_CASTLING_SIDES = frozenset({"kingside", "queenside"})
_PROMOTION_PIECES = frozenset({"queen", "rook", "bishop", "knight"})


@dataclass(frozen=True)
class MoveRecord:
	"""Every fact needed to describe one move without re-reading the position."""

	uci: str
	san: str
	from_square: str
	to_square: str
	color: str
	capture: bool
	captured_piece: str | None
	moving_piece: str
	changed_squares: tuple[str, ...]
	move_number: int = 1
	castling: str | None = None
	promotion: str | None = None
	en_passant: bool = False
	check: bool = False
	checkmate: bool = False

	def __post_init__(self) -> None:
		if self.color not in ("white", "black"):
			raise ValueError("A move color must be white or black")
		if not isinstance(self.move_number, int) or isinstance(self.move_number, bool) or self.move_number < 1:
			raise ValueError("A move number must be a positive whole number")
		if self.castling is not None and self.castling not in _CASTLING_SIDES:
			raise ValueError("Castling must be kingside, queenside or absent")
		if self.promotion is not None and self.promotion not in _PROMOTION_PIECES:
			raise ValueError("A promotion must name a queen, rook, bishop or knight")

	@property
	def piece_name(self) -> str:
		"""The bare moving piece name, without its color."""
		return self.moving_piece.split(" ", 1)[1] if " " in self.moving_piece else self.moving_piece

	@property
	def named_side(self) -> str:
		return self.color.capitalize()


class BoardState:
	"""A validated python-chess board with accessibility-friendly queries."""

	def __init__(self, fen: str | chess.Board | None = None):
		try:
			self.board = fen.copy(stack=True) if isinstance(fen, chess.Board) else chess.Board(fen) if fen is not None else chess.Board()
		except ValueError as error:
			raise ValueError(f"Invalid FEN: {error}") from error
		if not self.board.is_valid():
			raise ValueError("Invalid FEN: position is not a valid chess position")

	@property
	def fen(self) -> str:
		return self.board.fen()

	@property
	def side_to_move(self) -> str:
		return "white" if self.board.turn else "black"

	@property
	def is_check(self) -> bool:
		return self.board.is_check()

	@property
	def is_checkmate(self) -> bool:
		return self.board.is_checkmate()

	@property
	def is_stalemate(self) -> bool:
		return self.board.is_stalemate()

	@property
	def is_game_over(self) -> bool:
		return self.board.outcome(claim_draw=False) is not None

	@property
	def game_over_reason(self) -> str | None:
		outcome = self.board.outcome(claim_draw=False)
		if outcome is None:
			return None
		termination = outcome.termination.name.lower().replace("_", " ")
		return "checkmate" if termination == "checkmate" else f"draw by {termination}"

	@property
	def last_move(self) -> MoveRecord | None:
		if not self.board.move_stack:
			return None
		move = self.board.peek()
		before = self.board.copy(stack=True)
		before.pop()
		return record_move(before, move)

	def describe_square(self, coordinate: str) -> SquareInfo:
		square = parse_square(coordinate)
		piece = self.board.piece_at(square)
		if piece is None:
			return SquareInfo(coordinate=coordinate, piece=None)
		color = "white" if piece.color else "black"
		return SquareInfo(coordinate=coordinate, piece=f"{color} {chess.piece_name(piece.piece_type)}")

	def legal_moves(self, from_square: str | None = None) -> list[MoveRecord]:
		square = parse_square(from_square) if from_square is not None else None
		return [record_move(self.board, move) for move in self.board.legal_moves if square is None or move.from_square == square]

	def push_uci(self, notation: str) -> MoveRecord:
		try:
			move = self.board.parse_uci(notation)
		except ValueError as error:
			raise ValueError(f"Invalid or illegal UCI move: {notation}") from error
		if move not in self.board.legal_moves:
			raise ValueError(f"Illegal UCI move: {notation}")
		record = record_move(self.board, move)
		self.board.push(move)
		return record

	def parse_san(self, notation: str) -> MoveRecord:
		try:
			move = self.board.parse_san(notation)
		except ValueError as error:
			raise ValueError(f"Invalid or illegal SAN move: {notation}") from error
		if move not in self.board.legal_moves:
			raise ValueError(f"Illegal SAN move: {notation}")
		return record_move(self.board, move)

	def push_san(self, notation: str) -> MoveRecord:
		try:
			move = self.board.parse_san(notation)
		except ValueError as error:
			raise ValueError(f"Invalid or illegal SAN move: {notation}") from error
		if move not in self.board.legal_moves:
			raise ValueError(f"Illegal SAN move: {notation}")
		record = record_move(self.board, move)
		self.board.push(move)
		return record

	def ordered_squares(self, white_at_bottom: bool = True) -> list[str]:
		files = "abcdefgh" if white_at_bottom else "hgfedcba"
		ranks = "87654321" if white_at_bottom else "12345678"
		return [f"{file}{rank}" for rank in ranks for file in files]

	def read_rank(self, rank: int) -> list[SquareInfo]:
		if not isinstance(rank, int) or isinstance(rank, bool) or rank not in range(1, 9):
			raise ValueError("Rank must be an integer from 1 to 8")
		return [self.describe_square(f"{file}{rank}") for file in "abcdefgh"]


_UCI_NOTATION = re.compile(r"^[a-h][1-8][a-h][1-8][qrbn]?$")
_NULL_NOTATIONS = frozenset({"--", "z0", "0000", "@@@@"})
_CASTLING_NOTATIONS = frozenset({"o-o", "o-o-o"})


def resolve_move_notation(board: chess.Board, notation: str) -> chess.Move:
	"""Resolve SAN or UCI notation to one legal move without changing ``board``.

	This is the single entry point for user move text. It owns case folding,
	castling spellings, check/mate suffixes and null-move rejection so every
	workspace accepts the same input.
	"""
	if not isinstance(notation, str) or not notation.strip():
		raise ValueError(f"Enter a legal SAN or UCI move: {notation!r}")
	notation = notation.strip()
	if notation.lower() in _NULL_NOTATIONS:
		raise ValueError("Null moves are not supported.")

	if _UCI_NOTATION.fullmatch(notation.lower()):
		return resolve_uci_move(board, notation)

	candidates = [notation]
	castling, castling_suffix = (notation[:-1], notation[-1]) if notation[-1] in "+#" else (notation, "")
	if castling.lower() in _CASTLING_NOTATIONS:
		candidates.append(castling.upper() + castling_suffix)
	if notation[0] in "kqrbn":
		candidates.append(notation[0].upper() + notation[1:])
	if "=" in notation:
		prefix, promotion = notation.split("=", 1)
		if prefix and promotion and promotion[0] in "qrbn":
			candidates.append(f"{prefix}={promotion[0].upper()}{promotion[1:]}")
			if prefix[0] in "kqrbn":
				candidates.append(f"{prefix[0].upper()}{prefix[1:]}={promotion[0].upper()}{promotion[1:]}")

	moves: dict[str, chess.Move] = {}
	for candidate in candidates:
		try:
			move = board.parse_san(candidate)
		except ValueError:
			continue
		if move in board.legal_moves:
			moves[move.uci()] = move
	if len(moves) > 1:
		raise ValueError(f"Ambiguous move '{notation}'. Enter standard SAN with the piece letter capitalized.")
	if moves:
		return next(iter(moves.values()))
	raise ValueError(f"Invalid or illegal SAN or UCI move: {notation}")


def resolve_uci_move(board: chess.Board, notation: str) -> chess.Move:
	"""Resolve one UCI move and require it to be legal in ``board`` without changing it."""
	if not isinstance(notation, str) or not _UCI_NOTATION.fullmatch(notation.strip().lower()):
		raise ValueError(f"Invalid UCI move: {notation!r}")
	try:
		move = board.parse_uci(notation.strip().lower())
	except ValueError as error:
		raise ValueError(f"Illegal UCI move: {notation}") from error
	if move not in board.legal_moves:
		raise ValueError(f"Illegal UCI move: {notation}")
	return move


def record_move(board: chess.Board, move: chess.Move) -> MoveRecord:
	"""Describe one legal move from the position before it; ``board`` is unchanged."""
	en_passant = board.is_en_passant(move)
	captured_square = move.to_square
	if en_passant:
		captured_square = chess.square(chess.square_file(move.to_square), chess.square_rank(move.from_square))
	captured = board.piece_at(captured_square) if board.is_capture(move) else None
	moving = board.piece_at(move.from_square)
	changed = {move.from_square, move.to_square}
	if en_passant:
		changed.add(captured_square)
	if board.is_castling(move):
		rook_from = chess.square(7 if move.to_square > move.from_square else 0, chess.square_rank(move.from_square))
		rook_to = chess.square(chess.square_file(move.from_square) + (1 if move.to_square > move.from_square else -1), chess.square_rank(move.from_square))
		changed.update((rook_from, rook_to))
	after = board.copy(stack=False)
	after.push(move)
	if board.is_kingside_castling(move):
		castling = "kingside"
	elif board.is_queenside_castling(move):
		castling = "queenside"
	else:
		castling = None
	return MoveRecord(
		uci=move.uci(),
		san=board.san(move),
		from_square=chess.square_name(move.from_square),
		to_square=chess.square_name(move.to_square),
		color="white" if board.turn else "black",
		capture=board.is_capture(move),
		captured_piece=(f"{'white' if captured.color else 'black'} {chess.piece_name(captured.piece_type)}" if captured else None),
		moving_piece=f"{'white' if moving.color else 'black'} {chess.piece_name(moving.piece_type)}",
		changed_squares=tuple(sorted(chess.square_name(square) for square in changed)),
		move_number=board.fullmove_number,
		castling=castling,
		promotion=chess.piece_name(move.promotion) if move.promotion else None,
		en_passant=en_passant,
		check=after.is_check(),
		checkmate=after.is_checkmate(),
	)
