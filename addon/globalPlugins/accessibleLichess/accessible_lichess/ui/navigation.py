from __future__ import annotations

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


MAIN_MENU_ENTRIES = (
	MenuEntry(Activity.CONTINUE_GAME, "Continue Game", "Resume an available offline or Lichess game."),
	MenuEntry(Activity.OFFLINE, "Play Offline", "Start, resume, or manage an offline chess game."),
	MenuEntry(Activity.ONLINE, "Play Online", "Connect to Lichess, manage challenges, and open games."),
	MenuEntry(
		Activity.WATCH_LIVE,
		"Watch Live — unavailable",
		"Live broadcasts are not available in this version.",
	),
	MenuEntry(Activity.REVIEW_ANALYZE, "Review & Analyze", "Review a PGN or analyze an eligible position."),
	MenuEntry(Activity.SETTINGS, "Settings", "Configure saved game and engine preferences."),
	MenuEntry(Activity.HELP, "Help", "Read ChessBeacon navigation and keyboard help."),
)


def account_status_label(username: str | None) -> str:
	return f"Lichess: Connected as {username}" if username else "Lichess: Not connected"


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
