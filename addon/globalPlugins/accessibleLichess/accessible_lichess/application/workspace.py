from dataclasses import dataclass
from enum import Enum

from ..chess_core.board import parse_square
from .commands import CommandResult
from .interaction_mode import InteractionMode


@dataclass(frozen=True)
class SourceIdentity:
	"""Stable opaque identity for one game, review, or spectator source."""

	source_id: str

	def __post_init__(self) -> None:
		if not self.source_id.strip():
			raise ValueError("Source identity must not be empty")


@dataclass(frozen=True)
class PositionRef:
	"""Immutable reference to a cursor position within one source."""

	source_id: SourceIdentity
	cursor_id: str
	fen: str
	revision: int = 0

	def __post_init__(self) -> None:
		if not self.cursor_id.strip():
			raise ValueError("Position cursor identity must not be empty")
		if not self.fen.strip():
			raise ValueError("Position FEN must not be empty")
		if self.revision < 0:
			raise ValueError("Position revision must be nonnegative")


class DisplayKind(str, Enum):
	SOURCE = "source"
	ANALYSIS_BRANCH = "analysis_branch"
	ENGINE_PREVIEW = "engine_preview"


@dataclass(frozen=True)
class DisplayPosition:
	"""One immutable position currently rendered by a board workspace."""

	position: PositionRef
	focused_square: str
	white_at_bottom: bool
	kind: DisplayKind = DisplayKind.SOURCE

	def __post_init__(self) -> None:
		parse_square(self.focused_square)
		object.__setattr__(self, "kind", DisplayKind(self.kind))


@dataclass(frozen=True)
class WorkspaceSnapshot:
	"""One versioned view of a source and the single position displayed to the user."""

	workspace_id: str
	revision: int
	source_position: PositionRef
	display_position: DisplayPosition
	mode: InteractionMode

	def __post_init__(self) -> None:
		if not self.workspace_id.strip():
			raise ValueError("Workspace identity must not be empty")
		if self.revision < 0:
			raise ValueError("Workspace revision must be nonnegative")
		if self.source_position.source_id != self.display_position.position.source_id:
			raise ValueError("Displayed position must belong to the same source")
		object.__setattr__(self, "mode", InteractionMode(self.mode))


class WorkspaceEventKind(str, Enum):
	STATE_CHANGED = "state_changed"
	COMMAND_COMPLETED = "command_completed"
	CLOSED = "closed"


@dataclass(frozen=True)
class WorkspaceEvent:
	"""Immutable notification carrying the exact snapshot revision it describes."""

	snapshot: WorkspaceSnapshot
	kind: WorkspaceEventKind = WorkspaceEventKind.STATE_CHANGED
	command_result: CommandResult | None = None

	def __post_init__(self) -> None:
		object.__setattr__(self, "kind", WorkspaceEventKind(self.kind))

	@property
	def workspace_id(self) -> str:
		return self.snapshot.workspace_id

	@property
	def revision(self) -> int:
		return self.snapshot.revision
