"""Project validated history cursors into native navigation control state."""

from __future__ import annotations

from dataclasses import dataclass

from ..application.position_sources import HistoryState

__all__ = ["HistoryControls", "project_history_controls"]


@dataclass(frozen=True)
class HistoryControls:
	first_enabled: bool
	previous_enabled: bool
	next_enabled: bool
	latest_enabled: bool
	live_enabled: bool


def project_history_controls(
	state: HistoryState | None,
	*,
	displayed_position_detached: bool = False,
	position_available: bool = False,
) -> HistoryControls:
	"""Derive history button availability; ``None`` disables controls without a navigator."""
	if state is None:
		return HistoryControls(False, False, False, False, False)
	return HistoryControls(
		first_enabled=state.can_first,
		previous_enabled=state.can_previous,
		next_enabled=state.can_next,
		latest_enabled=state.can_latest_history,
		live_enabled=(
			state.can_return_to_live or (displayed_position_detached and position_available)
		),
	)
