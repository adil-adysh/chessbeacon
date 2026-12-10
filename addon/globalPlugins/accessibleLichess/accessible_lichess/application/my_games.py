"""Pure-Python controller for the My Games completed-history activity."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from threading import RLock
from typing import Protocol

from .lichess_platform import (
	AccountAuthStatus,
	AccountPort,
	AccountStateSnapshot,
	CompletedGameFilter,
	CompletedGameSort,
	CompletedGamesRepositoryPort,
	CompletedGameSummary,
	CompletedGameSyncCursor,
	DataSnapshot,
	GameExportRepositoryPort,
	RequestPriority,
	SynchronizationState,
	validate_completed_game_id,
)
from .operations import OperationCoordinator, OperationKind
from .runtime import ApplicationRuntime, Submission


class BackgroundExecutor(Protocol):
	"""Execute blocking work on a worker and marshal completion to the UI thread."""

	def submit(
		self,
		work: Callable[[], object],
		on_complete: Callable[[object | None, Exception | None], None],
	) -> None: ...


@dataclass(frozen=True)
class MyGamesState:
	"""Immutable UI projection state for My Games."""

	account: AccountStateSnapshot = field(default_factory=AccountStateSnapshot)
	total_downloaded: int = 0
	visible_games: tuple[CompletedGameSummary, ...] = ()
	filter: CompletedGameFilter = field(default_factory=CompletedGameFilter)
	sort: CompletedGameSort = CompletedGameSort.RECENT
	selected_game_id: str | None = None
	sync_cursor: CompletedGameSyncCursor | None = None
	synchronization_state: SynchronizationState = SynchronizationState.UNLOADED
	refresh_in_progress: bool = False
	loading_older: bool = False
	opening_game_id: str | None = None
	has_more_remote: bool = True
	last_error: str | None = None
	status_notice: str | None = None
	closed: bool = False


class MyGamesController:
	"""Own My Games filtering, pagination, and cache-first PGN opening."""

	def __init__(
		self,
		account_port: AccountPort,
		completed_games: CompletedGamesRepositoryPort,
		game_exports: GameExportRepositoryPort,
		operations: OperationCoordinator,
		executor: BackgroundExecutor,
		*,
		runtime: ApplicationRuntime | None = None,
		dispatch: Callable[[Callable[[], None]], None] | None = None,
	) -> None:
		self._account_port = account_port
		self._completed_games = completed_games
		self._game_exports = game_exports
		self._operations = operations
		self._executor = executor
		# A download is a runtime task when the composition root has one; the
		# executor stays as the fallback so this controller keeps working in a
		# runtime-less composition (and in the headless tests).
		self._runtime = runtime
		self._dispatch = dispatch
		self._submissions: set[Submission] = set()
		self._lock = RLock()
		self._listeners: list[Callable[[MyGamesState], None]] = []
		self._state = MyGamesState(account=account_port.state())
		self._unsub_account = account_port.subscribe(self._on_account_changed)
		self._unsub_games = completed_games.subscribe(self._on_games_changed)
		self._recompute_state(snapshot=completed_games.snapshot(), account=account_port.state())

	def state(self) -> MyGamesState:
		with self._lock:
			return self._state

	def subscribe(self, listener: Callable[[MyGamesState], None]) -> Callable[[], None]:
		with self._lock:
			if listener not in self._listeners:
				self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def activate(self) -> None:
		"""Ensure local games are shown immediately and refresh stale data when verified."""
		snapshot = self._completed_games.snapshot()
		account = self._account_port.state()
		self._recompute_state(snapshot=snapshot, account=account)
		if account.is_verified:
			self._completed_games.refresh_recent(force=False, priority=RequestPriority.FOREGROUND)

	def refresh(self, *, force: bool = True) -> None:
		account = self._account_port.state()
		if account.status is AccountAuthStatus.RESTORING:
			self._set_notice("Restoring saved Lichess account…")
			return
		if not account.is_verified:
			self._set_notice("Sign in to Lichess from Lichess Account to refresh your game history.")
			return
		self._completed_games.refresh_recent(force=force, priority=RequestPriority.FOREGROUND)

	def load_older_games(self, *, batch_size: int = 50) -> None:
		account = self._account_port.state()
		if not account.is_verified:
			self._set_notice("Sign in to Lichess to load older games from your account.")
			return
		with self._lock:
			if self._state.closed or self._state.loading_older or not self._state.has_more_remote:
				return
			self._publish_locked(replace(self._state, loading_older=True, status_notice="Loading older games…"))
		self._completed_games.load_older(batch_size=batch_size)

	def set_filter(self, criteria: CompletedGameFilter) -> None:
		with self._lock:
			if self._state.closed or criteria == self._state.filter:
				return
			self._state = replace(self._state, filter=criteria)
		self._recompute_state(snapshot=self._completed_games.snapshot(), account=self._account_port.state())

	def set_sort(self, sort: CompletedGameSort) -> None:
		with self._lock:
			if self._state.closed or sort == self._state.sort:
				return
			self._state = replace(self._state, sort=sort)
		self._recompute_state(snapshot=self._completed_games.snapshot(), account=self._account_port.state())

	def select_game(self, game_id: str | None) -> None:
		with self._lock:
			if self._state.closed or self._state.selected_game_id == game_id:
				return
			self._publish_locked(replace(self._state, selected_game_id=game_id))

	def selected_game(self) -> CompletedGameSummary | None:
		with self._lock:
			selected_id = self._state.selected_game_id
			if selected_id is None:
				return None
			return next((item for item in self._state.visible_games if item.game_id == selected_id), None)

	def open_game_pgn(
		self,
		game_id: str,
		*,
		on_loaded: Callable[[str, str], None],
		on_error: Callable[[str, str], None],
		force_refresh: bool = False,
	) -> None:
		"""Open a completed game PGN immediately from cache or download off the UI thread."""
		try:
			cleaned_id = validate_completed_game_id(game_id)
		except ValueError as error:
			on_error(game_id, str(error))
			return
		account_id = self._account_port.state().account_id
		if not force_refresh:
			cached = self._game_exports.get_cached_pgn(cleaned_id, account_id=account_id)
			if cached is not None:
				on_loaded(cleaned_id, cached)
				return
		ticket = self._operations.begin(OperationKind.GAME_IMPORT, identity=cleaned_id)
		self._operations.start(ticket)
		with self._lock:
			self._publish_locked(
				replace(
					self._state,
					opening_game_id=cleaned_id,
					status_notice=f"Downloading PGN for game {cleaned_id}…",
				)
			)

		def work() -> str:
			return self._game_exports.fetch_pgn(
				cleaned_id,
				account_id=account_id,
				force_refresh=force_refresh,
				priority=RequestPriority.FOREGROUND,
			)

		def done(result: object | None, error: Exception | None) -> None:
			self._finish_open_game(
				ticket,
				cleaned_id,
				result if isinstance(result, str) else None,
				error,
				on_loaded,
				on_error,
			)

		if (
			self._runtime is not None
			and self._dispatch is not None
			and self._game_exports.supports_async
			and self._submit_download(ticket, cleaned_id, account_id, force_refresh, on_loaded, on_error)
		):
			return
		self._executor.submit(work, done)

	def _submit_download(
		self,
		ticket,
		game_id: str,
		account_id: str | None,
		force_refresh: bool,
		on_loaded: Callable[[str, str], None],
		on_error: Callable[[str, str], None],
	) -> bool:
		"""Download one PGN as a runtime task; return False if none could start."""
		runtime = self._runtime
		dispatch = self._dispatch
		if runtime is None or dispatch is None:
			return False
		holder: list[Submission] = []

		async def run() -> None:
			try:
				pgn = await self._game_exports.fetch_pgn_async(
					game_id,
					account_id=account_id,
					force_refresh=force_refresh,
					priority=RequestPriority.FOREGROUND,
				)
			except asyncio.CancelledError:
				raise
			except Exception as error:  # noqa: BLE001 - boundary returns all task failures
				# Application boundary: report every failure through the documented
				# callback instead of leaving the operation ticket in flight.
				dispatch(
					lambda error=error: self._finish_open_game(
						ticket, game_id, None, error, on_loaded, on_error
					)
				)
			else:
				dispatch(
					lambda pgn=pgn: self._finish_open_game(
						ticket, game_id, pgn, None, on_loaded, on_error
					)
				)
			finally:
				submission = holder[0] if holder else None
				if submission is not None:
					with self._lock:
						self._submissions.discard(submission)

		submission = runtime.submit_quietly(
			run,
			name="ChessBeaconMyGamesDownload",
			owner="application.my_games",
		)
		if submission is None:
			return False
		holder.append(submission)
		with self._lock:
			if self._state.closed:
				submission.cancel()
				return True
			# Keep the tracked set bounded by dropping finished downloads.
			self._submissions = {item for item in self._submissions if not item.done}
			self._submissions.add(submission)
		return True

	def _finish_open_game(
		self,
		ticket,
		game_id: str,
		pgn: str | None,
		error: Exception | None,
		on_loaded: Callable[[str, str], None],
		on_error: Callable[[str, str], None],
	) -> None:
		"""Apply one download outcome on the UI thread."""
		with self._lock:
			closed = self._state.closed
			if not closed and self._state.opening_game_id == game_id:
				self._publish_locked(replace(self._state, opening_game_id=None, status_notice=None))
		if closed or not self._operations.is_valid(ticket):
			return
		if error is not None or pgn is None:
			self._operations.fail(ticket)
			on_error(game_id, str(error) if error is not None else "Invalid game PGN response.")
			return
		self._operations.complete(ticket)
		on_loaded(game_id, pgn)

	def search_completeness_message(self) -> str:
		"""Explain clearly whether the current view reflects a subset of downloaded games."""
		with self._lock:
			state = self._state
		total = state.total_downloaded
		visible = len(state.visible_games)
		if state.account.status is AccountAuthStatus.RESTORING and total == 0:
			return "Restoring saved Lichess account…"
		if not state.account.has_usable_identity and total == 0:
			return "Sign in to Lichess to browse your completed games, or open a game by ID."
		if total == 0:
			if state.refresh_in_progress:
				return "Synchronizing your completed games from Lichess…"
			if state.last_error:
				return f"Could not load games: {state.last_error}"
			return "No completed games downloaded yet."
		has_filter = any((
			state.filter.opponent_query.strip(),
			state.filter.opening_query.strip(),
			state.filter.color not in {"", "all"},
			state.filter.result not in {"", "all"},
			state.filter.rated not in {"", "all"},
			state.filter.speed not in {"", "all"},
			state.filter.variant not in {"", "all"},
			state.filter.since_ms is not None,
			state.filter.until_ms is not None,
		))
		if visible == 0 and has_filter:
			if state.has_more_remote:
				return (
					f"No matching games found in the {total} downloaded games. "
					"More older games may exist on Lichess; use Load older games to download more history."
				)
			return f"No matching games found in your {total} synchronized games."
		more_note = " More older games may be available on Lichess." if state.has_more_remote else " Full synchronized history loaded."
		if has_filter:
			return f"Showing {visible} of {total} downloaded games.{more_note}"
		return f"Showing {total} downloaded games.{more_note}"

	def close(self) -> None:
		with self._lock:
			if self._state.closed:
				return
			self._unsub_account()
			self._unsub_games()
			self._operations.close()
			pending = tuple(self._submissions)
			self._submissions.clear()
			self._publish_locked(replace(self._state, closed=True, refresh_in_progress=False, loading_older=False))
		# Closing the activity cancels its downloads instead of leaving them running.
		for submission in pending:
			submission.cancel()

	def _on_account_changed(self, account: AccountStateSnapshot) -> None:
		with self._lock:
			if self._state.closed:
				return
			if account.account_id != self._state.account.account_id:
				self._operations.advance_generation()
		self._recompute_state(snapshot=self._completed_games.snapshot(), account=account)

	def _on_games_changed(self, snapshot: DataSnapshot[tuple[CompletedGameSummary, ...]]) -> None:
		self._recompute_state(snapshot=snapshot, account=self._account_port.state())

	def _set_notice(self, message: str) -> None:
		with self._lock:
			if self._state.closed:
				return
			self._publish_locked(replace(self._state, status_notice=message))

	def _recompute_state(
		self,
		*,
		snapshot: DataSnapshot[tuple[CompletedGameSummary, ...]],
		account: AccountStateSnapshot,
	) -> None:
		with self._lock:
			if self._state.closed:
				return
			current_filter = self._state.filter
			current_sort = self._state.sort
			previous_selected = self._state.selected_game_id
		visible = self._completed_games.query(current_filter, current_sort)
		cursor = self._completed_games.sync_cursor()
		visible_ids = {item.game_id for item in visible}
		if previous_selected in visible_ids:
			selected_id = previous_selected
		elif visible:
			selected_id = visible[0].game_id
		else:
			selected_id = None
		has_more = not cursor.exhausted_older if cursor is not None else True
		with self._lock:
			if self._state.closed:
				return
			new_state = replace(
				self._state,
				account=account,
				total_downloaded=len(snapshot.items) if snapshot.has_value else 0,
				visible_games=visible,
				selected_game_id=selected_id,
				sync_cursor=cursor,
				synchronization_state=snapshot.synchronization_state,
				refresh_in_progress=snapshot.refresh_in_progress,
				loading_older=False if not snapshot.refresh_in_progress else self._state.loading_older,
				has_more_remote=has_more,
				last_error=snapshot.last_error,
			)
			self._publish_locked(new_state)

	def _publish_locked(self, state: MyGamesState) -> None:
		self._state = state
		listeners = tuple(self._listeners)
		for listener in listeners:
			listener(state)
