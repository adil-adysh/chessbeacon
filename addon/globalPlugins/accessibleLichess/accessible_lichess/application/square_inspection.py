"""Small policy helpers for immediate keyboard square inspection."""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic

import chess

from ..chess_core.board import BoardState, parse_square
from .commands import BoardCommand, parse_board_command


@dataclass
class SquareInspectionRepeat:
	"""Promote a quick repeat on the same displayed square to a detailed report."""

	interval_seconds: float = 0.8
	_key: tuple[str, str, str | None] | None = None
	_at: float = 0.0

	def next_is_detailed(
		self,
		fen: str,
		square: str,
		selected_origin: str | None,
		*,
		now: float | None = None,
	) -> bool:
		key = (fen, square.lower(), selected_origin)
		instant = monotonic() if now is None else now
		detailed = self._key == key and instant - self._at <= self.interval_seconds
		self._key = None if detailed else key
		self._at = instant
		return detailed

	def reset(self) -> None:
		self._key = None


def square_inspection_command(
	fen: str,
	square: str,
	*,
	selected_origin: str | None = None,
	detailed: bool = False,
) -> BoardCommand:
	"""Build an engine-free inspection against the displayed board snapshot."""
	board = BoardState(fen).board
	target = parse_square(square)
	suffix = " details" if detailed else ""
	if selected_origin is not None:
		origin = parse_square(selected_origin)
		moves = [move for move in board.legal_moves if move.from_square == origin and move.to_square == target]
		if not moves:
			raise ValueError("Illegal move.")
		if any(move.promotion is not None for move in moves):
			raise ValueError("Promotion required. Choose a promotion piece before inspecting the move.")
		return parse_board_command(f"whatif {moves[0].uci()}{suffix}")
	if board.piece_at(target) is not None:
		return parse_board_command(f"threats {chess.square_name(target)}{suffix}")
	return parse_board_command(f"control {chess.square_name(target)}{' full' if detailed else ''}")
