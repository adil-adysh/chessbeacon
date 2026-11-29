from __future__ import annotations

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


@dataclass(frozen=True)
class MoveRecord:
	uci: str
	san: str
	from_square: str
	to_square: str
	color: str
	capture: bool
	captured_piece: str | None
	moving_piece: str
	changed_squares: tuple[str, ...]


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
		return self.board.is_game_over(claim_draw=True)

	@property
	def game_over_reason(self) -> str | None:
		if self.board.is_checkmate():
			return "checkmate"
		if self.board.is_stalemate():
			return "stalemate"
		if self.board.is_insufficient_material():
			return "draw by insufficient material"
		if self.board.is_fifty_moves():
			return "draw by fifty-move rule"
		if self.board.is_repetition(3):
			return "draw by repetition"
		return None

	@property
	def last_move(self) -> MoveRecord | None:
		if not self.board.move_stack:
			return None
		move = self.board.peek()
		before = self.board.copy(stack=True)
		before.pop()
		return _record_move(before, move)

	def describe_square(self, coordinate: str) -> SquareInfo:
		square = parse_square(coordinate)
		piece = self.board.piece_at(square)
		if piece is None:
			return SquareInfo(coordinate=coordinate, piece=None)
		color = "white" if piece.color else "black"
		return SquareInfo(coordinate=coordinate, piece=f"{color} {chess.piece_name(piece.piece_type)}")

	def legal_moves(self, from_square: str | None = None) -> list[MoveRecord]:
		square = parse_square(from_square) if from_square is not None else None
		return [_record_move(self.board, move) for move in self.board.legal_moves if square is None or move.from_square == square]

	def push_uci(self, notation: str) -> MoveRecord:
		try:
			move = self.board.parse_uci(notation)
		except ValueError as error:
			raise ValueError(f"Invalid or illegal UCI move: {notation}") from error
		if move not in self.board.legal_moves:
			raise ValueError(f"Illegal UCI move: {notation}")
		record = _record_move(self.board, move)
		self.board.push(move)
		return record

	def parse_san(self, notation: str) -> MoveRecord:
		try:
			move = self.board.parse_san(notation)
		except ValueError as error:
			raise ValueError(f"Invalid or illegal SAN move: {notation}") from error
		if move not in self.board.legal_moves:
			raise ValueError(f"Illegal SAN move: {notation}")
		return _record_move(self.board, move)

	def push_san(self, notation: str) -> MoveRecord:
		try:
			move = self.board.parse_san(notation)
		except ValueError as error:
			raise ValueError(f"Invalid or illegal SAN move: {notation}") from error
		if move not in self.board.legal_moves:
			raise ValueError(f"Illegal SAN move: {notation}")
		record = _record_move(self.board, move)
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


def _record_move(board: chess.Board, move: chess.Move) -> MoveRecord:
	captured_square = move.to_square
	if board.is_en_passant(move):
		captured_square = chess.square(chess.square_file(move.to_square), chess.square_rank(move.from_square))
	captured = board.piece_at(captured_square) if board.is_capture(move) else None
	moving = board.piece_at(move.from_square)
	changed = {move.from_square, move.to_square}
	if board.is_en_passant(move):
		changed.add(captured_square)
	if board.is_castling(move):
		rook_from = chess.square(7 if move.to_square > move.from_square else 0, chess.square_rank(move.from_square))
		rook_to = chess.square(chess.square_file(move.from_square) + (1 if move.to_square > move.from_square else -1), chess.square_rank(move.from_square))
		changed.update((rook_from, rook_to))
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
	)
