"""Deterministic piece-activity facts for the displayed position."""

from dataclasses import dataclass

import chess

_MATERIAL = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}


@dataclass(frozen=True)
class PieceActivity:
	square: chess.Square
	piece: chess.Piece
	attacks: tuple[chess.Square, ...]
	attackers: tuple[chess.Square, ...]
	defenders: tuple[chess.Square, ...]
	legal_moves: tuple[str, ...] | None
	captures_against: tuple[str, ...]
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


def inspect_piece(board: chess.Board, square: chess.Square) -> PieceActivity:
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
		tuple(
			board.san(move)
			for move in legal_moves
			if move.to_square == square and board.is_capture(move)
			or (board.is_en_passant(move) and square == move.to_square + (-8 if board.turn else 8))
		) if piece.color != board.turn else (),
		board.is_pinned(piece.color, square),
	)
