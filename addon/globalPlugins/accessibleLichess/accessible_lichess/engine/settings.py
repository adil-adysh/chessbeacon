"""Resolve operation-specific engine search settings from one immutable snapshot.

Engine preferences are stored as :class:`EngineOptions` for compatibility, but the
meaning of those preferences differs by operation. Analysis may use time, depth or
nodes; an exploration stage caps time; engine-opponent play uses only the difficulty
level. This module is the single place that decides those meanings, so callers cannot
silently apply a different rule.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from logging import getLogger

from ..speech_levels import Verbosity, verbosity_from_setting
from .configuration import (
	ConfigSection,
	EngineConfigurationError,
	load_engine_announcement_policy,
	load_engine_options,
	save_engine_announcement_policy,
	save_engine_options,
)
from .models import (
	EngineAnnouncementPolicy,
	EngineDifficulty,
	EngineOptions,
	ExplorationBudgets,
)

log = getLogger(__name__)

PREFETCH_MAX_SECONDS = 2.0
EXPLORATION_STAGE_MIN_SECONDS = 1.0
EXPLORATION_STAGE_MAX_SECONDS = 600.0
EXPLORATION_OVERALL_MIN_SECONDS = 1.0
EXPLORATION_OVERALL_MAX_SECONDS = 3600.0
#: The command grammar accepts ``best 1`` through ``best 128``.
MAX_CANDIDATE_RANK = 128

_DEFAULT_STAGE_SECONDS = ExplorationBudgets().per_stage_seconds
_DEFAULT_OVERALL_SECONDS = ExplorationBudgets().overall_seconds
_SETTINGS_SUBSCRIBER_LOCK = threading.RLock()
_SETTINGS_SUBSCRIBERS: dict[int, tuple[object, list[Callable[[], None]]]] = {}


@dataclass(frozen=True)
class SearchLimits:
	"""One ordinary analysis request after operation-specific resolution."""

	time: float | None
	depth: int | None
	nodes: int | None
	multipv: int
	pv_length: int
	replaces_time_with: str | None = None


@dataclass(frozen=True)
class EngineSettingsSnapshot:
	"""Immutable settings read together so callers cannot mix two revisions."""

	options: EngineOptions
	exploration_budgets: ExplorationBudgets = field(default_factory=ExplorationBudgets)
	announcements: EngineAnnouncementPolicy = field(default_factory=EngineAnnouncementPolicy)


def resolve_analysis_search(
	options: EngineOptions,
	*,
	max_seconds: float | None = None,
) -> SearchLimits:
	"""Resolve an ordinary search.

	Depth and node limits replace the UCI time limit; the returned hint records why so
	presentation can state it instead of leaving the user to discover it. The service
	watchdog remains the hard safety bound either way.
	"""
	if options.depth_limit is not None or options.node_limit is not None:
		time = None
		if options.depth_limit is not None and options.node_limit is not None:
			replaces_time_with = "depth and node limits"
		elif options.depth_limit is not None:
			replaces_time_with = "depth limit"
		else:
			replaces_time_with = "node limit"
	else:
		time = options.time_limit
		if max_seconds is not None:
			time = min(time, max_seconds)
		replaces_time_with = None
	return SearchLimits(
		time=time,
		depth=options.depth_limit,
		nodes=options.node_limit,
		multipv=options.multipv,
		pv_length=options.pv_length,
		replaces_time_with=replaces_time_with,
	)


def resolve_exploration_stage_options(
	options: EngineOptions,
	budgets: ExplorationBudgets,
	*,
	multipv: int,
	pv_length: int,
) -> EngineOptions:
	"""Return the effective options for one staged exploration search."""
	return replace(
		options,
		multipv=multipv,
		pv_length=pv_length,
		time_limit=min(options.time_limit, budgets.per_stage_seconds),
	)


def resolve_candidate_search(options: EngineOptions, rank: int) -> EngineOptions:
	"""Widen one search so ``best rank`` can actually be answered.

	A saved MultiPV of three cannot report a fourth choice, so asking for rank N
	searches that position again with at least N candidates instead of refusing.
	The saved preference is untouched: the widened value applies to this search
	only.
	"""
	if isinstance(rank, bool) or not isinstance(rank, int) or not 1 <= rank <= MAX_CANDIDATE_RANK:
		raise EngineConfigurationError(
			f"Candidate rank must be between 1 and {MAX_CANDIDATE_RANK}"
		)
	return replace(options, multipv=max(options.multipv, rank))


def resolve_opponent_search(
	options: EngineOptions,
	difficulty: EngineDifficulty,
	*,
	max_seconds: float,
) -> float:
	"""Resolve an engine-opponent move search.

	Opponent play is governed by the selected difficulty. Analysis time, depth and node
	preferences deliberately do not cap or extend it; they remain analysis-only.
	"""
	return min(EngineDifficulty(difficulty).fallback_seconds, max_seconds)


def prefetch_block_reason(options: EngineOptions, *, max_seconds: float = PREFETCH_MAX_SECONDS) -> str | None:
	"""Why these search settings cannot be prefetched, or ``None`` when eligible.

	This deliberately does not read ``options.prefetch``; callers that own the
	background-work policy decide whether prefetching is enabled at all.
	"""
	if options.depth_limit is not None:
		return "depth_limit"
	if options.node_limit is not None:
		return "node_limit"
	if options.time_limit > max_seconds:
		return "time_limit"
	return None


def validate_exploration_budgets(budgets: ExplorationBudgets) -> None:
	"""Reject budgets the settings model and timer logic cannot honour."""
	if not isinstance(budgets, ExplorationBudgets):
		raise EngineConfigurationError("Exploration budgets must be an ExplorationBudgets value")
	for label, value, minimum, maximum in (
		(
			"Exploration time per calculation",
			budgets.per_stage_seconds,
			EXPLORATION_STAGE_MIN_SECONDS,
			EXPLORATION_STAGE_MAX_SECONDS,
		),
		(
			"Total exploration time",
			budgets.overall_seconds,
			EXPLORATION_OVERALL_MIN_SECONDS,
			EXPLORATION_OVERALL_MAX_SECONDS,
		),
	):
		if (
			isinstance(value, bool)
			or not isinstance(value, (int, float))
			or not math.isfinite(value)
			or not minimum <= value <= maximum
		):
			raise EngineConfigurationError(
				f"{label} must be between {minimum:g} and {maximum:g} seconds"
			)
	if budgets.overall_seconds < budgets.per_stage_seconds:
		raise EngineConfigurationError(
			"Total exploration time must be at least the time allowed per calculation"
		)


def load_engine_settings(section: ConfigSection) -> EngineSettingsSnapshot:
	"""Read one immutable settings snapshot from a config-like mapping."""
	return EngineSettingsSnapshot(
		options=load_engine_options(section),
		exploration_budgets=ExplorationBudgets(
			per_stage_seconds=_section_number(section, "explorationStageSeconds", _DEFAULT_STAGE_SECONDS),
			overall_seconds=_section_number(section, "explorationOverallSeconds", _DEFAULT_OVERALL_SECONDS),
		),
		announcements=load_engine_announcement_policy(section),
	)


class EngineSettingsStore:
	"""Durable engine-settings authority backed by NVDA's configuration map.

	``current`` always returns a fresh immutable snapshot. Callers that own an editor
	may keep their own visible snapshot; consumers without an editor (spectators,
	resumed games, new engine games) read this store so they never retain a stale copy.
	"""

	def __init__(self, section: ConfigSection):
		self._section = section

	def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
		"""Observe saved setting changes across stores backed by the same section."""
		if not callable(listener):
			raise TypeError("listener must be callable")
		key = id(self._section)
		with _SETTINGS_SUBSCRIBER_LOCK:
			entry = _SETTINGS_SUBSCRIBERS.get(key)
			if entry is None or entry[0] is not self._section:
				entry = (self._section, [])
				_SETTINGS_SUBSCRIBERS[key] = entry
			entry[1].append(listener)

		def unsubscribe() -> None:
			with _SETTINGS_SUBSCRIBER_LOCK:
				entry = _SETTINGS_SUBSCRIBERS.get(key)
				if entry is None or entry[0] is not self._section:
					return
				try:
					entry[1].remove(listener)
				except ValueError:
					return
				if not entry[1]:
					_SETTINGS_SUBSCRIBERS.pop(key, None)

		return unsubscribe

	def current(self) -> EngineSettingsSnapshot:
		return load_engine_settings(self._section)

	def save(self, snapshot: EngineSettingsSnapshot) -> None:
		validate_exploration_budgets(snapshot.exploration_budgets)
		previous = self.current()
		# Speech verbosity is app-wide and is edited only through set_verbosity.
		# Preserve its latest stored value when an older workspace saves other
		# engine controls from a snapshot it opened earlier.
		current_verbosity = self.current().options.verbosity
		save_engine_options(self._section, replace(snapshot.options, verbosity=current_verbosity))
		save_engine_announcement_policy(self._section, snapshot.announcements)
		self._section["explorationStageSeconds"] = round(snapshot.exploration_budgets.per_stage_seconds)
		self._section["explorationOverallSeconds"] = round(snapshot.exploration_budgets.overall_seconds)
		if self.current() != previous:
			self._notify_subscribers()

	def set_verbosity(self, verbosity: str) -> None:
		"""Persist the shared speech level without writing a stale settings snapshot."""
		self._section["verbosity"] = verbosity_from_setting(verbosity).value
		self._notify_subscribers()

	def _notify_subscribers(self) -> None:
		with _SETTINGS_SUBSCRIBER_LOCK:
			entry = _SETTINGS_SUBSCRIBERS.get(id(self._section))
			listeners = tuple(entry[1]) if entry is not None and entry[0] is self._section else ()
		for listener in listeners:
			try:
				listener()
			except Exception:
				log.exception("Engine-settings listener failed")

	@property
	def verbosity(self) -> Verbosity:
		"""Read only the speech preference, independently of engine configuration."""
		return verbosity_from_setting(str(self._section["verbosity"]))


def _section_number(section: ConfigSection, key: str, default: float) -> float:
	try:
		value = section[key]
	except (KeyError, TypeError):
		return default
	if isinstance(value, bool) or not isinstance(value, (int, float)):
		return default
	number = float(value)
	return number if math.isfinite(number) and number > 0 else default
