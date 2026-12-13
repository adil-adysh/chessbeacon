"""The one resolver for which position a board workspace currently displays.

Both board dialogs keep several legitimate position facts: the source cursor, an
optional analysis branch, an optional engine preview and (for spectators) a
temporary restored view. The precedence between them and the displayed cursor
identity used to be reconstructed independently in each dialog. This module makes
that decision once, from immutable facts supplied by the adapter.

Precedence is: temporary engine preview, analysis branch (only in Analyze), an
explicit override (a restored view or an engine-analysis source), then the source
position. Callers still own board construction and move-stack preservation.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..chess_core.board import BoardState
from .interaction_mode import InteractionMode
from .workspace import (
	DisplayKind,
	DisplayPosition,
	PositionRef,
	SourceIdentity,
)


@dataclass(frozen=True)
class DisplayPreview:
	"""One temporary engine line position, anchored to its source position."""

	source_position_id: str
	rank: int
	ply: int
	fen: str

	def __post_init__(self) -> None:
		if not isinstance(self.source_position_id, str) or not self.source_position_id.strip():
			raise ValueError("An engine preview requires its source position identity")
		if self.rank < 1:
			raise ValueError("An engine preview rank must be positive")
		if self.ply < 0:
			raise ValueError("An engine preview ply must be nonnegative")
		BoardState(self.fen)


@dataclass(frozen=True)
class DisplayBranch:
	"""The current node of the active analysis branch."""

	node_position_id: str
	fen: str

	def __post_init__(self) -> None:
		if not isinstance(self.node_position_id, str) or not self.node_position_id.strip():
			raise ValueError("An analysis branch position requires an identity")
		BoardState(self.fen)


@dataclass(frozen=True)
class DisplayOverride:
	"""An explicit displayed position that is neither the source nor an analysis branch."""

	position_id: str
	fen: str

	def __post_init__(self) -> None:
		if not isinstance(self.position_id, str) or not self.position_id.strip():
			raise ValueError("A displayed override requires a position identity")
		BoardState(self.fen)


def resolve_display_position(
	*,
	source_id: SourceIdentity,
	source_cursor_id: str,
	source_fen: str,
	focused_square: str,
	white_at_bottom: bool,
	mode: InteractionMode,
	preview: DisplayPreview | None = None,
	branch: DisplayBranch | None = None,
	override: DisplayOverride | None = None,
) -> DisplayPosition:
	"""Resolve the single displayed position from the workspace's current facts."""
	mode = InteractionMode(mode)
	if preview is not None:
		kind = DisplayKind.ENGINE_PREVIEW
		cursor_id = f"{preview.source_position_id}:pv:{preview.rank}:{preview.ply}"
		fen = preview.fen
	elif branch is not None and mode is InteractionMode.ANALYZE:
		kind = DisplayKind.ANALYSIS_BRANCH
		cursor_id = branch.node_position_id
		fen = branch.fen
	elif override is not None:
		kind = DisplayKind.SOURCE
		cursor_id = override.position_id
		fen = override.fen
	else:
		kind = DisplayKind.SOURCE
		cursor_id = source_cursor_id
		fen = source_fen
	return DisplayPosition(
		PositionRef(source_id, cursor_id, fen),
		focused_square,
		white_at_bottom,
		kind,
	)
