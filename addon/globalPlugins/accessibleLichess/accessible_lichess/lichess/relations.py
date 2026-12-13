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
from .usernames import normalise_username, username_key

FOLLOW_READ_SCOPE = "follow:read"
FOLLOW_WRITE_SCOPE = "follow:write"
PRESENCE_BATCH_LIMIT = 100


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


def _player(item: object) -> FollowedPlayer:
	if not isinstance(item, dict):
		raise ValueError("Invalid Lichess player record")
	user_id = username_key(item.get("id"))
	name = normalise_username(item.get("username") or item.get("name"))
	title = item.get("title")
	return FollowedPlayer(user_id, name, title if isinstance(title, str) and title else None)


class AsyncLichessRelations:
	"""Use the existing gateway and authenticated client; never call from wx handlers."""

	def __init__(self, api: AsyncAuthenticatedLichessClient,
			gateway: AsyncLichessApiGateway, *, account_id: str):
		self._api = api
		self._gateway = gateway
		self._account_id = username_key(account_id)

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

	async def presence(self, usernames: tuple[str, ...], *,
			priority: RequestPriority = RequestPriority.FOREGROUND) -> tuple[PlayerPresence, ...]:
		ids = tuple(dict.fromkeys(username_key(name) for name in usernames))
		results = []
		endpoint = "/api/users/status"
		for start in range(0, len(ids), PRESENCE_BATCH_LIMIT):
			batch = ids[start:start + PRESENCE_BATCH_LIMIT]
			params = (("ids", ",".join(batch)), ("withGameIds", "true"))
			path = endpoint + "?" + urlencode(params)
			data = await self._gateway.execute(
				self._identity("GET", endpoint, "account", params=params),
				lambda path=path: self._api.get_json(path),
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
		target = username_key(username)
		if target == self._account_id:
			raise ValueError("You cannot follow or unfollow yourself")
		path = "/api/rel/" + action + "/" + quote(target, safe="")
		await self._gateway.execute(
			self._identity("POST", path, FOLLOW_WRITE_SCOPE),
			lambda: self._api.post(path), deduplicable=False)
