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
