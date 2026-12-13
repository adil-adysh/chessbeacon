from __future__ import annotations

import json
from dataclasses import dataclass
from time import monotonic
from typing import Any
from urllib.parse import quote, urlencode

from ..application.lichess_platform import RequestPriority
from .async_gateway import AsyncLichessApiGateway
from .cache import LichessDataCache
from .gateway import LichessApiGateway, RequestIdentity


def perf_type_for_time_control(minutes: int, increment_seconds: int) -> str:
	"""Return Lichess's standard perf bucket for a clock using its 40-move estimate."""
	if type(minutes) is not int or minutes < 1:
		raise ValueError("minutes must be a positive integer")
	if type(increment_seconds) is not int or increment_seconds < 0:
		raise ValueError("increment must be a non-negative integer")
	estimated_seconds = minutes * 60 + increment_seconds * 40
	if estimated_seconds <= 179:
		return "bullet"
	if estimated_seconds <= 479:
		return "blitz"
	if estimated_seconds <= 1499:
		return "rapid"
	return "classical"


def default_opponent_rating_range(
	perf_ratings: tuple[tuple[str, int], ...], minutes: int, increment_seconds: int,
) -> tuple[int, int] | None:
	"""Use the user's current rating for the selected clock, with a bounded 100 point margin."""
	perf_type = perf_type_for_time_control(minutes, increment_seconds)
	rating = dict(perf_ratings).get(perf_type)
	if type(rating) is not int or not 0 <= rating <= 4000:
		return None
	return max(0, rating - 100), min(4000, rating + 100)

_REALTIME_LIMITS = {0, 15, 30, 45, 60, 90}
_CORRESPONDENCE_DAYS = {1, 2, 3, 5, 7, 10, 14}
_DECLINE_REASONS = {
	"generic",
	"later",
	"tooFast",
	"tooSlow",
	"timeControl",
	"rated",
	"casual",
	"standard",
	"variant",
	"noBot",
	"onlyBot",
}


@dataclass(frozen=True)
class ChallengeSummary:
	id: str
	opponent: str
	status: str
	rated: bool
	variant: str = "standard"
	initial_seconds: int | None = None
	increment_seconds: int | None = None
	opponent_rating: int | None = None
	time_control_type: str = "unknown"
	speed: str | None = None
	days_per_turn: int | None = None
	opponent_title: str | None = None
	color: str | None = None
	created_at_ms: int | None = None


@dataclass(frozen=True)
class ChallengeLists:
	incoming: tuple[ChallengeSummary, ...]
	outgoing: tuple[ChallengeSummary, ...]


@dataclass(frozen=True)
class OpenChallenge:
	"""A shareable open challenge created by this account."""

	id: str
	url: str
	white_url: str
	black_url: str


def validate_challenge_id(value: object) -> str:
	"""Return an 8-character Lichess challenge id or raise ``ValueError``."""
	if not isinstance(value, str) or len(value) != 8 or not value.isascii() or not value.isalnum():
		raise ValueError("Lichess returned an invalid challenge id")
	return value


def parse_open_challenge(data: object) -> OpenChallenge:
	if not isinstance(data, dict):
		raise ValueError("Lichess open challenge response must be an object")
	identifier = validate_challenge_id(data.get("id"))
	url = data.get("url")
	white = data.get("urlWhite")
	black = data.get("urlBlack")
	if not all(isinstance(value, str) and value.startswith("https://lichess.org/") for value in (url, white, black)):
		raise ValueError("Lichess open challenge response is missing its shareable URLs")
	return OpenChallenge(identifier, url, white, black)


def _challenge_id(data: object) -> str:
	if not isinstance(data, dict):
		raise ValueError("Lichess challenge response must be an object")
	return validate_challenge_id(data.get("id"))


def parse_challenge_lists(data: object) -> ChallengeLists:
	"""Parse a ``/api/challenge`` response into incoming and outgoing summaries.

	Shared by the thread and coroutine clients so the wire format is interpreted
	in exactly one place.
	"""
	if not isinstance(data, dict):
		raise ValueError("Lichess challenge list response must be an object")
	return ChallengeLists(
		_parse_challenge_list(data.get("in"), "challenger"),
		_parse_challenge_list(data.get("out"), "destUser"),
	)


