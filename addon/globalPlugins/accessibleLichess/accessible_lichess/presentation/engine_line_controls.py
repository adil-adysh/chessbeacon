"""Project the temporary engine-line viewer into navigation control state."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

__all__ = ["EngineLineControls", "EngineLineState", "project_engine_line_controls"]


class EngineLineState(Protocol):
	@property
	def current_ply(self) -> int: ...

	@property
	def selected_line(self) -> object: ...


@dataclass(frozen=True)
class EngineLineControls:
	visible: bool
	previous_enabled: bool
	next_enabled: bool
	return_enabled: bool


def project_engine_line_controls(viewer: EngineLineState | None) -> EngineLineControls:
	"""Derive preview navigation availability from the selected engine line."""
	if viewer is None:
		return EngineLineControls(False, False, False, False)
	moves = getattr(viewer.selected_line, "uci_moves", ())
	total = len(moves)
	return EngineLineControls(
		visible=True,
		previous_enabled=viewer.current_ply > 0,
		next_enabled=viewer.current_ply < total,
		return_enabled=viewer.current_ply > 0,
	)
