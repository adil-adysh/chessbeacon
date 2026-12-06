from __future__ import annotations

from dataclasses import dataclass

import chess

from ..engine.branch import AnalysisBranch
from .engine_line_viewer import EngineLineViewer, PreviewCursor


@dataclass(frozen=True)
class ExplorationOrigin:
	"""The position an engine exploration starts from and the source it stays rooted at."""

	board: chess.Board
	root_fen: str
	position_id: str
	base_node_id: str | None
	preview: PreviewCursor | None = None

	def __post_init__(self) -> None:
		if not isinstance(self.board, chess.Board):
			raise TypeError("Exploration origin board must be a chess.Board")
		if not self.root_fen.strip() or not self.position_id.strip():
			raise ValueError("Exploration origin identity must not be empty")

	@property
	def continued_from_ply(self) -> int | None:
		"""Ply of the previewed line this exploration continues from, if any."""
		return None if self.preview is None else self.preview.ply


def resolve_exploration_origin(
	*,
	viewer: EngineLineViewer | None,
	branch: AnalysisBranch | None,
	source_board: chess.Board,
	source_position_id: str,
	base_node_id: str | None = None,
) -> ExplorationOrigin:
	"""Choose where to search, continuing from the previewed line when the user is inside one.

	Every exploration command shares this rule: at ply zero, or with no preview open,
	the search starts at the branch or source position; once the user has navigated
	into an engine line, the search starts from the displayed position while the
	results stay rooted at the source so their move list reads continuously.
	"""
	if not isinstance(source_board, chess.Board):
		raise TypeError("Source board must be a chess.Board")
	if branch is not None:
		root_fen = branch.current_fen
		position_id = branch.position_id
		base_node_id = branch.current_node_id
		board = branch.board
	else:
		root_fen = source_board.fen()
		position_id = source_position_id
		board = source_board.copy(stack=True)
	preview = None
	if viewer is not None and viewer.current_ply > 0 and viewer.root_fen == root_fen:
		preview = PreviewCursor.capture(viewer)
		board = preview.viewer.board
	return ExplorationOrigin(board, root_fen, position_id, base_node_id, preview)