def _parse_challenge_list(value: object, opponent_key: str) -> tuple[ChallengeSummary, ...]:
	if not isinstance(value, list):
		raise ValueError("Lichess challenge list is missing an expected array")
	result = []
	for item in value:
		if not isinstance(item, dict) or not isinstance(item.get("id"), str):
			raise ValueError("Lichess challenge entry is missing a valid id")
		person = item.get(opponent_key)
		if not isinstance(person, dict):
			person = {}
		name = person.get("name") or person.get("id") or "Unknown player"
		status = item.get("status", "unknown")
		if not isinstance(name, str) or not isinstance(status, str):
			raise ValueError("Lichess challenge entry contains invalid player or status data")
		variant_data = item.get("variant")
		variant = variant_data.get("key", "unknown") if isinstance(variant_data, dict) else "unknown"
		clock = item.get("timeControl")
		limit = clock.get("limit") if isinstance(clock, dict) and clock.get("type") == "clock" else None
		increment = clock.get("increment") if isinstance(clock, dict) and clock.get("type") == "clock" else None
		rating = person.get("rating")
		time_control_type = clock.get("type", "unknown") if isinstance(clock, dict) else "unknown"
		days = clock.get("daysPerTurn") if time_control_type == "correspondence" else None
		speed = item.get("speed")
		title = person.get("title")
		color = item.get("color")
		created_at = item.get("createdAt")
		result.append(ChallengeSummary(
			item["id"], name, status, item.get("rated") is True, variant,
			limit if isinstance(limit, int) and not isinstance(limit, bool) else None,
			increment if isinstance(increment, int) and not isinstance(increment, bool) else None,
			rating if isinstance(rating, int) and not isinstance(rating, bool) else None,
			time_control_type if isinstance(time_control_type, str) else "unknown",
			speed if isinstance(speed, str) else None,
			days if type(days) is int and days > 0 else None,
			title if isinstance(title, str) and title else None,
			color if color in {"white", "black", "random"} else None,
			created_at if type(created_at) is int and created_at > 0 else None,
		))
	return tuple(result)


