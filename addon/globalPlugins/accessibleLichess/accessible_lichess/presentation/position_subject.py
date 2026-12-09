"""Which position a piece of feedback is about, stated explicitly.

A workspace can display a game position, a hypothetical branch or an engine line.
Feedback about "the last move" must describe the move before the displayed
position, never a move from another position that happens to be nearby.
"""

from __future__ import annotations

from ..application.workspace import DisplayKind
from ..chess_core.board import BoardState, MoveRecord


def last_move_of_display(
	board: BoardState,
	*,
	kind: DisplayKind,
	cursor_move: MoveRecord | None = None,
) -> MoveRecord | None:
	"""Return the move that produced the displayed position.

	Engine previews and analysis branches answer only from their own board. A
	source position may be rendered from a FEN with no move stack, so the source
	cursor's record is the fallback for that case only.
	"""
	if DisplayKind(kind) is DisplayKind.SOURCE:
		return board.last_move or cursor_move
	return board.last_move


def describe_position_without_move(
	*,
	ply: int,
	side_to_move: str,
	following_live: bool,
	history_available: bool,
	history_complete: bool,
) -> str:
	"""Describe a real position whose preceding move is unavailable in the selected history."""
	if ply < 0 or side_to_move not in {"white", "black"}:
		raise ValueError("Position ply or side to move is invalid")
	if ply == 0:
		return f"Starting position. {side_to_move.capitalize()} to move."
	if following_live and not history_complete:
		return f"Latest confirmed position. {side_to_move.capitalize()} to move. Earlier move history is incomplete."
	if history_available:
		return f"Position at ply {ply}. {side_to_move.capitalize()} to move. The preceding move is unavailable."
	return f"Latest confirmed position at ply {ply}. {side_to_move.capitalize()} to move. Earlier move history is unavailable."
