from globalPlugins.accessibleLichess.accessible_lichess.engine.models import AnalysisStatus
from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_analysis_controls import (
	EngineAnalysisControls,
	engine_analysis_toggle_target,
	project_engine_analysis_controls,
)


def _project(**overrides) -> bool:
	values = {
		"automatic_enabled": False,
		"branch_auto_enabled": False,
		"branch_search_active": False,
		"exploration_active": False,
		"search_status": AnalysisStatus.IDLE,
	}
	values.update(overrides)
	return project_engine_analysis_controls(**values).action == "stop"


def test_idle_engine_with_no_automatic_work_cannot_be_stopped() -> None:
	assert _project() is False


def test_automatic_analysis_can_be_stopped() -> None:
	assert _project(automatic_enabled=True) is True


def test_branch_automatic_analysis_can_be_stopped() -> None:
	assert _project(branch_auto_enabled=True) is True


def test_active_branch_search_can_be_stopped() -> None:
	assert _project(branch_search_active=True) is True


def test_active_exploration_can_be_stopped() -> None:
	assert _project(exploration_active=True) is True


def test_active_search_status_can_be_stopped() -> None:
	for status in (AnalysisStatus.STARTING, AnalysisStatus.ANALYZING, AnalysisStatus.PROVISIONAL):
		assert _project(search_status=status) is True


def test_completed_or_stopping_search_cannot_be_stopped_again() -> None:
	for status in (
		AnalysisStatus.COMPLETE,
		AnalysisStatus.CANCELLED,
		AnalysisStatus.ERROR,
		AnalysisStatus.STOPPING,
	):
		assert _project(search_status=status) is False


def test_one_engine_control_changes_from_analyze_to_stop_with_work_state() -> None:
	idle = project_engine_analysis_controls(
		automatic_enabled=False,
		branch_auto_enabled=False,
		branch_search_active=False,
		exploration_active=False,
		search_status=AnalysisStatus.IDLE,
	)
	active = project_engine_analysis_controls(
		automatic_enabled=True,
		branch_auto_enabled=False,
		branch_search_active=False,
		exploration_active=False,
		search_status=AnalysisStatus.ANALYZING,
	)
	stopping = project_engine_analysis_controls(
		automatic_enabled=False,
		branch_auto_enabled=False,
		branch_search_active=False,
		exploration_active=False,
		search_status=AnalysisStatus.STOPPING,
	)

	assert (idle.label, idle.action, idle.enabled) == ("Analyze current position", "start", True)
	assert (active.label, active.action, active.enabled) == ("Stop analysis", "stop", True)
	assert (stopping.label, stopping.action, stopping.enabled) == ("Stopping analysis", None, False)


def test_stateful_control_starts_analysis_for_the_active_position_type() -> None:
	start = EngineAnalysisControls("Analyze current position", "start", True)

	assert engine_analysis_toggle_target(start, analyze_mode=True) == "branch"
	assert engine_analysis_toggle_target(start, analyze_mode=False) == "position"


def test_stateful_control_stop_always_targets_all_active_engine_work() -> None:
	stop = EngineAnalysisControls("Stop analysis", "stop", True)

	assert engine_analysis_toggle_target(stop, analyze_mode=True) == "stop"
	assert engine_analysis_toggle_target(stop, analyze_mode=False) == "stop"
	assert engine_analysis_toggle_target(
		EngineAnalysisControls("Stopping analysis", None, False), analyze_mode=True
	) is None

class _ToggleRecorder:
	def __init__(self, *, guard: bool = True, accepted: bool = True) -> None:
		from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_analysis_controls import (
			EngineToggleHandlers,
		)

		self.calls: list[object] = []
		self.handlers = EngineToggleHandlers(
			stop=lambda: self.calls.append("stop"),
			guard_analyze=lambda: self.calls.append("guard") or guard,
			set_branch_auto=lambda value: self.calls.append(("auto", value)),
			request_branch_evaluation=lambda: self.calls.append("branch") or accepted,
			start_position=lambda: self.calls.append("position"),
			announce=lambda text: self.calls.append(("announce", text)),
			update_controls=lambda: self.calls.append("controls"),
		)