class LichessChallenges:
	"""Board API challenge operations. Call from a worker, not NVDA UI callbacks."""

	def __init__(
		self,
		api,
		*,
		clock=monotonic,
		cache_ttl_seconds: float = 15,
		cache: LichessDataCache | None = None,
		account_id: str | None = None,
		gateway: LichessApiGateway | None = None,
	):
		self._api = api
		self._cache = cache or LichessDataCache(capacity=1, clock=clock)
		self._cache_ttl_seconds = cache_ttl_seconds
		self._account_id = account_id
		self._gateway = gateway
		self._cache_key = (
			("account", account_id, "challenges") if account_id else ("account", "challenges")
		)

	def list_challenges(self, *, force_refresh: bool = False) -> ChallengeLists:
		cached = self._cache.get_fresh(self._cache_key)
		if cached is not None and not force_refresh:
			return cached.value
		generation = self._cache.begin_refresh(self._cache_key)
		if self._gateway is not None:
			data: Any = self._gateway.execute(
				RequestIdentity(
					method="GET",
					endpoint="/api/challenge",
					account_partition=self._account_id or "account",
					auth_partition="challenge:read",
					semantics="read",
				),
				lambda: self._api.get_json("/api/challenge"),
				priority=RequestPriority.FOREGROUND,
			)
		else:
			data = self._api.get_json("/api/challenge")
		result = parse_challenge_lists(data)
		self._cache.put_if_current(self._cache_key, generation, result, self._cache_ttl_seconds)
		return result

	def invalidate_cache(self) -> None:
		self._cache.invalidate(self._cache_key)

	def create(
		self,
		username: str,
		*,
		rated: bool,
		initial_seconds: int,
		increment_seconds: int,
		color: str = "random",
	):
		if not username or not username.strip():
			raise ValueError("username must not be empty")
		if not isinstance(rated, bool):
			raise ValueError("rated must be a boolean")
		if not self._valid_initial_time(initial_seconds):
			raise ValueError("unsupported real-time time control")
		if not isinstance(increment_seconds, int) or isinstance(increment_seconds, bool) or not 0 <= increment_seconds <= 60:
			raise ValueError("increment must be an integer from 0 to 60 seconds")
		if color not in {"white", "black", "random"}:
			raise ValueError("color must be white, black, or random")
		path = f"/api/challenge/{quote(username.strip(), safe='')}"
		try:
			return self._api.open_stream(
				path,
				method="POST",
				form={
					"rated": str(rated).lower(),
					"clock.limit": str(initial_seconds),
					"clock.increment": str(increment_seconds),
					"color": color,
					"variant": "standard",
					"keepAliveStream": "true",
				},
			)
		finally:
			self.invalidate_cache()

	def create_correspondence(
		self,
		username: str,
		*,
		days: int,
		rated: bool,
		color: str = "random",
	) -> str:
		"""Send a correspondence challenge; the response is a single JSON object."""
		if not isinstance(username, str) or not username.strip():
			raise ValueError("username must not be empty")
		if days not in _CORRESPONDENCE_DAYS:
			raise ValueError("days must be one of 1, 2, 3, 5, 7, 10, or 14")
		if not isinstance(rated, bool):
			raise ValueError("rated must be a boolean")
		if color not in {"white", "black", "random"}:
			raise ValueError("color must be white, black, or random")
		path = f"/api/challenge/{quote(username.strip(), safe='')}"
		try:
			data = json.loads(self._api.post_form(path, {
				"days": str(days),
				"rated": str(rated).lower(),
				"color": color,
				"variant": "standard",
			}))
			return _challenge_id(data)
		finally:
			self.invalidate_cache()

	def seek(
		self,
		*,
		minutes: int,
		increment_seconds: int,
		rated: bool,
		color: str = "random",
		rating_range: tuple[int, int] | None = None,
	):
		"""Open a standard real-time public seek; the returned stream owns its lifetime."""
		if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= 180:
			raise ValueError("minutes must be from 1 to 180")
		if not isinstance(increment_seconds, int) or isinstance(increment_seconds, bool) or not 0 <= increment_seconds <= 180:
			raise ValueError("increment must be from 0 to 180 seconds")
		if 60 * minutes + 40 * increment_seconds < 480:
			raise ValueError("Public Board matchmaking requires a rapid or classical clock. Try 10 minutes.")
		if not isinstance(rated, bool):
			raise ValueError("rated must be a boolean")
		if color not in {"random", "white", "black"}:
			raise ValueError("color must be random, white, or black")
		form = {
			"time": str(minutes),
			"increment": str(increment_seconds),
			"rated": str(rated).lower(),
			"variant": "standard",
		}
		if color != "random":
			form["color"] = color
		if rating_range is not None:
			if (
				not isinstance(rating_range, tuple) or len(rating_range) != 2
				or any(not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 4000 for value in rating_range)
				or rating_range[0] > rating_range[1]
			):
				raise ValueError("rating range must be an ordered pair from 0 to 4000")
			form["ratingRange"] = f"{rating_range[0]}-{rating_range[1]}"
		return self._api.open_stream("/api/board/seek", method="POST", form=form, read_timeout=30.0)

	def seek_correspondence(self, *, days: int, rated: bool, color: str = "random") -> str:
		"""Create a correspondence seek; Lichess returns a seek id, not a stream."""
		if days not in _CORRESPONDENCE_DAYS:
			raise ValueError("days must be one of 1, 2, 3, 5, 7, 10, or 14")
		if not isinstance(rated, bool):
			raise ValueError("rated must be a boolean")
		if color not in {"random", "white", "black"}:
			raise ValueError("color must be random, white, or black")
		form = {
			"days": str(days),
			"rated": str(rated).lower(),
			"variant": "standard",
		}
		if color != "random":
			form["color"] = color
		return _challenge_id(json.loads(self._api.post_form("/api/board/seek", form)))

	def create_open(
		self,
		*,
		rated: bool,
		initial_seconds: int | None = None,
		increment_seconds: int | None = None,
		days: int | None = None,
		name: str | None = None,
	) -> OpenChallenge:
		"""Create a shareable open challenge, real-time or correspondence."""
		if not isinstance(rated, bool):
			raise ValueError("rated must be a boolean")
		form: dict[str, str] = {"rated": str(rated).lower(), "variant": "standard"}
		if days is not None:
			if initial_seconds is not None or increment_seconds is not None:
				raise ValueError("a correspondence challenge cannot also set a clock")
			if days not in _CORRESPONDENCE_DAYS:
				raise ValueError("days must be one of 1, 2, 3, 5, 7, 10, or 14")
			form["days"] = str(days)
		else:
			if initial_seconds is None or increment_seconds is None:
				raise ValueError("a real-time challenge needs a clock and increment")
			if not self._valid_initial_time(initial_seconds):
				raise ValueError("unsupported real-time time control")
			if not isinstance(increment_seconds, int) or isinstance(increment_seconds, bool) or not 0 <= increment_seconds <= 60:
				raise ValueError("increment must be an integer from 0 to 60 seconds")
			form["clock.limit"] = str(initial_seconds)
			form["clock.increment"] = str(increment_seconds)
		if name is not None:
			if not isinstance(name, str) or not name.strip() or len(name) > 60:
				raise ValueError("name must be a short non-empty label")
			form["name"] = name.strip()
		data = json.loads(self._api.post_form("/api/challenge/open", form))
		return parse_open_challenge(data)

	def create_ai(
		self,
		*,
		level: int,
		initial_seconds: int | None = None,
		increment_seconds: int | None = None,
		days: int | None = None,
		color: str = "random",
	) -> str:
		"""Start a Lichess computer game and return its game id."""
		if not isinstance(level, int) or isinstance(level, bool) or not 1 <= level <= 8:
			raise ValueError("level must be from 1 to 8")
		if color not in {"random", "white", "black"}:
			raise ValueError("color must be random, white, or black")
		form: dict[str, str] = {"level": str(level), "variant": "standard", "color": color}
		if days is not None:
			if initial_seconds is not None or increment_seconds is not None:
				raise ValueError("a correspondence game cannot also set a clock")
			if days not in _CORRESPONDENCE_DAYS:
				raise ValueError("days must be one of 1, 2, 3, 5, 7, 10, or 14")
			form["days"] = str(days)
		else:
			if initial_seconds is None or increment_seconds is None:
				raise ValueError("a real-time game needs a clock and increment")
			if not self._valid_initial_time(initial_seconds):
				raise ValueError("unsupported real-time time control")
			if not isinstance(increment_seconds, int) or isinstance(increment_seconds, bool) or not 0 <= increment_seconds <= 60:
				raise ValueError("increment must be an integer from 0 to 60 seconds")
			form["clock.limit"] = str(initial_seconds)
			form["clock.increment"] = str(increment_seconds)
		data = json.loads(self._api.post_form("/api/challenge/ai", form))
		return _challenge_id(data)

	def accept(self, challenge_id: str, color: str | None = None) -> None:
		path = self._challenge_path(challenge_id, "accept")
		if color is not None:
			if color not in {"white", "black"}:
				raise ValueError("color must be white or black")
			path += "?" + urlencode({"color": color})
		try:
			self._api.post(path)
		finally:
			self.invalidate_cache()

	def decline(self, challenge_id: str, *, reason: str = "generic") -> None:
		if reason not in _DECLINE_REASONS:
			raise ValueError("unsupported challenge decline reason")
		try:
			self._api.post_form(self._challenge_path(challenge_id, "decline"), {"reason": reason})
		finally:
			self.invalidate_cache()

	def cancel(self, challenge_id: str) -> None:
		try:
			self._api.post(self._challenge_path(challenge_id, "cancel"))
		finally:
			self.invalidate_cache()

	@staticmethod
	def _valid_initial_time(seconds: int) -> bool:
		return (
			isinstance(seconds, int)
			and not isinstance(seconds, bool)
			and seconds in _REALTIME_LIMITS
			or isinstance(seconds, int)
			and not isinstance(seconds, bool)
			and 120 <= seconds <= 10800
			and seconds % 60 == 0
		)

	@staticmethod
	def _challenge_path(challenge_id: str, action: str) -> str:
		if not challenge_id:
			raise ValueError("challenge_id must not be empty")
		return f"/api/challenge/{quote(challenge_id, safe='')}/{action}"


