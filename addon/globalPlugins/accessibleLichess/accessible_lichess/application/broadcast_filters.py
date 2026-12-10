"""Pure filters for broadcast events, rounds, and game summaries."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from enum import Enum
from typing import TypeVar

import pytz

_Item = TypeVar("_Item")
_ROUND_NUMBER = re.compile(r"\d+")


@dataclass(frozen=True)
class DateRange:
	start: date | None = None
	end: date | None = None

	def __post_init__(self) -> None:
		if self.start is None and self.end is None:
			raise ValueError("date range must have a start or end")
		if self.start is not None and self.end is not None and self.start > self.end:
			raise ValueError("date range start must not be after its end")


class EventSortOrder(str, Enum):
	LIVE_FIRST = "live_first"
	DATE_ASCENDING = "date_ascending"
	DATE_DESCENDING = "date_descending"
	NAME = "name"


class RoundSortOrder(str, Enum):
	NATURAL = "natural"
	DATE_ASCENDING = "date_ascending"
	DATE_DESCENDING = "date_descending"


class GameSortOrder(str, Enum):
	DEFAULT = "default"
	PLAYER = "player"
	RESULT = "result"


@dataclass(frozen=True)
class EventFilter:
	text: str = ""
	status: str | None = None
	date_range: DateRange | None = None
	sort_order: EventSortOrder = EventSortOrder.LIVE_FIRST


@dataclass(frozen=True)
class RoundFilter:
	text: str = ""
	status: str | None = None
	sort_order: RoundSortOrder = RoundSortOrder.NATURAL


@dataclass(frozen=True)
class GameFilter:
	player: str = ""
	status: str | None = None
	color: str | None = None
	sort_order: GameSortOrder = GameSortOrder.DEFAULT


def filter_events(
	events: tuple[_Item, ...],
	criteria: EventFilter = EventFilter(),
	*,
	local_timezone: tzinfo | str | None = None,
) -> tuple[_Item, ...]:
	if criteria.date_range is not None and local_timezone is None:
		raise ValueError("local_timezone is required when filtering by date")
	timezone_info = _resolve_timezone(local_timezone) if local_timezone is not None else None
	filtered = tuple(
		event
		for event in events
		if _matches_text(
			criteria.text,
			(getattr(event, "name", ""), getattr(event, "description", "") or "", getattr(event, "slug", "")),
		)
		and (criteria.status is None or _event_status(event) == _status(criteria.status))
		and (
			criteria.date_range is None
			or _matches_date_range(getattr(event, "dates", ()), criteria.date_range, timezone_info)
		)
	)
	return _sort_events(filtered, criteria.sort_order)


def filter_rounds(rounds: tuple[_Item, ...], criteria: RoundFilter = RoundFilter()) -> tuple[_Item, ...]:
	filtered = tuple(
		item
		for item in rounds
		if _matches_text(criteria.text, (getattr(item, "name", ""), getattr(item, "slug", "")))
		and (criteria.status is None or _round_status(item) == _status(criteria.status))
	)
	if criteria.sort_order is RoundSortOrder.NATURAL:
		return tuple(sorted(filtered, key=lambda item: _natural_round_key(getattr(item, "name", ""))))
	if criteria.sort_order is RoundSortOrder.DATE_ASCENDING:
		return tuple(
			sorted(
				filtered,
				key=lambda item: (
					getattr(item, "starts_at", None) is None,
					getattr(item, "starts_at", None) or 0,
					_natural_round_key(getattr(item, "name", "")),
				),
			)
		)
	return tuple(
		sorted(
			filtered,
			key=lambda item: (
				getattr(item, "starts_at", None) is None,
				-(getattr(item, "starts_at", None) or 0),
				_natural_round_key(getattr(item, "name", "")),
			),
		)
	)


_GAME_RESULT_ORDER = {
	"unfinished": 0,
	"white_won": 1,
	"black_won": 2,
	"draw": 3,
	"unknown": 4,
}


def filter_games(games: tuple[_Item, ...], criteria: GameFilter = GameFilter()) -> tuple[_Item, ...]:
	player_query = _tokens(criteria.player)
	filtered = tuple(
		game
		for game in games
		if _game_matches_player(game, player_query, criteria.color)
		and (criteria.status is None or _game_status(game) == _status(criteria.status))
	)
	if criteria.sort_order is GameSortOrder.PLAYER:
		return tuple(
			sorted(filtered, key=lambda item: (_fold(getattr(item, "white", "")), _fold(getattr(item, "black", ""))))
		)
	if criteria.sort_order is GameSortOrder.RESULT:
		return tuple(
			sorted(filtered, key=lambda item: _GAME_RESULT_ORDER.get(_game_status(item), 4))
		)
	return filtered


def _event_status(event: object) -> str:
	status = getattr(event, "status", None)
	if status is not None:
		return _status(status)
	statuses = {_round_status(item) for item in getattr(event, "rounds", ())}
	if "live" in statuses:
		return "live"
	if statuses and statuses <= {"completed"}:
		return "completed"
	if "upcoming" in statuses:
		return "upcoming"
	return "unknown"


def _round_status(item: object) -> str:
	status = getattr(item, "status", None)
	if status is not None:
		return _status(status)
	if getattr(item, "ongoing", False):
		return "live"
	if getattr(item, "finished_at", None) is not None:
		return "completed"
	if getattr(item, "starts_at", None) is not None:
		return "upcoming"
	return "unknown"


def _game_status(game: object) -> str:
	status = getattr(game, "status", None)
	if status is not None:
		return _status(status)
	return {
		"1-0": "white_won",
		"0-1": "black_won",
		"1/2-1/2": "draw",
		"½-½": "draw",
		"*": "unfinished",
	}.get(getattr(game, "result", "*"), "unknown")


def _game_matches_player(game: object, tokens: tuple[str, ...], color: str | None) -> bool:
	if color is None:
		return _matches_tokens(tokens, (getattr(game, "white", ""), getattr(game, "black", "")))
	if _status(color) == "white":
		return _matches_tokens(tokens, (getattr(game, "white", ""),))
	if _status(color) == "black":
		return _matches_tokens(tokens, (getattr(game, "black", ""),))
	return False


def _sort_events(events: tuple[_Item, ...], order: EventSortOrder) -> tuple[_Item, ...]:
	if order is EventSortOrder.NAME:
		return tuple(sorted(events, key=lambda event: _fold(getattr(event, "name", ""))))
	if order is EventSortOrder.DATE_ASCENDING:
		return tuple(
			sorted(
				events,
				key=lambda event: (
					not (dates := getattr(event, "dates", ())),
					min(dates, default=0),
				),
			)
		)
	if order is EventSortOrder.DATE_DESCENDING:
		return tuple(
			sorted(
				events,
				key=lambda event: (
					not (dates := getattr(event, "dates", ())),
					-(max(dates, default=0)),
				),
			)
		)
	priority = {"live": 0, "upcoming": 1, "unknown": 2, "completed": 3}
	return tuple(sorted(events, key=lambda event: priority.get(_event_status(event), 2)))


def _matches_date_range(timestamps: tuple[int, ...], date_range: DateRange, timezone_info) -> bool:
	for timestamp in timestamps:
		if isinstance(timestamp, bool) or not isinstance(timestamp, int):
			continue
		utc_dt = datetime.fromtimestamp(timestamp / 1000, tz=UTC)
		local_date = (
			utc_dt.astimezone() if timezone_info is _SYSTEM_LOCAL else utc_dt.astimezone(timezone_info)
		).date()
		if (date_range.start is None or local_date >= date_range.start) and (
			date_range.end is None or local_date <= date_range.end
		):
			return True
	return False


def _matches_text(query: str, values: tuple[str, ...]) -> bool:
	return _matches_tokens(_tokens(query), values)


def _matches_tokens(tokens: tuple[str, ...], values: tuple[str, ...]) -> bool:
	if not tokens:
		return True
	text = " ".join(_fold(value) for value in values)
	return all(token in text for token in tokens)


def _tokens(value: str) -> tuple[str, ...]:
	return tuple(token for token in re.split(r"\s+", _fold(value).strip()) if token)


def _fold(value: str) -> str:
	normalized = unicodedata.normalize("NFKD", str(value)).casefold()
	return "".join(character for character in normalized if not unicodedata.combining(character))


def _status(value: object) -> str:
	return str(getattr(value, "value", value)).casefold()


def _natural_round_key(name: str) -> tuple[int, int | str, str]:
	match = _ROUND_NUMBER.search(name)
	if match is None:
		return (1, _fold(name), _fold(name))
	return (0, int(match.group()), _fold(name))


_FIXED_OFFSET_RE = re.compile(r"^(?:UTC)?([+-])(\d{1,2})(?::?(\d{2}))?$", re.IGNORECASE)
_SYSTEM_LOCAL = object()


def _resolve_timezone(timezone_spec: tzinfo | str) -> tzinfo | object:
	if isinstance(timezone_spec, tzinfo):
		return timezone_spec
	if not isinstance(timezone_spec, str) or not timezone_spec.strip():
		raise ValueError("local_timezone must be a valid time zone name, LOCAL, UTC offset, or tzinfo")
	raw = timezone_spec.strip()
	upper = raw.upper()
	if upper in {"UTC", "Z"}:
		return UTC
	if upper == "LOCAL":
		if datetime.now().astimezone().tzinfo is None:
			raise ValueError("Local system timezone is unavailable")
		return _SYSTEM_LOCAL
	match = _FIXED_OFFSET_RE.fullmatch(raw)
	if match is not None:
		sign = 1 if match.group(1) == "+" else -1
		hours = int(match.group(2))
		minutes = int(match.group(3) or 0)
		if hours > 23 or minutes > 59:
			raise ValueError("local_timezone offset is out of range")
		return timezone(sign * timedelta(hours=hours, minutes=minutes))
	try:
		return pytz.timezone(raw)
	except pytz.UnknownTimeZoneError as error:
		raise ValueError("local_timezone must name a valid time zone") from error
