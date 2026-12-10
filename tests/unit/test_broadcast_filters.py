from __future__ import annotations

from datetime import date, timedelta, timezone
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_filters import (
	DateRange,
	EventFilter,
	EventSortOrder,
	GameFilter,
	GameSortOrder,
	RoundFilter,
	RoundSortOrder,
	filter_events,
	filter_games,
	filter_rounds,
)


def test_event_text_filter_matches_unicode_tokens_in_any_order() -> None:
	events = (
		SimpleNamespace(id="a", name="World Chess Championship 2026", description="Open"),
		SimpleNamespace(id="b", name="World Cup", description="Chess"),
	)

	result = filter_events(events, EventFilter(text="championship 2026 WORLD"))

	assert [item.id for item in result] == ["a"]


def test_event_date_range_uses_injected_local_timezone_boundary() -> None:
	event = SimpleNamespace(id="a", name="Event", description=None, dates=(1767223800000,))
	criteria = EventFilter(date_range=DateRange(date(2026, 1, 1), date(2026, 1, 1)))

	assert filter_events((event,), criteria, local_timezone="Asia/Kolkata") == (event,)
	assert filter_events((event,), criteria, local_timezone="+05:30") == (event,)
	assert filter_events((event,), criteria, local_timezone=timezone(timedelta(hours=5, minutes=30))) == (event,)
	assert filter_events((event,), criteria, local_timezone="UTC") == ()


def test_broadcast_filters_use_pytz_without_zoneinfo_and_reject_invalid_timezone() -> None:
	event = SimpleNamespace(id="a", name="Event", description=None, dates=(1767223800000,))
	criteria = EventFilter(date_range=DateRange(date(2026, 1, 1), date(2026, 1, 1)))

	with pytest.raises(ValueError, match="valid time zone"):
		filter_events((event,), criteria, local_timezone="Invalid/Nowhere_Zone")


def test_round_sort_is_natural_and_keeps_unknown_ordered_after_numbered() -> None:
	rounds = tuple(SimpleNamespace(id=str(number), name=f"Round {number}") for number in (10, 2, 1))

	result = filter_rounds(rounds, RoundFilter(sort_order=RoundSortOrder.NATURAL))

	assert [item.name for item in result] == ["Round 1", "Round 2", "Round 10"]


def test_game_filter_matches_either_player_and_color() -> None:
	games = (
		SimpleNamespace(game_id="a", white="\u00c9lodie", black="Opponent", result="1-0"),
		SimpleNamespace(game_id="b", white="Opponent", black="Elodie", result="0-1"),
	)

	result = filter_games(games, GameFilter(player="elodie", color="black"))

	assert [item.game_id for item in result] == ["b"]


def test_event_sort_by_name_is_stable_for_equal_names() -> None:
	events = (
		SimpleNamespace(id="first", name="Same", description=None),
		SimpleNamespace(id="second", name="Same", description=None),
	)

	assert filter_events(events, EventFilter(sort_order=EventSortOrder.NAME)) == events


def test_event_and_round_date_sorts_place_missing_dates_last() -> None:
	events = (
		SimpleNamespace(id="undated", name="No Date", description=None, slug="no-date", dates=()),
		SimpleNamespace(id="older", name="Older", description=None, slug="older-slug", dates=(1_700_000_000_000,)),
		SimpleNamespace(id="newer", name="Newer", description=None, slug="newer", dates=(1_750_000_000_000,)),
	)
	asc_events = filter_events(events, EventFilter(sort_order=EventSortOrder.DATE_ASCENDING))
	desc_events = filter_events(events, EventFilter(sort_order=EventSortOrder.DATE_DESCENDING))
	assert [e.id for e in asc_events] == ["older", "newer", "undated"]
	assert [e.id for e in desc_events] == ["newer", "older", "undated"]
	assert [e.id for e in filter_events(events, EventFilter(text="older-slug"))] == ["older"]

	rounds = (
		SimpleNamespace(id="r3", name="Round 3", slug="r3", starts_at=None),
		SimpleNamespace(id="r2", name="Round 2", slug="r2", starts_at=2000),
		SimpleNamespace(id="r1", name="Round 1", slug="r1", starts_at=1000),
	)
	assert [r.id for r in filter_rounds(rounds, RoundFilter(sort_order=RoundSortOrder.DATE_ASCENDING))] == [
		"r1",
		"r2",
		"r3",
	]
	assert [r.id for r in filter_rounds(rounds, RoundFilter(sort_order=RoundSortOrder.DATE_DESCENDING))] == [
		"r2",
		"r1",
		"r3",
	]


def test_game_sort_groups_unicode_and_ascii_draws_and_tiebreaks_black() -> None:
	games = (
		SimpleNamespace(game_id="u_draw", white="Zed", black="Beta", result="½-½"),
		SimpleNamespace(game_id="w_win", white="Alice", black="Zed", result="1-0"),
		SimpleNamespace(game_id="a_draw", white="Alice", black="Alpha", result="1/2-1/2"),
		SimpleNamespace(game_id="live", white="Bob", black="Cara", result="*"),
	)
	by_player = filter_games(games, GameFilter(sort_order=GameSortOrder.PLAYER))
	assert [g.game_id for g in by_player] == ["a_draw", "w_win", "live", "u_draw"]
	by_result = filter_games(games, GameFilter(sort_order=GameSortOrder.RESULT))
	assert by_result[0].game_id == "live"
	assert {by_result[2].game_id, by_result[3].game_id} == {"u_draw", "a_draw"}
