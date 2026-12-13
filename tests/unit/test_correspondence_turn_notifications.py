"""Correspondence-turn transition tests."""

from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.application.notifications import (
	correspondence_turns_started,
)


def test_first_snapshot_is_only_a_baseline() -> None:
	assert correspondence_turns_started(None, {"g1": True, "g2": False}) == ()


def test_newly_my_turn_is_reported_once() -> None:
	previous = {"g1": False, "g2": True}
	current = {"g1": True, "g2": True}
	assert correspondence_turns_started(previous, current) == ("g1",)
	assert correspondence_turns_started(current, current) == ()


def test_other_players_turn_is_not_reported() -> None:
	assert correspondence_turns_started({"g1": True}, {"g1": False}) == ()


def test_a_discovered_game_already_on_my_turn_is_not_a_transition() -> None:
	assert correspondence_turns_started({"g1": False}, {"g1": False, "g2": True}) == ()


def test_an_empty_baseline_treats_existing_turns_as_discoveries() -> None:
	"""Clearing the list for an account switch must not announce the new account's turns."""
	assert correspondence_turns_started({}, {"g1": True, "g2": True}) == ()
