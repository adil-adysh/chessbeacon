from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from time import monotonic

from ..engine.models import ExplorationLineResult, ExplorationResult, Variation
from ..engine.presentation import format_evaluation, format_variation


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

	def __init__(self, *, background_quiet_period: float = 2.0, clock: Callable[[], float] = monotonic):
		if background_quiet_period < 0:
			raise ValueError("Background quiet period cannot be negative")
		self._foreground_session: str | None = None
		self._invalid_sessions: set[str] = set()
		self._seen_events: dict[tuple[str | None, str, int | str | None, str], None] = {}
		self._background_quiet_period = background_quiet_period
		self._clock = clock
		self._last_user_requested_at: float | None = None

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


def format_interaction_mode(mode: str) -> str:
	label = str(getattr(mode, "value", mode)).strip().capitalize()
	if label not in {"View", "Analyze", "Play"}:
		raise ValueError("Unknown chess interaction mode")
	return f"{label} mode."


def format_exploration_summary(result: ExplorationResult) -> str:
	if result.error == "stage_timeout":
		return "An engine search timed out. Try a lower depth, node limit, or search time."
	if result.error == "overall_timeout":
		return "Exploration timed out. Try fewer ranks, fewer lines, or a shorter continuation."
	if result.error:
		return f"Engine line exploration stopped. {result.error.rstrip('.')}."
	count = len(result.lines)
	if result.requested_count is not None and result.available_count < result.requested_count:
		summary = f"Found {result.available_count} of {result.requested_count} requested engine lines."
	else:
		partial = any(not line.complete for line in result.lines)
		status = "Partial engine line exploration" if partial or not result.complete else "Engine line exploration complete"
		summary = f"{status} with {count} line{'s' if count != 1 else ''}."
	if count:
		summary += " Press Alt Shift D to explore. Escape returns to the starting position."
	return summary


def format_exploration_request(
	rank_path: tuple[int, ...],
	requested_plies: int,
	*,
	line_count: int | None = None,
	continued_from_ply: int | None = None,
) -> str:
	if requested_plies < 1:
		raise ValueError("Requested exploration length must be positive")
	if continued_from_ply is not None and continued_from_ply < 1:
		raise ValueError("Continued exploration must start at a positive ply")
	continuation = (
		f" Continuing from the current line position at ply {continued_from_ply}."
		if continued_from_ply is not None
		else ""
	)
	length = f"{requested_plies} {'ply' if requested_plies == 1 else 'plies'}"
	if line_count is not None:
		if line_count < 1:
			raise ValueError("Requested line count must be positive")
		return (
			f"Exploring up to {line_count} engine {'line' if line_count == 1 else 'lines'} "
			f"for {length}.{continuation}"
		)
	if not rank_path or any(rank < 1 for rank in rank_path):
		raise ValueError("Exploration rank path must contain positive ranks")
	path = " then ".join(f"rank {rank}" for rank in rank_path)
	return f"Exploring {path} for {length}.{continuation}"


def format_exploration_line(line: ExplorationLineResult | Variation) -> str:
	if isinstance(line, Variation):
		return format_variation(line)
	rank = line.rank_path[0] if line.rank_path else 1
	move = line.san_moves[0] if line.san_moves else "no move"
	if line.terminal_result is not None:
		evaluation = {"1-0": "White wins", "0-1": "Black wins", "1/2-1/2": "draw"}[line.terminal_result]
	elif line.mate is not None:
		evaluation = f"mate in {abs(line.mate)} for {'White' if line.mate > 0 else 'Black'}"
	elif line.score_cp is None:
		evaluation = "evaluation unavailable"
	elif line.score_cp == 0:
		evaluation = "equal"
	else:
		evaluation = f"{'White' if line.score_cp > 0 else 'Black'} advantage, {abs(line.score_cp) / 100:.1f} pawns"
	message = f"Line {rank}: {move}. {evaluation}."
	if line.depth is not None:
		message += f" Depth {line.depth}."
	if not line.complete:
		message += f" Partial. {line.explanation or ''}"
	return message.strip()


def format_line_details(line: ExplorationLineResult | Variation) -> str:
	if isinstance(line, Variation):
		return format_variation(line, "detailed")
	parts = []
	decisions = {decision.ply: decision for decision in line.decisions}
	for ply, san in enumerate(line.san_moves, start=1):
		decision = decisions.get(ply)
		if decision is None:
			parts.append(f"Ply {ply}, {san}, followed the principal variation.")
			continue
		provenance = "cached search" if decision.cache_hit else "engine search"
		score = format_evaluation(decision.variation)
		depth = f" Depth {decision.variation.depth}." if decision.variation.depth is not None else ""
		parts.append(f"Ply {ply}, {san}, rank {decision.variation.rank}, {provenance}. {score}{depth}")
	parts.append(f"Final position. {format_exploration_line(line)}")
	return " ".join(parts)
