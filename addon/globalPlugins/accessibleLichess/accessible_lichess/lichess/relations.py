"""Account-bound asynchronous Lichess relations and presence API.

This adapter does not own UI state or cache data. Callers must publish results
only for the account/session generation that initiated the operation.
"""
from __future__ import annotations

from contextlib import aclosing
from dataclasses import dataclass
from urllib.parse import quote, urlencode

from ..application.lichess_platform import RequestPriority
from .async_client import AsyncAuthenticatedLichessClient
from .async_gateway import AsyncLichessApiGateway
from .gateway import RequestIdentity


FOLLOW_READ_SCOPE = "follow:read"
FOLLOW_WRITE_SCOPE = "follow:write"


@dataclass(frozen=True)
class FollowedPlayer:
	id: str
	username: str
	title: str | None = None


@dataclass(frozen=True)
class PlayerPresence:
	id: str
	username: str
	online: bool
	playing: bool
	game_id: str | None = None


def _username(value: str) -> str:
	if not isinstance(value, str) or not value.strip():
		raise ValueError("A username is required")
	value = value.strip()
	if not all(c.isascii() and (c.isalnum() or c in "_-") for c in value):
		raise ValueError("Invalid Lichess username")
	return value


def _player(item: object) -> FollowedPlayer:
	if not isinstance(item, dict):
		raise ValueError("Invalid Lichess player record")
	user_id = _username(item.get("id"))
	name = _username(item.get("username") or item.get("name"))
	title = item.get("title")
	return FollowedPlayer(user_id.lower(), name, title if isinstance(title, str) else None)


class AsyncLichessRelations:
	"""Use the existing gateway and authenticated client; never call from wx handlers."""

	def __init__(self, api: AsyncAuthenticatedLichessClient,
			gateway: AsyncLichessApiGateway, *, account_id: str):
		self._api = api
		self._gateway = gateway
		self._account_id = _username(account_id).lower()

	def _identity(self, method: str, endpoint: str, scope: str, *,
			params: tuple[tuple[str, str], ...] = (),
			accept: str = "application/json") -> RequestIdentity:
		return RequestIdentity(method=method, endpoint=endpoint, params=params,
			accept=accept, account_partition=self._account_id,
			auth_partition=scope, semantics="read" if method == "GET" else "mutation")

	async def following(self, *, priority: RequestPriority = RequestPriority.FOREGROUND
			) -> tuple[FollowedPlayer, ...]:
		path = "/api/rel/following"

		async def collect():
			players = {}
			async with aclosing(self._api.iter_ndjson(path)) as records:
				async for item in records:
					player = _player(item)
					players[player.id] = player
			return tuple(players.values())

		return await self._gateway.execute(
			self._identity("GET", path, FOLLOW_READ_SCOPE, accept="application/x-ndjson"),
			collect, priority=priority)

	async def search(self, term: str) -> tuple[str, ...]:
		term = _username(term)
		if len(term) < 4:
			raise ValueError("Enter at least four characters to search")
		endpoint = "/api/player/autocomplete"
		params = (("term", term), ("names", "true"))
		data = await self._gateway.execute(
			self._identity("GET", endpoint, "account", params=params),
			lambda: self._api.get_json(endpoint + "?" + urlencode(params)))
		if not isinstance(data, list):
			raise ValueError("Invalid Lichess username search response")
		return tuple(dict.fromkeys(_username(name) for name in data))

	async def presence(self, usernames: tuple[str, ...], *,
			priority: RequestPriority = RequestPriority.FOREGROUND) -> tuple[PlayerPresence, ...]:
		ids = tuple(dict.fromkeys(_username(name).lower() for name in usernames))
		results = []
		endpoint = "/api/users/status"
		for start in range(0, len(ids), 100):
			batch = ids[start:start + 100]
			params = (("ids", ",".join(batch)), ("withGameIds", "true"))
			data = await self._gateway.execute(
				self._identity("GET", endpoint, "account", params=params),
				lambda: self._api.get_json(endpoint + "?" + urlencode(params)),
				priority=priority)
			if not isinstance(data, list):
				raise ValueError("Invalid Lichess presence response")
			for item in data:
				player = _player(item)
				if player.id not in batch:
					raise ValueError("Unexpected Lichess presence user")
				game = item.get("playingId")
				results.append(PlayerPresence(
					player.id, player.username, item.get("online") is True,
					item.get("playing") is True,
					game if isinstance(game, str) and game else None))
		return tuple(results)

	async def follow(self, username: str) -> None:
		await self._change("follow", username)

	async def unfollow(self, username: str) -> None:
		await self._change("unfollow", username)

	async def _change(self, action: str, username: str) -> None:
		target = _username(username).lower()
		if target == self._account_id:
			raise ValueError("You cannot follow or unfollow yourself")
		path = "/api/rel/" + action + "/" + quote(target, safe="")
		await self._gateway.execute(
			self._identity("POST", path, FOLLOW_WRITE_SCOPE),
			lambda: self._api.post(path), deduplicable=False)
