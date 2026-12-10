from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import Any
from urllib.parse import quote, urlencode

from ..application.lichess_platform import RequestPriority
from .async_gateway import AsyncLichessApiGateway
from .cache import LichessDataCache
from .gateway import LichessApiGateway, RequestIdentity

_REALTIME_LIMITS = {0, 15, 30, 45, 60, 90}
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


@dataclass(frozen=True)
class ChallengeLists:
	incoming: tuple[ChallengeSummary, ...]
	outgoing: tuple[ChallengeSummary, ...]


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
		result.append(ChallengeSummary(item["id"], name, status, item.get("rated") is True))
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
