from __future__ import annotations

import pytest

from addon.globalPlugins.accessibleLichess.accessible_lichess.ui.account_control_state import (
	AccountControlState,
	account_control_presentation,
)
from addon.globalPlugins.accessibleLichess.accessible_lichess.ui.navigation import (
	MAIN_MENU_ENTRIES,
	Activity,
	ApplicationCoordinator,
	ContinueSource,
	FocusPolicy,
	MenuCloseAction,
	MenuKeyAction,
	NavigationAction,
	NavigationModel,
	OngoingGameSummary,
	WorkspacePage,
	account_status_label,
	broadcast_watcher_help_report,
	context_help_report,
	context_help_text,
	continue_game_choices,
	format_ongoing_game_label,
	menu_accessible_labels,
	menu_close_action,
	menu_key_action,
	workspace_page_for,
)


def test_navigation_can_open_each_menu_activity() -> None:
	model = NavigationModel()
	activities = (
		Activity.CONTINUE_GAME,
		Activity.OFFLINE,
		Activity.ONLINE,
		Activity.REVIEW_ANALYZE,
		Activity.PUZZLE_ANALYSIS,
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


@pytest.mark.parametrize(
	("state", "status", "connect_label", "disconnect_label", "connect_enabled", "disconnect_enabled"),
	[
		(AccountControlState(), "Not connected", "Connect account", "Disconnect and log out", True, False),
		(
			AccountControlState(username="Ada"),
			"Connected as Ada",
			"Connect account",
			"Disconnect and log out",
			False,
			True,
		),
		(
			AccountControlState(connecting=True),
			"Connecting to Lichess…",
			"Connecting…",
			"Disconnect and log out",
			False,
			False,
		),
		(
			AccountControlState(message="Connection failed: offline"),
			"Connection failed: offline",
			"Connect account",
			"Disconnect and log out",
			True,
			False,
		),
		(
			AccountControlState(username="Ada", disconnecting=True),
			"Disconnecting from Lichess…",
			"Connect account",
			"Disconnecting…",
			False,
			False,
		),
	],
)
def test_account_control_presentation_has_stable_status_and_actions(
	state, status, connect_label, disconnect_label, connect_enabled, disconnect_enabled
) -> None:
	presentation = account_control_presentation(state)
	assert presentation.status == status
	assert presentation.connect_label == connect_label
	assert presentation.disconnect_label == disconnect_label
	assert presentation.connect_enabled is connect_enabled
	assert presentation.disconnect_enabled is disconnect_enabled


def test_open_rejects_non_activity_values() -> None:
	model = NavigationModel()

	with pytest.raises(TypeError, match="activity"):
		model.open("online")


@pytest.mark.parametrize(
	("key", "focus", "expected"),
	[
		("enter", "activities", MenuKeyAction.ACTIVATE),
		("enter", "open", MenuKeyAction.PASS),
		("enter", "back", MenuKeyAction.PASS),
		("enter", "other", MenuKeyAction.PASS),
		("escape", "activities", MenuKeyAction.CLOSE),
		("escape", "open", MenuKeyAction.CLOSE),
		("escape", "back", MenuKeyAction.CLOSE),
		("escape", "other", MenuKeyAction.CLOSE),
		("f1", "activities", MenuKeyAction.HELP),
		("f1", "other", MenuKeyAction.HELP),
		("down", "activities", MenuKeyAction.PASS),
	],
)
def test_main_menu_key_action_is_scoped_to_owned_key_and_focus(key, focus, expected) -> None:
	assert menu_key_action(key, focus) is expected


def test_main_menu_close_vetoes_only_normal_close_requests() -> None:
	assert menu_close_action(can_veto=True) is MenuCloseAction.VETO_AND_HIDE
	assert menu_close_action(can_veto=False) is MenuCloseAction.DESTROY


def test_return_to_menu_does_not_push_menu_into_navigation_history() -> None:
	model = NavigationModel()
	model.open(Activity.OFFLINE)
	model.return_to_main_menu()
	model.open(Activity.ONLINE)
	model.return_to_main_menu()

	assert model.back() is Activity.ONLINE
	assert model.back() is Activity.MAIN_MENU
	assert model.current_activity is Activity.MAIN_MENU
	assert model.history == ()


def test_closing_transient_dialog_returns_to_menu_without_reopening_old_activity() -> None:
	model = NavigationModel()
	model.open(Activity.OFFLINE)
	model.return_to_main_menu()
	model.open(Activity.WATCH_LIVE)

	assert model.close_current_dialog() is Activity.MAIN_MENU
	assert model.back() is Activity.MAIN_MENU


def test_navigation_actions_name_distinct_transitions() -> None:
	assert {item.value for item in NavigationAction} == {
		"openActivity",
		"returnToMainMenu",
		"back",
		"closeCurrentDialog",
		"returnToPreviousActivity",
		"closeChessBeacon",
	}


def test_focus_policy_restores_only_existing_enabled_targets() -> None:
	policy = FocusPolicy()
	policy.remember(Activity.OFFLINE, "square:e4")
	policy.remember(Activity.ONLINE, "challenge:alice")

	assert policy.target(Activity.OFFLINE, lambda value: value == "square:e4", "square:d4") == "square:e4"
	assert policy.target(Activity.ONLINE, lambda _value: False, "button:refresh") == "button:refresh"
	assert policy.target(Activity.OFFLINE, lambda _value: False, None) is None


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
		self.events: list[str] = []

	def show(self, *, focus_after_show: bool = True) -> None:
		self.visible = True
		self.events.append("show" if focus_after_show else "show:no_focus")

	def hide(self) -> None:
		self.visible = False

	def focus(self) -> None:
		self.focus_count += 1
		self.events.append("focus")

	def show_activity(self, activity: Activity) -> None:
		self.activity = activity
		self.events.append(f"activity:{activity.value}")

	def open_new_game_dialog(self) -> None:
		self.events.append("new_game_dialog")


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


def test_opening_offline_activity_opens_new_game_dialog_before_board_focus() -> None:
	navigation = NavigationModel()
	menu = FakeMenu()
	workspace = FakeWorkspace()
	coordinator = ApplicationCoordinator(navigation, menu, workspace)

	coordinator.open_activity(Activity.OFFLINE)

	assert workspace.events == [
		"activity:offline",
		"show:no_focus",
		"new_game_dialog",
		"focus",
	]


def test_continuing_offline_activity_does_not_open_new_game_setup() -> None:
	coordinator = ApplicationCoordinator(NavigationModel(), FakeMenu(), FakeWorkspace())
	workspace = coordinator.workspace

	coordinator.open_activity(Activity.OFFLINE, setup_new_game=False)

	assert workspace.events == ["activity:offline", "show", "focus"]


@pytest.mark.parametrize(
	("activity", "page"),
	[
		(Activity.OFFLINE, WorkspacePage.OFFLINE),
		(Activity.ONLINE, WorkspacePage.ONLINE),
		(Activity.REVIEW_ANALYZE, WorkspacePage.REVIEW_ANALYZE),
		(Activity.SETTINGS, WorkspacePage.SETTINGS),
	],
)
def test_workspace_activity_selects_its_matching_page(activity: Activity, page: WorkspacePage) -> None:
	assert workspace_page_for(activity) is page


@pytest.mark.parametrize(
	"activity",
	[Activity.MAIN_MENU, Activity.CONTINUE_GAME, Activity.HELP, Activity.WATCH_LIVE, Activity.OFFICIAL_BROADCASTS, Activity.FRIENDS],
)
def test_non_workspace_destinations_do_not_map_to_a_workspace_page(activity: Activity) -> None:
	with pytest.raises(ValueError, match="workspace page"):
		workspace_page_for(activity)


def test_main_menu_exposes_a_tournament_watching_destination() -> None:
	assert [entry.activity for entry in MAIN_MENU_ENTRIES] == [
		Activity.PUZZLES,
		Activity.CONTINUE_GAME,
		Activity.OFFLINE,
		Activity.ONLINE,
		Activity.FRIENDS,
		Activity.MY_GAMES,
		Activity.WATCH_LIVE,
		Activity.OFFICIAL_BROADCASTS,
		Activity.REVIEW_ANALYZE,
		Activity.LICHESS_ACCOUNT,
		Activity.CHESS_ENGINES,
		Activity.SETTINGS,
		Activity.HELP,
	]
	watch_live = next(entry for entry in MAIN_MENU_ENTRIES if entry.activity is Activity.WATCH_LIVE)
	assert watch_live.label == "Watch an Arena game"
	assert "tournament" in watch_live.description.casefold()
	assert "games" in watch_live.description.casefold()


def test_menu_list_item_names_include_a_concise_purpose_once() -> None:
	labels = menu_accessible_labels()

	assert labels[0] == "Puzzles — Solve Lichess tactics, review mistakes, or practise offline"
	assert labels[2] == "New offline game — Choose settings and start a local chess game"
	assert labels[3] == "Play online — Manage active Lichess games and challenges"
	assert labels[4] == "Friends and following — See followed players, online presence, and find Lichess players"
	assert labels[5] == "My games — Browse, filter, and review your Lichess games"
	assert labels[9] == "Lichess account — Sign in, view account status, or sign out"
	assert len(labels) == len(set(labels)) == 13


def test_account_status_shows_username_or_signed_out_state_without_secrets() -> None:
	assert account_status_label(None) == "Lichess: Not connected. Open Lichess Account to sign in."
	assert account_status_label("ChessFriend") == (
		"Lichess: Connected as ChessFriend. Manage sign-out in Lichess Account."
	)


def test_workspace_page_mapping_rejects_untyped_activity() -> None:
	with pytest.raises(TypeError, match="Activity"):
		workspace_page_for("online")


def test_continue_game_offers_saved_game_when_no_active_game_is_known() -> None:
	choices = continue_game_choices(
		offline_session_available=False,
		active_online_game_id=None,
		ongoing_games=(),
	)

	assert len(choices) == 2
	assert choices[0].source is ContinueSource.SAVED_PGN
	assert choices[0].game_id is None
	assert choices[1].source is ContinueSource.CONNECT_ACCOUNT
	assert "connect" in choices[1].label.casefold()


def test_connected_account_with_no_known_games_can_refresh() -> None:
	choices = continue_game_choices(
		offline_session_available=False,
		active_online_game_id=None,
		ongoing_games=(),
		account_connected=True,
	)

	assert [choice.source for choice in choices] == [
		ContinueSource.SAVED_PGN,
		ContinueSource.CHECK_ONLINE_GAMES,
	]


def test_continue_game_lists_all_distinct_sessions_with_online_details() -> None:
	choices = continue_game_choices(
		offline_session_available=True,
		active_online_game_id="game-1",
		ongoing_games=(
			OngoingGameSummary("game-1", "Alice", "white", "standard", True, True),
			OngoingGameSummary("game-2", "Bob", "black", "chess960", False, False),
		),
	)

	assert [choice.source for choice in choices] == [
		ContinueSource.OFFLINE_SESSION,
		ContinueSource.ONLINE_GAME,
		ContinueSource.ONLINE_GAME,
		ContinueSource.SAVED_PGN,
	]
	assert choices[1].game_id == "game-1"
	assert "Alice" in choices[1].label
	assert "rated" in choices[1].label
	assert "your turn" in choices[1].label
	assert "Bob" in choices[2].label
	assert "black" in choices[2].label
	assert "casual" in choices[2].label
	assert "chess960" in choices[2].label
	assert "opponent turn" in choices[2].label


def test_context_help_explains_the_current_activity() -> None:
	assert "Lichess" in context_help_text(Activity.ONLINE)
	assert "engine" in context_help_text(Activity.REVIEW_ANALYZE).casefold()
	settings_help = context_help_text(Activity.SETTINGS)
	assert "speech verbosity" in settings_help.casefold()
	assert "Escape returns to the main menu" in settings_help
	assert "immediately" in settings_help
	assert "Escape" in context_help_text(Activity.MAIN_MENU)
	assert "tournament" in context_help_text(Activity.WATCH_LIVE).casefold()
	assert "study:read" in context_help_text(Activity.OFFICIAL_BROADCASTS)


def test_context_help_report_builds_line_navigable_document_for_every_activity() -> None:
	for activity in Activity:
		report = context_help_report(activity)
		assert report.title.startswith("ChessBeacon Help")
		assert report.contents.splitlines()[0] == report.title
		assert report.copy_text == report.contents
	broadcast = context_help_report(Activity.OFFICIAL_BROADCASTS)
	assert "Ctrl+R:" in broadcast.contents
	assert "study:read" in broadcast.contents

	watcher_with_id = broadcast_watcher_help_report("bc-42")
	assert watcher_with_id.title == "ChessBeacon Help — Official broadcast game bc-42"
	assert "Retry broadcast" in watcher_with_id.contents
	watcher_no_id = broadcast_watcher_help_report()
	assert watcher_no_id.title == "ChessBeacon Help — Official broadcast game"

class FailingWorkspace(FakeWorkspace):
	def __init__(self, failing: Activity) -> None:
		super().__init__()
		self.failing = failing

	def show_activity(self, activity: Activity) -> None:
		if activity is self.failing:
			raise ValueError(f"activity {activity.value} has no workspace page")
		super().show_activity(activity)


@pytest.mark.parametrize("restore", ["menu", "back"])
def test_restoring_an_activity_without_a_workspace_recovers_to_the_menu(restore: str) -> None:
	navigation = NavigationModel()
	menu = FakeMenu()
	workspace = FailingWorkspace(Activity.WATCH_LIVE)
	coordinator = ApplicationCoordinator(navigation, menu, workspace)
	navigation.open(Activity.WATCH_LIVE)
	coordinator.show_menu()
	menu_focus_before = menu.focus_count

	activity = (
		coordinator.return_to_previous_activity()
		if restore == "menu"
		else coordinator.back()
	)

	assert activity is Activity.MAIN_MENU
	assert navigation.current_activity is Activity.MAIN_MENU
	assert menu.visible
	assert menu.focus_count > menu_focus_before
	assert workspace.visible is False
	assert workspace.activity is None

def test_ongoing_game_label_includes_move_clock_and_correspondence_deadline() -> None:
	live = OngoingGameSummary(
		"live1234", "Opponent", "black", "standard", True, False,
		opponent_rating=1520, speed="blitz", board_compatible=True,
		move_number=18, seconds_left=252,
	)
	assert format_ongoing_game_label(live) == (
		"Opponent, rating 1520, Blitz, black, rated, standard, opponent turn, move 18, "
		"4 minutes 12 seconds remaining"
	)
	correspondence = OngoingGameSummary(
		"corr1234", "Friend", "white", "standard", False, True,
		speed="correspondence", move_number=1, seconds_left=259200, days_per_turn=3,
	)
	assert format_ongoing_game_label(correspondence) == (
		"Friend, Correspondence, white, casual, standard, your turn, move 1, 3 days per move"
	)
