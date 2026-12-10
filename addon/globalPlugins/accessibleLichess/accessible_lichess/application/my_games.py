"""Pure-Python controller for the My Games completed-history activity."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from threading import RLock
from typing import Any, Protocol, cast

from ..chess_core.pgn import PGNReview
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

log = logging.getLogger(__name__)


def _has_active_filter(criteria: CompletedGameFilter) -> bool:
	return any((
		criteria.opponent_query.strip(),
		criteria.opening_query.strip(),
		criteria.color not in {"", "all"},
		criteria.result not in {"", "all"},
		criteria.rated not in {"", "all"},
		criteria.speed not in {"", "all"},
		criteria.variant not in {"", "all"},
		criteria.since_ms is not None,
		criteria.until_ms is not None,
	))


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
	page_size: int = 50
	page_index: int = 0
	has_previous_page: bool = False
	has_next_page: bool = False
	query_in_progress: bool = False
	results_stale_for_pending_query: bool = False


class MyGamesController:
	"""Own My Games bounded pagination, async filtering, and cache-first PGN opening."""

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
		page_size: int = 50,
	) -> None:
		self._account_port = account_port
		self._completed_games = completed_games
		self._game_exports = game_exports
		self._operations = operations
		self._executor = executor
		# A download or large-history query runs as a runtime task when the
		# composition root has one; the executor stays as the fallback for
		# runtime-less compositions and headless tests.
		self._runtime = runtime
		self._dispatch = dispatch
		self._page_size = max(1, int(page_size))
		self._submissions: set[Submission] = set()
		self._query_submission: Submission | None = None
		self._query_generation = 0
		self._page_cursors: dict[int, object | None] = {0: None}
		self._lock = RLock()
		self._listeners: list[Callable[[MyGamesState], None]] = []
		self._state = MyGamesState(
			account=account_port.state(),
			page_size=self._page_size,
		)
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
		new_state: MyGamesState | None = None
		listeners: tuple[Callable[[MyGamesState], None], ...] = ()
		with self._lock:
			if self._state.closed or self._state.loading_older or not self._state.has_more_remote:
				return
			new_state = replace(self._state, loading_older=True, status_notice="Loading older games…")
			self._state = new_state
			listeners = tuple(self._listeners)
		self._emit(new_state, listeners)
		self._completed_games.load_older(batch_size=batch_size)

	def next_page(self) -> bool:
		"""Advance to the next bounded local page when available."""
		with self._lock:
			if self._state.closed or not self._state.has_next_page:
				return False
			self._state = replace(
				self._state,
				page_index=self._state.page_index + 1,
				results_stale_for_pending_query=True,
			)
		self._recompute_state(
			snapshot=self._completed_games.snapshot(),
			account=self._account_port.state(),
		)
		return True

	def previous_page(self) -> bool:
		"""Return to the previous bounded local page."""
		with self._lock:
			if self._state.closed or self._state.page_index <= 0:
				return False
			self._state = replace(
				self._state,
				page_index=self._state.page_index - 1,
				results_stale_for_pending_query=True,
			)
		self._recompute_state(
			snapshot=self._completed_games.snapshot(),
			account=self._account_port.state(),
		)
		return True

	def set_filter(self, criteria: CompletedGameFilter) -> None:
		emit_pair: tuple[MyGamesState, tuple[Callable[[MyGamesState], None], ...]] | None = None
		with self._lock:
			if self._state.closed or criteria == self._state.filter:
				return
			self._page_cursors = {0: None}
			stale = bool(
				self._runtime is not None and hasattr(self._completed_games, "query_page_async")
			)
			self._state = replace(
				self._state,
				filter=criteria,
				page_index=0,
				results_stale_for_pending_query=stale,
			)
			if stale:
				emit_pair = (self._state, tuple(self._listeners))
		if emit_pair is not None:
			self._emit(*emit_pair)
		self._recompute_state(snapshot=self._completed_games.snapshot(), account=self._account_port.state())

	def set_sort(self, sort: CompletedGameSort) -> None:
		emit_pair: tuple[MyGamesState, tuple[Callable[[MyGamesState], None], ...]] | None = None
		with self._lock:
			if self._state.closed or sort == self._state.sort:
				return
			self._page_cursors = {0: None}
			stale = bool(
				self._runtime is not None and hasattr(self._completed_games, "query_page_async")
			)
			self._state = replace(
				self._state,
				sort=sort,
				page_index=0,
				results_stale_for_pending_query=stale,
			)
			if stale:
				emit_pair = (self._state, tuple(self._listeners))
		if emit_pair is not None:
			self._emit(*emit_pair)
		self._recompute_state(snapshot=self._completed_games.snapshot(), account=self._account_port.state())

	def select_game(self, game_id: str | None) -> None:
		new_state: MyGamesState | None = None
		listeners: tuple[Callable[[MyGamesState], None], ...] = ()
		with self._lock:
			if self._state.closed or self._state.selected_game_id == game_id:
				return
			new_state = replace(self._state, selected_game_id=game_id)
			self._state = new_state
			listeners = tuple(self._listeners)
		self._emit(new_state, listeners)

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
		on_review_loaded: Callable[[str, str, PGNReview], None] | None = None,
	) -> None:
		"""Open a completed game PGN immediately from memory cache or retrieve off UI thread."""
		try:
			cleaned_id = validate_completed_game_id(game_id)
		except ValueError as error:
			on_error(game_id, str(error))
			return
		account_id = self._account_port.state().account_id
		if not force_refresh and on_review_loaded is None:
			mem_lookup = getattr(self._game_exports, "get_memory_cached_pgn", None)
			if mem_lookup is None:
				mem_lookup = self._game_exports.get_cached_pgn
			cached = mem_lookup(cleaned_id, account_id=account_id)
			if cached is not None:
				on_loaded(cleaned_id, cached)
				return
		ticket = self._operations.begin(OperationKind.GAME_IMPORT, identity=cleaned_id)
		self._operations.start(ticket)
		with self._lock:
			new_state = replace(
				self._state,
				opening_game_id=cleaned_id,
				status_notice=f"Loading game {cleaned_id}…",
			)
			self._state = new_state
			listeners = tuple(self._listeners)
		self._emit(new_state, listeners)

		def work() -> object:
			pgn = self._game_exports.fetch_pgn(
				cleaned_id,
				account_id=account_id,
				force_refresh=force_refresh,
				priority=RequestPriority.FOREGROUND,
			)
			if on_review_loaded is not None:
				return (pgn, PGNReview.from_text(pgn))
			return pgn

		def done(result: object | None, error: Exception | None) -> None:
			if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], str):
				self._finish_open_game(
					ticket,
					cleaned_id,
					result[0],
					error,
					on_loaded,
					on_error,
					review=result[1],
					on_review_loaded=on_review_loaded,
				)
			else:
				self._finish_open_game(
					ticket,
					cleaned_id,
					result if isinstance(result, str) else None,
					error,
					on_loaded,
					on_error,
					on_review_loaded=on_review_loaded,
				)

		if (
			self._runtime is not None
			and self._dispatch is not None
			and self._game_exports.supports_async
			and self._submit_download(
				ticket,
				cleaned_id,
				account_id,
				force_refresh,
				on_loaded,
				on_error,
				on_review_loaded=on_review_loaded,
			)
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
		*,
		on_review_loaded: Callable[[str, str, PGNReview], None] | None = None,
	) -> bool:
		"""Load/download and validate one PGN as a runtime task; return False if none could start."""
		runtime = self._runtime
		dispatch = self._dispatch
		if runtime is None or dispatch is None:
			return False
		holder: list[Submission] = []

		async def run() -> None:
			review: PGNReview | None = None
			try:
				fetch_review = getattr(self._game_exports, "fetch_review_async", None)
				if on_review_loaded is not None and callable(fetch_review):
					typed_fetch = cast(
						"Callable[..., Awaitable[tuple[str, PGNReview]]]", fetch_review
					)
					pgn, review = await typed_fetch(
						game_id,
						account_id=account_id,
						force_refresh=force_refresh,
						priority=RequestPriority.FOREGROUND,
					)
				else:
					pgn = await self._game_exports.fetch_pgn_async(
						game_id,
						account_id=account_id,
						force_refresh=force_refresh,
						priority=RequestPriority.FOREGROUND,
					)
					if on_review_loaded is not None:
						review = PGNReview.from_text(pgn)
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
					lambda pgn=pgn, review=review: self._finish_open_game(
						ticket,
						game_id,
						pgn,
						None,
						on_loaded,
						on_error,
						review=review,
						on_review_loaded=on_review_loaded,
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
		*,
		review: PGNReview | None = None,
		on_review_loaded: Callable[[str, str, PGNReview], None] | None = None,
	) -> None:
		"""Apply one download outcome outside controller locks on the UI thread."""
		emit_state: MyGamesState | None = None
		emit_listeners: tuple[Callable[[MyGamesState], None], ...] = ()
		with self._lock:
			closed = self._state.closed
			if not closed and self._state.opening_game_id == game_id:
				emit_state = replace(self._state, opening_game_id=None, status_notice=None)
				self._state = emit_state
				emit_listeners = tuple(self._listeners)
		if emit_state is not None:
			self._emit(emit_state, emit_listeners)
		if closed or not self._operations.is_valid(ticket):
			return
		if error is not None or pgn is None:
			self._operations.fail(ticket)
			on_error(game_id, str(error) if error is not None else "Invalid game PGN response.")
			return
		self._operations.complete(ticket)
		if on_review_loaded is not None and review is not None:
			on_review_loaded(game_id, pgn, review)
		else:
			on_loaded(game_id, pgn)

	def search_completeness_message(self) -> str:
		"""Explain clearly whether the current view reflects a bounded page or active filter."""
		with self._lock:
			state = self._state
		total = state.total_downloaded
		visible = len(state.visible_games)
		prefix = "Updating results… " if state.results_stale_for_pending_query else ""
		if state.account.status is AccountAuthStatus.RESTORING and total == 0:
			return f"{prefix}Restoring saved Lichess account…"
		if not state.account.has_usable_identity and total == 0:
			return f"{prefix}Sign in to Lichess to browse your completed games, or open a game by ID."
		if total == 0:
			if state.refresh_in_progress:
				return f"{prefix}Synchronizing your completed games from Lichess…"
			if state.last_error:
				return f"{prefix}Could not load games: {state.last_error}"
			return f"{prefix}No completed games downloaded yet."
		has_filter = _has_active_filter(state.filter)
		if visible == 0:
			if state.results_stale_for_pending_query or state.query_in_progress:
				return f"Searching {total:,} downloaded games…"
			if has_filter:
				if state.has_more_remote:
					return (
						f"No matching games found in the {total:,} downloaded games. "
						"More older games may exist on Lichess; use Load older games to download more history."
					)
				return f"No matching games found in your {total:,} synchronized games."
			return f"No games on this page of {total:,} downloaded games."
		start_num = (state.page_index * state.page_size) + 1
		end_num = start_num + visible - 1
		more_note = " More older games may be available on Lichess." if state.has_more_remote else " Full synchronized history loaded."
		if has_filter:
			return f"{prefix}Showing matching games {start_num} to {end_num} from {total:,} downloaded games.{more_note}"
		return f"{prefix}Showing games {start_num} to {end_num} of {total:,} downloaded games.{more_note}"

	def close(self) -> None:
		with self._lock:
			if self._state.closed:
				return
			self._unsub_account()
			self._unsub_games()
			self._operations.close()
			self._query_generation += 1
			pending = list(self._submissions)
			if self._query_submission is not None:
				pending.append(self._query_submission)
				self._query_submission = None
			self._submissions.clear()
			new_state = replace(
				self._state,
				closed=True,
				refresh_in_progress=False,
				loading_older=False,
				query_in_progress=False,
				results_stale_for_pending_query=False,
			)
			self._state = new_state
			listeners = tuple(self._listeners)
		self._emit(new_state, listeners)
		# Closing the activity cancels its downloads and queries instead of leaving them running.
		for submission in pending:
			submission.cancel()

	def _on_account_changed(self, account: AccountStateSnapshot) -> None:
		with self._lock:
			if self._state.closed:
				return
			if account.account_id != self._state.account.account_id:
				self._operations.advance_generation()
				self._page_cursors = {0: None}
				self._query_generation += 1
				self._state = replace(self._state, page_index=0)
		self._recompute_state(snapshot=self._completed_games.snapshot(), account=account)

	def _on_games_changed(self, snapshot: DataSnapshot[tuple[CompletedGameSummary, ...]]) -> None:
		with self._lock:
			if self._state.closed:
				return
			self._page_cursors = {0: None}
		self._recompute_state(snapshot=snapshot, account=self._account_port.state())

	def _set_notice(self, message: str) -> None:
		with self._lock:
			if self._state.closed:
				return
			new_state = replace(self._state, status_notice=message)
			self._state = new_state
			listeners = tuple(self._listeners)
		self._emit(new_state, listeners)

	def _repo_total_downloaded(self, snapshot: DataSnapshot[tuple[CompletedGameSummary, ...]], visible_count: int) -> int:
		total_fn = getattr(self._completed_games, "total_downloaded", None)
		repo_total = int(cast("Callable[[], int]", total_fn)()) if callable(total_fn) else 0
		snap_len = len(snapshot.items) if snapshot.has_value else 0
		return max(repo_total, snap_len, visible_count)

	def _recompute_state(
		self,
		*,
		snapshot: DataSnapshot[tuple[CompletedGameSummary, ...]],
		account: AccountStateSnapshot,
	) -> None:
		query_async = getattr(self._completed_games, "query_page_async", None)
		with self._lock:
			if self._state.closed:
				return
			current_filter = self._state.filter
			current_sort = self._state.sort
			previous_selected = self._state.selected_game_id
			page_index = self._state.page_index
			page_size = self._state.page_size
			fast_unfiltered_first_page = (
				not _has_active_filter(current_filter)
				and current_sort is CompletedGameSort.RECENT
				and page_index == 0
				and snapshot.has_value
			)
			use_async = (
				self._runtime is not None
				and callable(query_async)
				and not fast_unfiltered_first_page
				and account.has_usable_identity
				and bool(account.account_id)
			)

		cursor = self._completed_games.sync_cursor()
		has_more = not cursor.exhausted_older if cursor is not None else True

		if fast_unfiltered_first_page:
			visible = tuple(snapshot.items[:page_size])
			total = self._repo_total_downloaded(snapshot, len(visible))
			has_next = total > len(visible)
			visible_ids = {item.game_id for item in visible}
			if previous_selected in visible_ids:
				selected_id = previous_selected
			elif visible:
				selected_id = visible[0].game_id
			else:
				selected_id = None
			with self._lock:
				if self._state.closed:
					return
				self._query_generation += 1
				old_query = self._query_submission
				self._query_submission = None
				new_state = replace(
					self._state,
					account=account,
					total_downloaded=total,
					visible_games=visible,
					selected_game_id=selected_id,
					sync_cursor=cursor,
					synchronization_state=snapshot.synchronization_state,
					refresh_in_progress=snapshot.refresh_in_progress,
					loading_older=False if not snapshot.refresh_in_progress else self._state.loading_older,
					has_more_remote=has_more,
					last_error=snapshot.last_error,
					has_previous_page=False,
					has_next_page=has_next,
					query_in_progress=False,
					results_stale_for_pending_query=False,
				)
				self._state = new_state
				listeners = tuple(self._listeners)
			if old_query is not None:
				old_query.cancel()
			self._emit(new_state, listeners)
			return

		if use_async and account.account_id is not None:
			with self._lock:
				if self._state.closed:
					return
				self._query_generation += 1
				query_gen = self._query_generation
				old_query = self._query_submission
				self._query_submission = None
				page_cursor = self._page_cursors.get(page_index)
				target_account_id = account.account_id
				pending_state = replace(
					self._state,
					account=account,
					sync_cursor=cursor,
					synchronization_state=snapshot.synchronization_state,
					refresh_in_progress=snapshot.refresh_in_progress,
					loading_older=False if not snapshot.refresh_in_progress else self._state.loading_older,
					has_more_remote=has_more,
					last_error=snapshot.last_error,
					has_previous_page=page_index > 0,
					query_in_progress=True,
				)
				self._state = pending_state
				listeners = tuple(self._listeners)
			if old_query is not None:
				old_query.cancel()
			self._emit(pending_state, listeners)

			async def run_query() -> None:
				try:
					page = await query_async(  # type: ignore[misc]
						current_filter,
						current_sort,
						limit=page_size,
						offset=page_index * page_size,
						cursor=page_cursor,
						account_id=target_account_id,
					)
				except asyncio.CancelledError:
					raise
				except Exception as exc:  # noqa: BLE001 - report query failure cleanly
					self._apply_query_error(query_gen, target_account_id, str(exc))
					return
				self._apply_query_page(query_gen, target_account_id, page_index, page)

			assert self._runtime is not None
			submission = self._runtime.submit_quietly(
				run_query,
				name="ChessBeaconMyGamesQuery",
				owner="application.my_games",
			)
			if submission is not None:
				with self._lock:
					if self._state.closed or query_gen != self._query_generation:
						submission.cancel()
					else:
						self._query_submission = submission
				return

		# Synchronous bounded fallback (for runtime-less tests/headless compositions)
		query_page_sync = getattr(self._completed_games, "query_page", None)
		if callable(query_page_sync):
			with self._lock:
				page_cursor = self._page_cursors.get(page_index)
			page = cast("Callable[..., Any]", query_page_sync)(
				current_filter,
				current_sort,
				limit=page_size,
				offset=page_index * page_size,
				cursor=page_cursor,
			)
			visible = tuple(page.items)
			total = max(page.total_downloaded, self._repo_total_downloaded(snapshot, len(visible)))
			has_next = bool(page.has_more_local)
			next_cursor = page.next_cursor
		else:
			all_or_bounded = self._completed_games.query(current_filter, current_sort)
			visible = tuple(all_or_bounded[:page_size])
			total = self._repo_total_downloaded(snapshot, len(all_or_bounded))
			has_next = len(all_or_bounded) > page_size
			next_cursor = None
		visible_ids = {item.game_id for item in visible}
		if previous_selected in visible_ids:
			selected_id = previous_selected
		elif visible:
			selected_id = visible[0].game_id
		else:
			selected_id = None
		with self._lock:
			if self._state.closed:
				return
			if next_cursor is not None:
				self._page_cursors[page_index + 1] = next_cursor
			new_state = replace(
				self._state,
				account=account,
				total_downloaded=total,
				visible_games=visible,
				selected_game_id=selected_id,
				sync_cursor=cursor,
				synchronization_state=snapshot.synchronization_state,
				refresh_in_progress=snapshot.refresh_in_progress,
				loading_older=False if not snapshot.refresh_in_progress else self._state.loading_older,
				has_more_remote=has_more,
				last_error=snapshot.last_error,
				has_previous_page=page_index > 0,
				has_next_page=has_next,
				query_in_progress=False,
				results_stale_for_pending_query=False,
			)
			self._state = new_state
			listeners = tuple(self._listeners)
		self._emit(new_state, listeners)

	def _apply_query_page(self, query_gen: int, target_account_id: str, page_index: int, page: object) -> None:
		emit_state: MyGamesState | None = None
		emit_listeners: tuple[Callable[[MyGamesState], None], ...] = ()
		current_account = self._account_port.state()
		visible = tuple(getattr(page, "items", ()))
		total_downloaded = int(getattr(page, "total_downloaded", len(visible)))
		has_next = bool(getattr(page, "has_more_local", False))
		next_cursor = getattr(page, "next_cursor", None)
		with self._lock:
			if (
				self._state.closed
				or query_gen != self._query_generation
				or current_account.account_id != target_account_id
			):
				return
			previous_selected = self._state.selected_game_id
			visible_ids = {item.game_id for item in visible}
			if previous_selected in visible_ids:
				selected_id = previous_selected
			elif visible:
				selected_id = visible[0].game_id
			else:
				selected_id = None
			if next_cursor is not None:
				self._page_cursors[page_index + 1] = next_cursor
			self._query_submission = None
			emit_state = replace(
				self._state,
				account=current_account,
				total_downloaded=max(total_downloaded, len(visible)),
				visible_games=visible,
				selected_game_id=selected_id,
				has_previous_page=page_index > 0,
				has_next_page=has_next,
				query_in_progress=False,
				results_stale_for_pending_query=False,
				last_error=None,
			)
			self._state = emit_state
			emit_listeners = tuple(self._listeners)
		if emit_state is not None:
			if self._dispatch is not None:
				self._dispatch(lambda s=emit_state, ls=emit_listeners: self._emit(s, ls))
			else:
				self._emit(emit_state, emit_listeners)

	def _apply_query_error(self, query_gen: int, target_account_id: str, error_msg: str) -> None:
		emit_state: MyGamesState | None = None
		emit_listeners: tuple[Callable[[MyGamesState], None], ...] = ()
		current_account = self._account_port.state()
		with self._lock:
			if (
				self._state.closed
				or query_gen != self._query_generation
				or current_account.account_id != target_account_id
			):
				return
			self._query_submission = None
			emit_state = replace(
				self._state,
				query_in_progress=False,
				results_stale_for_pending_query=False,
				last_error=error_msg,
			)
			self._state = emit_state
			emit_listeners = tuple(self._listeners)
		if emit_state is not None:
			if self._dispatch is not None:
				self._dispatch(lambda s=emit_state, ls=emit_listeners: self._emit(s, ls))
			else:
				self._emit(emit_state, emit_listeners)

	@staticmethod
	def _emit(
		state: MyGamesState,
		listeners: tuple[Callable[[MyGamesState], None], ...],
	) -> None:
		for listener in listeners:
			try:
				listener(state)
			except Exception:
				log.exception("My Games state listener failed")
