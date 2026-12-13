"""Player search, public profiles and batch lookups against the documented API.

``/api/player/autocomplete?object=true`` returns usernames with their title and
online flag, so a search result needs no profile request. Full profiles use
``/api/user/{username}`` and the batch form uses ``POST /api/users``.
"""

from __future__ import annotations

from collections.abc import Iterable
from urllib.parse import quote, urlencode

from ..application.lichess_platform import RequestPriority
from ..application.social import PerfRating, PlayerHit, PlayerProfile
from .async_gateway import AsyncLichessApiGateway
from .gateway import LichessApiGateway, RequestIdentity
from .usernames import normalise_username, username_key

SEARCH_MIN_LENGTH = 4
PROFILE_BATCH_LIMIT = 300

_PERF_ORDER = (
	"ultraBullet", "bullet", "blitz", "rapid", "classical", "correspondence",
	"chess960", "crazyhouse", "antichess", "atomic", "horde", "kingOfTheHill",
	"racingKings", "threeCheck",
)


def parse_player_hits(data: object) -> tuple[PlayerHit, ...]:
	"""Parse an ``object=true`` autocomplete response."""
	if not isinstance(data, dict) or not isinstance(data.get("result"), list):
		raise ValueError("Lichess autocomplete response must contain a result array")
	hits: dict[str, PlayerHit] = {}
	for item in data["result"]:
		if not isinstance(item, dict):
			raise ValueError("Lichess autocomplete entry must be an object")
		identifier = item.get("id")
		name = item.get("name") or item.get("username")
		if not isinstance(identifier, str) or not isinstance(name, str):
			raise ValueError("Lichess autocomplete entry is missing id or name")
		key = username_key(identifier)
		title = item.get("title")
		online = item.get("online")
		hits[key] = PlayerHit(
			key,
			normalise_username(name),
			title if isinstance(title, str) and title else None,
			online if isinstance(online, bool) else None,
		)
	return tuple(hits.values())


def parse_player_profile(data: object) -> PlayerProfile:
	"""Parse ``/api/user/{username}`` or one entry of ``POST /api/users``."""
	if not isinstance(data, dict):
		raise ValueError("Lichess player response must be an object")
	identifier = data.get("id")
	name = data.get("username") or data.get("name")
	if not isinstance(identifier, str) or not isinstance(name, str):
		raise ValueError("Lichess player response is missing id or username")
	key = username_key(identifier)
	title = data.get("title")
	online = data.get("online")
	playing = data.get("playing")
	profile = data.get("profile")
	profile = profile if isinstance(profile, dict) else {}
	bio = profile.get("bio")
	country = profile.get("country")
	count = data.get("count")
	ratings = _parse_ratings(data.get("perfs"))
	url = data.get("url")
	return PlayerProfile(
		key,
		normalise_username(name),
		title if isinstance(title, str) and title else None,
		online if isinstance(online, bool) else None,
		playing if isinstance(playing, bool) else None,
		data.get("patron") is True,
		bio.strip() if isinstance(bio, str) and bio.strip() else None,
		country if isinstance(country, str) and len(country) == 2 else None,
		_ms(data.get("createdAt")),
		_ms(data.get("seenAt")),
		count.get("all") if isinstance(count, dict) and type(count.get("all")) is int else None,
		ratings,
		url if isinstance(url, str) and url.startswith("https://lichess.org/") else f"https://lichess.org/@/{quote(name, safe='')}",
	)


def _parse_ratings(value: object) -> tuple[PerfRating, ...]:
	if not isinstance(value, dict):
		return ()
	ratings: list[PerfRating] = []
	for key in _PERF_ORDER:
		entry = value.get(key)
		if not isinstance(entry, dict):
			continue
		rating = entry.get("rating")
		if type(rating) is not int or not 0 <= rating <= 4000:
			continue
		games = entry.get("games")
		ratings.append(PerfRating(
			key,
			rating,
			entry.get("provisional") is True,
			games if type(games) is int and games >= 0 else None,
		))
	return tuple(ratings)


def _ms(value: object) -> int | None:
	return value if type(value) is int and value > 0 else None


def _search_path(term: str) -> str:
	term = term.strip()
	if len(term) < SEARCH_MIN_LENGTH:
		raise ValueError(f"Enter at least {SEARCH_MIN_LENGTH} characters to search")
	params = (("term", term), ("object", "true"))
	return "/api/player/autocomplete?" + urlencode(params)


def _profile_path(username: str) -> str:
	return "/api/user/" + quote(normalise_username(username), safe="")