class AsyncLichessChallenges:
	"""Coroutine challenge reads for the repository refresh path.

	Only the list read has a coroutine caller today: the challenge dialog still
	creates, accepts, declines and cancels on worker threads, so those mutations
	stay in ``LichessChallenges`` rather than being duplicated here before their
	dialog call sites become coroutines.
	"""

	def __init__(
		self,
		api,
		*,
		clock=monotonic,
		cache_ttl_seconds: float = 15,
		cache: LichessDataCache | None = None,
		account_id: str | None = None,
		gateway: AsyncLichessApiGateway | None = None,
	):
		self._api = api
		self._cache = cache or LichessDataCache(capacity=1, clock=clock)
		self._cache_ttl_seconds = cache_ttl_seconds
		self._account_id = account_id
		self._gateway = gateway
		self._cache_key = (
			("account", account_id, "challenges") if account_id else ("account", "challenges")
		)

	async def list_challenges(self, *, force_refresh: bool = False) -> ChallengeLists:
		cached = self._cache.get_fresh(self._cache_key)
		if cached is not None and not force_refresh:
			return cached.value
		generation = self._cache.begin_refresh(self._cache_key)
		if self._gateway is not None:
			data: Any = await self._gateway.execute(
				RequestIdentity(
					method="GET",
					endpoint="/api/challenge",
					account_partition=self._account_id or "account",
					auth_partition="challenge:read",
					semantics="read",
				),
				lambda: self._api.get_json("/api/challenge"),
				priority=RequestPriority.FOREGROUND,
			)
		else:
			data = await self._api.get_json("/api/challenge")
		result = parse_challenge_lists(data)
		self._cache.put_if_current(self._cache_key, generation, result, self._cache_ttl_seconds)
		return result

	def invalidate_cache(self) -> None:
		self._cache.invalidate(self._cache_key)
