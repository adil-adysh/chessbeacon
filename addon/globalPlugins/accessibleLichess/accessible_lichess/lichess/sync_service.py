"""Application-level Lichess platform composition, warm-up, and synchronization."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from time import monotonic

from ..application.blocking import EMPTY_CONTEXTS, BlockingContexts
from ..application.broadcast_ports import AsyncBroadcastDiscoveryPort
from ..application.lichess_platform import (
	AccountAuthStatus,
	AccountStateSnapshot,
	PlatformMetricsSnapshot,
	RequestPriority,
)
from ..application.runtime import ApplicationRuntime, Submission
from ..policies.service import PolicyService
from .account_service import LichessAccountService
from .async_client import AsyncAuthenticatedLichessClient, AsyncLichessClient
from .async_gateway import AsyncLichessApiGateway
from .async_streams import (
	AsyncAccountEventService,
	AsyncOnlineGameStreamService,
	AsyncSpectatorStreamService,
)
from .async_tournament_watch import AsyncLichessTournamentClient, AsyncTournamentDiscoveryService
from .async_transport import AsyncLichessTransport
from .auth import AsyncLichessOAuthLogout, AsyncLichessOAuthValidation, LichessOAuth
from .broadcasts import AsyncLichessBroadcastClient
from .cache import LichessDataCache
from .challenges import AsyncLichessChallenges
from .credentials import WindowsCredentialStore
from .game_history import AsyncLichessGameExport, AsyncLichessGameHistory
from .games import AsyncLichessGames
from .gateway import LichessApiGateway
from .persistent_store import PersistentLichessStore, StorageNotReadyError, StorageReadiness
from .players import AsyncLichessPlayers
from .relations import AsyncLichessRelations
from .repositories import (
	ActiveGamesRepository,
	ArenaRepository,
	BroadcastRepository,
	ChallengesRepository,
	CompletedGamesRepository,
	GameExportRepository,
)
from .social import AsyncSocialClient
from .social_repository import SocialRepository
from .streaming.rate_limit import RateLimitAuthority
from .streams import AccountConnectionState

log = logging.getLogger(__name__)


def _last_request_duration(value: object) -> float | None:
	"""Normalise the gateway's last-duration metric without trusting its type."""
	if isinstance(value, bool) or value is None:
		return None
	if isinstance(value, int | float):
		return float(value)
	return None


