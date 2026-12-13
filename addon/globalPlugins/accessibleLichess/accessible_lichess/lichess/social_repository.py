"""Account-scoped following, presence, search and profile repository.

The repository owns network scheduling and the persistent following list; the
application controller owns the UI projection. Social reads are deliberately
separate from the active-game repositories so a slow following refresh can never
delay a move or a game stream.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from dataclasses import replace
from time import monotonic
from typing import Protocol

from ..application.lichess_platform import RequestPriority, SynchronizationState
from ..application.runtime import ApplicationRuntime
from ..application.social import (
	FOLLOW_READ_SCOPE,
	FOLLOW_WRITE_SCOPE,
	ProfileOutcome,
	SearchOutcome,
	SocialData,
	SocialPlayer,
	merge_presence,
)
from .client import LichessAPIError
from .persistent_store import PersistentLichessStore, StorageNotReadyError

log = logging.getLogger(__name__)

FOLLOWING_CACHE_NAMESPACE = "social"
FOLLOWING_CACHE_RETENTION_SECONDS = 30 * 24 * 60 * 60


class _AccountPort(Protocol):
	def state(self): ...

	@property
	def account_id(self) -> str | None: ...

	def authenticated_client(self): ...

	def subscribe(self, listener: Callable[[object], None]) -> Callable[[], None]: ...


class _AsyncSocialSource(Protocol):
	async def following(self, *, priority: RequestPriority = ...): ...

	async def presence(self, usernames: tuple[str, ...], *, priority: RequestPriority = ...): ...

	async def search(self, term: str, *, priority: RequestPriority = ...): ...

	async def profile(self, username: str, *, priority: RequestPriority = ...): ...

	async def follow(self, username: str) -> None: ...

	async def unfollow(self, username: str) -> None: ...


class SocialRepository:
	"""Cache-first following list with short-lived presence and fenced search."""

	def __init__(
		self,
		account_service: _AccountPort,
		store: PersistentLichessStore | None,
		gateway,
		*,
		runtime: ApplicationRuntime | None = None,
		dispatch: Callable[[Callable[[], None]], None] | None = None,
		async_client_factory: Callable[[str, str], _AsyncSocialSource] | None = None,
		clock: Callable[[], float] = monotonic,
		wall_clock: Callable[[], float] | None = None,
		presence_ttl_seconds: float = 60.0,
	) -> None:
		self._account = account_service
		self._store = store
		self._gateway = gateway
		self._runtime = runtime
		self._dispatch = dispatch
		self._async_client_factory = async_client_factory
		self._clock = clock
		self._wall_clock = wall_clock or monotonic
		self._presence_ttl_seconds = max(5.0, float(presence_ttl_seconds))
		self._lock = threading.RLock()
		self._listeners: list[Callable[[SocialData], None]] = []
		self._generation = 0
		self._presence_generation = 0
		self._search_generation = 0
		self._profile_generation = 0
		self._refresh_in_flight = False
		self._pending_refresh = False
		self._presence_in_flight = False
		self._closed = False
		self._data = SocialData(account_id=account_service.account_id)
		self._unsub_account = account_service.subscribe(self._on_account_changed)

	def snapshot(self) -> SocialData:
		with self._lock:
			return self._data

	def subscribe(self, listener: Callable[[SocialData], None]) -> Callable[[], None]:
		with self._lock:
			if listener not in self._listeners:
				self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	# -- following and presence -----------------------------------------

	def refresh(
		self,
		*,
		force: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> None:
		account = self._account.state()
		if self._closed or not account.is_verified or account.account_id is None:
			return
		if account.missing_scopes((FOLLOW_READ_SCOPE,)):
			self._publish(
				replace(
					self._data,
					authorization_required=True,
					state=SynchronizationState.AUTHORIZATION_REQUIRED,
					last_error=None,
				)
			)
			return
		with self._lock:
			if self._refresh_in_flight:
				if force:
					self._pending_refresh = True
				return
			self._refresh_in_flight = True
			self._generation += 1
			generation = self._generation
			account_id = account.account_id
			session_generation = account.session_generation
			self._data = replace(
				self._data,
				account_id=account_id,
				has_value=self._data.has_value and self._data.account_id == account_id,
				players=self._data.players if self._data.account_id == account_id else (),
				revision=self._data.revision + 1,
				state=(
					SynchronizationState.REFRESHING
					if self._data.has_value
					else SynchronizationState.LOADING_INITIAL
				),
				refresh_in_progress=True,
				last_error=None,
				authorization_required=False,
			)
			data = self._data
		self._emit(data)
		if self._runtime is None or self._async_client_factory is None:
			self._finish_without_source(generation, "Social synchronization is unavailable.")
			return
		token = getattr(self._account.authenticated_client(), "token", None)
		if not token:
			self._finish_without_source(generation, "The Lichess credential is unavailable.")
			return
		self._runtime.submit(
			lambda: self._refresh_async(generation, account_id, session_generation, token, priority),
			name="ChessBeaconSocialRefresh",
			owner="lichess.social_repository",
		)

	async def _refresh_async(
		self, generation: int, account_id: str, session_generation: int, token: str, priority: RequestPriority,
	) -> None:
		source = self._source(token, account_id)
		following = ()
		presence = ()
		error: str | None = None
		try:
			following = await source.following(priority=priority)
			if following:
				presence = await source.presence(tuple(player.id for player in following), priority=priority)
		except asyncio.CancelledError:
			self._finish_refresh(generation, account_id, session_generation, None, None, cancelled=True)
			raise
		except (LichessAPIError, OSError, TimeoutError, ValueError) as exc:
			error = self._message(exc)
		self._finish_refresh(generation, account_id, session_generation, following, presence, error=error)

	def _finish_refresh(
		self,
		generation: int,
		account_id: str,
		session_generation: int,
		following,
		presence,
		*,
		error: str | None = None,
		cancelled: bool = False,
	) -> None:
		players: tuple[SocialPlayer, ...] | None = None
		if following is not None:
			players = merge_presence(
				(
					SocialPlayer(player.id, player.username, player.title)
					for player in following
				),
				((row.id, row.online, row.playing, row.game_id) for row in presence or ()),
			)
		with self._lock:
			stale = (
				self._closed
				or generation != self._generation
				or account_id != self._account.account_id
				or self._account.state().session_generation != session_generation
			)
			if stale:
				return
			self._refresh_in_flight = False
			now = self._wall_clock()
			if players is not None:
				self._data = replace(
					self._data,
					players=players,
					has_value=True,
					account_id=account_id,
					revision=self._data.revision + 1,
					fetched_at=now,
					presence_fetched_at=now if presence else self._data.presence_fetched_at,
					state=SynchronizationState.FRESH,
					last_error=None,
					refresh_in_progress=False,
					authorization_required=False,
				)
			else:
				self._data = replace(
					self._data,
					state=(
						SynchronizationState.STALE
						if self._data.has_value
						else SynchronizationState.OFFLINE
					),
					last_error=None if cancelled else (error or "Could not refresh followed players."),
					refresh_in_progress=False,
				)
			data = self._data
			pending = self._pending_refresh
			self._pending_refresh = False
		self._emit(data)
		if players is not None:
			self._save_following(account_id, players)
		if pending:
			self.refresh(force=True)

	def refresh_presence(
		self,
		*,
		force: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> None:
		account = self._account.state()
		with self._lock:
			if self._closed or not account.is_verified or account.account_id is None:
				return
			if account.missing_scopes((FOLLOW_READ_SCOPE,)):
				return
			if self._presence_in_flight or not self._data.players:
				return
			if (
				not force
				and self._data.presence_fetched_at is not None
				and self._clock() - self._data.presence_fetched_at < self._presence_ttl_seconds
			):
				return
			if self._runtime is None or self._async_client_factory is None:
				return
			token = getattr(self._account.authenticated_client(), "token", None)
			if not token:
				return
			self._presence_in_flight = True
			self._presence_generation += 1
			generation = self._presence_generation
			account_id = account.account_id
			session_generation = account.session_generation
			names = tuple(player.id for player in self._data.players)
		self._runtime.submit(
			lambda: self._presence_async(generation, account_id, session_generation, token, names, priority),
			name="ChessBeaconSocialPresence",
			owner="lichess.social_repository",
		)

	async def _presence_async(
		self, generation: int, account_id: str, session_generation: int, token: str,
		names: tuple[str, ...], priority: RequestPriority,
	) -> None:
		rows = None
		error: str | None = None
		try:
			rows = await self._source(token, account_id).presence(names, priority=priority)
		except asyncio.CancelledError:
			self._finish_presence(generation, account_id, session_generation, None)
			raise
		except (LichessAPIError, OSError, TimeoutError, ValueError) as exc:
			error = self._message(exc)
		self._finish_presence(generation, account_id, session_generation, rows, error=error)

	def _finish_presence(
		self,
		generation: int,
		account_id: str,
		session_generation: int,
		rows,
		*,
		error: str | None = None,
	) -> None:
		with self._lock:
			if (
				self._closed
				or generation != self._presence_generation
				or account_id != self._account.account_id
				or self._account.state().session_generation != session_generation
			):
				return
			self._presence_in_flight = False
			if rows is None:
				# A failed presence read keeps the previous confirmed flags.
				self._data = replace(
					self._data,
					last_error=self._data.last_error or error,
				)
			else:
				self._data = replace(
					self._data,
					players=merge_presence(
						self._data.players,
						((row.id, row.online, row.playing, row.game_id) for row in rows),
					),
					presence_fetched_at=self._wall_clock(),
					revision=self._data.revision + 1,
				)
			data = self._data
		self._emit(data)

	# -- relationships ---------------------------------------------------

	def follow(self, username: str, *, on_complete: Callable[[str | None], None] | None = None) -> None:
		self._mutate("follow", username, on_complete)

	def unfollow(self, username: str, *, on_complete: Callable[[str | None], None] | None = None) -> None:
		self._mutate("unfollow", username, on_complete)

	def _mutate(self, action: str, username: str, on_complete: Callable[[str | None], None] | None) -> None:
		account = self._account.state()
		if not account.is_verified or account.account_id is None:
			self._notify(on_complete, "Sign in to Lichess to change who you follow.")
			return
		if account.missing_scopes((FOLLOW_WRITE_SCOPE,)):
			self._notify(on_complete, "Additional Lichess permission is required to change who you follow.")
			return
		if self._runtime is None or self._async_client_factory is None:
			self._notify(on_complete, "Social operations are unavailable.")
			return
		token = getattr(self._account.authenticated_client(), "token", None)
		if not token:
			self._notify(on_complete, "The Lichess credential is unavailable.")
			return
		account_id = account.account_id
		session_generation = account.session_generation

		async def run() -> None:
			try:
				source = self._source(token, account_id)
				if action == "follow":
					await source.follow(username)
				else:
					await source.unfollow(username)
			except asyncio.CancelledError:
				raise
			except (LichessAPIError, OSError, TimeoutError, ValueError) as exc:
				self._notify(on_complete, self._message(exc))
				return
			if (
				self._closed
				or account_id != self._account.account_id
				or self._account.state().session_generation != session_generation
			):
				return
			self._notify(on_complete, None)
			self.refresh(force=True, priority=RequestPriority.FOREGROUND)

		self._runtime.submit(run, name="ChessBeaconSocialMutation", owner="lichess.social_repository")

	# -- discovery -------------------------------------------------------

	def search(self, term: str, on_result: Callable[[SearchOutcome], None]) -> None:
		account = self._account.state()
		if not account.is_verified or account.account_id is None:
			self._notify_search(on_result, SearchOutcome(term, error="Sign in to Lichess to search for players."))
			return
		if self._runtime is None or self._async_client_factory is None:
			self._notify_search(on_result, SearchOutcome(term, error="Player search is unavailable."))
			return
		token = getattr(self._account.authenticated_client(), "token", None)
		if not token:
			self._notify_search(on_result, SearchOutcome(term, error="The Lichess credential is unavailable."))
			return
		with self._lock:
			self._search_generation += 1
			generation = self._search_generation
			account_id = account.account_id
			session_generation = account.session_generation

		async def run() -> None:
			try:
				results = await self._source(token, account_id).search(term)
			except asyncio.CancelledError:
				raise
			except (LichessAPIError, OSError, TimeoutError, ValueError) as exc:
				outcome = SearchOutcome(term, error=self._message(exc))
			else:
				outcome = SearchOutcome(term, results=tuple(results))
			with self._lock:
				current = (
					not self._closed
					and generation == self._search_generation
					and account_id == self._account.account_id
					and self._account.state().session_generation == session_generation
				)
			if not current:
				outcome = replace(outcome, superseded=True)
			self._notify_search(on_result, outcome)

		self._runtime.submit(run, name="ChessBeaconPlayerSearch", owner="lichess.social_repository")

	def profile(self, username: str, on_result: Callable[[ProfileOutcome], None]) -> None:
		account = self._account.state()
		if not account.is_verified or account.account_id is None:
			self._notify_profile(on_result, ProfileOutcome(username, error="Sign in to Lichess to open profiles."))
			return
		if self._runtime is None or self._async_client_factory is None:
			self._notify_profile(on_result, ProfileOutcome(username, error="Player profiles are unavailable."))
			return
		token = getattr(self._account.authenticated_client(), "token", None)
		if not token:
			self._notify_profile(on_result, ProfileOutcome(username, error="The Lichess credential is unavailable."))
			return
		with self._lock:
			self._profile_generation += 1
			generation = self._profile_generation
			account_id = account.account_id
			session_generation = account.session_generation

		async def run() -> None:
			try:
				profile = await self._source(token, account_id).profile(username)
			except asyncio.CancelledError:
				raise
			except (LichessAPIError, OSError, TimeoutError, ValueError) as exc:
				outcome = ProfileOutcome(username, error=self._message(exc))
			else:
				outcome = ProfileOutcome(username, profile=profile)
			with self._lock:
				current = (
					not self._closed
					and generation == self._profile_generation
					and account_id == self._account.account_id
					and self._account.state().session_generation == session_generation
				)
			if not current:
				outcome = replace(outcome, superseded=True)
			self._notify_profile(on_result, outcome)

		self._runtime.submit(run, name="ChessBeaconPlayerProfile", owner="lichess.social_repository")

	# -- persistence -----------------------------------------------------

	async def restore_from_store_async(self) -> None:
		account = self._account.state()
		account_id = account.account_id
		if self._store is None or account_id is None:
			return
		try:
			record = self._store.get_dataset(
				namespace=FOLLOWING_CACHE_NAMESPACE,
				dataset_key=self._cache_key(account_id),
			)
		except (StorageNotReadyError, OSError):
			return
		if record is None or not isinstance(record.payload, dict):
			return
		players = self._decode_players(record.payload.get("players"))
		if players is None:
			return
		with self._lock:
			if self._closed or account_id != self._account.account_id or self._data.fetched_at is not None:
				return
			self._data = replace(
				self._data,
				players=players,
				has_value=True,
				account_id=account_id,
				revision=self._data.revision + 1,
				fetched_at=record.fetched_at,
				state=SynchronizationState.STALE,
				last_error=None,
			)
			data = self._data
		self._emit(data)

	def _save_following(self, account_id: str, players: tuple[SocialPlayer, ...]) -> None:
		if self._store is None:
			return
		payload = {
			"players": [
				{"id": player.id, "username": player.username, "title": player.title}
				for player in players
			],
		}
		try:
			self._store.put_dataset(
				namespace=FOLLOWING_CACHE_NAMESPACE,
				dataset_key=self._cache_key(account_id),
				dataset_kind="following",
				payload=payload,
				revision=1,
				ttl_seconds=24 * 60 * 60,
				max_retention_seconds=FOLLOWING_CACHE_RETENTION_SECONDS,
			)
		except (StorageNotReadyError, OSError):
			log.debug("ChessBeacon: following cache could not be saved")

	@staticmethod
	def _cache_key(account_id: str) -> str:
		return f"{account_id.lower()}:following"

	@staticmethod
	def _decode_players(payload: object) -> tuple[SocialPlayer, ...] | None:
		if not isinstance(payload, list):
			return None
		players = []
		for item in payload:
			if not isinstance(item, dict):
				continue
			identifier = item.get("id")
			username = item.get("username")
			if not isinstance(identifier, str) or not isinstance(username, str):
				continue
			title = item.get("title")
			players.append(SocialPlayer(identifier.lower(), username, title if isinstance(title, str) else None))
		return tuple(players)

	# -- lifecycle -------------------------------------------------------

	def _source(self, token: str, account_id: str) -> _AsyncSocialSource:
		assert self._async_client_factory is not None
		return self._async_client_factory(token, account_id)

	def _on_account_changed(self, account) -> None:
		previous = self._data.account_id
		with self._lock:
			if self._closed:
				return
			self._generation += 1
			self._presence_generation += 1
			self._search_generation += 1
			self._profile_generation += 1
			self._refresh_in_flight = False
			self._pending_refresh = False
			self._presence_in_flight = False
			if account.account_id != previous:
				self._data = SocialData(
					account_id=account.account_id,
					authorization_required=bool(
						account.is_verified
						and account.account_id is not None
						and account.missing_scopes((FOLLOW_READ_SCOPE,))
					),
				)
			else:
				self._data = replace(self._data, account_id=account.account_id)
			data = self._data
		self._emit(data)
		if account.is_verified and account.account_id and self._runtime is not None:
			self._runtime.submit_quietly(
				self.restore_from_store_async,
				name="ChessBeaconSocialCacheRestore",
				owner="lichess.social_repository",
			)

	def _finish_without_source(self, generation: int, message: str) -> None:
		with self._lock:
			if generation != self._generation or self._closed:
				return
			self._refresh_in_flight = False
			self._data = replace(
				self._data,
				state=SynchronizationState.UNAVAILABLE,
				last_error=message,
				refresh_in_progress=False,
			)
			data = self._data
		self._emit(data)

	def close(self) -> None:
		with self._lock:
			if self._closed:
				return
			self._closed = True
			self._generation += 1
			self._presence_generation += 1
			self._search_generation += 1
			self._profile_generation += 1
			self._listeners.clear()
		self._unsub_account()

	def _publish(self, data: SocialData) -> None:
		with self._lock:
			if self._closed:
				return
			self._data = data
		self._emit(data)

	def _emit(self, data: SocialData) -> None:
		with self._lock:
			listeners = tuple(self._listeners)
		for listener in listeners:
			self._deliver(lambda item=data, target=listener: target(item))

	def _deliver(self, callback: Callable[[], None]) -> None:
		if self._dispatch is not None:
			self._dispatch(callback)
			return
		try:
			callback()
		except Exception:
			log.exception("ChessBeacon: social listener failed")

	def _notify(self, callback: Callable[[str | None], None] | None, message: str | None) -> None:
		if callback is not None:
			self._deliver(lambda: callback(message))

	def _notify_search(self, callback: Callable[[SearchOutcome], None], outcome: SearchOutcome) -> None:
		self._deliver(lambda: callback(outcome))

	def _notify_profile(self, callback: Callable[[ProfileOutcome], None], outcome: ProfileOutcome) -> None:
		self._deliver(lambda: callback(outcome))

	@staticmethod
	def _message(error: Exception) -> str:
		text = str(error).strip()
		return text or "The Lichess request failed."