def _batch_ids(usernames: Iterable[str]) -> tuple[str, ...]:
	ids = tuple(dict.fromkeys(username_key(name) for name in usernames))
	if not ids:
		raise ValueError("At least one username is required")
	if len(ids) > PROFILE_BATCH_LIMIT:
		raise ValueError(f"At most {PROFILE_BATCH_LIMIT} players can be requested at once")
	return ids


def _batch_path() -> str:
	return "/api/users?profile=true"


def _identity(path: str, *, method: str, account_id: str | None, params: tuple[tuple[str, str], ...] = ()) -> RequestIdentity:
	return RequestIdentity(
		method=method,
		endpoint=path.split("?", 1)[0],
		params=params,
		account_partition=account_id or "public",
		auth_partition="account",
		semantics="read",
	)


def _parse_batch(data: object) -> tuple[PlayerProfile, ...]:
	if not isinstance(data, list):
		raise ValueError("Lichess batch player response must be an array")
	return tuple(parse_player_profile(item) for item in data)


class LichessPlayers:
	"""Threaded player adapter; call from a worker, never from a wx handler."""

	def __init__(self, api, *, gateway: LichessApiGateway | None = None, account_id: str | None = None):
		self._api = api
		self._gateway = gateway
		self._account_id = account_id

	def search(self, term: str, *, priority: RequestPriority = RequestPriority.FOREGROUND) -> tuple[PlayerHit, ...]:
		path = _search_path(term)
		identity = _identity(
			path,
			method="GET",
			account_id=self._account_id,
			params=(("term", term.strip()), ("object", "true")),
		)
		if self._gateway is None:
			return parse_player_hits(self._api.get_json(path))
		data = self._gateway.execute(identity, lambda: self._api.get_json(path), priority=priority)
		return parse_player_hits(data)

	def profile(self, username: str, *, priority: RequestPriority = RequestPriority.FOREGROUND) -> PlayerProfile:
		path = _profile_path(username)
		identity = _identity(path, method="GET", account_id=self._account_id)
		if self._gateway is None:
			return parse_player_profile(self._api.get_json(path))
		data = self._gateway.execute(identity, lambda: self._api.get_json(path), priority=priority)
		return parse_player_profile(data)

	def profiles(self, usernames: Iterable[str], *, priority: RequestPriority = RequestPriority.FOREGROUND) -> tuple[PlayerProfile, ...]:
		ids = _batch_ids(usernames)
		path = _batch_path()
		identity = _identity(path, method="POST", account_id=self._account_id)
		body = ",".join(ids)
		if self._gateway is None:
			return _parse_batch(self._api.post_text(path, body))
		data = self._gateway.execute(
			identity,
			lambda: self._api.post_text(path, body),
			priority=priority,
			deduplicable=False,
		)
		return _parse_batch(data)


class AsyncLichessPlayers:
	"""Coroutine player adapter for repository and search refreshes."""

	def __init__(self, api, *, gateway: AsyncLichessApiGateway | None = None, account_id: str | None = None):
		self._api = api
		self._gateway = gateway
		self._account_id = account_id

	async def search(self, term: str, *, priority: RequestPriority = RequestPriority.FOREGROUND) -> tuple[PlayerHit, ...]:
		path = _search_path(term)
		identity = _identity(
			path,
			method="GET",
			account_id=self._account_id,
			params=(("term", term.strip()), ("object", "true")),
		)
		if self._gateway is None:
			return parse_player_hits(await self._api.get_json(path))
		data = await self._gateway.execute(identity, lambda: self._api.get_json(path), priority=priority)
		return parse_player_hits(data)

	async def profile(self, username: str, *, priority: RequestPriority = RequestPriority.FOREGROUND) -> PlayerProfile:
		path = _profile_path(username)
		identity = _identity(path, method="GET", account_id=self._account_id)
		if self._gateway is None:
			return parse_player_profile(await self._api.get_json(path))
		data = await self._gateway.execute(identity, lambda: self._api.get_json(path), priority=priority)
		return parse_player_profile(data)

	async def profiles(self, usernames: Iterable[str], *, priority: RequestPriority = RequestPriority.FOREGROUND) -> tuple[PlayerProfile, ...]:
		ids = _batch_ids(usernames)
		path = _batch_path()
		identity = _identity(path, method="POST", account_id=self._account_id)
		body = ",".join(ids)
		if self._gateway is None:
			return _parse_batch(await self._api.post_text(path, body))
		data = await self._gateway.execute(
			identity,
			lambda: self._api.post_text(path, body),
			priority=priority,
			deduplicable=False,
		)
		return _parse_batch(data)
