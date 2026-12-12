"""Cache-first, generation-fenced Lichess domain repositories."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from time import monotonic
from typing import Protocol

from ..application import lifecycle
from ..application.blocking import EMPTY_CONTEXTS, BlockingContexts
from ..application.broadcast_models import (
	BroadcastGame,
	BroadcastRound,
	BroadcastRoundDetails,
	BroadcastRoundStatus,
	BroadcastSearchPage,
	BroadcastTournament,
	MetadataCompleteness,
)
from ..application.lichess_platform import (
	AccountStateSnapshot,
	CompletedGameFilter,
	CompletedGameSort,
	CompletedGameSummary,
	CompletedGameSyncCursor,
	DataFreshness,
	DatasetPolicy,
	DataSnapshot,
	RequestPriority,
	SynchronizationState,
	validate_completed_game_id,
)
from ..application.runtime import ApplicationRuntime, Submission
from ..chess_core.pgn import PGNReview
from ..offline.persistence import write_pgn_atomically
from .account_service import LichessAccountService
from .broadcasts import (
	LichessBroadcastClient,
	iter_broadcast_pgn_games,
)
from .cache import LichessDataCache
from .challenges import ChallengeLists, LichessChallenges
from .client import LichessAPIError, LichessRateLimitError
from .game_history import PGN_ACCEPT, LichessGameHistory
from .games import LichessGames, OngoingGame
from .gateway import LichessApiGateway, RequestIdentity
from .persistent_store import (
	CompletedGamesPage,
	GamePageCursor,
	PersistentLichessStore,
	StorageNotReadyError,
	_account_namespace,
)
from .streams import AccountEvent, AccountEventKind
from .tournament_watch import ArenaTournament, LichessTournamentClient

log = logging.getLogger(__name__)


def _store_ready(store: object) -> bool:
	"""Return whether a store (real PersistentLichessStore or minimal test double) is ready."""
	return bool(getattr(store, "is_ready", True))


def _emit_snapshot(
	snapshot: object,
	listeners: tuple[Callable[[object], None], ...],
	dispatch: Callable[[Callable[[], None]], None] | None,
) -> None:
	"""Notify subscribers outside any repository state lock."""
	for listener in listeners:
		if dispatch is not None:
			try:
				dispatch(lambda cb=listener, s=snapshot: cb(s))
			except RuntimeError:
				pass
		else:
			try:
				listener(snapshot)
			except Exception:
				log.exception("ChessBeacon repositories: listener failed during snapshot notification")

DEFAULT_DATASET_POLICIES: dict[str, DatasetPolicy] = {
	"account_profile": DatasetPolicy("account_profile", 1800.0, 30 * 86400.0, persistent=True, account_partitioned=True),
	"active_games": DatasetPolicy("active_games", 20.0, None, persistent=False, account_partitioned=True),
	"challenges": DatasetPolicy("challenges", 15.0, None, persistent=False, account_partitioned=True),
	"completed_games_recent": DatasetPolicy("completed_games_recent", 180.0, None, persistent=True, account_partitioned=True),
	"game_export_pgn": DatasetPolicy("game_export_pgn", 30 * 86400.0, 365 * 86400.0, persistent=True, account_partitioned=True),
	"arena_tournaments": DatasetPolicy("arena_tournaments", 20.0, 3600.0, persistent=True, account_partitioned=False),
	"arena_games": DatasetPolicy("arena_games", 15.0, None, persistent=False, account_partitioned=False),
	"official_broadcast_index": DatasetPolicy("official_broadcast_index", 300.0, 7 * 86400.0, persistent=True, account_partitioned=False),
	"broadcast_tournament_details": DatasetPolicy("broadcast_tournament_details", 600.0, 7 * 86400.0, persistent=True, account_partitioned=False),
	"broadcast_round_details": DatasetPolicy("broadcast_round_details", 300.0, 7 * 86400.0, persistent=True, account_partitioned=False),
	"broadcast_completed_round_pgn": DatasetPolicy("broadcast_completed_round_pgn", 7 * 86400.0, 365 * 86400.0, persistent=True, account_partitioned=False),
	"broadcast_search": DatasetPolicy("broadcast_search", 180.0, 86400.0, persistent=True, account_partitioned=True),
}


def _default_executor(work: Callable[[], None], name: str) -> None:
	"""Run one repository refresh on a tracked background worker.

	Shutdown admission is enforced by the lifecycle registry, so a refresh that
	was already queued when the add-on started unloading is refused instead of
	starting a worker that teardown would not be able to see.
	"""
	try:
		lifecycle.start(work, name=name, owner="lichess.repositories")
	except lifecycle.LifecycleClosed:
		log.debug("ChessBeacon repositories: skipped %s after shutdown admission closed", name)


def _is_network_unavailable(error: Exception) -> bool:
	return isinstance(error, (OSError, TimeoutError, LichessRateLimitError)) or (
		isinstance(error, LichessAPIError) and not isinstance(error, ValueError)
	)


def _optional_int(value: object) -> int | None:
	"""Read an optional non-negative integer from a persisted dataset payload."""
	if value is None or isinstance(value, bool) or not isinstance(value, int) or value < 0:
		return None
	return value


class _AsyncGamesSource(Protocol):
	"""Minimal coroutine games API the active-games refresh needs."""

	async def list_ongoing(
		self,
		*,
		limit: int = 10,
		priority: RequestPriority = RequestPriority.RECONCILIATION,
	) -> tuple[OngoingGame, ...]: ...


class ActiveGamesRepository:
	"""Display repository + authoritative reconciliation fence for active Lichess games."""

	def __init__(
		self,
		account_service: LichessAccountService,
		gateway: LichessApiGateway,
		*,
		executor: Callable[[Callable[[], None], str], None] = _default_executor,
		dispatch: Callable[[Callable[[], None]], None] | None = None,
		clock: Callable[[], float] = monotonic,
		wall_clock: Callable[[], float] | None = None,
		runtime: ApplicationRuntime | None = None,
		blocking: BlockingContexts = EMPTY_CONTEXTS,
		async_api_factory: Callable[[str, str], _AsyncGamesSource] | None = None,
	) -> None:
		self._account = account_service
		self._gateway = gateway
		self._executor = executor
		self._dispatch = dispatch
		self._clock = clock
		self._wall_clock = wall_clock or (lambda: 0.0)
		self._runtime = runtime
		self._blocking = blocking
		self._async_api_factory = async_api_factory
		self._submission: Submission | None = None
		self._policy = DEFAULT_DATASET_POLICIES["active_games"]
		self._lock = threading.RLock()
		self._generation = 0
		self._refresh_in_flight = False
		self._pending_reconcile = False
		self._protected_game_ids: set[str] = set()
		self._listeners: list[Callable[[DataSnapshot[tuple[OngoingGame, ...]]], None]] = []
		self._snapshot = DataSnapshot[tuple[OngoingGame, ...]](
			items=(),
			has_value=False,
			dataset_identity="active_games",
			account_identity=account_service.account_id,
		)
		self._unsub_account = account_service.subscribe(self._on_account_changed)
		self._unsub_events = account_service.subscribe_events(self._on_account_event)

	def snapshot(self) -> DataSnapshot[tuple[OngoingGame, ...]]:
		with self._lock:
			return self._snapshot

	def subscribe(self, listener: Callable[[DataSnapshot[tuple[OngoingGame, ...]]], None]) -> Callable[[], None]:
		with self._lock:
			if listener not in self._listeners:
				self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def protect_game_until_finished(self, game_id: str) -> None:
		"""Keep an owned live session in account policy until its terminal snapshot."""
		if not isinstance(game_id, str) or not game_id:
			raise ValueError("game_id must not be empty")
		with self._lock:
			self._protected_game_ids.add(game_id)
		self._account.policy_service.register_active_competitive_game(game_id)

	def release_protected_game(self, game_id: str) -> None:
		with self._lock:
			self._protected_game_ids.discard(game_id)
		# Remove after the repository lock so a refresh already in flight cannot
		# re-add this completed game after the terminal stream transition.
		self._account.policy_service.remove_active_competitive_game(game_id)

	def invalidate(self) -> None:
		with self._lock:
			self._generation += 1
			self._snapshot = DataSnapshot(
				items=self._snapshot.items,
				has_value=self._snapshot.has_value,
				dataset_identity="active_games",
				account_identity=self._account.account_id,
				revision=self._snapshot.revision + 1,
				fetched_at=self._snapshot.fetched_at,
				freshness=DataFreshness.STALE if self._snapshot.has_value else DataFreshness.MISSING,
				synchronization_state=(
					SynchronizationState.STALE if self._snapshot.has_value else SynchronizationState.UNLOADED
				),
				completeness=self._snapshot.completeness,
				refresh_in_progress=self._refresh_in_flight,
				last_error=self._snapshot.last_error,
				source=self._snapshot.source,
			)
			snap = self._snapshot
			listeners = tuple(self._listeners)
		_emit_snapshot(snap, listeners, self._dispatch)

	def refresh(
		self,
		*,
		force: bool = False,
		priority: RequestPriority = RequestPriority.RECONCILIATION,
		reconcile_policy: bool = True,
	) -> None:
		"""Fetch authoritative /api/account/playing and reconcile policy + display rows."""
		account_state = self._account.state()
		client = self._account.authenticated_client()
		if not account_state.is_verified or client is None or account_state.account_id is None:
			return
		with self._lock:
			if self._refresh_in_flight:
				if force or reconcile_policy:
					self._pending_reconcile = True
				return
			if (
				not force
				and not reconcile_policy
				and self._snapshot.has_value
				and self._snapshot.fetched_at is not None
				and (self._wall_clock() - self._snapshot.fetched_at) < self._policy.fresh_ttl_seconds
			):
				return
			self._refresh_in_flight = True
			self._generation += 1
			gen = self._generation
			account_id = account_state.account_id
			session_gen = account_state.session_generation
			self._snapshot = DataSnapshot(
				items=self._snapshot.items,
				has_value=self._snapshot.has_value,
				dataset_identity="active_games",
				account_identity=account_id,
				revision=self._snapshot.revision + 1,
				fetched_at=self._snapshot.fetched_at,
				freshness=self._snapshot.freshness,
				synchronization_state=(
					SynchronizationState.REFRESHING
					if self._snapshot.has_value
					else SynchronizationState.LOADING_INITIAL
				),
				completeness=self._snapshot.completeness,
				refresh_in_progress=True,
				last_error=None,
				source=self._snapshot.source,
			)
			snap = self._snapshot
			listeners = tuple(self._listeners)
		_emit_snapshot(snap, listeners, self._dispatch)

		token = getattr(client, "token", None)
		if self._runtime is not None and self._async_api_factory is not None and token:
			# Only the fetch moves to the loop; the policy reconcile, the marker
			# write and the publish stay in one shared completion path.
			self._submission = self._runtime.submit(
				lambda: self._refresh_async(
					gen, account_id, session_gen, token, priority, reconcile_policy
				),
				name="ChessBeaconActiveGamesSync",
				owner="lichess.repositories",
			)
			return
		self._executor(
			lambda: self._refresh_inline(gen, account_id, session_gen, client, priority, reconcile_policy),
			"ChessBeaconActiveGamesSync",
		)

	def _refresh_inline(self, gen, account_id, session_gen, client, priority, reconcile_policy) -> None:
		games_api = LichessGames(client, gateway=self._gateway, account_id=account_id)
		games: tuple[OngoingGame, ...] | None = None
		error_msg: str | None = None
		offline = False
		try:
			games = games_api.list_ongoing(limit=50, priority=priority)
		except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
			error_msg = str(error)
			offline = _is_network_unavailable(error)
			self._account.policy_service.mark_account_activity_unknown()
			self._account.persist_policy_marker()
		should_persist, run_again = self._complete_refresh(
			gen,
			account_id,
			session_gen,
			games,
			error_msg,
			priority,
			reconcile_policy,
			offline=offline,
		)
		if should_persist:
			self._account.persist_policy_marker()
		if run_again:
			self.refresh(force=True, priority=priority, reconcile_policy=True)

	async def _refresh_async(
		self,
		gen,
		account_id,
		session_gen,
		token,
		priority,
		reconcile_policy,
	) -> None:
		api = self._async_api_factory(token, account_id)  # type: ignore[misc]
		games: tuple[OngoingGame, ...] | None = None
		error_msg: str | None = None
		offline = False
		try:
			games = await api.list_ongoing(limit=50, priority=priority)
		except asyncio.CancelledError:
			self._complete_refresh(
				gen,
				account_id,
				session_gen,
				None,
				None,
				priority,
				False,
				allow_rerun=False,
			)
			raise
		except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
			error_msg = str(error)
			offline = _is_network_unavailable(error)
			# Unknown activity is a fair-play transition: mark it immediately, then
			# write the protected marker without blocking the loop.
			self._account.policy_service.mark_account_activity_unknown()
			await self._account.persist_policy_marker_async()
		should_persist, run_again = self._complete_refresh(
			gen,
			account_id,
			session_gen,
			games,
			error_msg,
			priority,
			reconcile_policy,
			offline=offline,
		)
		if should_persist:
			await self._account.persist_policy_marker_async()
		if run_again:
			self.refresh(force=True, priority=priority, reconcile_policy=True)

	def _complete_refresh(
		self,
		gen: int,
		account_id: str,
		session_gen: int,
		games: tuple[OngoingGame, ...] | None,
		error_msg: str | None,
		priority: RequestPriority,
		reconcile_policy: bool,
		*,
		offline: bool = False,
		allow_rerun: bool = True,
	) -> tuple[bool, bool]:
		"""Apply one refresh outcome under the generation/account/session fence.

		Returns ``(persist_policy_marker, run_again)``; callers persist the marker
		and start the follow-up refresh so both execution models stay identical.
		"""
		run_again = False
		should_persist_marker = False
		emit_snap: DataSnapshot[tuple[OngoingGame, ...]] | None = None
		emit_listeners: tuple[Callable[[DataSnapshot[tuple[OngoingGame, ...]]], None], ...] = ()
		current_account = self._account.state()
		with self._lock:
			self._refresh_in_flight = False
			stale = (
				gen != self._generation
				or current_account.account_id != account_id
				or current_account.session_generation != session_gen
			)
			if not stale:
				if games is not None:
					if reconcile_policy:
						with self._lock:
							protected_game_ids = tuple(self._protected_game_ids)
						self._account.policy_service.reconcile_active_competitive_games(
							tuple(dict.fromkeys([*(g.game_id for g in games), *sorted(protected_game_ids)]))
						)
						should_persist_marker = True
					now = self._wall_clock()
					self._snapshot = DataSnapshot(
						items=games,
						has_value=True,
						dataset_identity="active_games",
						account_identity=account_id,
						revision=self._snapshot.revision + 1,
						fetched_at=now,
						freshness=DataFreshness.FRESH,
						synchronization_state=SynchronizationState.FRESH,
						completeness="complete",
						refresh_in_progress=False,
						next_refresh_eligible_at=now + self._policy.fresh_ttl_seconds,
						last_error=None,
						source="network",
					)
				else:
					self._snapshot = DataSnapshot(
						items=self._snapshot.items,
						has_value=self._snapshot.has_value,
						dataset_identity="active_games",
						account_identity=account_id,
						revision=self._snapshot.revision + 1,
						fetched_at=self._snapshot.fetched_at,
						freshness=DataFreshness.STALE if self._snapshot.has_value else DataFreshness.MISSING,
						synchronization_state=(
							SynchronizationState.OFFLINE
							if (offline and self._snapshot.has_value)
							else SynchronizationState.STALE
							if self._snapshot.has_value
							else SynchronizationState.UNAVAILABLE
						),
						completeness=self._snapshot.completeness,
						refresh_in_progress=False,
						last_error=error_msg,
						source=self._snapshot.source,
					)
				emit_snap = self._snapshot
				emit_listeners = tuple(self._listeners)
			if allow_rerun and self._pending_reconcile:
				self._pending_reconcile = False
				run_again = True
			elif not allow_rerun:
				self._pending_reconcile = False
		if emit_snap is not None:
			_emit_snapshot(emit_snap, emit_listeners, self._dispatch)
		return should_persist_marker, run_again

	def _on_account_changed(self, state: AccountStateSnapshot) -> None:
		emit_snap: DataSnapshot[tuple[OngoingGame, ...]] | None = None
		emit_listeners: tuple[Callable[[DataSnapshot[tuple[OngoingGame, ...]]], None], ...] = ()
		with self._lock:
			if state.account_id != self._snapshot.account_identity or not state.has_usable_identity:
				self._generation += 1
				self._pending_reconcile = False
				self._snapshot = DataSnapshot(
					items=(),
					has_value=False,
					dataset_identity="active_games",
					account_identity=state.account_id if state.has_usable_identity else None,
					revision=self._snapshot.revision + 1,
					synchronization_state=(
						SynchronizationState.AUTHORIZATION_REQUIRED
						if not state.has_usable_identity
						else SynchronizationState.UNLOADED
					),
				)
				emit_snap = self._snapshot
				emit_listeners = tuple(self._listeners)
		if emit_snap is not None:
			_emit_snapshot(emit_snap, emit_listeners, self._dispatch)

	def _on_account_event(self, event: AccountEvent) -> None:
		if event.kind is AccountEventKind.GAME_FINISH:
			emit_snap: DataSnapshot[tuple[OngoingGame, ...]] | None = None
			emit_listeners: tuple[Callable[[DataSnapshot[tuple[OngoingGame, ...]]], None], ...] = ()
			with self._lock:
				# Advance generation so an older in-flight /account/playing cannot resurrect this finished game.
				self._generation += 1
				if self._snapshot.has_value:
					remaining = tuple(g for g in self._snapshot.items if g.game_id != event.entity_id)
					self._snapshot = DataSnapshot(
						items=remaining,
						has_value=True,
						dataset_identity="active_games",
						account_identity=self._snapshot.account_identity,
						revision=self._snapshot.revision + 1,
						fetched_at=self._snapshot.fetched_at,
						freshness=DataFreshness.STALE,
						synchronization_state=SynchronizationState.STALE,
						completeness=self._snapshot.completeness,
						refresh_in_progress=self._refresh_in_flight,
						source="event",
					)
					emit_snap = self._snapshot
					emit_listeners = tuple(self._listeners)
			if emit_snap is not None:
				_emit_snapshot(emit_snap, emit_listeners, self._dispatch)
			self.refresh(force=True, priority=RequestPriority.RECONCILIATION, reconcile_policy=True)
		elif event.kind is AccountEventKind.GAME_START:
			with self._lock:
				self._generation += 1
			self.refresh(force=True, priority=RequestPriority.RECONCILIATION, reconcile_policy=True)

	def close(self) -> None:
		self._unsub_account()
		self._unsub_events()
		submission = self._submission
		self._submission = None
		if submission is not None:
			submission.cancel()


class _AsyncChallengeSource(Protocol):
	"""Minimal coroutine challenge API the repository refresh needs."""

	async def list_challenges(self, *, force_refresh: bool = False) -> ChallengeLists: ...


class ChallengesRepository:
	"""Memory-only, event-invalidated repository for incoming & outgoing Lichess challenges."""

	def __init__(
		self,
		account_service: LichessAccountService,
		gateway: LichessApiGateway,
		*,
		executor: Callable[[Callable[[], None], str], None] = _default_executor,
		dispatch: Callable[[Callable[[], None]], None] | None = None,
		wall_clock: Callable[[], float] | None = None,
		runtime: ApplicationRuntime | None = None,
		blocking: BlockingContexts = EMPTY_CONTEXTS,
		async_api_factory: Callable[[str, str], _AsyncChallengeSource] | None = None,
	) -> None:
		self._account = account_service
		self._gateway = gateway
		self._executor = executor
		self._dispatch = dispatch
		self._wall_clock = wall_clock or (lambda: 0.0)
		self._runtime = runtime
		self._blocking = blocking
		self._async_api_factory = async_api_factory
		self._submission: Submission | None = None
		self._policy = DEFAULT_DATASET_POLICIES["challenges"]
		self._lock = threading.RLock()
		self._generation = 0
		self._refresh_in_flight = False
		self._pending_refresh = False
		self._listeners: list[Callable[[DataSnapshot[ChallengeLists]], None]] = []
		self._snapshot = DataSnapshot[ChallengeLists](
			items=ChallengeLists((), ()),
			has_value=False,
			dataset_identity="challenges",
			account_identity=account_service.account_id,
		)
		self._unsub_account = account_service.subscribe(self._on_account_changed)
		self._unsub_events = account_service.subscribe_events(self._on_account_event)

	def snapshot(self) -> DataSnapshot[ChallengeLists]:
		with self._lock:
			return self._snapshot

	def subscribe(self, listener: Callable[[DataSnapshot[ChallengeLists]], None]) -> Callable[[], None]:
		with self._lock:
			if listener not in self._listeners:
				self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def invalidate(self) -> None:
		with self._lock:
			self._generation += 1
			self._snapshot = DataSnapshot(
				items=self._snapshot.items,
				has_value=self._snapshot.has_value,
				dataset_identity="challenges",
				account_identity=self._account.account_id,
				revision=self._snapshot.revision + 1,
				fetched_at=self._snapshot.fetched_at,
				freshness=DataFreshness.STALE if self._snapshot.has_value else DataFreshness.MISSING,
				synchronization_state=(
					SynchronizationState.STALE if self._snapshot.has_value else SynchronizationState.UNLOADED
				),
				refresh_in_progress=self._refresh_in_flight,
				last_error=self._snapshot.last_error,
				source=self._snapshot.source,
			)
			snap = self._snapshot
			listeners = tuple(self._listeners)
		_emit_snapshot(snap, listeners, self._dispatch)

	def note_mutation(self) -> None:
		"""Advance generation fence after create/accept/decline/cancel so older fetches cannot resurrect rows."""
		self.invalidate()
		self.refresh(force=True, priority=RequestPriority.FOREGROUND)

	def refresh(
		self,
		*,
		force: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> None:
		account_state = self._account.state()
		client = self._account.authenticated_client()
		if not account_state.is_verified or client is None or account_state.account_id is None:
			return
		with self._lock:
			if self._refresh_in_flight:
				if force:
					self._pending_refresh = True
				return
			if (
				not force
				and self._snapshot.has_value
				and self._snapshot.fetched_at is not None
				and (self._wall_clock() - self._snapshot.fetched_at) < self._policy.fresh_ttl_seconds
			):
				return
			self._refresh_in_flight = True
			self._generation += 1
			gen = self._generation
			account_id = account_state.account_id
			session_gen = account_state.session_generation
			self._snapshot = DataSnapshot(
				items=self._snapshot.items,
				has_value=self._snapshot.has_value,
				dataset_identity="challenges",
				account_identity=account_id,
				revision=self._snapshot.revision + 1,
				fetched_at=self._snapshot.fetched_at,
				freshness=self._snapshot.freshness,
				synchronization_state=(
					SynchronizationState.REFRESHING
					if self._snapshot.has_value
					else SynchronizationState.LOADING_INITIAL
				),
				refresh_in_progress=True,
				last_error=None,
				source=self._snapshot.source,
			)
			snap = self._snapshot
			listeners = tuple(self._listeners)
		_emit_snapshot(snap, listeners, self._dispatch)

		token = getattr(client, "token", None)
		if self._runtime is not None and self._async_api_factory is not None and token:
			# Fenced by the same generation/account/session check as the thread
			# path: the completion handler is shared, so only the fetch differs.
			self._submission = self._runtime.submit(
				lambda: self._refresh_async(gen, account_id, session_gen, token, priority),
				name="ChessBeaconChallengesSync",
				owner="lichess.repositories",
			)
			return
		self._executor(
			lambda: self._refresh_sync(gen, account_id, session_gen, client, priority),
			"ChessBeaconChallengesSync",
		)

	def _refresh_sync(self, gen, account_id, session_gen, client, priority) -> None:
		api = LichessChallenges(client, gateway=self._gateway, account_id=account_id)
		result: ChallengeLists | None = None
		error_msg: str | None = None
		offline = False
		try:
			result = api.list_challenges(force_refresh=True)
		except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
			error_msg = str(error)
			offline = _is_network_unavailable(error)
		self._complete_refresh(gen, account_id, session_gen, result, error_msg, priority, offline=offline)

	async def _refresh_async(self, gen, account_id, session_gen, token, priority) -> None:
		api = self._async_api_factory(token, account_id)  # type: ignore[misc]
		result: ChallengeLists | None = None
		error_msg: str | None = None
		offline = False
		try:
			result = await api.list_challenges(force_refresh=True)
		except asyncio.CancelledError:
			# Cancelled work still clears "refreshing" and keeps the old rows; the
			# cancellation then propagates so the runtime records it as cancelled.
			self._complete_refresh(
				gen, account_id, session_gen, None, None, priority, allow_rerun=False
			)
			raise
		except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
			error_msg = str(error)
			offline = _is_network_unavailable(error)
		self._complete_refresh(gen, account_id, session_gen, result, error_msg, priority, offline=offline)

	def _complete_refresh(
		self,
		gen: int,
		account_id: str,
		session_gen: int,
		result: ChallengeLists | None,
		error_msg: str | None,
		priority: RequestPriority,
		*,
		offline: bool = False,
		allow_rerun: bool = True,
	) -> None:
		"""Apply one refresh outcome under the generation/account/session fence."""
		run_again = False
		emit_snap: DataSnapshot[ChallengeLists] | None = None
		emit_listeners: tuple[Callable[[DataSnapshot[ChallengeLists]], None], ...] = ()
		with self._lock:
			self._refresh_in_flight = False
			current = self._account.state()
			stale = (
				gen != self._generation
				or current.account_id != account_id
				or current.session_generation != session_gen
			)
			if not stale:
				if result is not None:
					now = self._wall_clock()
					self._snapshot = DataSnapshot(
						items=result,
						has_value=True,
						dataset_identity="challenges",
						account_identity=account_id,
						revision=self._snapshot.revision + 1,
						fetched_at=now,
						freshness=DataFreshness.FRESH,
						synchronization_state=SynchronizationState.FRESH,
						completeness="complete",
						refresh_in_progress=False,
						next_refresh_eligible_at=now + self._policy.fresh_ttl_seconds,
						last_error=None,
						source="network",
					)
				else:
					self._snapshot = DataSnapshot(
						items=self._snapshot.items,
						has_value=self._snapshot.has_value,
						dataset_identity="challenges",
						account_identity=account_id,
						revision=self._snapshot.revision + 1,
						fetched_at=self._snapshot.fetched_at,
						freshness=DataFreshness.STALE if self._snapshot.has_value else DataFreshness.MISSING,
						synchronization_state=(
							SynchronizationState.OFFLINE
							if (offline and self._snapshot.has_value)
							else SynchronizationState.STALE
							if self._snapshot.has_value
							else SynchronizationState.UNAVAILABLE
						),
						refresh_in_progress=False,
						last_error=error_msg,
						source=self._snapshot.source,
					)
				emit_snap = self._snapshot
				emit_listeners = tuple(self._listeners)
			if allow_rerun and self._pending_refresh:
				self._pending_refresh = False
				run_again = True
			elif not allow_rerun:
				self._pending_refresh = False
		if emit_snap is not None:
			_emit_snapshot(emit_snap, emit_listeners, self._dispatch)
		if run_again:
			self.refresh(force=True, priority=priority)

	def _on_account_changed(self, state: AccountStateSnapshot) -> None:
		emit_snap: DataSnapshot[ChallengeLists] | None = None
		emit_listeners: tuple[Callable[[DataSnapshot[ChallengeLists]], None], ...] = ()
		with self._lock:
			if state.account_id != self._snapshot.account_identity or not state.has_usable_identity:
				self._generation += 1
				self._pending_refresh = False
				self._snapshot = DataSnapshot(
					items=ChallengeLists((), ()),
					has_value=False,
					dataset_identity="challenges",
					account_identity=state.account_id if state.has_usable_identity else None,
					revision=self._snapshot.revision + 1,
					synchronization_state=(
						SynchronizationState.AUTHORIZATION_REQUIRED
						if not state.has_usable_identity
						else SynchronizationState.UNLOADED
					),
				)
				emit_snap = self._snapshot
				emit_listeners = tuple(self._listeners)
		if emit_snap is not None:
			_emit_snapshot(emit_snap, emit_listeners, self._dispatch)

	def _on_account_event(self, event: AccountEvent) -> None:
		if event.kind in {
			AccountEventKind.CHALLENGE,
			AccountEventKind.CHALLENGE_CANCELED,
			AccountEventKind.CHALLENGE_DECLINED,
			AccountEventKind.GAME_START,
		}:
			self.invalidate()
			self.refresh(force=True, priority=RequestPriority.RECONCILIATION)

	def close(self) -> None:
		self._unsub_account()
		self._unsub_events()
		submission = self._submission
		self._submission = None
		if submission is not None:
			submission.cancel()


class _AsyncHistorySource(Protocol):
	"""Minimal coroutine completed-game API the persistent repository needs."""

	async def iter_user_game_summaries(
		self,
		username: str,
		*,
		limit: int = 50,
		since_ms: int | None = None,
		until_ms: int | None = None,
		account_id: str | None = None,
		priority: RequestPriority = RequestPriority.FOREGROUND,
		should_stop: Callable[[], bool] | None = None,
	) -> tuple[CompletedGameSummary, ...]: ...

	async def fetch_game_summary(
		self,
		game_id: str,
		*,
		account_username: str = "",
		account_id: str | None = None,
		priority: RequestPriority = RequestPriority.RECONCILIATION,
	) -> CompletedGameSummary: ...


class CompletedGamesRepository:
	"""Persistent, account-isolated, incremental completed-game metadata repository."""

	_BOUNDARY_OVERLAP_MS = 5000

	def __init__(
		self,
		account_service: LichessAccountService,
		store: PersistentLichessStore,
		gateway: LichessApiGateway,
		*,
		executor: Callable[[Callable[[], None], str], None] = _default_executor,
		dispatch: Callable[[Callable[[], None]], None] | None = None,
		wall_clock: Callable[[], float] | None = None,
		initial_batch_size: int = 50,
		page_size: int = 50,
		defer_restore: bool = False,
		runtime: ApplicationRuntime | None = None,
		blocking: BlockingContexts = EMPTY_CONTEXTS,
		async_history_factory: Callable[[str, str], _AsyncHistorySource] | None = None,
	) -> None:
		self._account = account_service
		self._store = store
		self._gateway = gateway
		self._executor = executor
		self._dispatch = dispatch
		self._wall_clock = wall_clock or (lambda: 0.0)
		self._initial_batch_size = initial_batch_size
		self._page_size = max(1, int(page_size))
		self._runtime = runtime
		self._blocking = blocking
		self._async_history_factory = async_history_factory
		self._submission: Submission | None = None
		self._restore_submission: Submission | None = None
		self._policy = DEFAULT_DATASET_POLICIES["completed_games_recent"]
		self._lock = threading.RLock()
		self._generation = 0
		self._sync_in_flight = False
		self._pending_refresh = False
		self._total_downloaded = 0
		self._sync_cursor: CompletedGameSyncCursor | None = None
		self._listeners: list[Callable[[DataSnapshot[tuple[CompletedGameSummary, ...]]], None]] = []
		self._snapshot = DataSnapshot[tuple[CompletedGameSummary, ...]](
			items=(),
			has_value=False,
			dataset_identity="completed_games",
			account_identity=None,
		)
		if not defer_restore and _store_ready(self._store):
			self._restore_for_account(account_service.state())
		else:
			state = account_service.state()
			self._snapshot = DataSnapshot(
				items=(),
				has_value=False,
				dataset_identity="completed_games",
				account_identity=state.account_id if state.has_usable_identity else None,
				synchronization_state=(
					SynchronizationState.AUTHORIZATION_REQUIRED
					if not state.has_usable_identity
					else SynchronizationState.UNLOADED
				),
			)
		self._unsub_account = account_service.subscribe(self._on_account_changed)
		self._unsub_events = account_service.subscribe_events(self._on_account_event)

	def snapshot(self) -> DataSnapshot[tuple[CompletedGameSummary, ...]]:
		with self._lock:
			return self._snapshot

	def total_downloaded(self) -> int:
		with self._lock:
			return self._total_downloaded

	def subscribe(
		self,
		listener: Callable[[DataSnapshot[tuple[CompletedGameSummary, ...]]], None],
	) -> Callable[[], None]:
		with self._lock:
			if listener not in self._listeners:
				self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def sync_cursor(self) -> CompletedGameSyncCursor | None:
		with self._lock:
			account_id = self._snapshot.account_identity
			cached = self._sync_cursor
		if not account_id:
			return None
		if cached is not None and cached.account_id == account_id:
			return cached
		if not _store_ready(self._store) or self._blocking.database is not None:
			return None
		return self._store.get_game_sync_cursor(account_id)

	def _query_store_page(
		self,
		account_id: str,
		criteria: CompletedGameFilter | None = None,
		sort: CompletedGameSort = CompletedGameSort.RECENT,
		*,
		limit: int = 50,
		offset: int = 0,
		cursor: GamePageCursor | None = None,
	) -> CompletedGamesPage:
		query_page_fn = getattr(self._store, "query_completed_games_page", None)
		if callable(query_page_fn):
			return query_page_fn(
				account_id,
				criteria,
				sort,
				limit=limit,
				offset=offset,
				cursor=cursor,
			)
		try:
			rows = self._store.query_completed_games(
				account_id,
				criteria or CompletedGameFilter(),
				sort,
				limit=limit + 1,
				offset=offset,
			)
		except TypeError:
			rows = tuple(self._store.query_completed_games(account_id))[offset : offset + limit + 1]
		has_more = len(rows) > limit
		page_items = tuple(rows[:limit])
		count_fn = getattr(self._store, "count_completed_games", None)
		total = int(count_fn(account_id)) if callable(count_fn) else len(page_items)
		return CompletedGamesPage(
			items=page_items,
			total_downloaded=max(total, len(page_items)),
			has_more_local=has_more,
			offset=offset,
		)

	def query_page(
		self,
		criteria: CompletedGameFilter | None = None,
		sort: CompletedGameSort = CompletedGameSort.RECENT,
		*,
		limit: int | None = None,
		offset: int = 0,
		cursor: GamePageCursor | None = None,
	) -> CompletedGamesPage:
		criteria = criteria or CompletedGameFilter()
		account_id = self._snapshot.account_identity
		page_limit = self._page_size if limit is None else max(1, int(limit))
		if not account_id or not _store_ready(self._store):
			return CompletedGamesPage(items=(), total_downloaded=0, has_more_local=False, offset=max(0, offset))
		return self._query_store_page(
			account_id,
			criteria,
			sort,
			limit=page_limit,
			offset=offset,
			cursor=cursor,
		)

	async def query_page_async(
		self,
		criteria: CompletedGameFilter | None = None,
		sort: CompletedGameSort = CompletedGameSort.RECENT,
		*,
		limit: int | None = None,
		offset: int = 0,
		cursor: GamePageCursor | None = None,
		account_id: str | None = None,
	) -> CompletedGamesPage:
		"""Query one bounded page through the owned database worker."""
		target_account = account_id if account_id is not None else self._snapshot.account_identity
		page_limit = self._page_size if limit is None else max(1, int(limit))
		if not target_account or not _store_ready(self._store):
			return CompletedGamesPage(items=(), total_downloaded=0, has_more_local=False, offset=max(0, offset))
		return await self._blocking.run_database(
			self._query_store_page,
			target_account,
			criteria or CompletedGameFilter(),
			sort,
			limit=page_limit,
			offset=offset,
			cursor=cursor,
		)

	async def restore_from_store_async(self) -> None:
		"""Restore the bounded initial page and sync cursor on the database worker."""
		if not _store_ready(self._store):
			return
		state = self._account.state()
		with self._lock:
			gen = self._generation
		if not state.has_usable_identity or not state.account_id:
			snap, listeners = self._apply_unauthenticated_restore(gen)
			if snap is not None:
				_emit_snapshot(snap, listeners, self._dispatch)
			return
		account_id = state.account_id
		try:
			page, cursor = await self._blocking.run_database(
				self._read_restore_projection,
				account_id,
				self._page_size,
			)
		except StorageNotReadyError:
			return
		snap, listeners = self._commit_restore_projection(gen, account_id, page, cursor, stale=False)
		if snap is not None:
			_emit_snapshot(snap, listeners, self._dispatch)

	def _read_restore_projection(
		self,
		account_id: str,
		page_size: int,
	) -> tuple[CompletedGamesPage, CompletedGameSyncCursor | None]:
		page = self._query_store_page(account_id, limit=page_size)
		cursor = self._store.get_game_sync_cursor(account_id)
		return page, cursor

	def query(
		self,
		criteria: CompletedGameFilter | None = None,
		sort: CompletedGameSort = CompletedGameSort.RECENT,
		*,
		limit: int | None = None,
		offset: int = 0,
	) -> tuple[CompletedGameSummary, ...]:
		criteria = criteria or CompletedGameFilter()
		account_id = self._snapshot.account_identity
		if not account_id or not _store_ready(self._store):
			return ()
		effective_limit = self._page_size if limit is None else max(1, int(limit))
		return self._store.query_completed_games(
			account_id,
			criteria,
			sort,
			limit=effective_limit,
			offset=offset,
		)

	def invalidate(self) -> None:
		snap, listeners = self._restore_for_account(self._account.state(), stale=True, bump_generation=True)
		if snap is not None:
			_emit_snapshot(snap, listeners, self._dispatch)

	def refresh_recent(
		self,
		*,
		force: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> None:
		state = self._account.state()
		client = self._account.authenticated_client()
		if not state.is_verified or client is None or not state.account_id or not state.username:
			return
		snap: DataSnapshot[tuple[CompletedGameSummary, ...]] | None = None
		listeners: tuple[Callable[[DataSnapshot[tuple[CompletedGameSummary, ...]]], None], ...] = ()
		with self._lock:
			if self._sync_in_flight:
				# A forced refresh that arrives mid-batch is remembered, not lost:
				# this is what a GAME_FINISH fallback or the Refresh button asks for.
				if force:
					self._pending_refresh = True
				return
			cursor = self._sync_cursor
			if cursor is None and _store_ready(self._store) and self._blocking.database is None:
				cursor = self._store.get_game_sync_cursor(state.account_id)
				self._sync_cursor = cursor
			if (
				not force
				and cursor is not None
				and cursor.last_sync_at is not None
				and (self._wall_clock() - cursor.last_sync_at) < self._policy.fresh_ttl_seconds
			):
				return
			self._sync_in_flight = True
			gen = self._generation
			account_id = state.account_id
			username = state.username
			session_gen = state.session_generation
			self._snapshot = DataSnapshot(
				items=self._snapshot.items,
				has_value=self._snapshot.has_value,
				dataset_identity="completed_games",
				account_identity=account_id,
				revision=self._snapshot.revision + 1,
				fetched_at=self._snapshot.fetched_at,
				freshness=self._snapshot.freshness,
				synchronization_state=(
					SynchronizationState.REFRESHING
					if self._snapshot.has_value
					else SynchronizationState.LOADING_INITIAL
				),
				completeness=self._snapshot.completeness,
				refresh_in_progress=True,
				last_error=None,
				source=self._snapshot.source,
			)
			snap = self._snapshot
			listeners = tuple(self._listeners)
		if snap is not None:
			_emit_snapshot(snap, listeners, self._dispatch)

		def work() -> None:
			self._execute_sync_batch(
				client=client,
				account_id=account_id,
				username=username,
				session_gen=session_gen,
				generation=gen,
				older=False,
				batch_size=self._initial_batch_size,
				priority=priority,
			)

		token = getattr(client, "token", None)
		if self._runtime is not None and self._async_history_factory is not None and token:
			self._submission = self._runtime.submit(
				lambda: self._execute_batch_async(
					token=token,
					account_id=account_id,
					username=username,
					session_gen=session_gen,
					generation=gen,
					older=False,
					batch_size=self._initial_batch_size,
					priority=priority,
				),
				name="ChessBeaconCompletedGamesSync",
				owner="lichess.repositories",
			)
			return
		self._executor(work, "ChessBeaconCompletedGamesSync")

	def load_older(self, *, batch_size: int = 50) -> None:
		state = self._account.state()
		client = self._account.authenticated_client()
		if not state.is_verified or client is None or not state.account_id or not state.username:
			return
		with self._lock:
			if self._sync_in_flight:
				return
			cursor = self._sync_cursor
			if cursor is None and _store_ready(self._store) and self._blocking.database is None:
				cursor = self._store.get_game_sync_cursor(state.account_id)
				self._sync_cursor = cursor
			if cursor is not None and cursor.exhausted_older:
				return
			self._sync_in_flight = True
			gen = self._generation
			account_id = state.account_id
			username = state.username
			session_gen = state.session_generation
			self._snapshot = DataSnapshot(
				items=self._snapshot.items,
				has_value=self._snapshot.has_value,
				dataset_identity="completed_games",
				account_identity=account_id,
				revision=self._snapshot.revision + 1,
				fetched_at=self._snapshot.fetched_at,
				freshness=self._snapshot.freshness,
				synchronization_state=SynchronizationState.REFRESHING,
				completeness=self._snapshot.completeness,
				refresh_in_progress=True,
				last_error=None,
				source=self._snapshot.source,
			)
			snap = self._snapshot
			listeners = tuple(self._listeners)
		_emit_snapshot(snap, listeners, self._dispatch)

		def work() -> None:
			self._execute_sync_batch(
				client=client,
				account_id=account_id,
				username=username,
				session_gen=session_gen,
				generation=gen,
				older=True,
				batch_size=batch_size,
				priority=RequestPriority.FOREGROUND,
			)

		token = getattr(client, "token", None)
		if self._runtime is not None and self._async_history_factory is not None and token:
			self._submission = self._runtime.submit(
				lambda: self._execute_batch_async(
					token=token,
					account_id=account_id,
					username=username,
					session_gen=session_gen,
					generation=gen,
					older=True,
					batch_size=batch_size,
					priority=RequestPriority.FOREGROUND,
				),
				name="ChessBeaconCompletedGamesOlder",
				owner="lichess.repositories",
			)
			return
		self._executor(work, "ChessBeaconCompletedGamesOlder")

	def _execute_sync_batch(
		self,
		*,
		client,
		account_id: str,
		username: str,
		session_gen: int,
		generation: int,
		older: bool,
		batch_size: int,
		priority: RequestPriority,
	) -> None:
		history = LichessGameHistory(client)
		cursor, since_ms, until_ms = self._sync_window(account_id, older)
		batch: list[CompletedGameSummary] = []
		error_msg: str | None = None
		offline = False
		cancel_event = threading.Event()

		def fetch_stream() -> list[CompletedGameSummary]:
			collected: list[CompletedGameSummary] = []
			for item in history.iter_user_game_summaries(
				username,
				limit=batch_size,
				since_ms=since_ms,
				until_ms=until_ms,
				account_id=account_id,
				cancel_event=cancel_event,
			):
				current = self._account.state()
				if current.account_id != account_id or current.session_generation != session_gen:
					cancel_event.set()
					break
				collected.append(item)
			return collected

		try:
			batch = self._gateway.execute(
				self._batch_identity(account_id, older, batch_size, since_ms, until_ms),
				fetch_stream,
				priority=priority,
				deduplicable=False,
				cancel_event=cancel_event,
			)
		except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
			error_msg = str(error)
			offline = _is_network_unavailable(error)

		if self._apply_batch(
			cursor=cursor,
			account_id=account_id,
			session_gen=session_gen,
			generation=generation,
			older=older,
			batch_size=batch_size,
			batch=batch,
			error_msg=error_msg,
			offline=offline,
		):
			self.refresh_recent(force=True, priority=priority)

	async def _execute_batch_async(
		self,
		*,
		token: str,
		account_id: str,
		username: str,
		session_gen: int,
		generation: int,
		older: bool,
		batch_size: int,
		priority: RequestPriority,
	) -> None:
		"""Fetch one batch on the runtime loop, then apply it off the loop.

		The cursor read and the redb writes are short, bounded native calls, so
		they run on the owned database context; the network read is genuinely
		asynchronous and is cancelled as a task. Only the fetch differs from the
		thread path — the persistence and the generation fence are shared with
		:meth:`_apply_batch`.
		"""
		api = self._async_history_factory(token, account_id)  # type: ignore[misc]
		cursor, since_ms, until_ms = await self._blocking.run_database(
			self._sync_window, account_id, older
		)
		batch: tuple[CompletedGameSummary, ...] = ()
		error_msg: str | None = None
		offline = False
		try:
			batch = await api.iter_user_game_summaries(
				username,
				limit=batch_size,
				since_ms=since_ms,
				until_ms=until_ms,
				account_id=account_id,
				priority=priority,
				should_stop=self._left_account(account_id, session_gen),
			)
		except asyncio.CancelledError:
			# Abandoned work persists nothing and keeps the previous rows, but it
			# must clear "refreshing" before the cancellation propagates.
			self._abandon_batch(generation, account_id, session_gen)
			raise
		except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
			error_msg = str(error)
			offline = _is_network_unavailable(error)
		run_again = await self._blocking.run_database(
			self._apply_batch,
			cursor=cursor,
			account_id=account_id,
			session_gen=session_gen,
			generation=generation,
			older=older,
			batch_size=batch_size,
			batch=batch,
			error_msg=error_msg,
			offline=offline,
		)
		if run_again:
			# The follow-up starts a new task rather than re-entering this one.
			self.refresh_recent(force=True, priority=priority)

	def _left_account(self, account_id: str, session_gen: int) -> Callable[[], bool]:
		"""Fence predicate the asynchronous batch checks between streamed rows."""

		def should_stop() -> bool:
			current = self._account.state()
			return current.account_id != account_id or current.session_generation != session_gen

		return should_stop

	def _sync_window(
		self,
		account_id: str,
		older: bool,
	) -> tuple[CompletedGameSyncCursor | None, int | None, int | None]:
		"""Read the persisted boundary the next batch must continue from."""
		cursor = self._store.get_game_sync_cursor(account_id)
		since_ms: int | None = None
		until_ms: int | None = None
		if older:
			if cursor is not None and cursor.oldest_ms is not None:
				until_ms = max(0, cursor.oldest_ms + 1)
		elif cursor is not None and cursor.newest_ms is not None:
			since_ms = max(0, cursor.newest_ms - self._BOUNDARY_OVERLAP_MS)
		return cursor, since_ms, until_ms

	@staticmethod
	def _batch_identity(
		account_id: str,
		older: bool,
		batch_size: int,
		since_ms: int | None,
		until_ms: int | None,
	) -> RequestIdentity:
		"""Sanitized request identity for one completed-game batch."""
		params = [("max", str(batch_size)), ("mode", "older" if older else "recent")]
		if since_ms is not None:
			params.append(("since", str(since_ms)))
		if until_ms is not None:
			params.append(("until", str(until_ms)))
		return RequestIdentity(
			method="GET",
			endpoint=f"/api/games/user/{account_id}",
			params=tuple(params),
			accept="application/x-ndjson",
			account_partition=account_id,
			auth_partition="authenticated",
			semantics="read",
		)

	def _apply_batch(
		self,
		*,
		cursor: CompletedGameSyncCursor | None,
		account_id: str,
		session_gen: int,
		generation: int,
		older: bool,
		batch_size: int,
		batch: Sequence[CompletedGameSummary],
		error_msg: str | None,
		offline: bool,
	) -> bool:
		"""Persist one batch outcome and publish it under the fence.

		Returns whether a forced refresh arrived while this batch was in flight and
		must run next; the caller starts it so neither execution model re-enters
		the batch from inside its own completion.
		"""
		with self._lock:
			current = self._account.state()
			if (
				generation != self._generation
				or current.account_id != account_id
				or current.session_generation != session_gen
			):
				self._sync_in_flight = False
				return False

		if error_msg is None:
			now = self._wall_clock()
			commit_batch_fn = getattr(self._store, "commit_completed_game_batch", None)
			if callable(commit_batch_fn):
				new_cursor, page = commit_batch_fn(
					account_id,
					batch,
					older=older,
					batch_size=batch_size,
					now=now,
					previous_cursor=cursor,
					page_limit=self._page_size,
				)
			else:
				existing_before = int(self._store.count_completed_games(account_id))
				if batch:
					self._store.upsert_completed_games(account_id, batch)
				total_now = int(self._store.count_completed_games(account_id))
				newest_candidates = [g.last_move_at_ms for g in batch if g.last_move_at_ms > 0]
				if cursor is not None and cursor.newest_ms is not None:
					newest_candidates.append(cursor.newest_ms)
				oldest_candidates = [g.last_move_at_ms for g in batch if g.last_move_at_ms > 0]
				if cursor is not None and cursor.oldest_ms is not None:
					oldest_candidates.append(cursor.oldest_ms)
				exhausted_val = cursor.exhausted_older if cursor is not None else False
				if older:
					if len(batch) < batch_size or total_now == existing_before:
						exhausted_val = True
				elif cursor is None and len(batch) < batch_size:
					exhausted_val = True
				new_cursor = CompletedGameSyncCursor(
					account_id=account_id,
					newest_ms=max(newest_candidates) if newest_candidates else None,
					oldest_ms=min(oldest_candidates) if oldest_candidates else None,
					exhausted_older=exhausted_val,
					total_synced=total_now,
					last_sync_at=now,
				)
				self._store.save_game_sync_cursor(new_cursor)
				page = self._query_store_page(account_id, limit=self._page_size)
			exhausted = new_cursor.exhausted_older
			page_items = page.items
			total_after = page.total_downloaded
		else:
			if batch:
				self._store.upsert_completed_games(account_id, batch)
			page = self._query_store_page(account_id, limit=self._page_size)
			new_cursor = cursor
			exhausted = cursor.exhausted_older if cursor is not None else False
			page_items = page.items
			total_after = page.total_downloaded

		emit_snap: DataSnapshot[tuple[CompletedGameSummary, ...]] | None = None
		emit_listeners: tuple[Callable[[DataSnapshot[tuple[CompletedGameSummary, ...]]], None], ...] = ()
		run_again = False
		with self._lock:
			self._sync_in_flight = False
			current = self._account.state()
			if (
				generation != self._generation
				or current.account_id != account_id
				or current.session_generation != session_gen
			):
				return False
			run_again = self._pending_refresh
			self._pending_refresh = False
			self._total_downloaded = total_after
			self._sync_cursor = new_cursor
			if error_msg is None:
				self._snapshot = DataSnapshot(
					items=page_items,
					has_value=True,
					dataset_identity="completed_games",
					account_identity=account_id,
					revision=self._snapshot.revision + 1,
					fetched_at=now,
					freshness=DataFreshness.FRESH,
					synchronization_state=(
						SynchronizationState.FRESH if exhausted else SynchronizationState.PARTIAL
					),
					completeness="complete" if exhausted else "partial",
					refresh_in_progress=False,
					next_refresh_eligible_at=now + self._policy.fresh_ttl_seconds,
					last_error=None,
					source="network",
				)
			else:
				has_val = bool(page_items) or total_after > 0 or self._snapshot.has_value
				self._snapshot = DataSnapshot(
					items=page_items,
					has_value=has_val,
					dataset_identity="completed_games",
					account_identity=account_id,
					revision=self._snapshot.revision + 1,
					fetched_at=self._snapshot.fetched_at,
					freshness=DataFreshness.STALE if has_val else DataFreshness.MISSING,
					synchronization_state=(
						SynchronizationState.OFFLINE
						if (offline and has_val)
						else SynchronizationState.STALE
						if has_val
						else SynchronizationState.UNAVAILABLE
					),
					completeness="partial" if has_val else "unknown",
					refresh_in_progress=False,
					last_error=error_msg,
					source="persistent" if has_val else self._snapshot.source,
				)
			emit_snap = self._snapshot
			emit_listeners = tuple(self._listeners)
		if emit_snap is not None:
			_emit_snapshot(emit_snap, emit_listeners, self._dispatch)
		return run_again

	def _abandon_batch(self, generation: int, account_id: str, session_gen: int) -> None:
		"""Clear an abandoned batch without persisting anything it had not applied.

		Cancellation is not failure: the previous persisted rows stay authoritative,
		the cursor keeps its boundary, and a later refresh re-reads the same window.
		Only the "refreshing" flag must be withdrawn so the UI stops waiting.
		"""
		emit_snap: DataSnapshot[tuple[CompletedGameSummary, ...]] | None = None
		emit_listeners: tuple[Callable[[DataSnapshot[tuple[CompletedGameSummary, ...]]], None], ...] = ()
		with self._lock:
			self._sync_in_flight = False
			# A cancelled batch must not start its deferred refresh: the work was
			# abandoned because the account, session or runtime went away.
			self._pending_refresh = False
			current = self._account.state()
			if (
				generation != self._generation
				or current.account_id != account_id
				or current.session_generation != session_gen
			):
				return
			self._snapshot = DataSnapshot(
				items=self._snapshot.items,
				has_value=self._snapshot.has_value,
				dataset_identity="completed_games",
				account_identity=account_id,
				revision=self._snapshot.revision + 1,
				fetched_at=self._snapshot.fetched_at,
				freshness=self._snapshot.freshness,
				synchronization_state=self._snapshot.synchronization_state,
				completeness=self._snapshot.completeness,
				refresh_in_progress=False,
				last_error=self._snapshot.last_error,
				source=self._snapshot.source,
			)
			emit_snap = self._snapshot
			emit_listeners = tuple(self._listeners)
		if emit_snap is not None:
			_emit_snapshot(emit_snap, emit_listeners, self._dispatch)

	def ingest_finished_game(self, game_id: str) -> None:
		"""Fetch and insert one newly completed game triggered by GAME_FINISH."""
		state = self._account.state()
		client = self._account.authenticated_client()
		if not state.is_verified or client is None or not state.account_id or not state.username:
			return
		try:
			cleaned_id = validate_completed_game_id(game_id)
		except ValueError:
			return
		account_id = state.account_id
		username = state.username
		session_gen = state.session_generation
		gen = self._generation

		def work() -> None:
			history = LichessGameHistory(client)
			try:
				summary = self._gateway.execute(
					RequestIdentity(
						method="GET",
						endpoint=f"/game/export/{cleaned_id}",
						params=(("format", "json"),),
						accept="application/json",
						account_partition=account_id,
						auth_partition="authenticated",
						semantics="read",
					),
					lambda: history.fetch_game_summary(
						cleaned_id,
						account_username=username,
						account_id=account_id,
					),
					priority=RequestPriority.RECONCILIATION,
				)
			except (LichessAPIError, OSError, TimeoutError, ValueError):
				self.refresh_recent(force=True, priority=RequestPriority.RECONCILIATION)
				return

			self._apply_finished_game(gen, account_id, session_gen, summary)

		token = getattr(client, "token", None)
		if self._runtime is not None and self._async_history_factory is not None and token:
			self._submission = self._runtime.submit(
				lambda: self._ingest_async(
					token=token,
					account_id=account_id,
					username=username,
					session_gen=session_gen,
					generation=gen,
					game_id=cleaned_id,
				),
				name="ChessBeaconGameFinishSync",
				owner="lichess.repositories",
			)
			return
		self._executor(work, "ChessBeaconGameFinishSync")

	async def _ingest_async(
		self,
		*,
		token: str,
		account_id: str,
		username: str,
		session_gen: int,
		generation: int,
		game_id: str,
	) -> None:
		"""Fetch one finished game on the loop and persist it off the loop."""
		api = self._async_history_factory(token, account_id)  # type: ignore[misc]
		try:
			summary = await api.fetch_game_summary(
				game_id,
				account_username=username,
				account_id=account_id,
				priority=RequestPriority.RECONCILIATION,
			)
		except asyncio.CancelledError:
			raise
		except (LichessAPIError, OSError, TimeoutError, ValueError):
			# The single-game export failed, so fall back to the batch refresh,
			# exactly as the thread path does.
			self.refresh_recent(force=True, priority=RequestPriority.RECONCILIATION)
			return
		await self._blocking.run_database(
			self._apply_finished_game, generation, account_id, session_gen, summary
		)

	def _apply_finished_game(
		self,
		generation: int,
		account_id: str,
		session_gen: int,
		summary: CompletedGameSummary,
	) -> None:
		"""Insert one finished game and advance the sync boundary atomically under the fence."""
		with self._lock:
			current = self._account.state()
			if (
				generation != self._generation
				or current.account_id != account_id
				or current.session_generation != session_gen
			):
				return
		now = self._wall_clock()
		commit_finished_fn = getattr(self._store, "commit_finished_game", None)
		if callable(commit_finished_fn):
			new_cursor, page = commit_finished_fn(
				account_id,
				summary,
				now=now,
				page_limit=self._page_size,
			)
		else:
			self._store.upsert_completed_games(account_id, (summary,))
			cursor = self._store.get_game_sync_cursor(account_id)
			total = int(self._store.count_completed_games(account_id))
			newest = max(
				filter(None, [summary.last_move_at_ms, cursor.newest_ms if cursor else None]),
				default=None,
			)
			oldest = min(
				filter(None, [summary.last_move_at_ms, cursor.oldest_ms if cursor else None]),
				default=None,
			)
			new_cursor = CompletedGameSyncCursor(
				account_id=account_id,
				newest_ms=newest,
				oldest_ms=oldest,
				exhausted_older=cursor.exhausted_older if cursor else False,
				total_synced=total,
				last_sync_at=now,
			)
			self._store.save_game_sync_cursor(new_cursor)
			page = self._query_store_page(account_id, limit=self._page_size)
		emit_snap: DataSnapshot[tuple[CompletedGameSummary, ...]] | None = None
		emit_listeners: tuple[Callable[[DataSnapshot[tuple[CompletedGameSummary, ...]]], None], ...] = ()
		with self._lock:
			current = self._account.state()
			if (
				generation != self._generation
				or current.account_id != account_id
				or current.session_generation != session_gen
			):
				return
			self._sync_cursor = new_cursor
			self._total_downloaded = page.total_downloaded
			self._snapshot = DataSnapshot(
				items=page.items,
				has_value=True,
				dataset_identity="completed_games",
				account_identity=account_id,
				revision=self._snapshot.revision + 1,
				fetched_at=now,
				freshness=DataFreshness.FRESH,
				synchronization_state=self._snapshot.synchronization_state,
				completeness=self._snapshot.completeness,
				refresh_in_progress=self._sync_in_flight,
				source="event",
			)
			emit_snap = self._snapshot
			emit_listeners = tuple(self._listeners)
		if emit_snap is not None:
			_emit_snapshot(emit_snap, emit_listeners, self._dispatch)

	def _apply_unauthenticated_restore(
		self,
		generation: int,
	) -> tuple[
		DataSnapshot[tuple[CompletedGameSummary, ...]] | None,
		tuple[Callable[[DataSnapshot[tuple[CompletedGameSummary, ...]]], None], ...],
	]:
		with self._lock:
			if generation != self._generation:
				return None, ()
			self._sync_cursor = None
			self._total_downloaded = 0
			self._snapshot = DataSnapshot(
				items=(),
				has_value=False,
				dataset_identity="completed_games",
				account_identity=None,
				revision=self._snapshot.revision + 1,
				synchronization_state=SynchronizationState.AUTHORIZATION_REQUIRED,
			)
			return self._snapshot, tuple(self._listeners)

	def _commit_restore_projection(
		self,
		generation: int,
		account_id: str,
		page: CompletedGamesPage,
		cursor: CompletedGameSyncCursor | None,
		*,
		stale: bool,
	) -> tuple[
		DataSnapshot[tuple[CompletedGameSummary, ...]] | None,
		tuple[Callable[[DataSnapshot[tuple[CompletedGameSummary, ...]]], None], ...],
	]:
		now = self._wall_clock()
		has_val = bool(page.items) or page.total_downloaded > 0 or (cursor is not None)
		is_fresh = (
			not stale
			and cursor is not None
			and cursor.last_sync_at is not None
			and (now - cursor.last_sync_at) < self._policy.fresh_ttl_seconds
		)
		sync_state = SynchronizationState.UNLOADED
		if has_val:
			sync_state = SynchronizationState.FRESH if is_fresh else SynchronizationState.STALE
		with self._lock:
			state = self._account.state()
			target_id = state.account_id if state.has_usable_identity else None
			if generation != self._generation or target_id != account_id:
				return None, ()
			self._sync_cursor = cursor
			self._total_downloaded = max(page.total_downloaded, cursor.total_synced if cursor else 0)
			self._snapshot = DataSnapshot(
				items=page.items,
				has_value=has_val,
				dataset_identity="completed_games",
				account_identity=account_id,
				revision=self._snapshot.revision + 1,
				fetched_at=cursor.last_sync_at if cursor is not None else None,
				freshness=(
					DataFreshness.FRESH
					if is_fresh
					else DataFreshness.STALE
					if has_val
					else DataFreshness.MISSING
				),
				synchronization_state=sync_state,
				completeness=(
					"complete"
					if (cursor is not None and cursor.exhausted_older)
					else "partial"
					if has_val
					else "unknown"
				),
				source="persistent" if has_val else "none",
			)
			return self._snapshot, tuple(self._listeners)

	def _restore_for_account(
		self,
		state: AccountStateSnapshot,
		*,
		stale: bool = False,
		bump_generation: bool = False,
	) -> tuple[
		DataSnapshot[tuple[CompletedGameSummary, ...]] | None,
		tuple[Callable[[DataSnapshot[tuple[CompletedGameSummary, ...]]], None], ...],
	]:
		with self._lock:
			if bump_generation:
				self._generation += 1
				self._pending_refresh = False
			if not state.has_usable_identity or not state.account_id:
				self._sync_cursor = None
				self._total_downloaded = 0
				self._snapshot = DataSnapshot(
					items=(),
					has_value=False,
					dataset_identity="completed_games",
					account_identity=None,
					revision=self._snapshot.revision + 1,
					synchronization_state=SynchronizationState.AUTHORIZATION_REQUIRED,
				)
				return self._snapshot, tuple(self._listeners)
			account_id = state.account_id
			gen = self._generation
			if not _store_ready(self._store) or (bump_generation and self._blocking.database is not None and self._runtime is not None):
				self._sync_cursor = None
				self._total_downloaded = 0
				self._snapshot = DataSnapshot(
					items=(),
					has_value=False,
					dataset_identity="completed_games",
					account_identity=account_id,
					revision=self._snapshot.revision + 1,
					synchronization_state=SynchronizationState.UNLOADED,
				)
				if _store_ready(self._store) and self._runtime is not None:
					self._restore_submission = self._runtime.submit_quietly(
						self.restore_from_store_async,
						name="ChessBeaconCompletedGamesRestore",
						owner="lichess.repositories",
					)
				return self._snapshot, tuple(self._listeners)
		try:
			page, cursor = self._read_restore_projection(account_id, self._page_size)
		except StorageNotReadyError:
			return None, ()
		return self._commit_restore_projection(gen, account_id, page, cursor, stale=stale)

	def _on_account_changed(self, state: AccountStateSnapshot) -> None:
		emit_snap: DataSnapshot[tuple[CompletedGameSummary, ...]] | None = None
		emit_listeners: tuple[Callable[[DataSnapshot[tuple[CompletedGameSummary, ...]]], None], ...] = ()
		schedule_async_restore = False
		with self._lock:
			target_id = state.account_id if state.has_usable_identity else None
			if target_id == self._snapshot.account_identity:
				return
			self._generation += 1
			self._sync_in_flight = False
			self._pending_refresh = False
			if target_id is None:
				self._sync_cursor = None
				self._total_downloaded = 0
				self._snapshot = DataSnapshot(
					items=(),
					has_value=False,
					dataset_identity="completed_games",
					account_identity=None,
					revision=self._snapshot.revision + 1,
					synchronization_state=SynchronizationState.AUTHORIZATION_REQUIRED,
				)
				emit_snap = self._snapshot
				emit_listeners = tuple(self._listeners)
			elif self._runtime is not None and self._blocking.database is not None and _store_ready(self._store):
				self._sync_cursor = None
				self._total_downloaded = 0
				self._snapshot = DataSnapshot(
					items=(),
					has_value=False,
					dataset_identity="completed_games",
					account_identity=target_id,
					revision=self._snapshot.revision + 1,
					synchronization_state=SynchronizationState.UNLOADED,
				)
				emit_snap = self._snapshot
				emit_listeners = tuple(self._listeners)
				schedule_async_restore = True
		if schedule_async_restore and self._runtime is not None:
			self._restore_submission = self._runtime.submit_quietly(
				self.restore_from_store_async,
				name="ChessBeaconCompletedGamesRestore",
				owner="lichess.repositories",
			)
		elif target_id is not None and not schedule_async_restore:
			emit_snap, emit_listeners = self._restore_for_account(state)
		if emit_snap is not None:
			_emit_snapshot(emit_snap, emit_listeners, self._dispatch)

	def _on_account_event(self, event: AccountEvent) -> None:
		if event.kind is AccountEventKind.GAME_FINISH:
			self.ingest_finished_game(event.entity_id)

	def close(self) -> None:
		self._unsub_account()
		self._unsub_events()
		submission = self._submission
		self._submission = None
		if submission is not None:
			submission.cancel()
		restore_submission = self._restore_submission
		self._restore_submission = None
		if restore_submission is not None:
			restore_submission.cancel()


class _AsyncPgnSource(Protocol):
	"""Minimal coroutine PGN-export API the repository needs."""

	async def fetch_pgn(
		self,
		game_id: str,
		*,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> str: ...


class GameExportRepository:
	"""Validated persistent + memory repository for individual completed-game PGN exports."""

	def __init__(
		self,
		account_service: LichessAccountService,
		store: PersistentLichessStore,
		gateway: LichessApiGateway,
		*,
		clock: Callable[[], float] = monotonic,
		runtime: ApplicationRuntime | None = None,
		blocking: BlockingContexts = EMPTY_CONTEXTS,
		async_client_factory: Callable[[str | None, str | None], _AsyncPgnSource] | None = None,
	) -> None:
		self._account = account_service
		self._store = store
		self._gateway = gateway
		self._runtime = runtime
		self._blocking = blocking
		self._async_client_factory = async_client_factory
		self._memory = LichessDataCache(capacity=64, clock=clock)
		self._policy = DEFAULT_DATASET_POLICIES["game_export_pgn"]

	@property
	def supports_async(self) -> bool:
		"""True when a download can run as a task on the application runtime."""
		return self._runtime is not None and self._async_client_factory is not None

	def get_memory_cached_pgn(self, game_id: str, *, account_id: str | None = None) -> str | None:
		"""Return a fresh PGN from the process memory cache only (never touches native DB)."""
		cleaned = validate_completed_game_id(game_id)
		namespace = _account_namespace(account_id)
		mem = self._memory.get_fresh((namespace, "game-pgn", cleaned))
		return mem.value if mem is not None else None

	def get_cached_pgn(self, game_id: str, *, account_id: str | None = None) -> str | None:
		cleaned = validate_completed_game_id(game_id)
		namespace = _account_namespace(account_id)
		key = (namespace, "game-pgn", cleaned)
		mem = self._memory.get_fresh(key)
		if mem is not None:
			return mem.value
		if not _store_ready(self._store):
			return None
		return self._load_and_validate_stored_pgn(cleaned, account_id, key)

	def _load_and_validate_stored_pgn(
		self,
		cleaned: str,
		account_id: str | None,
		key: tuple[str, str, str],
	) -> str | None:
		"""Read and validate one cached PGN from persistent storage outside the UI thread."""
		if not _store_ready(self._store):
			return None
		try:
			stored = self._store.get_game_pgn(cleaned, account_id=account_id)
		except StorageNotReadyError:
			return None
		if stored is None:
			return None
		pgn_text, _fetched_at = stored
		try:
			PGNReview.from_text(pgn_text)
		except ValueError:
			return None
		self._memory.put(key, pgn_text, ttl_seconds=self._policy.fresh_ttl_seconds)
		return pgn_text

	def fetch_pgn(
		self,
		game_id: str,
		*,
		account_id: str | None = None,
		force_refresh: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> str:
		cleaned = validate_completed_game_id(game_id)
		if not force_refresh:
			cached = self.get_cached_pgn(cleaned, account_id=account_id)
			if cached is not None:
				return cached

		namespace = _account_namespace(account_id)
		key = (namespace, "game-pgn", cleaned)
		gen = self._memory.begin_refresh(key)
		client = self._account.authenticated_client() if account_id else None
		api = client or self._gateway.public_client

		def download() -> str:
			pgn = api.get_text(f"/game/export/{cleaned}", accept=PGN_ACCEPT)
			if not pgn.strip():
				raise ValueError("Lichess returned an empty game export")
			PGNReview.from_text(pgn)
			return pgn

		pgn = self._gateway.execute(
			RequestIdentity(
				method="GET",
				endpoint=f"/game/export/{cleaned}",
				accept=PGN_ACCEPT,
				account_partition=namespace,
				auth_partition="authenticated" if client is not None else "public",
				semantics="read",
			),
			download,
			priority=priority,
			deduplicable=True,
		)
		# Commit only if validated and refresh generation was not superseded.
		if self._memory.put_if_current(key, gen, pgn, ttl_seconds=self._policy.fresh_ttl_seconds):
			self._store.save_game_pgn(cleaned, pgn, account_id=account_id)
		return pgn

	async def fetch_pgn_async(
		self,
		game_id: str,
		*,
		account_id: str | None = None,
		force_refresh: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> str:
		"""Coroutine twin of :meth:`fetch_pgn`, executing persistent reads/validation on the DB worker."""
		cleaned = validate_completed_game_id(game_id)
		namespace = _account_namespace(account_id)
		key = (namespace, "game-pgn", cleaned)
		if not force_refresh:
			mem_cached = self.get_memory_cached_pgn(cleaned, account_id=account_id)
			if mem_cached is not None:
				return mem_cached
			if _store_ready(self._store):
				stored = await self._blocking.run_database(
					self._load_and_validate_stored_pgn,
					cleaned,
					account_id,
					key,
				)
				if stored is not None:
					return stored

		gen = self._memory.begin_refresh(key)
		client = self._account.authenticated_client() if account_id else None
		token = getattr(client, "token", None)
		api = self._async_client_factory(token if account_id else None, account_id)  # type: ignore[misc]
		pgn = await api.fetch_pgn(cleaned, priority=priority)
		await self._blocking.run_database(self._commit_download, cleaned, account_id, key, gen, pgn)
		return pgn

	async def fetch_review_async(
		self,
		game_id: str,
		*,
		account_id: str | None = None,
		force_refresh: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> tuple[str, PGNReview]:
		"""Fetch/load, validate, and build PGNReview off the UI thread."""
		pgn = await self.fetch_pgn_async(
			game_id,
			account_id=account_id,
			force_refresh=force_refresh,
			priority=priority,
		)
		review = await self._blocking.run_database(PGNReview.from_text, pgn)
		return pgn, review

	async def save_pgn_async(
		self,
		game_id: str,
		destination: str | Path,
		*,
		account_id: str | None = None,
		force_refresh: bool = False,
	) -> str:
		"""Fetch one export and write it atomically, off the caller's thread.

		This is the coroutine twin of "download then save" that *save PGN* used to
		run on a worker thread. The write is a bounded local file operation with
		no network, awaited inside the coroutine that owns the export, so a
		cancelled save leaves the previous file untouched: the writer replaces the
		destination only after the temporary file is complete.
		"""
		pgn = await self.fetch_pgn_async(
			game_id,
			account_id=account_id,
			force_refresh=force_refresh,
		)
		await asyncio.to_thread(write_pgn_atomically, Path(destination), pgn)
		return pgn

	def _commit_download(
		self,
		cleaned: str,
		account_id: str | None,
		key: tuple[str, str, str],
		gen: int,
		pgn: str,
	) -> None:
		"""Validate one download and persist it if its refresh generation is current."""
		PGNReview.from_text(pgn)
		if self._memory.put_if_current(key, gen, pgn, ttl_seconds=self._policy.fresh_ttl_seconds):
			self._store.save_game_pgn(cleaned, pgn, account_id=account_id)

	def invalidate_memory(self) -> None:
		self._memory.clear()


class _AsyncTournamentSource(Protocol):
	"""Minimal coroutine arena-index API the repository refresh needs."""

	async def current_tournaments(
		self,
		*,
		force_refresh: bool = False,
		refresh_generation: int | None = None,
	) -> tuple[ArenaTournament, ...]: ...


class ArenaRepository:
	"""Shared public repository for Arena tournament index and short-lived game discovery."""

	def __init__(
		self,
		store: PersistentLichessStore,
		gateway: LichessApiGateway,
		*,
		memory_cache: LichessDataCache | None = None,
		executor: Callable[[Callable[[], None], str], None] = _default_executor,
		dispatch: Callable[[Callable[[], None]], None] | None = None,
		clock: Callable[[], float] = monotonic,
		wall_clock: Callable[[], float] | None = None,
		runtime: ApplicationRuntime | None = None,
		blocking: BlockingContexts = EMPTY_CONTEXTS,
		async_client_factory: Callable[[], _AsyncTournamentSource] | None = None,
		defer_restore: bool = False,
	) -> None:
		self._store = store
		self._gateway = gateway
		self._memory = memory_cache or LichessDataCache(capacity=64, clock=clock)
		self._executor = executor
		self._dispatch = dispatch
		self._wall_clock = wall_clock or (lambda: 0.0)
		self._runtime = runtime
		self._blocking = blocking
		self._async_client_factory = async_client_factory
		self._submission: Submission | None = None
		self._policy = DEFAULT_DATASET_POLICIES["arena_tournaments"]
		self._client = LichessTournamentClient(
			transport=gateway.transport,
			cache=self._memory,
			gateway=gateway,
		)
		self._lock = threading.RLock()
		self._generation = 0
		self._refresh_in_flight = False
		self._listeners: list[Callable[[DataSnapshot[tuple[ArenaTournament, ...]]], None]] = []
		if not defer_restore and _store_ready(self._store):
			self._snapshot = self._restore_initial_snapshot()
		else:
			self._snapshot = DataSnapshot(
				items=(),
				has_value=False,
				dataset_identity="arena_tournaments",
				account_identity=None,
			)

	async def restore_from_store_async(self) -> None:
		if not _store_ready(self._store):
			return
		with self._lock:
			gen = self._generation
		try:
			restored = await self._blocking.run_database(self._restore_initial_snapshot)
		except StorageNotReadyError:
			return
		emit_snap: DataSnapshot[tuple[ArenaTournament, ...]] | None = None
		emit_listeners: tuple[Callable[[DataSnapshot[tuple[ArenaTournament, ...]]], None], ...] = ()
		with self._lock:
			if gen != self._generation or self._snapshot.source == "network":
				return
			self._snapshot = restored
			emit_snap = self._snapshot
			emit_listeners = tuple(self._listeners)
		if emit_snap is not None:
			_emit_snapshot(emit_snap, emit_listeners, self._dispatch)

	def _restore_initial_snapshot(self) -> DataSnapshot[tuple[ArenaTournament, ...]]:
		if not _store_ready(self._store):
			return DataSnapshot(
				items=(),
				has_value=False,
				dataset_identity="arena_tournaments",
				account_identity=None,
			)
		record = self._store.get_dataset(namespace="public", dataset_key="arena_tournaments")
		if record is None or not isinstance(record.payload, list):
			return DataSnapshot(
				items=(),
				has_value=False,
				dataset_identity="arena_tournaments",
				account_identity=None,
			)
		try:
			tournaments = tuple(
				ArenaTournament(
					id=str(item["id"]),
					name=str(item["name"]),
					variant=str(item["variant"]) if item.get("variant") is not None else None,
					players=_optional_int(item.get("players")),
					clock_seconds=_optional_int(item.get("clock_seconds")),
					increment_seconds=_optional_int(item.get("increment_seconds")),
				)
				for item in record.payload
				if isinstance(item, dict)
			)
		except (KeyError, TypeError, ValueError):
			return DataSnapshot(items=(), has_value=False, dataset_identity="arena_tournaments")
		now = self._wall_clock()
		fresh = now < record.expires_at
		return DataSnapshot(
			items=tournaments,
			has_value=True,
			dataset_identity="arena_tournaments",
			revision=record.revision,
			fetched_at=record.fetched_at,
			freshness=DataFreshness.FRESH if fresh else DataFreshness.STALE,
			synchronization_state=SynchronizationState.FRESH if fresh else SynchronizationState.STALE,
			completeness="complete",
			source="persistent",
		)

	@property
	def client(self) -> LichessTournamentClient:
		return self._client

	def snapshot(self) -> DataSnapshot[tuple[ArenaTournament, ...]]:
		with self._lock:
			return self._snapshot

	def subscribe(
		self,
		listener: Callable[[DataSnapshot[tuple[ArenaTournament, ...]]], None],
	) -> Callable[[], None]:
		with self._lock:
			if listener not in self._listeners:
				self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def invalidate(self) -> None:
		with self._lock:
			self._generation += 1
			self._memory.invalidate(("public", "arena-tournaments", "started"))
			self._snapshot = DataSnapshot(
				items=self._snapshot.items,
				has_value=self._snapshot.has_value,
				dataset_identity="arena_tournaments",
				revision=self._snapshot.revision + 1,
				fetched_at=self._snapshot.fetched_at,
				freshness=DataFreshness.STALE if self._snapshot.has_value else DataFreshness.MISSING,
				synchronization_state=SynchronizationState.STALE if self._snapshot.has_value else SynchronizationState.UNLOADED,
				source=self._snapshot.source,
			)
			snap = self._snapshot
			listeners = tuple(self._listeners)
		_emit_snapshot(snap, listeners, self._dispatch)

	def invalidate_after_clear(self) -> None:
		with self._lock:
			self._generation += 1
			self._memory.clear()
			self._snapshot = DataSnapshot(
				items=(),
				has_value=False,
				dataset_identity="arena_tournaments",
				revision=self._snapshot.revision + 1,
			)
			snap = self._snapshot
			listeners = tuple(self._listeners)
		_emit_snapshot(snap, listeners, self._dispatch)

	def refresh(
		self,
		*,
		force: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> None:
		with self._lock:
			if self._refresh_in_flight:
				return
			if (
				not force
				and self._snapshot.has_value
				and self._snapshot.fetched_at is not None
				and (self._wall_clock() - self._snapshot.fetched_at) < self._policy.fresh_ttl_seconds
			):
				return
			self._refresh_in_flight = True
			self._generation += 1
			gen = self._generation
			self._snapshot = DataSnapshot(
				items=self._snapshot.items,
				has_value=self._snapshot.has_value,
				dataset_identity="arena_tournaments",
				revision=self._snapshot.revision + 1,
				fetched_at=self._snapshot.fetched_at,
				freshness=self._snapshot.freshness,
				synchronization_state=(
					SynchronizationState.REFRESHING
					if self._snapshot.has_value
					else SynchronizationState.LOADING_INITIAL
				),
				refresh_in_progress=True,
				last_error=None,
				source=self._snapshot.source,
			)
			snap = self._snapshot
			listeners = tuple(self._listeners)
		_emit_snapshot(snap, listeners, self._dispatch)

		if self._runtime is not None and self._async_client_factory is not None:
			# The completion writes the persistent dataset, so it runs on the default
			# executor rather than on the loop (see the active-games marker write).
			self._submission = self._runtime.submit(
				lambda: self._refresh_async(gen),
				name="ChessBeaconArenaIndexSync",
				owner="lichess.repositories",
			)
			return
		self._executor(lambda: self._refresh_inline(gen), "ChessBeaconArenaIndexSync")

	def _refresh_inline(self, gen: int) -> None:
		tournaments: tuple[ArenaTournament, ...] | None = None
		error_msg: str | None = None
		offline = False
		try:
			tournaments = self._client.current_tournaments(force_refresh=True)
		except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
			error_msg = str(error)
			offline = _is_network_unavailable(error)
		self._complete_refresh(gen, tournaments, error_msg, offline)

	async def _refresh_async(self, gen: int) -> None:
		assert self._async_client_factory is not None
		api = self._async_client_factory()
		tournaments: tuple[ArenaTournament, ...] | None = None
		error_msg: str | None = None
		offline = False
		try:
			tournaments = await api.current_tournaments(force_refresh=True)
		except asyncio.CancelledError:
			await self._blocking.run_database(self._complete_refresh, gen, None, None, False)
			raise
		except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
			error_msg = str(error)
			offline = _is_network_unavailable(error)
		await self._blocking.run_database(
			self._complete_refresh, gen, tournaments, error_msg, offline
		)

	def _complete_refresh(
		self,
		gen: int,
		tournaments: tuple[ArenaTournament, ...] | None,
		error_msg: str | None,
		offline: bool,
	) -> None:
		"""Apply one index refresh under the generation fence.

		Runs on the executor (or on the default executor for the coroutine path)
		because it writes the persistent dataset.
		"""
		emit_snap: DataSnapshot[tuple[ArenaTournament, ...]] | None = None
		emit_listeners: tuple[Callable[[DataSnapshot[tuple[ArenaTournament, ...]]], None], ...] = ()
		with self._lock:
			self._refresh_in_flight = False
			if gen != self._generation:
				return
			if tournaments is not None:
				now = self._wall_clock()
				rev = self._snapshot.revision + 1
				if _store_ready(self._store):
					self._store.put_dataset(
						namespace="public",
						dataset_key="arena_tournaments",
						dataset_kind=self._policy.dataset_kind,
						payload=[
							{
								"id": tournament.id,
								"name": tournament.name,
								"variant": tournament.variant,
								"players": tournament.players,
								"clock_seconds": tournament.clock_seconds,
								"increment_seconds": tournament.increment_seconds,
							}
							for tournament in tournaments
						],
						revision=rev,
						ttl_seconds=self._policy.fresh_ttl_seconds,
						max_retention_seconds=self._policy.max_retention_seconds,
					)
				self._snapshot = DataSnapshot(
					items=tournaments,
					has_value=True,
					dataset_identity="arena_tournaments",
					revision=rev,
					fetched_at=now,
					freshness=DataFreshness.FRESH,
					synchronization_state=SynchronizationState.FRESH,
					completeness="complete",
					refresh_in_progress=False,
					next_refresh_eligible_at=now + self._policy.fresh_ttl_seconds,
					last_error=None,
					source="network",
				)
			else:
				self._snapshot = DataSnapshot(
					items=self._snapshot.items,
					has_value=self._snapshot.has_value,
					dataset_identity="arena_tournaments",
					revision=self._snapshot.revision + 1,
					fetched_at=self._snapshot.fetched_at,
					freshness=DataFreshness.STALE if self._snapshot.has_value else DataFreshness.MISSING,
					synchronization_state=(
						SynchronizationState.OFFLINE
						if (offline and self._snapshot.has_value)
						else SynchronizationState.STALE
						if self._snapshot.has_value
						else SynchronizationState.UNAVAILABLE
					),
					refresh_in_progress=False,
					last_error=error_msg,
					source=self._snapshot.source,
				)
			emit_snap = self._snapshot
			emit_listeners = tuple(self._listeners)
		if emit_snap is not None:
			_emit_snapshot(emit_snap, emit_listeners, self._dispatch)

	def close(self) -> None:
		submission = self._submission
		self._submission = None
		if submission is not None:
			submission.cancel()


class _AsyncBroadcastIndexSource(Protocol):
	"""Minimal coroutine broadcast client the index refresh needs."""

	async def list_official(
		self,
		*,
		force_refresh: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> tuple[BroadcastTournament, ...]: ...


class BroadcastRepository:
	"""Normalized, persistent repository for official broadcast index, details, and completed rounds."""

	def __init__(
		self,
		account_service: LichessAccountService,
		store: PersistentLichessStore,
		gateway: LichessApiGateway,
		*,
		memory_cache: LichessDataCache | None = None,
		executor: Callable[[Callable[[], None], str], None] = _default_executor,
		dispatch: Callable[[Callable[[], None]], None] | None = None,
		wall_clock: Callable[[], float] | None = None,
		runtime: ApplicationRuntime | None = None,
		blocking: BlockingContexts = EMPTY_CONTEXTS,
		async_index_factory: Callable[[], _AsyncBroadcastIndexSource] | None = None,
		defer_restore: bool = False,
	) -> None:
		self._account = account_service
		self._store = store
		self._gateway = gateway
		self._memory = memory_cache or LichessDataCache(capacity=128)
		self._executor = executor
		self._dispatch = dispatch
		self._wall_clock = wall_clock or (lambda: 0.0)
		self._runtime = runtime
		self._blocking = blocking
		self._async_index_factory = async_index_factory
		self._submission: Submission | None = None
		self._index_policy = DEFAULT_DATASET_POLICIES["official_broadcast_index"]
		self._detail_policy = DEFAULT_DATASET_POLICIES["broadcast_tournament_details"]
		self._round_policy = DEFAULT_DATASET_POLICIES["broadcast_round_details"]
		self._pgn_policy = DEFAULT_DATASET_POLICIES["broadcast_completed_round_pgn"]
		self._search_policy = DEFAULT_DATASET_POLICIES["broadcast_search"]
		self._lock = threading.RLock()
		self._index_generation = 0
		self._index_refresh_in_flight = False
		self._listeners: list[Callable[[DataSnapshot[tuple[BroadcastTournament, ...]]], None]] = []
		if not defer_restore and _store_ready(self._store):
			self._index_snapshot = self._restore_official_index()
		else:
			self._index_snapshot = DataSnapshot(
				items=(),
				has_value=False,
				dataset_identity="official_broadcast_index",
			)

	async def restore_from_store_async(self) -> None:
		if not _store_ready(self._store):
			return
		with self._lock:
			gen = self._index_generation
		try:
			restored = await self._blocking.run_database(self._restore_official_index)
		except StorageNotReadyError:
			return
		emit_snap: DataSnapshot[tuple[BroadcastTournament, ...]] | None = None
		emit_listeners: tuple[Callable[[DataSnapshot[tuple[BroadcastTournament, ...]]], None], ...] = ()
		with self._lock:
			if gen != self._index_generation or self._index_snapshot.source == "network":
				return
			self._index_snapshot = restored
			emit_snap = self._index_snapshot
			emit_listeners = tuple(self._listeners)
		if emit_snap is not None:
			_emit_snapshot(emit_snap, emit_listeners, self._dispatch)

	def _restore_official_index(self) -> DataSnapshot[tuple[BroadcastTournament, ...]]:
		if not _store_ready(self._store):
			return DataSnapshot(
				items=(),
				has_value=False,
				dataset_identity="official_broadcast_index",
			)
		loaded = self._store.load_broadcast_index(namespace="public", dataset_key="official_broadcast_index")
		if loaded is None:
			return DataSnapshot(
				items=(),
				has_value=False,
				dataset_identity="official_broadcast_index",
			)
		events, record = loaded
		now = self._wall_clock()
		fresh = now < record.expires_at
		return DataSnapshot(
			items=events,
			has_value=True,
			dataset_identity="official_broadcast_index",
			revision=record.revision,
			fetched_at=record.fetched_at,
			freshness=DataFreshness.FRESH if fresh else DataFreshness.STALE,
			synchronization_state=SynchronizationState.FRESH if fresh else SynchronizationState.STALE,
			completeness="complete",
			source="persistent",
		)

	def official_index_snapshot(self) -> DataSnapshot[tuple[BroadcastTournament, ...]]:
		with self._lock:
			return self._index_snapshot

	def subscribe_official_index(
		self,
		listener: Callable[[DataSnapshot[tuple[BroadcastTournament, ...]]], None],
	) -> Callable[[], None]:
		with self._lock:
			if listener not in self._listeners:
				self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def refresh_official_index(
		self,
		*,
		force: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> None:
		with self._lock:
			if self._index_refresh_in_flight:
				return
			if (
				not force
				and self._index_snapshot.has_value
				and self._index_snapshot.fetched_at is not None
				and (self._wall_clock() - self._index_snapshot.fetched_at) < self._index_policy.fresh_ttl_seconds
			):
				return
			self._index_refresh_in_flight = True
			self._index_generation += 1
			gen = self._index_generation
			self._index_snapshot = DataSnapshot(
				items=self._index_snapshot.items,
				has_value=self._index_snapshot.has_value,
				dataset_identity="official_broadcast_index",
				revision=self._index_snapshot.revision + 1,
				fetched_at=self._index_snapshot.fetched_at,
				freshness=self._index_snapshot.freshness,
				synchronization_state=(
					SynchronizationState.REFRESHING
					if self._index_snapshot.has_value
					else SynchronizationState.LOADING_INITIAL
				),
				refresh_in_progress=True,
				last_error=None,
				source=self._index_snapshot.source,
			)
			snap = self._index_snapshot
			listeners = tuple(self._listeners)
		_emit_snapshot(snap, listeners, self._dispatch)

		def work() -> None:
			client = LichessBroadcastClient(
				self._gateway.public_client,
				cache=self._memory,
				gateway=self._gateway,
			)
			events: tuple[BroadcastTournament, ...] | None = None
			error_msg: str | None = None
			offline = False
			cancel_event = threading.Event()
			try:
				events = client.list_official(cancel_event, force_refresh=True)
			except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
				error_msg = str(error)
				offline = _is_network_unavailable(error)

			self._complete_index_refresh(gen, events, error_msg, offline)

		if self._runtime is not None and self._async_index_factory is not None:
			self._submission = self._runtime.submit(
				lambda: self._refresh_index_async(gen, priority),
				name="ChessBeaconBroadcastIndexSync",
				owner="lichess.repositories",
			)
			return
		self._executor(work, "ChessBeaconBroadcastIndexSync")

	async def _refresh_index_async(self, gen: int, priority: RequestPriority) -> None:
		"""Read the public index on the loop, then persist it off the loop."""
		assert self._async_index_factory is not None
		client = self._async_index_factory()
		events: tuple[BroadcastTournament, ...] | None = None
		error_msg: str | None = None
		offline = False
		try:
			events = await client.list_official(force_refresh=True, priority=priority)
		except asyncio.CancelledError:
			self._abandon_index_refresh(gen)
			raise
		except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
			error_msg = str(error)
			offline = _is_network_unavailable(error)
		await self._blocking.run_database(
			self._complete_index_refresh, gen, events, error_msg, offline
		)

	def _abandon_index_refresh(self, gen: int) -> None:
		"""Withdraw the "refreshing" flag for a cancelled index read, keeping the rows."""
		emit_snap: DataSnapshot[tuple[BroadcastTournament, ...]] | None = None
		emit_listeners: tuple[Callable[[DataSnapshot[tuple[BroadcastTournament, ...]]], None], ...] = ()
		with self._lock:
			self._index_refresh_in_flight = False
			if gen != self._index_generation:
				return
			self._index_snapshot = DataSnapshot(
				items=self._index_snapshot.items,
				has_value=self._index_snapshot.has_value,
				dataset_identity="official_broadcast_index",
				revision=self._index_snapshot.revision + 1,
				fetched_at=self._index_snapshot.fetched_at,
				freshness=self._index_snapshot.freshness,
				synchronization_state=self._index_snapshot.synchronization_state,
				completeness=self._index_snapshot.completeness,
				refresh_in_progress=False,
				last_error=self._index_snapshot.last_error,
				source=self._index_snapshot.source,
			)
			emit_snap = self._index_snapshot
			emit_listeners = tuple(self._listeners)
		if emit_snap is not None:
			_emit_snapshot(emit_snap, emit_listeners, self._dispatch)

	def _complete_index_refresh(
		self,
		gen: int,
		events: tuple[BroadcastTournament, ...] | None,
		error_msg: str | None,
		offline: bool,
	) -> None:
		"""Persist and publish one index outcome under the generation fence."""
		emit_snap: DataSnapshot[tuple[BroadcastTournament, ...]] | None = None
		emit_listeners: tuple[Callable[[DataSnapshot[tuple[BroadcastTournament, ...]]], None], ...] = ()
		with self._lock:
			self._index_refresh_in_flight = False
			if gen != self._index_generation:
				return
			if events is not None:
				now = self._wall_clock()
				rev = self._index_snapshot.revision + 1
				if _store_ready(self._store):
					self._store.save_broadcast_index(
						namespace="public",
						dataset_key="official_broadcast_index",
						dataset_kind=self._index_policy.dataset_kind,
						events=events,
						revision=rev,
						ttl_seconds=self._index_policy.fresh_ttl_seconds,
						max_retention_seconds=self._index_policy.max_retention_seconds,
					)
				self._index_snapshot = DataSnapshot(
					items=events,
					has_value=True,
					dataset_identity="official_broadcast_index",
					revision=rev,
					fetched_at=now,
					freshness=DataFreshness.FRESH,
					synchronization_state=SynchronizationState.FRESH,
					completeness="complete",
					refresh_in_progress=False,
					next_refresh_eligible_at=now + self._index_policy.fresh_ttl_seconds,
					last_error=None,
					source="network",
				)
			else:
				self._index_snapshot = DataSnapshot(
					items=self._index_snapshot.items,
					has_value=self._index_snapshot.has_value,
					dataset_identity="official_broadcast_index",
					revision=self._index_snapshot.revision + 1,
					fetched_at=self._index_snapshot.fetched_at,
					freshness=DataFreshness.STALE if self._index_snapshot.has_value else DataFreshness.MISSING,
					synchronization_state=(
						SynchronizationState.OFFLINE
						if (offline and self._index_snapshot.has_value)
						else SynchronizationState.STALE
						if self._index_snapshot.has_value
						else SynchronizationState.UNAVAILABLE
					),
					refresh_in_progress=False,
					last_error=error_msg,
					source=self._index_snapshot.source,
				)
			emit_snap = self._index_snapshot
			emit_listeners = tuple(self._listeners)
		if emit_snap is not None:
			_emit_snapshot(emit_snap, emit_listeners, self._dispatch)

	def close(self) -> None:
		"""Cancel an in-flight index read; safe from any thread."""
		submission = self._submission
		self._submission = None
		if submission is not None:
			submission.cancel()

	def cached_tournament(self, tournament_id: str) -> BroadcastTournament | None:
		return self._store.get_broadcast_event(tournament_id) if _store_ready(self._store) else None

	def cached_round_details(self, round_id: str) -> BroadcastRoundDetails | None:
		return self._store.get_broadcast_round_details(round_id) if _store_ready(self._store) else None

	def cached_round(self, round_id: str) -> BroadcastRound | None:
		details = self.cached_round_details(round_id)
		return details.round if details is not None else None

	def cached_search(self, query: str, page: int = 1) -> BroadcastSearchPage | None:
		if not _store_ready(self._store):
			return None
		account_id = self._account.account_id
		namespace = _account_namespace(account_id)
		key = f"broadcast_search:{query.strip().casefold()}:{page}"
		loaded = self._store.load_broadcast_search_page(namespace=namespace, dataset_key=key)
		return loaded[0] if loaded is not None else None

	def make_discovery_port(self, authenticated_client=None, account_id: str | None = None) -> _RepositoryBroadcastDiscoveryPort:
		return _RepositoryBroadcastDiscoveryPort(self, authenticated_client, account_id)

	def invalidate_after_clear(self) -> None:
		with self._lock:
			self._index_generation += 1
			self._memory.clear()
			self._index_snapshot = DataSnapshot(
				items=(),
				has_value=False,
				dataset_identity="official_broadcast_index",
				revision=self._index_snapshot.revision + 1,
			)
			snap = self._index_snapshot
			listeners = tuple(self._listeners)
		_emit_snapshot(snap, listeners, self._dispatch)


class _RepositoryBroadcastDiscoveryPort:
	"""BroadcastDiscoveryPort adapter backed by persistent BroadcastRepository + gateway."""

	def __init__(
		self,
		repository: BroadcastRepository,
		authenticated_client=None,
		account_id: str | None = None,
	) -> None:
		self._repo = repository
		self._auth_client = authenticated_client
		self._account_id = account_id
		self._raw = LichessBroadcastClient(
			repository._gateway.public_client,
			authenticated_client,
			cache=repository._memory,
			account_id=account_id,
			gateway=repository._gateway,
		)

	def list_official(self, cancel_event, *, force_refresh: bool = False) -> tuple[BroadcastTournament, ...]:
		if not force_refresh:
			snap = self._repo.official_index_snapshot()
			if snap.has_value and snap.freshness is DataFreshness.FRESH:
				return snap.items
		events = self._raw.list_official(cancel_event, force_refresh=force_refresh)
		if not cancel_event.is_set():
			self._repo._store.save_broadcast_index(
				namespace="public",
				dataset_key="official_broadcast_index",
				dataset_kind=self._repo._index_policy.dataset_kind,
				events=events,
				revision=self._repo.official_index_snapshot().revision + 1,
				ttl_seconds=self._repo._index_policy.fresh_ttl_seconds,
				max_retention_seconds=self._repo._index_policy.max_retention_seconds,
			)
		return events

	def get_tournament(self, tournament_id: str, *, force_refresh: bool = False) -> BroadcastTournament:
		if not force_refresh:
			cached = self._repo._store.get_broadcast_event(tournament_id)
			if cached is not None and cached.metadata_completeness is MetadataCompleteness.COMPLETE:
				return cached
		event = self._raw.get_tournament(tournament_id, force_refresh=force_refresh)
		self._repo._store.upsert_broadcast_events((event,))
		return event

	def get_round(self, round_id: str, *, force_refresh: bool = False) -> BroadcastRoundDetails:
		if not force_refresh:
			cached = self._repo._store.get_broadcast_round_details(round_id)
			if cached is not None and cached.round.status is BroadcastRoundStatus.COMPLETED:
				return cached
		details = self._raw.get_round(round_id, force_refresh=force_refresh)
		self._repo._store.upsert_broadcast_round_details(details)
		return details

	def get_round_pgn(self, round_id: str, *, force_refresh: bool = False) -> tuple[BroadcastGame, ...]:
		if not force_refresh:
			cached_details = self._repo._store.get_broadcast_round_details(round_id)
			cached_pgn = self._repo._store.get_completed_broadcast_round_pgn(round_id)
			if (
				cached_details is not None
				and cached_details.round.status is BroadcastRoundStatus.COMPLETED
				and cached_pgn is not None
			):
				pgn_text, _fetched_at = cached_pgn
				games = tuple(iter_broadcast_pgn_games(pgn_text.splitlines()))
				if games:
					return games
		if self._auth_client is None:
			raise PermissionError("Connect a Lichess account with the study:read scope to export broadcast PGN")
		path = f"/api/broadcast/round/{round_id}.pgn?clocks=1"
		text = self._repo._gateway.execute(
			RequestIdentity(
				method="GET",
				endpoint=f"/api/broadcast/round/{round_id}.pgn",
				params=(("clocks", "1"),),
				accept="application/x-chess-pgn",
				account_partition=self._account_id or "account",
				auth_partition="study:read",
				semantics="read",
			),
			lambda: self._auth_client.get_text(path, accept="application/x-chess-pgn"),
			priority=RequestPriority.FOREGROUND,
		)
		games = tuple(iter_broadcast_pgn_games(text.splitlines()))
		if text.strip() and not games:
			raise ValueError("Lichess broadcast round PGN contains no valid games")
		details = self._repo._store.get_broadcast_round_details(round_id)
		if details is not None and details.round.status is BroadcastRoundStatus.COMPLETED and text.strip():
			self._repo._store.save_completed_broadcast_round_pgn(
				round_id, "", text
			)
		return games

	def search(
		self,
		query: str,
		page: int = 1,
		*,
		force_refresh: bool = False,
	) -> BroadcastSearchPage:
		namespace = _account_namespace(self._account_id)
		dataset_key = f"broadcast_search:{query.strip().casefold()}:{page}"
		if not force_refresh:
			loaded = self._repo._store.load_broadcast_search_page(
				namespace=namespace, dataset_key=dataset_key
			)
			if loaded is not None:
				search_page, record = loaded
				if self._repo._wall_clock() < record.expires_at:
					return search_page
		result = self._raw.search(query, page=page, force_refresh=force_refresh)
		self._repo._store.save_broadcast_search_page(
			namespace=namespace,
			dataset_key=dataset_key,
			page=result,
			revision=1,
			ttl_seconds=self._repo._search_policy.fresh_ttl_seconds,
			max_retention_seconds=self._repo._search_policy.max_retention_seconds,
		)
		return result
