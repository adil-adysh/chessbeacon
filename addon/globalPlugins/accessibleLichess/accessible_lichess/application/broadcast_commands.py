"""Typed commands for common power-user broadcast browser operations."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from enum import Enum

from .broadcast_filters import EventFilter, EventSortOrder, GameFilter
from .broadcast_models import BroadcastRound


class BroadcastCommandKind(str, Enum):
	EVENT_FILTER = "event_filter"
	GAME_FILTER = "game_filter"
	OPEN_URL = "open_url"
	OPEN_ROUND = "open_round"


@dataclass(frozen=True)
class BroadcastCommand:
	kind: BroadcastCommandKind
	event_filter: EventFilter | None = None
	game_filter: GameFilter | None = None
	value: str = ""


def parse_broadcast_command(value: str) -> BroadcastCommand:
	if not isinstance(value, str) or not value.strip():
		raise ValueError("Enter a broadcast command")
	try:
		parts = shlex.split(value.strip())
	except ValueError as error:
		raise ValueError("Check the quotes in the broadcast command") from error
	command, *arguments = parts
	command = command.casefold()
	if command == "open" and len(arguments) == 1:
		return BroadcastCommand(BroadcastCommandKind.OPEN_URL, value=arguments[0])
	if command == "round" and len(arguments) == 1:
		return BroadcastCommand(BroadcastCommandKind.OPEN_ROUND, value=arguments[0])
	if command == "events":
		status = arguments[0].casefold() if arguments and arguments[0].casefold() in {
			"live", "upcoming", "completed"
		} else None
		text = " ".join(arguments[1:] if status is not None else arguments)
		return BroadcastCommand(
			BroadcastCommandKind.EVENT_FILTER,
			EventFilter(text=text, status=status),
		)
	if command == "player" and arguments:
		color = None
		if len(arguments) >= 3 and arguments[-2].casefold() == "color":
			color = arguments[-1].casefold()
			arguments = arguments[:-2]
			if color not in {"white", "black"}:
				raise ValueError("Player color must be white or black")
		player = " ".join(arguments).strip()
		if not player:
			raise ValueError("Enter a player name")
		return BroadcastCommand(
			BroadcastCommandKind.GAME_FILTER,
			game_filter=GameFilter(player=player, color=color),
		)
	if command == "games":
		status = " ".join(arguments).casefold().replace(" ", "_") or None
		if status not in {None, "unfinished", "white_won", "black_won", "draw"}:
			raise ValueError("Game status must be unfinished, white won, black won or draw")
		return BroadcastCommand(
			BroadcastCommandKind.GAME_FILTER,
			game_filter=GameFilter(status=status),
		)
	if command == "sort" and arguments and arguments[0].casefold() == "recent" and len(arguments) == 1:
		return BroadcastCommand(
			BroadcastCommandKind.EVENT_FILTER,
			EventFilter(sort_order=EventSortOrder.DATE_DESCENDING),
		)
	raise ValueError("Use events, player, games, round, sort recent or open <Lichess URL>")


def resolve_broadcast_round(rounds: tuple[BroadcastRound, ...], value: str) -> int:
	"""Resolve a round command to a list index, accepting IDs, names, slugs and round numbers."""
	if not rounds:
		return -1
	if value.casefold() == "latest":
		return len(rounds) - 1
	match = next((
		index for index, round_item in enumerate(rounds)
		if value.casefold() in {round_item.id.casefold(), round_item.name.casefold(), round_item.slug.casefold()}
	), -1)
	if match >= 0 or not value.isdecimal():
		return match
	return next((
		index for index, round_item in enumerate(rounds)
		if value in re.findall(r"\d+", f"{round_item.name} {round_item.slug}")
	), -1)
