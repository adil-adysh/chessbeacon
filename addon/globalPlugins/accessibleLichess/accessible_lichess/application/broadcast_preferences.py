"""Bounded preferences for recently watched official broadcasts."""

from __future__ import annotations

import json
from collections.abc import MutableMapping
from dataclasses import dataclass
from time import time


@dataclass(frozen=True)
class RecentlyWatchedBroadcast:
	tournament_id: str | None
	tournament_name: str
	tournament_slug: str | None
	round_id: str
	round_name: str
	game_id: str
	game_name: str
	last_opened_ms: int


class BroadcastPreferences:
	"""Store only broadcast identities and display names in NVDA preferences."""

	def __init__(
		self,
		storage: MutableMapping[str, object],
		*,
		max_recent: int = 20,
		clock_ms=lambda: int(time() * 1000),
	):
		self._storage = storage
		self._max_recent = max(1, max_recent)
		self._clock_ms = clock_ms

	def recently_watched(self) -> tuple[RecentlyWatchedBroadcast, ...]:
		value = self._storage.get("recentlyWatched", "")
		if not isinstance(value, str) or not value:
			return ()
		try:
			items = json.loads(value)
		except (json.JSONDecodeError, TypeError):
			return ()
		if not isinstance(items, list):
			return ()
		return tuple(
			item
			for raw in items
			if (item := _parse_recent_item(raw)) is not None
		)[: self._max_recent]

	def record(self, item: RecentlyWatchedBroadcast) -> None:
		if not _valid_item(item):
			raise ValueError("Recently watched broadcast metadata is invalid")
		recorded = RecentlyWatchedBroadcast(
			item.tournament_id,
			_clean_label(item.tournament_name),
			_clean_optional_label(item.tournament_slug),
			item.round_id,
			_clean_label(item.round_name),
			item.game_id,
			_clean_label(item.game_name),
			self._clock_ms(),
		)
		key = recorded.game_id
		remaining = tuple(entry for entry in self.recently_watched() if entry.game_id != key)
		self._storage["recentlyWatched"] = json.dumps(
			[_serialize(recorded), *(_serialize(entry) for entry in remaining[: self._max_recent - 1])],
			ensure_ascii=False,
			separators=(",", ":"),
		)

	def clear(self) -> None:
		self._storage["recentlyWatched"] = ""


def _serialize(item: RecentlyWatchedBroadcast) -> dict[str, object]:
	return {
		"tournamentId": item.tournament_id,
		"tournamentName": item.tournament_name,
		"tournamentSlug": item.tournament_slug,
		"roundId": item.round_id,
		"roundName": item.round_name,
		"gameId": item.game_id,
		"gameName": item.game_name,
		"lastOpenedMs": item.last_opened_ms,
	}


def _parse_recent_item(value: object) -> RecentlyWatchedBroadcast | None:
	if not isinstance(value, dict):
		return None
	item = RecentlyWatchedBroadcast(
		value.get("tournamentId") if isinstance(value.get("tournamentId"), str) else None,
		value.get("tournamentName", ""),
		value.get("tournamentSlug") if isinstance(value.get("tournamentSlug"), str) else None,
		value.get("roundId", ""),
		value.get("roundName", ""),
		value.get("gameId", ""),
		value.get("gameName", ""),
		value.get("lastOpenedMs", 0),
	)
	return item if _valid_item(item) else None


def _valid_item(item: RecentlyWatchedBroadcast) -> bool:
	return (
		isinstance(item.tournament_name, str)
		and isinstance(item.round_id, str)
		and 1 <= len(item.round_id) <= 32
		and isinstance(item.round_name, str)
		and isinstance(item.game_id, str)
		and 1 <= len(item.game_id) <= 32
		and isinstance(item.game_name, str)
		and isinstance(item.last_opened_ms, int)
		and not isinstance(item.last_opened_ms, bool)
		and item.last_opened_ms >= 0
	)


def _clean_label(value: str) -> str:
	return " ".join(value.split())[:200]


def _clean_optional_label(value: str | None) -> str | None:
	return _clean_label(value) if isinstance(value, str) and value else None
