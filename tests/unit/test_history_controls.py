from globalPlugins.accessibleLichess.accessible_lichess.application.position_sources import HistoryState
from globalPlugins.accessibleLichess.accessible_lichess.presentation.history_controls import (
	project_history_controls,
)


def test_no_history_navigator_disables_navigation() -> None:
	controls = project_history_controls(None)

	assert not any((
		controls.first_enabled,
		controls.previous_enabled,
		controls.next_enabled,
		controls.latest_enabled,
		controls.live_enabled,
	))


def test_unavailable_history_disables_navigation() -> None:
	controls = project_history_controls(HistoryState(current_index=0, last_index=0, available=False))

	assert not any((
		controls.first_enabled,
		controls.previous_enabled,
		controls.next_enabled,
		controls.latest_enabled,
	))


def test_start_of_history_disables_backward_actions() -> None:
	controls = project_history_controls(HistoryState(current_index=0, last_index=4))

	assert controls.first_enabled is False
	assert controls.previous_enabled is False
	assert controls.next_enabled is True
	assert controls.latest_enabled is True


def test_middle_of_history_allows_both_directions() -> None:
	controls = project_history_controls(HistoryState(current_index=2, last_index=4))

	assert controls.first_enabled is True
	assert controls.previous_enabled is True
	assert controls.next_enabled is True
	assert controls.latest_enabled is True


def test_end_of_history_disables_forward_actions() -> None:
	controls = project_history_controls(HistoryState(current_index=4, last_index=4))

	assert controls.first_enabled is True
	assert controls.previous_enabled is True
	assert controls.next_enabled is False
	assert controls.latest_enabled is False


def test_return_to_live_is_available_only_when_not_following_live() -> None:
	following = project_history_controls(
		HistoryState(current_index=4, last_index=4, following_live=True, live_available=True)
	)
	reviewing = project_history_controls(
		HistoryState(current_index=2, last_index=4, following_live=False, live_available=True)
	)

	assert following.live_enabled is False
	assert reviewing.live_enabled is True


def test_incomplete_live_tail_allows_review_of_validated_history_without_crossing_gap() -> None:
	controls = project_history_controls(
		HistoryState(
			current_index=3,
			last_index=3,
			following_live=True,
			available=True,
			live_available=True,
			complete=False,
		)
	)

	assert controls.first_enabled is True
	assert controls.previous_enabled is False
	assert controls.next_enabled is False
	assert controls.latest_enabled is False


def test_detached_display_enables_return_to_live_even_when_source_follows_live() -> None:
	controls = project_history_controls(
		HistoryState(current_index=4, last_index=4, following_live=True, live_available=True),
		displayed_position_detached=True,
		position_available=True,
	)

	assert controls.live_enabled is True


def test_partial_history_exposes_latest_validated_position_while_following_live() -> None:
	controls = project_history_controls(
		HistoryState(
			current_index=35,
			last_index=30,
			following_live=True,
			available=True,
			live_available=True,
			complete=False,
			live_index=35,
			reconciliation_required=True,
		)
	)

	assert controls.previous_enabled is False
	assert controls.next_enabled is False
	assert controls.latest_enabled is True
	assert controls.live_enabled is False
