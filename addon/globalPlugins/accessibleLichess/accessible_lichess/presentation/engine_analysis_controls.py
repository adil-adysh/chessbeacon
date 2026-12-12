"""Project engine workflow state into start/stop control availability."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ..engine.models import AnalysisStatus

__all__ = [
	"EngineAnalysisControls",
	"engine_analysis_toggle_target",
	"project_engine_analysis_controls",
]

_ACTIVE_SEARCH_STATUSES = frozenset({
	AnalysisStatus.STARTING,
	AnalysisStatus.ANALYZING,
	AnalysisStatus.PROVISIONAL,
})


@dataclass(frozen=True)
class EngineAnalysisControls:
	label: str
	action: str | None
	enabled: bool


def engine_analysis_toggle_target(
	controls: EngineAnalysisControls,
	*,
	analyze_mode: bool,
) -> Literal["stop", "branch", "position"] | None:
	"""Resolve the stateful toggle to the work type shown in the active mode."""
	if controls.action == "stop":
		return "stop"
	if controls.action == "start":
		return "branch" if analyze_mode else "position"
	return None


def project_engine_analysis_controls(
	*,
	automatic_enabled: bool,
	branch_auto_enabled: bool,
	branch_search_active: bool,
	exploration_active: bool,
	search_status: AnalysisStatus,
) -> EngineAnalysisControls:
	"""Project the current engine state into one stateful Analyze/Stop control."""
	can_stop = (
		automatic_enabled
		or branch_auto_enabled
		or branch_search_active
		or exploration_active
		or search_status in _ACTIVE_SEARCH_STATUSES
	)
	if search_status is AnalysisStatus.STOPPING:
		return EngineAnalysisControls("Stopping analysis", None, False)
	if can_stop:
		return EngineAnalysisControls("Stop analysis", "stop", True)
	return EngineAnalysisControls("Analyze current position", "start", True)
