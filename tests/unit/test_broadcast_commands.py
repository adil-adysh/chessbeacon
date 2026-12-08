from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_commands import (
	BroadcastCommandKind,
	parse_broadcast_command,
	resolve_broadcast_round,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_filters import EventSortOrder
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_models import BroadcastRound


def test_commands_reuse_existing_event_and_game_filter_models() -> None:
	events = parse_broadcast_command('events live "world championship"')
	assert events.kind is BroadcastCommandKind.EVENT_FILTER
	assert events.event_filter.text == "world championship"
	assert events.event_filter.status == "live"
	player = parse_broadcast_command("player gukesh color white")
	assert player.kind is BroadcastCommandKind.GAME_FILTER
	assert player.game_filter.player == "gukesh"
	assert player.game_filter.color == "white"
	assert parse_broadcast_command("games white won").game_filter.status == "white_won"
	assert parse_broadcast_command("sort recent").event_filter.sort_order is EventSortOrder.DATE_DESCENDING


def test_commands_parse_navigation_and_validated_url_operations() -> None:
	assert parse_broadcast_command("round latest").value == "latest"
	assert parse_broadcast_command('open "https://lichess.org/broadcast/event/tour0001"').value.startswith("https://")


def test_round_command_resolves_numeric_names_without_lexicographic_sorting() -> None:
	rounds = (
		BroadcastRound("round0001", "Round 2", "round-2", "https://lichess.org/broadcast/event/round-2/round0001", False),
		BroadcastRound("round0010", "Round 10", "round-10", "https://lichess.org/broadcast/event/round-10/round0010", False),
	)
	assert resolve_broadcast_round(rounds, "10") == 1
	assert resolve_broadcast_round(rounds, "round0001") == 0
	assert resolve_broadcast_round(rounds, "latest") == 1
	assert resolve_broadcast_round(rounds, "3") == -1


@pytest.mark.parametrize("value", ("", "player", "games invalid", "player A color red", "open one two"))
def test_commands_reject_ambiguous_or_unsupported_syntax(value: str) -> None:
	with pytest.raises(ValueError):
		parse_broadcast_command(value)