def test_execute_engine_toggle_stops_active_work() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_analysis_controls import (
		EngineAnalysisControls,
		execute_engine_toggle,
	)

	recorder = _ToggleRecorder()
	target = execute_engine_toggle(
		EngineAnalysisControls("Stop analysis", "stop", True),
		analyze_mode=True,
		handlers=recorder.handlers,
	)

	assert target == "stop"
	assert recorder.calls == ["stop"]


def test_execute_engine_toggle_starts_position_analysis_outside_analyze() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_analysis_controls import (
		EngineAnalysisControls,
		execute_engine_toggle,
	)

	recorder = _ToggleRecorder()
	target = execute_engine_toggle(
		EngineAnalysisControls("Analyze current position", "start", True),
		analyze_mode=False,
		handlers=recorder.handlers,
	)

	assert target == "position"
	assert recorder.calls == ["position"]


def test_execute_engine_toggle_enables_accepted_branch_analysis() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_analysis_controls import (
		EngineAnalysisControls,
		execute_engine_toggle,
	)

	recorder = _ToggleRecorder(guard=True, accepted=True)
	target = execute_engine_toggle(
		EngineAnalysisControls("Analyze current position", "start", True),
		analyze_mode=True,
		handlers=recorder.handlers,
	)

	assert target == "branch"
	assert recorder.calls == [
		"guard",
		("auto", True),
		"branch",
		("announce", "Automatic analysis enabled for the current analysis branch."),
		"controls",
	]


def test_execute_engine_toggle_disables_branch_analysis_when_the_start_is_rejected() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_analysis_controls import (
		EngineAnalysisControls,
		execute_engine_toggle,
	)

	recorder = _ToggleRecorder(guard=True, accepted=False)
	execute_engine_toggle(
		EngineAnalysisControls("Analyze current position", "start", True),
		analyze_mode=True,
		handlers=recorder.handlers,
	)

	assert recorder.calls == ["guard", ("auto", True), "branch", ("auto", False), "controls"]


def test_execute_engine_toggle_stops_before_branch_state_when_guard_denies() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_analysis_controls import (
		EngineAnalysisControls,
		execute_engine_toggle,
	)

	recorder = _ToggleRecorder(guard=False)
	target = execute_engine_toggle(
		EngineAnalysisControls("Analyze current position", "start", True),
		analyze_mode=True,
		handlers=recorder.handlers,
	)

	assert target == "branch"
	assert recorder.calls == ["guard"]


def test_execute_engine_toggle_does_nothing_while_stopping() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_analysis_controls import (
		EngineAnalysisControls,
		execute_engine_toggle,
	)

	recorder = _ToggleRecorder()
	target = execute_engine_toggle(
		EngineAnalysisControls("Stopping analysis", None, False),
		analyze_mode=True,
		handlers=recorder.handlers,
	)

	assert target is None
	assert recorder.calls == []

def test_engine_control_state_renders_start_allowed() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_analysis_controls import (
		EngineAnalysisControls,
		project_engine_analysis_control_state,
	)

	state = project_engine_analysis_control_state(
		EngineAnalysisControls("Analyze current position", "start", True),
		allowed=True,
	)

	assert (state.label, state.enabled, state.accessible_name) == (
		"Analyze current position",
		True,
		"Start engine analysis of the current position",
	)


def test_engine_control_state_explains_a_denied_start() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_analysis_controls import (
		EngineAnalysisControls,
		project_engine_analysis_control_state,
	)

	state = project_engine_analysis_control_state(
		EngineAnalysisControls("Analyze current position", "start", True),
		allowed=False,
		denial_reason="waitingForPosition",
	)

	assert state.enabled is False
	assert state.accessible_name.endswith("unavailable: waitingForPosition")

	generic = project_engine_analysis_control_state(
		EngineAnalysisControls("Analyze current position", "start", True),
		allowed=False,
	)
	assert generic.accessible_name.endswith("unavailable: policyRestricted")


def test_engine_control_state_always_allows_stop_and_disables_stopping() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_analysis_controls import (
		EngineAnalysisControls,
		project_engine_analysis_control_state,
	)

	stop = project_engine_analysis_control_state(
		EngineAnalysisControls("Stop analysis", "stop", True), allowed=False
	)
	assert stop.enabled is True
	assert stop.accessible_name == "Stop engine analysis"

	stopping = project_engine_analysis_control_state(
		EngineAnalysisControls("Stopping analysis", None, False), allowed=True
	)
	assert stopping.enabled is False
	assert stopping.accessible_name == "Engine analysis is stopping"
