from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class Activity(str, Enum):
	MAIN_MENU = "mainMenu"
	CONTINUE_GAME = "continueGame"
	OFFLINE = "offline"
	ONLINE = "online"
	REVIEW_ANALYZE = "reviewAnalyze"
	SETTINGS = "settings"
	HELP = "help"
	WATCH_LIVE = "watchLive"


class WorkspacePage(str, Enum):
	OFFLINE = "offline"
	ONLINE = "online"
	REVIEW_ANALYZE = "reviewAnalyze"
	SETTINGS = "settings"


@dataclass(frozen=True)
class MenuEntry:
	activity: Activity
	label: str
	description: str


class ContinueSource(str, Enum):
	OFFLINE_SESSION = "offlineSession"
	ONLINE_GAME = "onlineGame"
	SAVED_PGN = "savedPgn"


@dataclass(frozen=True)
class OngoingGameSummary:
	game_id: str
	opponent: str
	color: str
	variant: str
	rated: bool
	is_my_turn: bool


@dataclass(frozen=True)
class ContinueGameChoice:
	label: str
	source: ContinueSource
	game_id: str | None = None


def continue_game_choices(
	*,
	offline_session_available: bool,
	active_online_game_id: str | None,
	ongoing_games: Iterable[OngoingGameSummary],
) -> tuple[ContinueGameChoice, ...]:
	choices: list[ContinueGameChoice] = []
	games = tuple(ongoing_games)
	game_by_id = {game.game_id: game for game in games}
	if offline_session_available:
		choices.append(ContinueGameChoice("Continue the current offline game", ContinueSource.OFFLINE_SESSION))
	seen_game_ids: set[str] = set()
	if active_online_game_id:
		current_game = game_by_id.get(active_online_game_id)
		label = format_ongoing_game_label(current_game) if current_game is not None else "Continue the current Lichess game"
		choices.append(
			ContinueGameChoice(label, ContinueSource.ONLINE_GAME, active_online_game_id)
		)
		seen_game_ids.add(active_online_game_id)
	for game in games:
		if game.game_id in seen_game_ids:
			continue
		seen_game_ids.add(game.game_id)
		choices.append(ContinueGameChoice(format_ongoing_game_label(game), ContinueSource.ONLINE_GAME, game.game_id))
	choices.append(ContinueGameChoice("Choose an unfinished saved offline game…", ContinueSource.SAVED_PGN))
	return tuple(choices)


def format_ongoing_game_label(game: OngoingGameSummary) -> str:
	rating = "rated" if game.rated else "casual"
	turn = "your turn" if game.is_my_turn else "opponent turn"
	return f"{game.opponent}, {game.color}, {rating}, {game.variant}, {turn}"


MAIN_MENU_ENTRIES = (
	MenuEntry(Activity.CONTINUE_GAME, "Continue Game", "Resume an available offline or Lichess game."),
	MenuEntry(Activity.OFFLINE, "Play Offline", "Start, resume, or manage an offline chess game."),
	MenuEntry(Activity.ONLINE, "Play Online", "Connect to Lichess, manage challenges, and open games."),
	MenuEntry(
		Activity.WATCH_LIVE,
		"Watch Live",
		"Find a live Lichess Arena tournament, list its ongoing games, and choose one to watch.",
	),
	MenuEntry(Activity.REVIEW_ANALYZE, "Review & Analyze", "Review a PGN or analyze an eligible position."),
	MenuEntry(Activity.SETTINGS, "Settings", "Configure saved game and engine preferences."),
	MenuEntry(Activity.HELP, "Help", "Read ChessBeacon navigation and keyboard help."),
)


def account_status_label(username: str | None) -> str:
	if username:
		return f"Lichess: Connected as {username}. Manage sign-out in Play Online."
	return "Lichess: Not connected. Connect or sign in from Play Online."