class LichessSynchronizationService:
	"""Coordinates startup warm-up, account-verified sync, reconnect reconciliation, and cache clearing."""

	def __init__(
		self,
		*,
		account_service: LichessAccountService,
		store: PersistentLichessStore,
		gateway: LichessApiGateway,
		memory_cache: LichessDataCache,
		active_games: ActiveGamesRepository,
		challenges: ChallengesRepository,
		completed_games: CompletedGamesRepository,
		game_exports: GameExportRepository,
		arena: ArenaRepository,
		broadcasts: BroadcastRepository,
		runtime: ApplicationRuntime | None = None,
		dispatch: Callable[[Callable[[], None]], None] | None = None,
		blocking: BlockingContexts = EMPTY_CONTEXTS,
		async_gateway: AsyncLichessApiGateway | None = None,
		rate_limit_authority: RateLimitAuthority | None = None,
	) -> None:
		self._account = account_service
		self._store = store
		self._gateway = gateway
		self._async_gateway = async_gateway
		self._rate_limit_authority = rate_limit_authority
		self._memory = memory_cache
		self._active_games = active_games
		self._challenges = challenges
		self._completed_games = completed_games
		self._game_exports = game_exports
		self._arena = arena
		self._broadcasts = broadcasts
		self._runtime = runtime
		self._dispatch = dispatch
		self._blocking = blocking
		self._lock = threading.RLock()
		self._closed = False
		self._warmed_up = False
		self._last_synced_generation: int | None = None
		self._last_stream_state: AccountConnectionState | None = None
		self._unsub_account = account_service.subscribe(self._on_account_state)
		self._unsub_stream = account_service.subscribe_stream_state(self._on_stream_state)

	def warm_up_startup(self) -> None:
		"""Non-blocking startup warm-up: restore credentials and schedule low-priority public index refresh."""
		with self._lock:
			if self._closed or self._warmed_up:
				return
			self._warmed_up = True
		self._account.restore_saved_account_async()
		if self._account.state().is_verified:
			self.schedule_account_sync(force=False)
		# Only refresh official broadcast index in background when missing or expired and not cooling down.
		cooldown = (
			self._rate_limit_authority.cooldown_remaining_seconds()
			if self._rate_limit_authority is not None
			else self._gateway.cooldown_remaining_seconds()
		)
		index_snap = self._broadcasts.official_index_snapshot()
		if (
			not index_snap.has_value or index_snap.freshness.value != "fresh"
		) and cooldown <= 0:
			self._broadcasts.refresh_official_index(force=False, priority=RequestPriority.WARMUP)

	def schedule_account_sync(self, *, force: bool = False) -> None:
		"""Reconcile active games first, then warm up challenges and recent completed games."""
		if self._closed:
			return
		state = self._account.state()
		if not state.is_verified:
			return
		self._active_games.refresh(
			force=True,
			priority=RequestPriority.RECONCILIATION,
			reconcile_policy=True,
		)
		self._challenges.refresh(force=force, priority=RequestPriority.WARMUP)
		self._completed_games.refresh_recent(force=force, priority=RequestPriority.WARMUP)

	def clear_downloaded_data(self, *, include_game_library: bool = False) -> int:
		"""Clear disposable API cache (and optionally downloaded game history) without relaxing policy."""
		removed = self._store.clear_downloaded_data(include_game_library=include_game_library)
		self._invalidate_after_clear(include_game_library)
		return removed

	async def clear_downloaded_data_async(self, *, include_game_library: bool = False) -> int:
		"""Clear the same data without a native transaction on the caller's thread.

		The store call is one bounded redb transaction, so it runs on the owned
		database context; the in-memory invalidation is cheap state work and stays
		on the loop, where the repository snapshots are published.
		"""
		removed = await self._blocking.run_database(
			self._store.clear_downloaded_data,
			include_game_library=include_game_library,
		)
		self._invalidate_after_clear(include_game_library)
		return removed

	def submit_clear_downloaded_data(
		self,
		complete: Callable[[int | None, Exception | None], None],
		*,
		include_game_library: bool = False,
	) -> Submission | None:
		"""Clear the cache as a runtime task; None means the caller must do it inline."""
		runtime = self._runtime
		dispatch = self._dispatch
		if runtime is None or dispatch is None:
			return None

		async def run() -> None:
			try:
				removed = await self.clear_downloaded_data_async(
					include_game_library=include_game_library
				)
			except asyncio.CancelledError:
				raise
			except Exception as error:  # noqa: BLE001 - the completion reports it
				dispatch(lambda error=error: complete(None, error))
				return
			dispatch(lambda removed=removed: complete(removed, None))

		return runtime.submit_quietly(
			run,
			name="ChessBeaconClearDownloadedData",
			owner="lichess.sync_service",
		)

	def _invalidate_after_clear(self, include_game_library: bool) -> None:
		self._memory.clear()
		self._game_exports.invalidate_memory()
		self._arena.invalidate_after_clear()
		self._broadcasts.invalidate_after_clear()
		if include_game_library:
			self._completed_games.invalidate()

	def metrics(self) -> PlatformMetricsSnapshot:
		hits, misses, stale_hits = self._memory.stats()
		gw = self._gateway.metrics()
		async_gw = self._async_gateway.metrics() if self._async_gateway is not None else None
		authority_metrics = (
			self._rate_limit_authority.metrics_snapshot()
			if self._rate_limit_authority is not None
			else None
		)
		net_source = authority_metrics or async_gw or gw
		bg_queue = int(gw.get("background_queue_length", 0))  # type: ignore[arg-type]
		if async_gw is not None:
			bg_queue += int(async_gw.get("background_queue_length", 0))  # type: ignore[arg-type]
		return PlatformMetricsSnapshot(
			cache_hits=hits,
			cache_misses=misses,
			stale_cache_hits=stale_hits,
			persistent_restores=(
				1 if self._broadcasts.official_index_snapshot().source == "persistent" else 0
			) + (
				1 if self._completed_games.snapshot().source == "persistent" else 0
			),
			network_requests=int(net_source["network_requests"]),  # type: ignore[arg-type]
			deduplicated_requests=int(net_source["deduplicated_requests"]),  # type: ignore[arg-type]
			refresh_operations=0,
			rate_limit_events=int(net_source["rate_limit_events"]),  # type: ignore[arg-type]
			failed_refreshes=int(net_source["failed_requests"]),  # type: ignore[arg-type]
			background_queue_length=bg_queue,
			active_subscriptions=1 if self._account.account_events is not None else 0,
			storage_size_bytes=self._store.storage_size_bytes(),
			last_request_duration_ms=_last_request_duration(net_source.get("last_request_duration_ms")),
			storage_backend=self._store.backend_kind,
			storage_degraded_reason=self._store.degraded_reason,
		)

	def _on_account_state(self, state: AccountStateSnapshot) -> None:
		with self._lock:
			if self._closed:
				return
			if state.status is AccountAuthStatus.VERIFIED and state.session_generation != self._last_synced_generation:
				self._last_synced_generation = state.session_generation
				should_sync = True
			else:
				should_sync = False
		if should_sync:
			self.schedule_account_sync(force=False)

	def _on_stream_state(self, stream_state: AccountConnectionState) -> None:
		with self._lock:
			if self._closed:
				return
			prev = self._last_stream_state
			self._last_stream_state = stream_state
		if stream_state is AccountConnectionState.CONNECTED and prev is AccountConnectionState.RECONNECTING:
			# Connectivity recovered (including clean EOF): reconcile active policy and stale lists.
			self.schedule_account_sync(force=False)

	def close(self) -> None:
		with self._lock:
			if self._closed:
				return
			self._closed = True
		self._unsub_account()
		self._unsub_stream()


