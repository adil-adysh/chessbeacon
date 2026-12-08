from __future__ import annotations

import json

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_preferences import (
	BroadcastPreferences,
	RecentlyWatchedBroadcast,
)


def _item(game_id: str) -> RecentlyWatchedBroadcast:
	return RecentlyWatchedBroadcast(
		"tour0001", "Event", "event-slug", "round001", "Round 1", game_id, "White vs Black", 0
	)


def test_recent_broadcasts_are_bounded_most_recent_first_and_deduplicated() -> None:
	storage: dict[str, object] = {}
	now = [100]
	prefs = BroadcastPreferences(storage, max_recent=2, clock_ms=lambda: now[0])
	prefs.record(_item("game0001"))
	now[0] += 1
	prefs.record(_item("game0002"))
	now[0] += 1
	prefs.record(_item("game0001"))

	items = prefs.recently_watched()
	assert [item.game_id for item in items] == ["game0001", "game0002"]
	assert items[0].last_opened_ms == 102
	assert "pgn" not in json.dumps(storage).casefold()


def test_recent_broadcasts_skip_malformed_records_and_clear_storage() -> None:
	storage = {"recentlyWatched": json.dumps([{"gameId": "x"}, {"unexpected": "secret"}])}
	prefs = BroadcastPreferences(storage)
	assert prefs.recently_watched() == ()
	prefs.record(_item("game0001"))
	prefs.clear()
	assert prefs.recently_watched() == ()


def test_record_rejects_invalid_game_identity() -> None:
	prefs = BroadcastPreferences({})
	with pytest.raises(ValueError):
		prefs.record(_item(""))
