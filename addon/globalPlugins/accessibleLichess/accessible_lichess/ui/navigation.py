from __future__ import annotations

from enum import Enum


class Activity(str, Enum):
	MAIN_MENU = "mainMenu"
	OFFLINE = "offline"
	ONLINE = "online"
	REVIEW_ANALYZE = "reviewAnalyze"
	SETTINGS = "settings"
	HELP = "help"
	WATCH_LIVE = "watchLive"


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