class LichessPlatform:
	"""Application-level composition root owning all shared Lichess services and repositories."""

	def __init__(
		self,
		*,
		db_path: Path | str | None = None,
		policy_service: PolicyService | None = None,
		oauth: LichessOAuth | None = None,
		active_game_guard: WindowsCredentialStore | None = None,
		gateway: LichessApiGateway | None = None,
		dispatch: Callable[[Callable[[], None]], None] | None = None,
		executor: Callable[[Callable[[], None], str], None] | None = None,
		clock: Callable[[], float] = monotonic,
		wall_clock: Callable[[], float] | None = None,
		can_sign_out_check: Callable[[], str | None] | None = None,
		runtime: ApplicationRuntime | None = None,
		defer_store_open: bool = False,
		rate_limit_authority: RateLimitAuthority | None = None,
	) -> None:
		import time

		effective_wall_clock = wall_clock or time.time
		self.policy_service = policy_service or PolicyService()
		self.memory_cache = LichessDataCache(capacity=256, clock=clock)
		self.rate_limit_authority = rate_limit_authority or (
			getattr(gateway, "rate_limit_authority", None) if gateway is not None else None
		) or RateLimitAuthority(clock=clock)
		self.store = PersistentLichessStore(
			db_path,
			wall_clock=effective_wall_clock,
			defer_open=defer_store_open,
		)
		self.gateway = gateway or LichessApiGateway(
			clock=clock,
			rate_limit_authority=self.rate_limit_authority,
			lazy_workers=(runtime is not None),
		)
		self.runtime = runtime
		self._defer_store_open = defer_store_open
		self._init_lock = threading.Lock()
		self._init_started = not defer_store_open
		self._init_completed = not defer_store_open
		self._readiness_listeners: list[Callable[[StorageReadiness], None]] = []
		# Synchronous execution contexts: one owned thread for the persistent store
		# and one for the Windows credential guard, created through the runtime so
		# they are registered as shutdown hooks *first* and therefore retired last.
		# Nothing here runs native work on NVDA's thread or on the event loop.
		self.blocking = EMPTY_CONTEXTS
		if runtime is not None:
			database_worker = runtime.blocking_worker("ChessBeacon database", capacity=8)
			database_worker.set_on_close(self._close_store_on_owner)
			self.blocking = BlockingContexts(
				database=database_worker,
				credentials=runtime.blocking_worker("ChessBeacon credentials", capacity=4),
			)
		# The asynchronous transport exists only when an application runtime does:
		# it owns HTTPX clients that must be closed by the runtime's shutdown
		# hooks, never by an unrelated test or a synchronous caller.
		self.async_transport: AsyncLichessTransport | None = None
		self.async_gateway: AsyncLichessApiGateway | None = None
		account_events_factory = None
		if runtime is not None:
			self.async_transport = AsyncLichessTransport()
			transport = self.async_transport
			runtime.add_shutdown_hook("lichess-http-clients", transport.aclose)
			# Shutdown hooks run in reverse order, so the scheduler stops (and
			# cancels its requests) before the clients it uses are closed.
			self.async_gateway = AsyncLichessApiGateway(
				runtime,
				rate_limit_authority=self.rate_limit_authority,
			)
			self.async_gateway.start()
			runtime.add_shutdown_hook("lichess-async-gateway", self.async_gateway.aclose)

			def _make_account_events(client, on_event, on_state):
				return AsyncAccountEventService(
					AsyncAuthenticatedLichessClient(transport, client.token),
					runtime,
					on_publish=on_event,
					on_state_change=on_state,
					rate_limit_authority=self.rate_limit_authority,
				)

			account_events_factory = _make_account_events

		challenges_async_factory = None
		games_async_factory = None
		arena_async_factory = None
		history_async_factory = None
		export_async_factory = None
		broadcast_index_async_factory = None
		logout_async_factory = None
		validation_async_factory = None
		social_async_factory = None
		if self.async_transport is not None and self.async_gateway is not None:
			transport = self.async_transport
			async_gateway = self.async_gateway
			memory_cache = self.memory_cache
			blocking = self.blocking

			def make_challenges(token: str, account_id: str) -> AsyncLichessChallenges:
				return AsyncLichessChallenges(
					AsyncAuthenticatedLichessClient(transport, token),
					gateway=async_gateway,
					account_id=account_id,
				)

			def make_games(token: str, account_id: str) -> AsyncLichessGames:
				return AsyncLichessGames(
					AsyncAuthenticatedLichessClient(transport, token),
					gateway=async_gateway,
					account_id=account_id,
				)

			def make_history(token: str, account_id: str) -> AsyncLichessGameHistory:
				return AsyncLichessGameHistory(
					AsyncAuthenticatedLichessClient(transport, token),
					gateway=async_gateway,
					account_id=account_id,
				)

			def make_export(token: str | None, account_id: str | None) -> AsyncLichessGameExport:
				# A PGN export needs no credential, so a signed-out fetch uses the
				# transport's unauthenticated client instead of borrowing a token.
				api = (
					AsyncAuthenticatedLichessClient(transport, token)
					if token
					else AsyncLichessClient(transport)
				)
				return AsyncLichessGameExport(
					api,
					gateway=async_gateway,
					account_id=account_id,
					credentialed=bool(token),
				)

			def make_arena() -> AsyncLichessTournamentClient:
				return AsyncLichessTournamentClient(
					AsyncLichessClient(transport),
					cache=memory_cache,
					gateway=async_gateway,
				)

			def make_broadcast_index() -> AsyncLichessBroadcastClient:
				return AsyncLichessBroadcastClient(
					AsyncLichessClient(transport),
					cache=memory_cache,
					gateway=async_gateway,
				)

			def make_logout(source: LichessOAuth) -> AsyncLichessOAuthLogout:
				return AsyncLichessOAuthLogout(
					source,
					transport,
					gateway=async_gateway,
					blocking=blocking,
				)

			def make_validation(source: LichessOAuth) -> AsyncLichessOAuthValidation:
				return AsyncLichessOAuthValidation(
					source,
					transport,
					gateway=async_gateway,
					blocking=blocking,
				)

			def make_social(token: str, account_id: str) -> AsyncSocialClient:
				api = AsyncAuthenticatedLichessClient(transport, token)
				return AsyncSocialClient(
					AsyncLichessRelations(api, async_gateway, account_id=account_id),
					AsyncLichessPlayers(api, gateway=async_gateway, account_id=account_id),
				)

			challenges_async_factory = make_challenges
			games_async_factory = make_games
			history_async_factory = make_history
			export_async_factory = make_export
			arena_async_factory = make_arena
			broadcast_index_async_factory = make_broadcast_index
			logout_async_factory = make_logout
			validation_async_factory = make_validation
			social_async_factory = make_social

		self.account_service = LichessAccountService(
			oauth=oauth,
			gateway=self.gateway,
			store=self.store,
			policy_service=self.policy_service,
			active_game_guard=active_game_guard,
			account_events_factory=account_events_factory,
			dispatch=dispatch,
			executor=executor,
			clock=clock,
			wall_clock=effective_wall_clock,
			can_sign_out_check=can_sign_out_check,
			runtime=runtime,
			async_logout_factory=logout_async_factory,
			async_validation_factory=validation_async_factory,
			blocking=self.blocking,
			defer_init=defer_store_open,
		)
		repo_exec = executor or LichessAccountService._default_executor
		self.active_games = ActiveGamesRepository(
			self.account_service,
			self.gateway,
			executor=repo_exec,
			dispatch=dispatch,
			clock=clock,
			wall_clock=effective_wall_clock,
			runtime=runtime,
			blocking=self.blocking,
			async_api_factory=games_async_factory,
		)
		self.challenges = ChallengesRepository(
			self.account_service,
			self.gateway,
			executor=repo_exec,
			dispatch=dispatch,
			wall_clock=effective_wall_clock,
			runtime=runtime,
			blocking=self.blocking,
			async_api_factory=challenges_async_factory,
		)
		self.social = SocialRepository(
			self.account_service,
			self.store,
			self.gateway,
			runtime=runtime,
			dispatch=dispatch,
			async_client_factory=social_async_factory,
			clock=clock,
			wall_clock=effective_wall_clock,
		)
		self.completed_games = CompletedGamesRepository(
			self.account_service,
			self.store,
			self.gateway,
			executor=repo_exec,
			dispatch=dispatch,
			wall_clock=effective_wall_clock,
			runtime=runtime,
			blocking=self.blocking,
			async_history_factory=history_async_factory,
			defer_restore=defer_store_open,
		)
		self.game_exports = GameExportRepository(
			self.account_service,
			self.store,
			self.gateway,
			clock=clock,
			runtime=runtime,
			blocking=self.blocking,
			async_client_factory=export_async_factory,
		)
		self.arena = ArenaRepository(
			self.store,
			self.gateway,
			memory_cache=self.memory_cache,
			executor=repo_exec,
			dispatch=dispatch,
			clock=clock,
			wall_clock=effective_wall_clock,
			runtime=runtime,
			blocking=self.blocking,
			async_client_factory=arena_async_factory,
			defer_restore=defer_store_open,
		)
		self.broadcasts = BroadcastRepository(
			self.account_service,
			self.store,
			self.gateway,
			memory_cache=self.memory_cache,
			executor=repo_exec,
			dispatch=dispatch,
			wall_clock=effective_wall_clock,
			runtime=runtime,
			blocking=self.blocking,
			async_index_factory=broadcast_index_async_factory,
			defer_restore=defer_store_open,
		)
		self.sync_service = LichessSynchronizationService(
			account_service=self.account_service,
			store=self.store,
			gateway=self.gateway,
			memory_cache=self.memory_cache,
			active_games=self.active_games,
			challenges=self.challenges,
			completed_games=self.completed_games,
			game_exports=self.game_exports,
			arena=self.arena,
			broadcasts=self.broadcasts,
			runtime=runtime,
			dispatch=dispatch,
			blocking=self.blocking,
			async_gateway=self.async_gateway,
			rate_limit_authority=self.rate_limit_authority,
		)

	def storage_readiness(self) -> StorageReadiness:
		return self.store.readiness

	def subscribe_storage_readiness(self, listener: Callable[[StorageReadiness], None]) -> Callable[[], None]:
		with self._init_lock:
			self._readiness_listeners.append(listener)
			current = self.store.readiness

		def unsubscribe() -> None:
			with self._init_lock:
				try:
					self._readiness_listeners.remove(listener)
				except ValueError:
					pass

		listener(current)
		return unsubscribe

	def _emit_storage_readiness(self, readiness: StorageReadiness) -> None:
		with self._init_lock:
			listeners = list(self._readiness_listeners)
		for listener in listeners:
			try:
				listener(readiness)
			except Exception:
				log.exception("ChessBeacon: storage readiness listener failed")

	async def initialize_async(self) -> StorageReadiness:
		"""Initialize persistent storage on the DB worker and restore projections asynchronously."""
		with self._init_lock:
			if self._init_completed:
				return self.store.readiness
			self._init_started = True
		self._emit_storage_readiness(self.store.readiness)
		try:
			readiness = await self.blocking.run_database(self.store.initialize)
		except asyncio.CancelledError:
			raise
		except StorageNotReadyError:
			readiness = self.store.readiness
		except Exception:
			log.exception("ChessBeacon: asynchronous persistent store initialization failed")
			readiness = self.store.readiness
		self._emit_storage_readiness(readiness)
		for restore_fn in (
			getattr(self.completed_games, "restore_from_store_async", None),
			getattr(self.arena, "restore_from_store_async", None),
			getattr(self.broadcasts, "restore_from_store_async", None),
			getattr(self.social, "restore_from_store_async", None),
		):
			if callable(restore_fn):
				try:
					await restore_fn()
				except asyncio.CancelledError:
					raise
				except Exception:
					log.exception("ChessBeacon: deferred repository restore failed")
		init_account = getattr(self.account_service, "initialize_async", None)
		if callable(init_account):
			try:
				await init_account()
			except asyncio.CancelledError:
				raise
			except Exception:
				log.exception("ChessBeacon: deferred account initialization failed")
		with self._init_lock:
			self._init_completed = True
		self.sync_service.warm_up_startup()
		return readiness

	def start_background_initialization(self) -> Submission | None:
		"""Schedule asynchronous platform initialization without blocking the UI thread."""
		if self.runtime is None:
			return None
		with self._init_lock:
			if self._init_completed:
				return None
			self._init_started = True
		return self.runtime.submit_quietly(
			self.initialize_async,
			name="ChessBeaconPlatformInitialize",
			owner="lichess.sync_service",
		)

	def async_broadcast_discovery(
		self,
		token: str | None,
		account_id: str | None,
	) -> AsyncBroadcastDiscoveryPort | None:
		"""Coroutine broadcast discovery for the browser, or None without a runtime.

		The public index needs no credential, so a signed-out browser still gets a
		coroutine discovery port; the authenticated reads then raise the same
		``PermissionError`` their thread counterparts do. The client shares the
		platform memory cache with the thread client and schedules every read
		through the coroutine gateway.
		"""
		transport = self.async_transport
		if transport is None:
			return None
		return AsyncLichessBroadcastClient(
			AsyncLichessClient(transport),
			authenticated_client=(
				AsyncAuthenticatedLichessClient(transport, token) if token else None
			),
			cache=self.memory_cache,
			gateway=self.async_gateway,
			account_id=account_id,
		)

	def game_stream(self, api, session, game_id):
		"""Create the game-stream service for the online path.

		With a runtime and an asynchronous transport the stream runs as a task on
		the owned loop; otherwise the thread implementation is returned, so a
		composition root without a runtime keeps working. The UI never chooses
		between the two itself.
		"""
		if self.runtime is not None and self.async_transport is not None:
			token = getattr(api, "token", None)
			if token:
				return AsyncOnlineGameStreamService(
					AsyncAuthenticatedLichessClient(self.async_transport, token),
					session,
					game_id,
					self.runtime,
					rate_limit_authority=self.rate_limit_authority,
				)
		from .streams import OnlineGameStreamService

		return OnlineGameStreamService(api, session, game_id)

	def spectator_stream(self, session, game_id):
		"""Create the spectator stream for one public game.

		Public requests never carry an account token, so the coroutine service uses
		the transport's unauthenticated client.
		"""
		if self.runtime is not None and self.async_transport is not None:
			return AsyncSpectatorStreamService(
				AsyncLichessClient(self.async_transport),
				session,
				game_id,
				self.runtime,
				rate_limit_authority=self.rate_limit_authority,
			)
		from .spectator import LichessSpectator
		from .spectator_stream import SpectatorStreamService

		return SpectatorStreamService(LichessSpectator(), session, game_id)

	def tournament_discovery(self):
		"""Create the Arena discovery service for the Watch Live dialog.

		With a runtime and an asynchronous transport, the tournament index and the
		live-game NDJSON stream are runtime tasks sharing the platform memory cache;
		otherwise the thread implementation serves the same dialog contract. The UI
		never chooses between them.
		"""
		if self.runtime is not None and self.async_transport is not None:
			return AsyncTournamentDiscoveryService(
				AsyncLichessTournamentClient(
					AsyncLichessClient(self.async_transport),
					cache=self.memory_cache,
					gateway=self.async_gateway,
				),
				self.runtime,
			)
		from .tournament_watch import TournamentDiscoveryService

		return TournamentDiscoveryService(self.arena.client)

	def close(self) -> None:
		"""Stop every service and retire in-flight work.

		The persistent store is deliberately **not** closed here when an
		application runtime exists: a cancelled repository task may still be
		inside the owned database context writing to it, and closing it first
		would be a use-after-close. The composition root closes it through
		:meth:`close_store` once the runtime has stopped, which also means the
		database worker has already drained and exited.
		"""
		self.sync_service.close()
		self.active_games.close()
		self.challenges.close()
		self.social.close()
		self.completed_games.close()
		self.arena.close()
		self.broadcasts.close()
		self.account_service.close()
		if self.async_gateway is not None:
			self.async_gateway.close()
		self.gateway.close()
		if self.runtime is None:
			# Nothing can be running a native store call: this composition has no
			# owned loop, so the store can close with the platform.
			self.store.close()

	def _close_store_on_owner(self) -> None:
		"""Close the persistent store physically on the database worker thread."""
		if not self.store.is_closed:
			self.store.close()

	def close_store(self) -> bool:
		"""Close the persistent store safely after verifying no database worker survives.

		When the runtime's database worker ran its on-close hook cleanly, the
		store is already closed and this call is an idempotent no-op. If the
		database worker survived shutdown, closing the store underneath it is
		refused so native handles are never destroyed while active.
		"""
		database = self.blocking.database
		if database is not None and not database.closed:
			log.warning(
				"ChessBeacon: refusing to close persistent store while database worker remains active"
			)
			return False
		if not self.store.is_closed:
			self.store.close()
		return True
