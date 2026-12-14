"""Centralized Lichess account lifecycle, automatic restoration, and operation authorization."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import replace
from time import monotonic
from typing import Protocol

from ..application import lifecycle
from ..application.blocking import EMPTY_CONTEXTS, BlockingContexts
from ..application.lichess_platform import (
	AccountAuthStatus,
	AccountStateSnapshot,
	AuthorizationRequirement,
	PendingOperationContext,
	RequestPriority,
)
from ..application.runtime import ApplicationRuntime, Submission
from ..policies.service import (
	PolicyService,
	encode_protected_account_marker,
	protected_marker_revision_is_current,
)
from .auth import (
	LichessOAuth,
	OAuthError,
	OAuthMissingScopeError,
	OAuthRevokedError,
	OAuthTransientError,
	ValidatedAccount,
)
from .client import AuthenticatedLichessClient, LichessAPIError
from .credentials import WindowsCredentialStore
from .gateway import LichessApiGateway, RequestIdentity
from .online_session import AccountRefreshFence
from .persistent_store import PersistentLichessStore
from .streams import (
	AccountConnectionState,
	AccountEvent,
	AccountEventKind,
	AccountEventService,
	AccountEventStream,
	apply_account_stream_state,
)

log = logging.getLogger(__name__)


class _AsyncLogoutSource(Protocol):
	"""Minimal coroutine logout the account service needs."""

	async def logout(self, *, priority: RequestPriority = RequestPriority.RECONCILIATION) -> None: ...


class _AsyncValidationSource(Protocol):
	"""Minimal coroutine saved-account validation the restore path needs."""

	async def validate_saved_account(
		self,
		*,
		priority: RequestPriority = RequestPriority.RECONCILIATION,
	) -> ValidatedAccount | None: ...


class LichessAccountService:
	"""Application-wide owner of Lichess OAuth, restoration, account events, and continuation."""

	def __init__(
		self,
		*,
		oauth: LichessOAuth | None = None,
		gateway: LichessApiGateway | None = None,
		store: PersistentLichessStore | None = None,
		policy_service: PolicyService | None = None,
		active_game_guard: WindowsCredentialStore | None = None,
		account_events_factory: Callable[
			[AuthenticatedLichessClient, Callable[[AccountEvent], None], Callable[[AccountConnectionState], None]],
			AccountEventStream,
		]
		| None = None,
		executor: Callable[[Callable[[], None], str], None] | None = None,
		dispatch: Callable[[Callable[[], None]], None] | None = None,
		clock: Callable[[], float] = monotonic,
		wall_clock: Callable[[], float] | None = None,
		can_sign_out_check: Callable[[], str | None] | None = None,
		runtime: ApplicationRuntime | None = None,
		async_logout_factory: Callable[[LichessOAuth], _AsyncLogoutSource] | None = None,
		async_validation_factory: Callable[[LichessOAuth], _AsyncValidationSource] | None = None,
		blocking: BlockingContexts = EMPTY_CONTEXTS,
		defer_init: bool = False,
	) -> None:
		self._gateway = gateway or LichessApiGateway(clock=clock)
		self._oauth = oauth or LichessOAuth(
			"chessbeacon-nvda",
			transport=self._gateway.transport,
		)
		self._store = store
		self._policy_service = policy_service or PolicyService()
		self._active_game_guard = active_game_guard or WindowsCredentialStore("ChessBeacon/Lichess/ActiveGame")
		self._account_events_factory = account_events_factory or (
			lambda client, on_event, on_state: AccountEventService(
				client,
				on_publish=on_event,
				on_state_change=on_state,
			)
		)
		self._executor = executor or self._default_executor
		self._dispatch = dispatch
		self._clock = clock
		self._wall_clock = wall_clock or (lambda: 0.0)
		self._can_sign_out_check = can_sign_out_check
		self._runtime = runtime
		self._async_logout_factory = async_logout_factory
		self._async_validation_factory = async_validation_factory
		self._blocking = blocking
		self._submission: Submission | None = None

		self._lock = threading.RLock()
		self._marker_write_lock = threading.Lock()
		self._session_generation = 0
		self._closed = False
		self._auth_cancel = threading.Event()
		self._auth_in_flight = False
		self._restore_in_flight = False
		self._sign_out_in_flight = False
		self._client: AuthenticatedLichessClient | None = None
		self._account_events: AccountEventStream | None = None
		self._last_stream_state: AccountConnectionState | None = None
		self._refresh_fence = AccountRefreshFence()
		self._active_game_guard_policy_revision: int | None = None
		self._active_game_guard_saved = False

		if defer_init:
			self._state = AccountStateSnapshot(
				status=AccountAuthStatus.RESTORING,
				message="Initializing Lichess account…",
			)
		else:
			self._state = self._build_initial_state()
		self._state_listeners: list[Callable[[AccountStateSnapshot], None]] = []
		self._event_listeners: list[Callable[[AccountEvent], None]] = []
		self._stream_state_listeners: list[Callable[[AccountConnectionState], None]] = []
		self._restoration_waiters: list[Callable[[AccountStateSnapshot], None]] = []
		self._reauth_previous: AccountStateSnapshot | None = None
		self._pending_continuations: list[
			tuple[int, AuthorizationRequirement, Callable[[], None], PendingOperationContext | None, Callable[[str], None] | None]
		] = []

	async def initialize_async(self) -> None:
		"""Load initial credential/profile state off NVDA's UI thread."""
		has_token = False
		try:
			has_token = bool(await self._blocking.run_credential(self._oauth.has_saved_credentials))
		except OSError:
			has_token = False
		cached = None
		if has_token and self._store is not None and getattr(self._store, "is_ready", True):
			try:
				cached = await self._blocking.run_database(self._store.load_active_account_profile)
			except Exception:  # noqa: BLE001
				cached = None
		notify: tuple[AccountStateSnapshot, tuple[Callable[[AccountStateSnapshot], None], ...]] | None = None
		waiters: list[Callable[[AccountStateSnapshot], None]] = []
		with self._lock:
			if (
				self._closed
				or self._auth_in_flight
				or self._sign_out_in_flight
				or self._state.status is AccountAuthStatus.VERIFIED
			):
				return
			if not has_token:
				snap = AccountStateSnapshot(
					status=AccountAuthStatus.SIGNED_OUT,
					session_generation=self._session_generation,
				)
				notify = self._set_state_locked(snap)
				waiters = self._drain_restoration_waiters_locked()
			else:
				snap = AccountStateSnapshot(
					status=AccountAuthStatus.RESTORING,
					account_id=cached.account_id if cached else self._state.account_id,
					username=cached.username if cached else self._state.username,
					granted_scopes=cached.granted_scopes if cached else self._state.granted_scopes,
					session_generation=self._session_generation,
					last_verified_at=cached.last_verified_at if cached else self._state.last_verified_at,
					message=(
						f"Restoring saved Lichess account ({cached.username})…"
						if cached is not None
						else "Restoring saved Lichess account…"
					),
				)
				notify = self._set_state_locked(snap)
		if notify is not None:
			self._emit_state(*notify)
			for waiter in waiters:
				self._deliver_callback(lambda cb=waiter, s=notify[0]: cb(s))

	@staticmethod
	def _default_executor(work: Callable[[], None], name: str) -> None:
		"""Run one account operation on a tracked background worker.

		Admission is enforced by the lifecycle registry: account work requested
		after the add-on started unloading is refused rather than started.
		"""
		try:
			lifecycle.start(work, name=name, owner="lichess.account_service")
		except lifecycle.LifecycleClosed:
			log.debug("ChessBeacon account: skipped %s after shutdown admission closed", name)

	def _build_initial_state(self) -> AccountStateSnapshot:
		try:
			has_token = self._oauth.has_saved_credentials()
		except OSError:
			has_token = False
		if not has_token:
			return AccountStateSnapshot(status=AccountAuthStatus.SIGNED_OUT)
		cached = self._store.load_active_account_profile() if self._store is not None else None
		if cached is not None:
			return AccountStateSnapshot(
				status=AccountAuthStatus.RESTORING,
				account_id=cached.account_id,
				username=cached.username,
				granted_scopes=cached.granted_scopes,
				last_verified_at=cached.last_verified_at,
				message=f"Restoring saved Lichess account ({cached.username})…",
			)
		return AccountStateSnapshot(
			status=AccountAuthStatus.RESTORING,
			message="Restoring saved Lichess account…",
		)

	# --- Observable State & Properties ---

	def state(self) -> AccountStateSnapshot:
		with self._lock:
			return self._state

	@property
	def session_generation(self) -> int:
		with self._lock:
			return self._session_generation

	@property
	def account_id(self) -> str | None:
		with self._lock:
			return self._state.account_id if self._state.is_signed_in else None

	@property
	def username(self) -> str | None:
		with self._lock:
			return self._state.username if self._state.has_usable_identity else None

	@property
	def policy_service(self) -> PolicyService:
		return self._policy_service

	@property
	def account_events(self) -> AccountEventStream | None:
		with self._lock:
			return self._account_events

	@property
	def refresh_fence(self) -> AccountRefreshFence:
		return self._refresh_fence

	@property
	def event_stream_connected(self) -> bool:
		"""Whether the verified account is receiving server-side game events."""
		with self._lock:
			service = self._account_events
			return self._state.is_verified and service is not None and service.state is AccountConnectionState.CONNECTED

	def authenticated_client(self) -> AuthenticatedLichessClient | None:
		with self._lock:
			if not self._state.is_verified:
				return None
			return self._client

	def subscribe(self, listener: Callable[[AccountStateSnapshot], None]) -> Callable[[], None]:
		with self._lock:
			if listener not in self._state_listeners:
				self._state_listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._state_listeners:
					self._state_listeners.remove(listener)

		return unsubscribe

	def subscribe_events(self, listener: Callable[[AccountEvent], None]) -> Callable[[], None]:
		with self._lock:
			if listener not in self._event_listeners:
				self._event_listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._event_listeners:
					self._event_listeners.remove(listener)

		return unsubscribe

	def subscribe_stream_state(self, listener: Callable[[AccountConnectionState], None]) -> Callable[[], None]:
		with self._lock:
			if listener not in self._stream_state_listeners:
				self._stream_state_listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._stream_state_listeners:
					self._stream_state_listeners.remove(listener)

		return unsubscribe

	# --- Compatibility methods for BroadcastAccountPort ---

	def connect_account(self) -> None:
		self.sign_in()

	def disconnect_account(self) -> None:
		self.sign_out()

	# --- Automatic Saved-Account Restoration ---

	def restore_saved_account_async(self) -> None:
		"""Asynchronously validate any saved token without opening a browser or holding _lock over native I/O."""
		with self._lock:
			if self._closed or self._restore_in_flight or self._auth_in_flight or self._sign_out_in_flight:
				return
			if self._state.status is AccountAuthStatus.VERIFIED:
				return
			if self._runtime is not None and self._async_validation_factory is not None:
				self._restore_in_flight = True
				generation = self._session_generation
				use_async = True
			else:
				use_async = False

		if use_async:
			self._submission = self._runtime.submit(  # type: ignore[union-attr]
				lambda: self._prepare_and_run_restore_async(generation),
				name="ChessBeaconAccountRestore",
				owner="lichess.account_service",
			)
			return

		# Sync / headless fallback: perform native credential/store checks OUTSIDE self._lock.
		try:
			has_token = self._oauth.has_saved_credentials()
		except OSError:
			has_token = False
		cached = None
		if has_token and self._store is not None and getattr(self._store, "is_ready", True):
			try:
				cached = self._store.load_active_account_profile()
			except Exception:  # noqa: BLE001
				cached = None

		notify: tuple[AccountStateSnapshot, tuple[Callable[[AccountStateSnapshot], None], ...]] | None = None
		waiters: list[Callable[[AccountStateSnapshot], None]] = []
		generation = 0
		should_start = False
		with self._lock:
			if self._closed or self._restore_in_flight or self._auth_in_flight or self._sign_out_in_flight:
				return
			if self._state.status is AccountAuthStatus.VERIFIED:
				return
			if not has_token:
				if self._state.status is not AccountAuthStatus.SIGNED_OUT:
					notify = self._set_state_locked(
						AccountStateSnapshot(
							status=AccountAuthStatus.SIGNED_OUT,
							session_generation=self._session_generation,
						)
					)
					waiters = self._drain_restoration_waiters_locked()
			else:
				self._restore_in_flight = True
				generation = self._session_generation
				notify = self._set_state_locked(
					AccountStateSnapshot(
						status=AccountAuthStatus.RESTORING,
						account_id=cached.account_id if cached else self._state.account_id,
						username=cached.username if cached else self._state.username,
						granted_scopes=cached.granted_scopes if cached else self._state.granted_scopes,
						session_generation=generation,
						last_verified_at=cached.last_verified_at if cached else self._state.last_verified_at,
						message=(
							f"Restoring saved Lichess account ({cached.username})…"
							if cached is not None
							else "Restoring saved Lichess account…"
						),
					)
				)
				should_start = True

		if notify is not None:
			self._emit_state(*notify)
			for waiter in waiters:
				self._deliver_callback(lambda cb=waiter, snap=notify[0]: cb(snap))
		if should_start:
			self._executor(lambda: self._run_restore(generation), "ChessBeaconAccountRestore")

	async def _prepare_and_run_restore_async(self, generation: int) -> None:
		"""Prepare restore credential check off UI/lock, validate on loop, and commit in phases."""
		try:
			has_token = bool(await self._blocking.run_credential(self._oauth.has_saved_credentials))
		except OSError:
			has_token = False
		if not has_token:
			await self._apply_restore_async(generation, None, None, None, frozenset(), frozenset())
			return
		cached = None
		if self._store is not None and getattr(self._store, "is_ready", True):
			try:
				cached = await self._blocking.run_database(self._store.load_active_account_profile)
			except Exception:  # noqa: BLE001
				cached = None
		notify: tuple[AccountStateSnapshot, tuple[Callable[[AccountStateSnapshot], None], ...]] | None = None
		with self._lock:
			if self._closed or generation != self._session_generation:
				self._restore_in_flight = False
				return
			notify = self._set_state_locked(
				AccountStateSnapshot(
					status=AccountAuthStatus.RESTORING,
					account_id=cached.account_id if cached else self._state.account_id,
					username=cached.username if cached else self._state.username,
					granted_scopes=cached.granted_scopes if cached else self._state.granted_scopes,
					session_generation=generation,
					last_verified_at=cached.last_verified_at if cached else self._state.last_verified_at,
					message=(
						f"Restoring saved Lichess account ({cached.username})…"
						if cached is not None
						else "Restoring saved Lichess account…"
					),
				)
			)
		if notify is not None:
			self._emit_state(*notify)
		await self._run_restore_async(generation)

	def restore_saved_account(self) -> AccountStateSnapshot:
		"""Synchronously validate saved credentials (for tests/headless flows)."""
		with self._lock:
			if self._closed:
				return self._state
			generation = self._session_generation
		self._run_restore(generation)
		return self.state()

	def _restore_failure_outcome(
		self,
		error: BaseException,
	) -> tuple[AccountAuthStatus, str, frozenset[str], frozenset[str]]:
		"""Describe one validation failure exactly as ``_run_restore`` reports it."""
		if isinstance(error, OAuthTransientError):
			if error.retry_after is not None:
				self._gateway.record_rate_limit(error.retry_after)
			return (
				AccountAuthStatus.TEMPORARILY_UNAVAILABLE,
				str(error),
				frozenset(),
				frozenset(),
			)
		if isinstance(error, OAuthMissingScopeError):
			return (
				AccountAuthStatus.MISSING_PERMISSIONS,
				str(error),
				error.missing_scopes,
				error.granted_scopes,
			)
		if isinstance(error, OAuthRevokedError):
			return (AccountAuthStatus.REVOKED_OR_INVALID, str(error), frozenset(), frozenset())
		# Network/transport uncertainty is temporary unless revocation is explicit.
		if isinstance(error, OAuthError):
			return (AccountAuthStatus.REVOKED_OR_INVALID, str(error), frozenset(), frozenset())
		return (
			AccountAuthStatus.TEMPORARILY_UNAVAILABLE,
			str(error),
			frozenset(),
			frozenset(),
		)

	def _run_restore(self, generation: int) -> None:
		validated: ValidatedAccount | None = None
		failure_status: AccountAuthStatus | None = None
		failure_message: str | None = None
		missing_scopes: frozenset[str] = frozenset()
		granted_on_missing: frozenset[str] = frozenset()
		try:
			validated = self._gateway.execute(
				RequestIdentity(
					method="POST",
					endpoint="/api/token/test+account",
					account_partition="saved",
					auth_partition="saved",
					semantics="auth",
				),
				self._oauth.validate_saved_account,
				priority=RequestPriority.RECONCILIATION,
				deduplicable=False,
			)
		except (OAuthError, LichessAPIError, OSError, TimeoutError, ValueError) as error:
			failure_status, failure_message, missing_scopes, granted_on_missing = self._restore_failure_outcome(error)
		self._apply_restore(
			generation,
			validated,
			failure_status,
			failure_message,
			missing_scopes,
			granted_on_missing,
		)

	async def _run_restore_async(self, generation: int) -> None:
		"""Validate the saved account on the loop, then complete in lock-free phases."""
		validated: ValidatedAccount | None = None
		failure_status: AccountAuthStatus | None = None
		failure_message: str | None = None
		missing_scopes: frozenset[str] = frozenset()
		granted_on_missing: frozenset[str] = frozenset()
		try:
			validated = await self._async_validation_factory(self._oauth).validate_saved_account()  # type: ignore[misc]
		except asyncio.CancelledError:
			self._abandon_restore(generation)
			raise
		except (OAuthError, LichessAPIError, OSError, TimeoutError, ValueError) as error:
			failure_status, failure_message, missing_scopes, granted_on_missing = self._restore_failure_outcome(error)
		await self._apply_restore_async(
			generation,
			validated,
			failure_status,
			failure_message,
			missing_scopes,
			granted_on_missing,
		)

	async def _apply_restore_async(
		self,
		generation: int,
		validated: ValidatedAccount | None,
		failure_status: AccountAuthStatus | None,
		failure_message: str | None,
		missing_scopes: frozenset[str],
		granted_on_missing: frozenset[str],
	) -> None:
		"""Run native restore preparation/cleanup on blocking workers before short lock commit."""
		if validated is not None:
			token = await self._blocking.run_credential(self._oauth._credentials.load)
			if not token:
				await self._apply_restore_async(
					generation,
					None,
					AccountAuthStatus.REVOKED_OR_INVALID,
					"Saved Lichess access token disappeared before activation",
					frozenset(),
					frozenset(),
				)
				return
			verified_at = self._wall_clock()
			if self._is_generation_current(generation):
				previous_account_id = self.state().account_id
				if previous_account_id and previous_account_id != validated.account.id:
					self._policy_service.mark_account_activity_unknown()
					await self._blocking.run_credential(self._persist_marker_outside_lock)
				if self._store is not None and getattr(self._store, "is_ready", True):
					await self._blocking.run_database(
						self._store.save_account_profile,
						account_id=validated.account.id,
						username=validated.account.username,
						granted_scopes=validated.granted_scopes,
						last_verified_at=verified_at,
					)
			self._commit_prepared_verified_account(
				validated,
				generation=generation,
				token=token,
				verified_at=verified_at,
				clear_restore_in_flight=True,
			)
			return

		cached = None
		if (
			failure_status in {AccountAuthStatus.TEMPORARILY_UNAVAILABLE, AccountAuthStatus.MISSING_PERMISSIONS}
			and self._store is not None
			and getattr(self._store, "is_ready", True)
		):
			cached = await self._blocking.run_database(self._store.load_active_account_profile)
		elif failure_status is not None and self._is_generation_current(generation):
			try:
				await self._blocking.run_credential(self._oauth.clear_saved_credentials)
			except OSError:
				pass
			if self._store is not None and getattr(self._store, "is_ready", True):
				await self._blocking.run_database(self._store.clear_active_account_hint)
		self._commit_non_verified_restore(
			generation=generation,
			failure_status=failure_status,
			failure_message=failure_message,
			missing_scopes=missing_scopes,
			granted_on_missing=granted_on_missing,
			cached=cached,
		)

	def _is_generation_current(self, generation: int) -> bool:
		with self._lock:
			return not self._closed and generation == self._session_generation

	def _abandon_restore(self, generation: int) -> None:
		"""Withdraw a cancelled restore without publishing a fabricated outcome."""
		waiters: list[Callable[[AccountStateSnapshot], None]] = []
		snap: AccountStateSnapshot
		with self._lock:
			self._restore_in_flight = False
			snap = self._state
			if self._closed or generation != self._session_generation:
				waiters = self._drain_restoration_waiters_locked()
		for waiter in waiters:
			self._deliver_callback(lambda cb=waiter, s=snap: cb(s))

	def _apply_restore(
		self,
		generation: int,
		validated: ValidatedAccount | None,
		failure_status: AccountAuthStatus | None,
		failure_message: str | None,
		missing_scopes: frozenset[str],
		granted_on_missing: frozenset[str],
	) -> None:
		"""Publish one restore outcome in three phases without holding _lock across native work."""
		if validated is not None:
			token = self._oauth._credentials.load()
			if not token:
				self._apply_restore(
					generation,
					None,
					AccountAuthStatus.REVOKED_OR_INVALID,
					"Saved Lichess access token disappeared before activation",
					frozenset(),
					frozenset(),
				)
				return
			verified_at = self._wall_clock()
			if self._is_generation_current(generation):
				previous_account_id = self.state().account_id
				if previous_account_id and previous_account_id != validated.account.id:
					self._policy_service.mark_account_activity_unknown()
					self._persist_marker_outside_lock()
				if self._store is not None and getattr(self._store, "is_ready", True):
					self._store.save_account_profile(
						account_id=validated.account.id,
						username=validated.account.username,
						granted_scopes=validated.granted_scopes,
						last_verified_at=verified_at,
					)
			self._commit_prepared_verified_account(
				validated,
				generation=generation,
				token=token,
				verified_at=verified_at,
				clear_restore_in_flight=True,
			)
			return

		cached = None
		if (
			failure_status in {AccountAuthStatus.TEMPORARILY_UNAVAILABLE, AccountAuthStatus.MISSING_PERMISSIONS}
			and self._store is not None
			and getattr(self._store, "is_ready", True)
		):
			cached = self._store.load_active_account_profile()
		elif failure_status is not None and self._is_generation_current(generation):
			try:
				self._oauth.clear_saved_credentials()
			except OSError:
				pass
			if self._store is not None and getattr(self._store, "is_ready", True):
				self._store.clear_active_account_hint()
		self._commit_non_verified_restore(
			generation=generation,
			failure_status=failure_status,
			failure_message=failure_message,
			missing_scopes=missing_scopes,
			granted_on_missing=granted_on_missing,
			cached=cached,
		)

	def _commit_non_verified_restore(
		self,
		*,
		generation: int,
		failure_status: AccountAuthStatus | None,
		failure_message: str | None,
		missing_scopes: frozenset[str],
		granted_on_missing: frozenset[str],
		cached,
	) -> None:
		waiters: list[Callable[[AccountStateSnapshot], None]] = []
		notify: tuple[AccountStateSnapshot, tuple[Callable[[AccountStateSnapshot], None], ...]] | None = None
		with self._lock:
			self._restore_in_flight = False
			if self._closed or generation != self._session_generation:
				waiters = self._drain_restoration_waiters_locked()
				snapshot = self._state
			elif failure_status is None:
				snapshot = AccountStateSnapshot(
					status=AccountAuthStatus.SIGNED_OUT,
					session_generation=generation,
				)
				notify = self._set_state_locked(snapshot)
				waiters = self._drain_restoration_waiters_locked()
			elif failure_status is AccountAuthStatus.TEMPORARILY_UNAVAILABLE:
				snapshot = AccountStateSnapshot(
					status=AccountAuthStatus.TEMPORARILY_UNAVAILABLE,
					account_id=cached.account_id if cached else self._state.account_id,
					username=cached.username if cached else self._state.username,
					granted_scopes=cached.granted_scopes if cached else self._state.granted_scopes,
					session_generation=generation,
					last_verified_at=cached.last_verified_at if cached else self._state.last_verified_at,
					message=failure_message or "Could not verify your saved account while offline.",
				)
				notify = self._set_state_locked(snapshot)
				waiters = self._drain_restoration_waiters_locked()
			elif failure_status is AccountAuthStatus.MISSING_PERMISSIONS:
				missing_text = ", ".join(sorted(missing_scopes)) if missing_scopes else "required permissions"
				snapshot = AccountStateSnapshot(
					status=AccountAuthStatus.MISSING_PERMISSIONS,
					account_id=cached.account_id if cached else None,
					username=cached.username if cached else None,
					granted_scopes=granted_on_missing,
					session_generation=generation,
					message=f"Saved Lichess session needs additional permissions ({missing_text}). Sign in again to authorize.",
				)
				notify = self._set_state_locked(snapshot)
				waiters = self._drain_restoration_waiters_locked()
			else:
				snapshot = AccountStateSnapshot(
					status=AccountAuthStatus.REVOKED_OR_INVALID,
					session_generation=generation,
					message=failure_message or "Your saved Lichess session expired or was revoked. Sign in again.",
				)
				notify = self._set_state_locked(snapshot)
				waiters = self._drain_restoration_waiters_locked()

		if notify is not None:
			self._emit_state(*notify)
		for waiter in waiters:
			self._deliver_callback(lambda cb=waiter, snap=snapshot: cb(snap))

	# --- Interactive Browser OAuth Sign-In ---

	def sign_in(
		self,
		*,
		on_success: Callable[[AccountStateSnapshot], None] | None = None,
		on_failure: Callable[[str], None] | None = None,
		pending: PendingOperationContext | None = None,
		browser_open=None,
		callback_timeout: float = 180.0,
		force_reauthorization: bool = False,
		scopes: tuple[str, ...] | None = None,
	) -> bool:
		"""Start single-flight browser OAuth sign-in off the UI thread.

		``force_reauthorization`` runs the consent flow again for an already
		verified account, which is how an older token gains the social scopes.
		The previous verified state is kept until the new token is committed, so
		a declined or cancelled consent leaves gameplay untouched.
		"""
		verified_snap: AccountStateSnapshot | None = None
		reauthorizing = False
		with self._lock:
			if self._closed or self._sign_out_in_flight:
				return False
			if self._state.is_verified and not force_reauthorization:
				verified_snap = self._state
			elif self._auth_in_flight:
				if pending is not None or on_success is not None:
					self._pending_continuations.append(
						(
							self._session_generation,
							AuthorizationRequirement(
								scopes=(),
								require_verified=True,
								description=pending.description if pending else "",
								is_mutation=pending.is_mutation if pending else False,
							),
							(lambda: on_success(self.state())) if on_success is not None else (lambda: None),
							pending,
							on_failure,
						)
					)
				return False
			else:
				self._auth_in_flight = True
				self._auth_cancel = threading.Event()
				cancel_event = self._auth_cancel
				# Advance generation so any prior in-flight restoration cannot overwrite this sign-in!
				self._session_generation += 1
				generation = self._session_generation
				self._policy_service.mark_account_activity_unknown()
				pending_label = pending.description if pending is not None else self._state.pending_operation_label
				if force_reauthorization and self._state.is_verified:
					reauthorizing = True
					self._reauth_previous = self._state
				notify_signin = self._set_state_locked(
					AccountStateSnapshot(
						status=AccountAuthStatus.AUTHORIZING,
						account_id=self._state.account_id,
						username=self._state.username,
						granted_scopes=self._state.granted_scopes,
						session_generation=generation,
						pending_operation_label=pending_label,
						message=(
							"Waiting for Lichess permission…"
							if reauthorizing
							else "Waiting for Lichess browser sign-in…"
						),
					)
				)
		if verified_snap is not None:
			if on_success is not None:
				self._deliver_callback(lambda s=verified_snap: on_success(s))
			return True

		self._persist_marker_outside_lock()
		self._emit_state(*notify_signin)

		def run() -> None:
			validated: ValidatedAccount | None = None
			error_message: str | None = None
			try:
				kwargs: dict[str, object] = {
					"callback_timeout": callback_timeout,
					"cancel_event": cancel_event,
				}
				if scopes is not None:
					kwargs["scopes"] = scopes
				if browser_open is not None:
					kwargs["browser_open"] = browser_open
				validated = self._oauth.authorize_validated(**kwargs)  # type: ignore[arg-type]
				if cancel_event.is_set():
					error_message = "Lichess sign-in was canceled."
					validated = None
			except (OAuthError, LichessAPIError, OSError, ValueError) as error:
				error_message = str(error)

			if validated is not None and error_message is None:
				token = self._oauth._credentials.load()
				if not token:
					error_message = "Saved Lichess access token disappeared before activation"
				else:
					verified_at = self._wall_clock()
					if self._is_generation_current(generation):
						previous_account_id = self.state().account_id
						if previous_account_id and previous_account_id != validated.account.id:
							self._policy_service.mark_account_activity_unknown()
							self._persist_marker_outside_lock()
						if self._store is not None and getattr(self._store, "is_ready", True):
							self._store.save_account_profile(
								account_id=validated.account.id,
								username=validated.account.username,
								granted_scopes=validated.granted_scopes,
								last_verified_at=verified_at,
							)
					committed, continuations_to_run, unavail_callbacks = self._commit_prepared_verified_account(
						validated,
						generation=generation,
						token=token,
						verified_at=verified_at,
						clear_auth_in_flight=True,
						take_continuations=True,
					)
					for unavail_cb in unavail_callbacks:
						self._deliver_callback(
							lambda cb=unavail_cb: cb("The Lichess session does not include all required permissions.")
						)
					if committed is not None:
						with self._lock:
							self._reauth_previous = None
						if on_success is not None:
							self._deliver_callback(lambda snap=committed, cb=on_success: cb(snap))
						for callback, context in continuations_to_run:
							if context is not None and context.is_mutation:
								# Never replay unconfirmed consequential mutations automatically.
								continue
							self._deliver_callback(callback)
					return

			notify_done: tuple[AccountStateSnapshot, tuple[Callable[[AccountStateSnapshot], None], ...]] | None = None
			with self._lock:
				self._auth_in_flight = False
				if self._closed or generation != self._session_generation:
					return
				previous = self._reauth_previous
				self._reauth_previous = None
				if previous is not None and previous.is_verified:
					# Declined or failed additional authorization: keep every
					# capability the session already had.
					snapshot = replace(
						previous,
						session_generation=generation,
						message=error_message
						or "Additional Lichess permission was not granted. Existing features remain available.",
					)
				else:
					snapshot = AccountStateSnapshot(
						status=AccountAuthStatus.SIGNED_OUT,
						session_generation=generation,
						message=error_message or "Could not connect to Lichess.",
					)
				notify_done = self._set_state_locked(snapshot)
				self._pending_continuations.clear()

			if notify_done is not None:
				self._emit_state(*notify_done)

			if on_failure is not None:
				msg = error_message or "Could not connect to Lichess."
				self._deliver_callback(lambda m=msg, cb=on_failure: cb(m))

		self._executor(run, "ChessBeaconLichessSignIn")
		return True

	def cancel_sign_in(self) -> None:
		notify: tuple[AccountStateSnapshot, tuple[Callable[[AccountStateSnapshot], None], ...]] | None = None
		with self._lock:
			if not self._auth_in_flight:
				return
			self._auth_cancel.set()
			self._session_generation += 1
			self._auth_in_flight = False
			self._pending_continuations.clear()
			previous = self._reauth_previous
			self._reauth_previous = None
			if previous is not None and previous.is_verified:
				notify = self._set_state_locked(
					replace(
						previous,
						session_generation=self._session_generation,
						message=(
							"Additional Lichess permission was not granted. "
							"Existing features remain available."
						),
					)
				)
			else:
				notify = self._set_state_locked(
					AccountStateSnapshot(
						status=AccountAuthStatus.SIGNED_OUT,
						session_generation=self._session_generation,
						message="Lichess sign-in was canceled.",
					)
				)
		if notify is not None:
			self._emit_state(*notify)

	def reauthorize(
		self,
		*,
		pending: PendingOperationContext | None = None,
		on_success: Callable[[AccountStateSnapshot], None] | None = None,
		on_failure: Callable[[str], None] | None = None,
		browser_open=None,
		callback_timeout: float = 180.0,
		scopes: tuple[str, ...] | None = None,
	) -> bool:
		"""Ask Lichess for consent again so an older token gains newer scopes.

		Refused while a competitive game is guarded, because restarting the
		account event stream mid-game could hide a game-critical event.
		"""
		if self._can_sign_out_check is not None:
			refusal = self._can_sign_out_check()
			if refusal:
				if on_failure is not None:
					self._deliver_callback(lambda msg=refusal: on_failure(msg))
				return False
		return self.sign_in(
			on_success=on_success,
			on_failure=on_failure,
			pending=pending,
			browser_open=browser_open,
			callback_timeout=callback_timeout,
			force_reauthorization=True,
			scopes=scopes,
		)

	# --- Operation-Level Authorization & Continuation ---

	def authorize_operation(
		self,
		requirement: AuthorizationRequirement,
		action: Callable[[], None],
		*,
		pending: PendingOperationContext | None = None,
		on_unavailable: Callable[[str], None] | None = None,
		prompt_sign_in: bool = True,
	) -> bool:
		"""Check capabilities, await restoration if restoring, or prompt sign-in and resume."""
		if not requirement.scopes and not requirement.require_verified:
			action()
			return True

		should_start_sign_in = False
		pending_callback: tuple[Callable[[str], None], str] | None = None
		with self._lock:
			snap = self._state
			if snap.is_verified and set(requirement.scopes) <= snap.granted_scopes or snap.status is AccountAuthStatus.TEMPORARILY_UNAVAILABLE and not requirement.require_verified:
				run_now = True
			else:
				run_now = False

			if run_now:
				pass
			elif snap.status is AccountAuthStatus.RESTORING:
				def after_restore(restored: AccountStateSnapshot) -> None:
					self.authorize_operation(
						requirement,
						action,
						pending=pending,
						on_unavailable=on_unavailable,
						prompt_sign_in=prompt_sign_in,
					)

				self._restoration_waiters.append(after_restore)
				return False
			elif snap.status is AccountAuthStatus.TEMPORARILY_UNAVAILABLE:
				message = snap.message or "Lichess verification is temporarily unavailable while offline."
				if on_unavailable is not None:
					pending_callback = (on_unavailable, message)
			elif snap.is_verified and requirement.scopes and snap.missing_scopes(requirement.scopes):
				# An older token can still play; a social operation needs one
				# explicit consent instead of silently doing nothing.
				missing = ", ".join(sorted(snap.missing_scopes(requirement.scopes)))
				message = (
					f"Additional Lichess permission is required to "
					f"{requirement.description or 'continue'}. Missing permission: {missing}. "
					"Authorize Lichess access from the account section, then retry."
				)
				if on_unavailable is not None:
					pending_callback = (on_unavailable, message)
			else:
				if not prompt_sign_in:
					message = (
						snap.message
						or f"Sign in to Lichess before {requirement.description or 'continuing'}."
					)
					if on_unavailable is not None:
						pending_callback = (on_unavailable, message)
				elif requirement.is_mutation:
					# Mutations require explicit user confirmation after auth; do not auto-replay blindly.
					if on_unavailable is not None:
						pending_callback = (
							on_unavailable,
							f"Sign in to Lichess first, then confirm {requirement.description or 'this action'}.",
						)
					should_start_sign_in = True
				else:
					self._pending_continuations.append(
						(self._session_generation + 1, requirement, action, pending, on_unavailable)
					)
					should_start_sign_in = True
		if pending_callback is not None:
			cb, msg = pending_callback
			self._deliver_callback(lambda c=cb, m=msg: c(m))
			if not should_start_sign_in:
				return False
		if run_now:
			action()
			return True
		if should_start_sign_in:
			self.sign_in(pending=pending, on_failure=on_unavailable)
		return False

	# --- Sign-Out & Fair-Play Guard ---

	def sign_out(
		self,
		*,
		on_complete: Callable[[bool, str | None], None] | None = None,
	) -> bool:
		"""Sign out centrally, preserving fair-play markers and rejecting during active play."""
		with self._lock:
			if self._closed or self._sign_out_in_flight:
				return False
			has_events = self._account_events is not None

		if self._can_sign_out_check is not None:
			refusal = self._can_sign_out_check()
			if refusal:
				if on_complete is not None:
					self._deliver_callback(lambda msg=refusal: on_complete(False, msg))
				return False
		if has_events:
			apply_account_stream_state(
				AccountConnectionState.CLOSED,
				refresh_fence=self._refresh_fence,
				policy_service=self._policy_service,
			)
		if not self._persist_marker_outside_lock(require_persisted=True):
			msg = (
				"Could not save the protected Lichess activity state. "
				"Stay connected and retry sign-out after it can be saved."
			)
			if on_complete is not None:
				self._deliver_callback(lambda: on_complete(False, msg))
			return False

		with self._lock:
			if self._closed or self._sign_out_in_flight:
				return False
			self._sign_out_in_flight = True
			self._auth_cancel.set()
			self._auth_in_flight = False
			self._restore_in_flight = False
			self._pending_continuations.clear()
			self._session_generation += 1
			generation = self._session_generation
			events_service, self._account_events = self._account_events, None
			self._client = None
			notify_out = self._set_state_locked(
				AccountStateSnapshot(
					status=AccountAuthStatus.DISCONNECTING,
					username=self._state.username,
					session_generation=generation,
					message="Disconnecting from Lichess…",
				)
			)

		if self._store is not None and getattr(self._store, "is_ready", True):
			self._store.clear_active_account_hint()
		self._emit_state(*notify_out)

		def run() -> None:
			revocation_error: str | None = None
			try:
				if events_service is not None:
					events_service.close()
				self._oauth.logout()
			except (LichessAPIError, OAuthError, OSError) as error:
				revocation_error = str(error)
			self._complete_sign_out(generation, revocation_error, on_complete)

		if self._runtime is not None and self._async_logout_factory is not None:
			self._submission = self._runtime.submit(
				lambda: self._finish_sign_out_async(generation, on_complete, events_service),
				name="ChessBeaconLichessSignOut",
				owner="lichess.account_service",
			)
			return True
		self._executor(run, "ChessBeaconLichessSignOut")
		return True

	async def _finish_sign_out_async(
		self,
		generation: int,
		on_complete: Callable[[bool, str | None], None] | None,
		events_service: AccountEventStream | None,
	) -> None:
		"""Revoke the token on the loop, then complete the sign-out off the loop."""
		revocation_error: str | None = None
		try:
			if events_service is not None:
				events_service.close()
			await self._async_logout_factory(self._oauth).logout()  # type: ignore[misc]
		except asyncio.CancelledError:
			# The session was already retired above; still clear the saved token so a
			# cancelled sign-out cannot leave a usable credential behind.
			await self._blocking.run_credential(self._oauth.clear_saved_credentials)
			raise
		except (LichessAPIError, OAuthError, OSError) as error:
			revocation_error = str(error)
		await self._blocking.run_credential(
			self._complete_sign_out, generation, revocation_error, on_complete
		)

	def _complete_sign_out(
		self,
		generation: int,
		revocation_error: str | None,
		on_complete: Callable[[bool, str | None], None] | None,
	) -> None:
		"""Publish the signed-out state under the session-generation fence."""
		notify_done: tuple[AccountStateSnapshot, tuple[Callable[[AccountStateSnapshot], None], ...]] | None = None
		with self._lock:
			self._sign_out_in_flight = False
			if self._closed or generation != self._session_generation:
				return
			message = (
				"Signed out on this device; Lichess did not confirm token revocation."
				if revocation_error
				else None
			)
			notify_done = self._set_state_locked(
				AccountStateSnapshot(
					status=AccountAuthStatus.SIGNED_OUT,
					session_generation=generation,
					message=message,
				)
			)
		if notify_done is not None:
			self._emit_state(*notify_done)
		if on_complete is not None:
			self._deliver_callback(lambda err=revocation_error, cb=on_complete: cb(True, err))

	def close(self) -> None:
		with self._lock:
			if self._closed:
				return
			self._closed = True
			self._auth_cancel.set()
			self._session_generation += 1
			events_service, self._account_events = self._account_events, None
			self._client = None
			self._pending_continuations.clear()
			self._restoration_waiters.clear()
			submission = self._submission
			self._submission = None
		self._persist_marker_outside_lock(require_persisted=False)
		if events_service is not None:
			events_service.close()
		if submission is not None:
			submission.cancel()

	# --- Internal Helpers ---

	def _commit_prepared_verified_account(
		self,
		validated: ValidatedAccount,
		*,
		generation: int,
		token: str,
		verified_at: float,
		clear_restore_in_flight: bool = False,
		clear_auth_in_flight: bool = False,
		take_continuations: bool = False,
	) -> tuple[
		AccountStateSnapshot | None,
		list[tuple[Callable[[], None], PendingOperationContext | None]],
		list[Callable[[str], None]],
	]:
		"""Commit prepared account metadata under short critical section, then start streams outside _lock."""
		client = self._gateway.make_authenticated_client(token)
		events = self._account_events_factory(
			client,
			lambda event, gen=generation: self._handle_account_event(gen, event),
			lambda conn_state, gen=generation: self._handle_stream_state(gen, conn_state),
		)

		old_events: AccountEventStream | None = None
		waiters: list[Callable[[AccountStateSnapshot], None]] = []
		with self._lock:
			if clear_restore_in_flight:
				self._restore_in_flight = False
			if clear_auth_in_flight:
				self._auth_in_flight = False
			if self._closed or generation != self._session_generation:
				if clear_restore_in_flight:
					waiters = self._drain_restoration_waiters_locked()
				current_state = self._state
			else:
				old_events = self._account_events
				self._account_events = events
				self._client = client
				current_state = self._state
		if old_events is None and (self._closed or not self._is_generation_current(generation)):
			for waiter in waiters:
				self._deliver_callback(lambda cb=waiter, snap=current_state: cb(snap))
			return None, [], []

		if old_events is not None:
			self._executor(old_events.close, "ChessBeaconOldAccountEventsClose")
		try:
			events.start()
		except Exception:
			with self._lock:
				if self._account_events is events:
					self._account_events = None
					self._client = None
			raise

		snapshot = AccountStateSnapshot(
			status=AccountAuthStatus.VERIFIED,
			account_id=validated.account.id,
			username=validated.account.username,
			perf_ratings=validated.account.perf_ratings,
			granted_scopes=validated.granted_scopes,
			session_generation=generation,
			last_verified_at=verified_at,
		)
		notify: tuple[AccountStateSnapshot, tuple[Callable[[AccountStateSnapshot], None], ...]] | None = None
		continuations_to_run: list[tuple[Callable[[], None], PendingOperationContext | None]] = []
		unavail_callbacks: list[Callable[[str], None]] = []
		stop_started_events = False
		with self._lock:
			if self._closed or generation != self._session_generation or self._account_events is not events:
				stop_started_events = self._account_events is not events
				if clear_restore_in_flight:
					waiters = self._drain_restoration_waiters_locked()
				snapshot = self._state
			else:
				notify = self._set_state_locked(snapshot)
				if clear_restore_in_flight:
					waiters = self._drain_restoration_waiters_locked()
				if take_continuations:
					continuations_to_run, unavail_callbacks = self._take_matching_continuations_locked(snapshot)

		if stop_started_events:
			events.close()
			for waiter in waiters:
				self._deliver_callback(lambda cb=waiter, snap=snapshot: cb(snap))
			return None, [], []

		if notify is not None:
			self._emit_state(*notify)
		for waiter in waiters:
			self._deliver_callback(lambda cb=waiter, snap=snapshot: cb(snap))
		return snapshot, continuations_to_run, unavail_callbacks

	def _handle_account_event(self, generation: int, event: AccountEvent) -> None:
		should_persist = False
		with self._lock:
			if self._closed or generation != self._session_generation:
				return
			if event.kind in {AccountEventKind.GAME_START, AccountEventKind.GAME_FINISH}:
				self._refresh_fence.note_activity()
			if event.kind is AccountEventKind.GAME_START:
				self._policy_service.register_active_competitive_game(event.entity_id)
				should_persist = True
			elif event.kind is AccountEventKind.GAME_FINISH:
				self._policy_service.mark_account_activity_unknown()
				should_persist = True
			listeners = tuple(self._event_listeners)
		if should_persist:
			self._persist_marker_outside_lock()
		for listener in listeners:
			try:
				listener(event)
			except Exception:
				log.exception("Account event listener failed")

	def _handle_stream_state(self, generation: int, state: AccountConnectionState) -> None:
		should_persist = False
		with self._lock:
			if self._closed or generation != self._session_generation:
				return
			self._last_stream_state = state
			apply_account_stream_state(
				state,
				refresh_fence=self._refresh_fence,
				policy_service=self._policy_service,
			)
			if state in {
				AccountConnectionState.CONNECTING,
				AccountConnectionState.RECONNECTING,
				AccountConnectionState.FAILED,
				AccountConnectionState.CLOSED,
			}:
				should_persist = True
			listeners = tuple(self._stream_state_listeners)
		if should_persist:
			self._persist_marker_outside_lock()
		for listener in listeners:
			try:
				listener(state)
			except Exception:
				log.exception("Account stream-state listener failed")

	def _persist_marker_outside_lock(self, *, require_persisted: bool = False) -> bool:
		"""Write or clear the protected-activity marker without holding self._lock."""
		with self._marker_write_lock:
			with self._lock:
				activity = self._policy_service.account_activity
			marker = encode_protected_account_marker(activity)
			if marker is None:
				try:
					self._active_game_guard.clear()
				except OSError:
					with self._lock:
						self._active_game_guard_policy_revision = None
						self._active_game_guard_saved = False
					return not require_persisted
				with self._lock:
					self._active_game_guard_policy_revision = activity.revision
					self._active_game_guard_saved = protected_marker_revision_is_current(
						self._policy_service.account_activity,
						self._active_game_guard_policy_revision,
					)
					return self._active_game_guard_saved
			try:
				self._active_game_guard.save(marker)
			except OSError:
				with self._lock:
					self._active_game_guard_saved = False
				return not require_persisted
			with self._lock:
				self._active_game_guard_policy_revision = activity.revision
				self._active_game_guard_saved = protected_marker_revision_is_current(
					self._policy_service.account_activity,
					self._active_game_guard_policy_revision,
				)
				return self._active_game_guard_saved

	def persist_policy_marker(self) -> bool:
		return self._persist_marker_outside_lock(require_persisted=False)

	async def persist_policy_marker_async(self) -> bool:
		"""Persist the protected-activity marker without blocking the loop.

		The write is a native credential call, so it runs on the owned credential
		context. It is *not* skipped when the awaiting task is cancelled: losing
		the persisted marker would let a restarted add-on forget that competitive
		games were active, so the write outlives a cancelled refresh.
		"""
		return await self._blocking.run_credential(
			self.persist_policy_marker, skip_if_cancelled=False
		)

	def _drain_restoration_waiters_locked(self) -> list[Callable[[AccountStateSnapshot], None]]:
		waiters = list(self._restoration_waiters)
		self._restoration_waiters.clear()
		return waiters

	def _take_matching_continuations_locked(
		self,
		snapshot: AccountStateSnapshot,
	) -> tuple[
		list[tuple[Callable[[], None], PendingOperationContext | None]],
		list[Callable[[str], None]],
	]:
		remaining: list[
			tuple[int, AuthorizationRequirement, Callable[[], None], PendingOperationContext | None, Callable[[str], None] | None]
		] = []
		ready: list[tuple[Callable[[], None], PendingOperationContext | None]] = []
		unavailable: list[Callable[[str], None]] = []
		for gen, req, callback, context, on_unavail in self._pending_continuations:
			if gen > snapshot.session_generation:
				remaining.append((gen, req, callback, context, on_unavail))
				continue
			if set(req.scopes) <= snapshot.granted_scopes:
				ready.append((callback, context))
			elif on_unavail is not None:
				unavailable.append(on_unavail)
		self._pending_continuations = remaining
		return ready, unavailable

	def _set_state_locked(
		self, snapshot: AccountStateSnapshot
	) -> tuple[AccountStateSnapshot, tuple[Callable[[AccountStateSnapshot], None], ...]]:
		if (
			snapshot.account_id is not None
			and snapshot.account_id == self._state.account_id
			and not snapshot.perf_ratings
			and self._state.perf_ratings
		):
			snapshot = replace(snapshot, perf_ratings=self._state.perf_ratings)
		self._state = snapshot
		return snapshot, tuple(self._state_listeners)

	def _emit_state(
		self,
		snapshot: AccountStateSnapshot,
		listeners: Iterable[Callable[[AccountStateSnapshot], None]],
	) -> None:
		for listener in listeners:
			self._deliver_callback(lambda cb=listener, snap=snapshot: cb(snap))

	def _deliver_callback(self, fn: Callable[[], None]) -> None:
		if self._dispatch is not None:
			try:
				self._dispatch(fn)
			except RuntimeError:
				pass
			return
		try:
			fn()
		except Exception:
			log.exception("Account service listener failed")
