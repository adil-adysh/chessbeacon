"""Project engine workflow state into one start/stop control and dispatch its target."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from ..engine.models import AnalysisStatus

__all__ = [
	"EngineAnalysisControlState",
	"EngineAnalysisControls",
	"EngineToggleHandlers",
	"engine_analysis_toggle_target",
	"execute_engine_toggle",
	"project_engine_analysis_control_state",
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


@dataclass(frozen=True)
class EngineAnalysisControlState:
	"""Immutable rendering state for the one Analyze/Stop control."""

	label: str
	enabled: bool
	accessible_name: str


def project_engine_analysis_control_state(
	controls: EngineAnalysisControls,
	*,
	allowed: bool,
	denial_reason: str | None = None,
) -> EngineAnalysisControlState:
	"""Render the toggle's label, enabled state and accessible name once."""
	name = {
		"start": "Start engine analysis of the current position",
		"stop": "Stop engine analysis",
		None: "Engine analysis is stopping",
	}[controls.action]
	if controls.action == "start" and not allowed:
		name += f"; unavailable: {denial_reason or 'policyRestricted'}"
	return EngineAnalysisControlState(
		label=controls.label,
		enabled=controls.enabled and (controls.action == "stop" or allowed),
		accessible_name=name,
	)


@dataclass(frozen=True)
class EngineToggleHandlers:
	"""The application operations one engine toggle may invoke."""

	stop: Callable[[], object]
	guard_analyze: Callable[[], bool]
	set_branch_auto: Callable[[bool], None]
	request_branch_evaluation: Callable[[], bool]
	start_position: Callable[[], object]
	announce: Callable[[str], None]
	update_controls: Callable[[], None]


def execute_engine_toggle(
	controls: EngineAnalysisControls,
	*,
	analyze_mode: bool,
	handlers: EngineToggleHandlers,
) -> Literal["stop", "branch", "position"] | None:
	"""Dispatch the stateful Analyze/Stop target through one shared implementation.

	Both the workspace and spectator dialogs call this, so the toggle cannot drift
	to one window. A rejected branch start disables branch auto-analysis again.
	"""
	target = engine_analysis_toggle_target(controls, analyze_mode=analyze_mode)
	if target == "stop":
		handlers.stop()
	elif target == "branch":
		if not handlers.guard_analyze():
			return target
		handlers.set_branch_auto(True)
		accepted = handlers.request_branch_evaluation()
		if not accepted:
			handlers.set_branch_auto(False)
		else:
			handlers.announce("Automatic analysis enabled for the current analysis branch.")
		handlers.update_controls()
	elif target == "position":
		handlers.start_position()
	return target
