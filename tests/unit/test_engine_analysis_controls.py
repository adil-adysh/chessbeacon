from globalPlugins.accessibleLichess.accessible_lichess.engine.models import AnalysisStatus
from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_analysis_controls import (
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
