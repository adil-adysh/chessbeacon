from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum


class AnnouncementCategory(str, Enum):
	USER_REQUESTED = "userRequested"
	GAME_EVENT = "gameEvent"
	APPLICATION_STATE = "applicationState"
	BACKGROUND = "background"


class AnnouncementPriority(str, Enum):
	CRITICAL = "critical"
	USER_REQUESTED = "userRequested"
	NORMAL = "normal"
	BACKGROUND = "background"


@dataclass(frozen=True)
class SpeechEvent:
	text: str
	category: AnnouncementCategory
	priority: AnnouncementPriority
	source: str
	session_id: str | None = None
	revision: int | str | None = None
	event_id: str | None = None


class SpeechCoordinator:
	"""Apply session, priority and semantic deduplication rules before calling NVDA speech."""

	def __init__(self):
		self._foreground_session: str | None = None
		self._invalid_sessions: set[str] = set()
		self._seen_events: dict[tuple[str | None, str, int | str | None, str], None] = {}

	@property
	def foreground_session(self) -> str | None:
		return self._foreground_session

	def set_foreground_session(self, session_id: str | None) -> None:
		self._foreground_session = None if session_id in self._invalid_sessions else session_id

	def invalidate_session(self, session_id: str) -> None:
		self._invalid_sessions.add(session_id)
		if self._foreground_session == session_id:
			self._foreground_session = None
		for key in tuple(self._seen_events):
			if key[0] == session_id:
				del self._seen_events[key]

	def announce(self, event: SpeechEvent, sink: Callable[[str], None]) -> bool:
		if not event.text.strip() or (event.session_id is not None and event.session_id in self._invalid_sessions):
			return False
		if (
			event.session_id is not None
			and event.session_id != self._foreground_session
			and event.priority is not AnnouncementPriority.CRITICAL
		):
			return False
		key = None
		if event.event_id is not None and event.category is not AnnouncementCategory.USER_REQUESTED:
			key = (event.session_id, event.source, event.revision, event.event_id)
			if key in self._seen_events:
				return False
			self._seen_events[key] = None
			if len(self._seen_events) > 4096:
				self._seen_events.pop(next(iter(self._seen_events)))
		sink(event.text)
		return True
