import pytest
from globalPlugins.accessibleLichess.accessible_lichess.ui.activity_state import (
	ActivityTransitionError,
	resolve_activity_page,
	shows_board,
	workspace_pages,
)
from globalPlugins.accessibleLichess.accessible_lichess.ui.navigation import Activity, WorkspacePage


def test_standard_workspace_exposes_all_activity_pages_in_order() -> None:
	assert workspace_pages(offline_only=False) == (
		WorkspacePage.OFFLINE,
		WorkspacePage.ONLINE,
		WorkspacePage.REVIEW_ANALYZE,
		WorkspacePage.SETTINGS,
	)


def test_offline_only_workspace_omits_the_online_page() -> None:
	assert workspace_pages(offline_only=True) == (
		WorkspacePage.OFFLINE,
		WorkspacePage.REVIEW_ANALYZE,
		WorkspacePage.SETTINGS,
	)


@pytest.mark.parametrize(
	("activity", "page"),
	[
		(Activity.OFFLINE, WorkspacePage.OFFLINE),
		(Activity.ONLINE, WorkspacePage.ONLINE),
		(Activity.REVIEW_ANALYZE, WorkspacePage.REVIEW_ANALYZE),
		(Activity.SETTINGS, WorkspacePage.SETTINGS),
	],
)
def test_supported_activities_resolve_to_their_pages(activity, page) -> None:
	assert resolve_activity_page(activity, review_only=False, offline_only=False) is page


def test_review_workspace_rejects_non_review_activities() -> None:
	with pytest.raises(ActivityTransitionError, match="only supports Review & Analyze"):
		resolve_activity_page(Activity.OFFLINE, review_only=True, offline_only=False)


def test_offline_workspace_rejects_online_activity() -> None:
	with pytest.raises(ActivityTransitionError, match="Online activity is unavailable"):
		resolve_activity_page(Activity.ONLINE, review_only=False, offline_only=True)


def test_activity_without_a_page_is_rejected() -> None:
	with pytest.raises(ActivityTransitionError, match="has no workspace page"):
		resolve_activity_page(Activity.HELP, review_only=False, offline_only=False)


def test_settings_activity_hides_the_chessboard() -> None:
	assert shows_board(Activity.SETTINGS) is False
	assert shows_board(Activity.OFFLINE) is True
	assert shows_board(Activity.ONLINE) is True
	assert shows_board(Activity.REVIEW_ANALYZE) is True


def test_online_activity_only_shows_a_board_when_its_source_exists() -> None:
	assert shows_board(Activity.ONLINE, has_position_source=False) is False
	assert shows_board(Activity.ONLINE, has_position_source=True) is True

