"""Coroutine composition of the relation and player adapters for social work."""

from __future__ import annotations

from ..application.lichess_platform import RequestPriority
from ..application.social import PlayerHit, PlayerProfile
from .players import AsyncLichessPlayers
from .relations import AsyncLichessRelations, FollowedPlayer, PlayerPresence

__all__ = ["AsyncSocialClient"]


class AsyncSocialClient:
	"""One account-bound social surface over the two adapters."""

	def __init__(self, relations: AsyncLichessRelations, players: AsyncLichessPlayers):
		self._relations = relations
		self._players = players

	async def following(self, *, priority: RequestPriority = RequestPriority.FOREGROUND) -> tuple[FollowedPlayer, ...]:
		return await self._relations.following(priority=priority)

	async def presence(
		self, usernames: tuple[str, ...], *, priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> tuple[PlayerPresence, ...]:
		if not usernames:
			return ()
		return await self._relations.presence(usernames, priority=priority)

	async def search(self, term: str, *, priority: RequestPriority = RequestPriority.FOREGROUND) -> tuple[PlayerHit, ...]:
		return await self._players.search(term, priority=priority)

	async def profile(self, username: str, *, priority: RequestPriority = RequestPriority.FOREGROUND) -> PlayerProfile:
		return await self._players.profile(username, priority=priority)

	async def follow(self, username: str) -> None:
		await self._relations.follow(username)

	async def unfollow(self, username: str) -> None:
		await self._relations.unfollow(username)
