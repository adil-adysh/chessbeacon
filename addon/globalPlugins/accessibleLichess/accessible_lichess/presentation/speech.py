from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from time import monotonic

from ..engine.models import ExplorationLineResult, ExplorationResult, Variation
from .engine_feedback import (
	describe_exploration_line,
	describe_exploration_request,
	describe_exploration_summary,
	describe_line_details,
)
from .move_speech import Verbosity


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


class FeedbackKind(str, Enum):
	"""What the user did, so the right speech category and priority follow."""

	USER_QUERY = "userQuery"
	MOVE_EVENT = "moveEvent"
	STATE_CHANGE = "stateChange"
	BACKGROUND_PROGRESS = "backgroundProgress"
	CRITICAL_RESULT = "criticalResult"


_FEEDBACK_LEVELS: dict[FeedbackKind, tuple[AnnouncementCategory, AnnouncementPriority]] = {
	FeedbackKind.USER_QUERY: (AnnouncementCategory.USER_REQUESTED, AnnouncementPriority.USER_REQUESTED),
	FeedbackKind.MOVE_EVENT: (AnnouncementCategory.GAME_EVENT, AnnouncementPriority.NORMAL),
	FeedbackKind.STATE_CHANGE: (AnnouncementCategory.APPLICATION_STATE, AnnouncementPriority.NORMAL),
	FeedbackKind.BACKGROUND_PROGRESS: (AnnouncementCategory.BACKGROUND, AnnouncementPriority.BACKGROUND),
	FeedbackKind.CRITICAL_RESULT: (AnnouncementCategory.GAME_EVENT, AnnouncementPriority.CRITICAL),
}


def feedback_level(kind: FeedbackKind) -> tuple[AnnouncementCategory, AnnouncementPriority]:
	"""The one inference from interaction type to speech category and priority."""
	return _FEEDBACK_LEVELS[FeedbackKind(kind)]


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

	def __init__(
		self,
		*,
		background_quiet_period: float = 2.0,
		clock: Callable[[], float] = monotonic,
		verbosity: Callable[[], Verbosity] | None = None,
	):
		if background_quiet_period < 0:
			raise ValueError("Background quiet period cannot be negative")
		self._foreground_session: str | None = None
		self._invalid_sessions: set[str] = set()
		self._seen_events: dict[tuple[str | None, str, int | str | None, str], None] = {}
		self._background_quiet_period = background_quiet_period
		self._clock = clock
		self._verbosity = verbosity
		self._last_user_requested_at: float | None = None

	@property
	def verbosity(self) -> Verbosity:
		return self._verbosity() if self._verbosity is not None else Verbosity.STANDARD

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
		now = self._clock()
		if (
			event.session_id is not None
			and event.session_id != self._foreground_session
			and event.priority is not AnnouncementPriority.CRITICAL
		):
			return False
		if (
			event.category is AnnouncementCategory.BACKGROUND
			and event.priority is not AnnouncementPriority.CRITICAL
			and self._last_user_requested_at is not None
			and now - self._last_user_requested_at < self._background_quiet_period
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
		if event.category is AnnouncementCategory.USER_REQUESTED:
			self._last_user_requested_at = now
		sink(event.text)
		return True

	def announce_text(
		self,
		text: str,
		sink: Callable[[str], None],
		*,
		source: str,
		category: AnnouncementCategory = AnnouncementCategory.GAME_EVENT,
		priority: AnnouncementPriority = AnnouncementPriority.NORMAL,
		session_id: str | None = None,
		revision: int | str | None = None,
		event_id: str | None = None,
	) -> bool:
		"""Build and route one speech event through the shared policy authority."""
		return announce_speech_text(
			self,
			text,
			sink,
			source=source,
			category=category,
			priority=priority,
			session_id=session_id,
			revision=revision,
			event_id=event_id,
		)


def announce_speech_text(
	speech: SpeechCoordinator,
	text: str,
	sink: Callable[[str], None],
	*,
	source: str,
	category: AnnouncementCategory = AnnouncementCategory.GAME_EVENT,
	priority: AnnouncementPriority = AnnouncementPriority.NORMAL,
	session_id: str | None = None,
	revision: int | str | None = None,
	event_id: str | None = None,
) -> bool:
	"""Create the canonical speech event and send it through a coordinator."""
	return speech.announce(
		SpeechEvent(text, category, priority, source, session_id, revision, event_id),
		sink,
	)


def resolve_board_feedback_levels(
	*,
	category: AnnouncementCategory | None = None,
	priority: AnnouncementPriority | None = None,
	kind: FeedbackKind | None = None,
) -> tuple[AnnouncementCategory, AnnouncementPriority]:
	"""Resolve feedback level and board defaults once for every workspace adapter."""
	if kind is not None:
		kind_category, kind_priority = feedback_level(kind)
		category = kind_category if category is None else category
		priority = kind_priority if priority is None else priority
	return (
		AnnouncementCategory.GAME_EVENT if category is None else category,
		AnnouncementPriority.NORMAL if priority is None else priority,
	)


def format_interaction_mode(mode: str) -> str:
	label = str(getattr(mode, "value", mode)).strip().capitalize()
	if label not in {"View", "Analyze", "Play"}:
		raise ValueError("Unknown chess interaction mode")
	return f"{label} mode."



def format_exploration_summary(result: ExplorationResult) -> str:
	return describe_exploration_summary(result)


def format_exploration_request(
	rank_path: tuple[int, ...],
	requested_plies: int,
	*,
	line_count: int | None = None,
	continued_from_ply: int | None = None,
) -> str:
	return describe_exploration_request(
		rank_path,
		requested_plies,
		line_count=line_count,
		continued_from_ply=continued_from_ply,
	)


def format_exploration_line(
	line: ExplorationLineResult | Variation,
	root_fen: str | None = None,
	verbosity: str = "standard",
) -> str:
	return describe_exploration_line(line, root_fen, verbosity)


def format_line_details(
	line: ExplorationLineResult | Variation,
	root_fen: str | None = None,
) -> str:
	return describe_line_details(line, root_fen)
