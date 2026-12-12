"""Cross-workflow interaction contracts for the state-to-presentation projections."""

from globalPlugins.accessibleLichess.accessible_lichess.application.position_sources import HistoryState
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import AnalysisStatus
from globalPlugins.accessibleLichess.accessible_lichess.lichess.models import OnlineGameSnapshot
from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_analysis_controls import (
	project_engine_analysis_controls,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.game_controls import (
	project_offline_game_controls,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.history_controls import (
	project_history_controls,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.online_controls import (
	project_challenge_controls,
	project_online_game_controls,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.models import SessionAction


def _snapshot(status: str = "started", *, offered_by: str | None = None) -> OnlineGameSnapshot:
	return OnlineGameSnapshot(
		game_id="game-1",
		player_color="white",
		opponent="opponent",
		variant="standard",
		rated=False,
		moves=(),
		fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		turn="white",
		status=status,
		winner=None,
		draw_offered_by=offered_by,
	)


def test_offline_game_controls_follow_the_session_lifecycle() -> None:
	active = project_offline_game_controls(
		actions=frozenset({SessionAction.PAUSE, SessionAction.RESIGN, SessionAction.UNDO}),
		analysis_only=False,
		has_moves=True,
	)
	completed = project_offline_game_controls(
		actions=frozenset({SessionAction.RESTART}),
		analysis_only=False,
		has_moves=True,
	)
	engine_error = project_offline_game_controls(
		actions=frozenset({SessionAction.RETRY_ENGINE, SessionAction.RESTART}),
		analysis_only=False,
		has_moves=True,
	)

	assert active.resign_enabled and active.save_enabled and not active.retry_visible
	assert not completed.resign_enabled and not completed.undo_enabled and completed.save_enabled
	assert engine_error.retry_visible and engine_error.game_action == "restart"


def test_online_draw_controls_follow_offer_and_game_lifecycle() -> None:
	assert project_online_game_controls(None, connected=True, busy=False).offer_draw_visible is False

	active = project_online_game_controls(_snapshot(), connected=True, busy=False)
	assert active.offer_draw_visible and active.offer_draw_enabled
	assert not active.accept_draw_visible

	offered = project_online_game_controls(_snapshot(offered_by="black"), connected=True, busy=False)
	assert offered.accept_draw_visible and offered.accept_draw_enabled
	assert not offered.offer_draw_enabled

	finished = project_online_game_controls(_snapshot("resign"), connected=True, busy=False)
	assert not finished.offer_draw_visible and not finished.resign_visible


def test_challenge_actions_follow_selection_between_refreshes() -> None:
	incoming_ids = frozenset({"incoming-1"})
	outgoing_ids = frozenset({"outgoing-1"})

	none_selected = project_challenge_controls(
		selected_challenge_id=None,
		incoming_challenge_ids=incoming_ids,
		outgoing_challenge_ids=outgoing_ids,
		busy=False,
	)
	incoming_selected = project_challenge_controls(
		selected_challenge_id="incoming-1",
		incoming_challenge_ids=incoming_ids,
		outgoing_challenge_ids=outgoing_ids,
		busy=False,
	)
	outgoing_selected = project_challenge_controls(
		selected_challenge_id="outgoing-1",
		incoming_challenge_ids=incoming_ids,
		outgoing_challenge_ids=outgoing_ids,
		busy=False,
	)

	assert not any((none_selected.accept_enabled, none_selected.decline_enabled, none_selected.cancel_enabled))
	assert incoming_selected.accept_enabled and not incoming_selected.cancel_enabled
	assert outgoing_selected.cancel_enabled and not outgoing_selected.accept_enabled


def test_history_navigation_crosses_boundaries_in_order() -> None:
	start = project_history_controls(HistoryState(current_index=0, last_index=2))
	middle = project_history_controls(HistoryState(current_index=1, last_index=2))
	end = project_history_controls(HistoryState(current_index=2, last_index=2))

	assert not start.previous_enabled and start.next_enabled
	assert middle.previous_enabled and middle.next_enabled
	assert end.previous_enabled and not end.next_enabled


def test_engine_stop_state_tracks_work_lifecycle() -> None:
	idle = project_engine_analysis_controls(
		automatic_enabled=False,
		branch_auto_enabled=False,
		branch_search_active=False,
		exploration_active=False,
		search_status=AnalysisStatus.IDLE,
	)
	running = project_engine_analysis_controls(
		automatic_enabled=True,
		branch_auto_enabled=False,
		branch_search_active=False,
		exploration_active=False,
		search_status=AnalysisStatus.ANALYZING,
	)
	stopped = project_engine_analysis_controls(
		automatic_enabled=False,
		branch_auto_enabled=False,
		branch_search_active=False,
		exploration_active=False,
		search_status=AnalysisStatus.CANCELLED,
	)

	assert idle.action == "start" and idle.label == "Analyze current position"
	assert running.action == "stop" and running.label == "Stop analysis"
	assert stopped.action == "start"


def test_stateful_offline_game_sequence_keeps_controls_consistent() -> None:
	active_actions = frozenset({SessionAction.PAUSE, SessionAction.RESIGN, SessionAction.UNDO})
	completed_actions = frozenset({SessionAction.RESTART})

	active = project_offline_game_controls(
		actions=active_actions, analysis_only=False, has_moves=True,
	)
	saving = project_offline_game_controls(
		actions=active_actions, analysis_only=False, has_moves=True, save_pending=True,
	)
	finished = project_offline_game_controls(
		actions=completed_actions, analysis_only=False, has_moves=True,
	)
	saved = project_offline_game_controls(
		actions=completed_actions, analysis_only=False, has_moves=True, save_pending=False,
	)

	assert active.resign_enabled and active.save_enabled
	assert saving.save_enabled is False and saving.resign_enabled is True
	assert finished.resign_enabled is False and finished.undo_enabled is False
	assert saved.save_enabled is True
