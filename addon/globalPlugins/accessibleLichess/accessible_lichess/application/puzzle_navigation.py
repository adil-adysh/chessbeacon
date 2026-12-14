"""The View-mode read-only command subset available on a puzzle board."""

from __future__ import annotations

import chess

from ..chess_core.board import resolve_move_notation


def resolve_puzzle_move_command(board: chess.Board, notation: str) -> tuple[str, str]:
	"""Resolve typed SAN/UCI to validated UCI plus its destination focus square."""
	move = resolve_move_notation(board, notation)
	return move.uci(), chess.square_name(move.to_square)
