from __future__ import annotations

import pytest

from addon.globalPlugins.accessibleLichess.accessible_lichess.ui.navigation import (
	Activity,
	ApplicationCoordinator,
	NavigationModel,
)


def test_navigation_can_open_each_menu_activity() -> None:
	model = NavigationModel()
	activities = (
		Activity.CONTINUE_GAME,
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


class FakeMenu:
	def __init__(self) -> None:
		self.visible = False
		self.focus_count = 0

	def show(self) -> None:
		self.visible = True

	def hide(self) -> None:
		self.visible = False

	def focus(self) -> None:
		self.focus_count += 1


class FakeWorkspace:
	def __init__(self) -> None:
		self.visible = False
		self.focus_count = 0
		self.close_count = 0
		self.activity: Activity | None = None

	def show(self) -> None:
		self.visible = True

	def hide(self) -> None:
		self.visible = False

	def focus(self) -> None:
		self.focus_count += 1

	def show_activity(self, activity: Activity) -> None:
		self.activity = activity


def test_application_navigation_hides_workspace_without_closing_it() -> None:
	navigation = NavigationModel()
	menu = FakeMenu()
	workspace = FakeWorkspace()
	coordinator = ApplicationCoordinator(navigation, menu, workspace)

	coordinator.open_activity(Activity.ONLINE)
	coordinator.show_menu()

	assert menu.visible
	assert not workspace.visible
	assert workspace.activity is Activity.ONLINE
	assert workspace.close_count == 0
	assert navigation.current_activity is Activity.MAIN_MENU


def test_application_navigation_restores_previous_workspace_from_menu() -> None:
	navigation = NavigationModel()
	menu = FakeMenu()
	workspace = FakeWorkspace()
	coordinator = ApplicationCoordinator(navigation, menu, workspace)
	coordinator.open_activity(Activity.OFFLINE)
	coordinator.show_menu()

	assert coordinator.back() is Activity.OFFLINE
	assert not menu.visible
	assert workspace.visible
	assert workspace.activity is Activity.OFFLINE
	assert workspace.focus_count == 2
	assert workspace.close_count == 0
