from __future__ import annotations

import pytest

from addon.globalPlugins.accessibleLichess.accessible_lichess.ui.navigation import (
	Activity,
	NavigationModel,
)


def test_navigation_can_open_each_menu_activity() -> None:
	model = NavigationModel()
	activities = (
		Activity.OFFLINE,
		Activity.ONLINE,
		Activity.REVIEW_ANALYZE,
		Activity.SETTINGS,
		Activity.HELP,
		Activity.WATCH_LIVE,
	)

	for activity in activities:
		assert model.open(activity) is activity
		model.back()


def test_back_returns_to_previous_activity() -> None:
	model = NavigationModel()
	model.open(Activity.ONLINE)

	assert model.open(Activity.REVIEW_ANALYZE) is Activity.REVIEW_ANALYZE
	assert model.back() is Activity.ONLINE


def test_back_without_history_returns_to_main_menu() -> None:
	model = NavigationModel()

	assert model.back() is Activity.MAIN_MENU


def test_selected_board_square_survives_menu_round_trip() -> None:
	model = NavigationModel()
	model.remember_square("a7")
	model.open(Activity.OFFLINE)
	model.open(Activity.MAIN_MENU)

	assert model.remembered_square == "a7"


@pytest.mark.parametrize("coordinate", ["A1", "i4", "e0", "e9", "ee4", ""])
def test_rejects_invalid_remembered_square(coordinate: str) -> None:
	model = NavigationModel()

	with pytest.raises(ValueError, match="square"):
		model.remember_square(coordinate)


def test_navigation_model_does_not_own_game_sessions() -> None:
	model = NavigationModel()

	assert not hasattr(model, "session")
	assert not hasattr(model, "close_session")


def test_open_rejects_non_activity_values() -> None:
	model = NavigationModel()

	with pytest.raises(TypeError, match="activity"):
		model.open("online")
