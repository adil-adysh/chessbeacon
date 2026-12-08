from __future__ import annotations

import builtins
from datetime import date
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_filters import (
	DateRange,
	EventFilter,
	EventSortOrder,
	GameFilter,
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
	assert filter_events((event,), criteria, local_timezone="UTC") == ()


def test_broadcast_filters_import_without_zoneinfo_and_fail_only_for_named_date_filter(monkeypatch) -> None:
	event = SimpleNamespace(id="a", name="Event", description=None, dates=(1767223800000,))
	criteria = EventFilter(date_range=DateRange(date(2026, 1, 1), date(2026, 1, 1)))
	original_import = builtins.__import__

	def import_without_zoneinfo(name, *args, **kwargs):
		if name == "zoneinfo":
			raise ModuleNotFoundError("No module named 'zoneinfo'")
		return original_import(name, *args, **kwargs)

	monkeypatch.setattr(builtins, "__import__", import_without_zoneinfo)
	with pytest.raises(ValueError, match="unavailable in this Python runtime"):
		filter_events((event,), criteria, local_timezone="Asia/Kolkata")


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
