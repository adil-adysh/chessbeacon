"""Deterministic piece-activity facts for the displayed position."""

from dataclasses import dataclass

import chess

_MATERIAL = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}


@dataclass(frozen=True)
class CaptureExchange:
	capture: str
	recaptures: tuple[str, ...]


@dataclass(frozen=True)
class PieceActivity:
	square: chess.Square
	piece: chess.Piece
	attacks: tuple[chess.Square, ...]
	attackers: tuple[chess.Square, ...]
	defenders: tuple[chess.Square, ...]
	legal_moves: tuple[str, ...] | None
	exchanges: tuple[CaptureExchange, ...]
	pinned: bool

	@property
	def name(self) -> str:
		color = "White" if self.piece.color else "Black"
		return f"{color} {chess.piece_name(self.piece.piece_type)} on {chess.square_name(self.square)}"

	@property
	def exposed(self) -> bool:
		return bool(self.attackers and not self.defenders and self.piece.piece_type != chess.KING)

	@property
	def material(self) -> int | None:
		return _MATERIAL.get(self.piece.piece_type)


def inspect_piece(board: chess.Board, square: chess.Square, *, include_exchanges: bool = False) -> PieceActivity:
	piece = board.piece_at(square)
	if piece is None:
		raise ValueError(f"No piece on {chess.square_name(square)}.")
	legal_moves = tuple(board.legal_moves)
	return PieceActivity(
		square, piece,
		tuple(board.attacks(square)),
		tuple(board.attackers(not piece.color, square)),
		tuple(board.attackers(piece.color, square)),
		tuple(board.san(move) for move in legal_moves if move.from_square == square)
		if piece.color == board.turn else None,
		capture_exchanges(board, square, legal_moves) if include_exchanges and piece.color != board.turn else (),
		board.is_pinned(piece.color, square),
	)


def capture_exchanges(
	board: chess.Board, square: chess.Square, moves: tuple[chess.Move, ...],
) -> tuple[CaptureExchange, ...]:
	exchanges = []
	for capture in moves:
		if not board.is_capture(capture):
			continue
		captured = capture.to_square
		if board.is_en_passant(capture):
			captured += -8 if board.turn else 8
		if captured != square:
			continue
		child = board.copy(stack=True)
		child.push(capture)
		recaptures = () if child.is_game_over() else tuple(
			child.san(move) for move in child.legal_moves
			if move.to_square == capture.to_square and child.is_capture(move)
		)
		exchanges.append(CaptureExchange(board.san(capture), recaptures))
	return tuple(exchanges)


_capture_exchanges = capture_exchanges