def context_help_text(activity: Activity) -> str:
	if not isinstance(activity, Activity):
		raise TypeError("activity must be an Activity value")
	help_text = {
		Activity.MAIN_MENU: (
			"Main menu: use the arrow keys to choose an activity, Enter to open it, Tab or Shift+Tab to move "
			"between controls, and Escape to return to the previous screen. NVDA+Alt+C opens this menu."
		),
		Activity.CONTINUE_GAME: (
			"Continue Game lists unfinished offline and Lichess sessions. Lichess games reconnect and synchronize "
			"before moves are enabled. Choose a saved PGN to resume an offline game."
		),
		Activity.OFFLINE: (
			"Offline chess: use New game to choose analysis, local players, or an engine opponent. Use the game "
			"controls to pause, undo, save, or resume. Escape returns to the menu without closing the game."
		),
		Activity.ONLINE: (
			"Play Online: connect to Lichess in your browser, review challenges and ongoing games, or create a "
			"challenge. Moves are confirmed by the Lichess game stream. Escape returns to the menu without resigning."
		),
		Activity.REVIEW_ANALYZE: (
			"Review and Analyze: open or resume a PGN, navigate the move history, and use engine analysis only "
			"when the current account and game context permit it."
		),
		Activity.SETTINGS: (
			"Settings: edit default offline opponent, color, clock, increment, and orientation. Engine preferences "
			"are shared with eligible analysis."
		),
		Activity.HELP: "Choose an activity from the main menu or press NVDA+Alt+C to reopen it.",
		Activity.WATCH_LIVE: (
			"Watch Live: choose a currently running Arena tournament, load its ongoing games, and open one in the "
			"read-only spectator board. Use Shift+A/D to review moves, End for latest confirmed game history, and "
			"Home to return to the latest available live position. Engine analysis is disabled while your account "
			"has an active competitive game."
		),
	}
	return help_text[activity]


def workspace_page_for(activity: Activity) -> WorkspacePage:
	if not isinstance(activity, Activity):
		raise TypeError("activity must be an Activity value")
	pages = {
		Activity.OFFLINE: WorkspacePage.OFFLINE,
		Activity.ONLINE: WorkspacePage.ONLINE,
		Activity.REVIEW_ANALYZE: WorkspacePage.REVIEW_ANALYZE,
		Activity.SETTINGS: WorkspacePage.SETTINGS,
	}
	try:
		return pages[activity]
	except KeyError as error:
		raise ValueError(f"activity {activity.value} has no workspace page") from error


class NavigationModel:
	"""Track visible application activities and the last logical board square."""

	def __init__(self):
		self._current = Activity.MAIN_MENU
		self._history: list[Activity] = []
		self._remembered_square = "e4"

	@property
	def current_activity(self) -> Activity:
		return self._current

	@property
	def remembered_square(self) -> str:
		return self._remembered_square

	def open(self, activity: Activity) -> Activity:
		if not isinstance(activity, Activity):
			raise TypeError("activity must be an Activity value")
		if activity is self._current:
			return self._current
		self._history.append(self._current)
		self._current = activity
		return self._current

	def back(self) -> Activity:
		self._current = self._history.pop() if self._history else Activity.MAIN_MENU
		return self._current

	def remember_square(self, coordinate: str) -> None:
		if (
			not isinstance(coordinate, str)
			or len(coordinate) != 2
			or coordinate[0] not in "abcdefgh"
			or coordinate[1] not in "12345678"
		):
			raise ValueError("square must be a coordinate from a1 through h8")
		self._remembered_square = coordinate


class MenuSurface(Protocol):
	def show(self) -> None: ...

	def hide(self) -> None: ...

	def focus(self) -> None: ...


class WorkspaceSurface(Protocol):
	def show(self) -> None: ...

	def hide(self) -> None: ...

	def focus(self) -> None: ...

	def show_activity(self, activity: Activity) -> None: ...


class ApplicationCoordinator:
	"""Switch visible surfaces while leaving game and worker ownership untouched."""

	def __init__(self, navigation: NavigationModel, menu: MenuSurface, workspace: WorkspaceSurface | None = None):
		self.navigation = navigation
		self.menu = menu
		self.workspace = workspace

	def set_workspace(self, workspace: WorkspaceSurface | None) -> None:
		self.workspace = workspace

	def show_menu(self) -> None:
		self.navigation.open(Activity.MAIN_MENU)
		if self.workspace is not None:
			self.workspace.hide()
		self.menu.show()
		self.menu.focus()

	def open_activity(self, activity: Activity) -> None:
		if activity is Activity.MAIN_MENU:
			self.show_menu()
			return
		if self.workspace is None:
			raise RuntimeError("workspace must be created before opening an activity")
		self.navigation.open(activity)
		self.menu.hide()
		self.workspace.show_activity(activity)
		self.workspace.show()
		self.workspace.focus()

	def back(self) -> Activity:
		activity = self.navigation.back()
		if activity is Activity.MAIN_MENU or self.workspace is None:
			if self.workspace is not None:
				self.workspace.hide()
			self.menu.show()
			self.menu.focus()
		else:
			self.menu.hide()
			self.workspace.show_activity(activity)
			self.workspace.show()
			self.workspace.focus()
		return activity
