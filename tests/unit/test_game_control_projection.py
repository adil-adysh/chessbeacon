from globalPlugins.accessibleLichess.accessible_lichess.presentation.game_controls import (
	project_offline_game_controls,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.models import SessionAction


def test_active_game_actions_enable_live_game_controls() -> None:
	controls = project_offline_game_controls(
		actions=frozenset({
			SessionAction.PAUSE,
			SessionAction.RESIGN,
			SessionAction.UNDO,
			SessionAction.CLAIM_DRAW,
			SessionAction.RESTART,
			SessionAction.CLOSE,
		}),
		analysis_only=False,
	)

	assert controls.game_action == "pause"
	assert controls.game_action_label == "Pause game"
	assert controls.game_action_enabled is True
	assert controls.resign_enabled is True
	assert controls.undo_enabled is True
	assert controls.claim_draw_enabled is True
	assert controls.retry_visible is False


def test_completed_game_disables_actions_that_no_longer_apply() -> None:
	controls = project_offline_game_controls(
		actions=frozenset({SessionAction.RESTART, SessionAction.CLOSE}),
		analysis_only=False,
	)

	assert controls.game_action == "restart"
	assert controls.game_action_label == "Restart game"
	assert controls.game_action_enabled is True
	assert controls.resign_enabled is False
	assert controls.undo_enabled is False
	assert controls.claim_draw_enabled is False
	assert controls.retry_visible is False


def test_engine_failure_exposes_retry_and_pause_is_unavailable() -> None:
	controls = project_offline_game_controls(
		actions=frozenset({
			SessionAction.RETRY_ENGINE,
			SessionAction.RESIGN,
			SessionAction.RESTART,
		}),
		analysis_only=False,
	)

	assert controls.retry_visible is True
	assert controls.game_action == "restart"
	assert controls.game_action_enabled is True
	assert controls.resign_enabled is True


def test_paused_game_labels_the_resume_action() -> None:
	controls = project_offline_game_controls(
		actions=frozenset({SessionAction.RESUME, SessionAction.RESIGN, SessionAction.RESTART}),
		analysis_only=False,
	)

	assert controls.game_action == "resume"
	assert controls.game_action_label == "Resume game"
	assert controls.game_action_enabled is True


def test_analysis_board_never_offers_resign_or_draw_claims() -> None:
	controls = project_offline_game_controls(
		actions=frozenset({SessionAction.PAUSE, SessionAction.RESIGN, SessionAction.CLAIM_DRAW}),
		analysis_only=True,
	)

	assert controls.resign_enabled is False
	assert controls.claim_draw_enabled is False
	assert controls.game_action == "pause"


def test_save_requires_a_played_game() -> None:
	empty = project_offline_game_controls(
		actions=frozenset({SessionAction.PAUSE, SessionAction.RESTART}),
		analysis_only=False,
		has_moves=False,
	)
	played = project_offline_game_controls(
		actions=frozenset({SessionAction.PAUSE, SessionAction.RESTART}),
		analysis_only=False,
		has_moves=True,
	)
	saving = project_offline_game_controls(
		actions=frozenset({SessionAction.PAUSE, SessionAction.RESTART}),
		analysis_only=False,
		has_moves=True,
		save_pending=True,
	)

	assert empty.save_enabled is False
	assert played.save_enabled is True
	assert saving.save_enabled is False


