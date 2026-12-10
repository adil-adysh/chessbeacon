"""The completed-games batch refresh as a runtime task.

The store is the real persistent store: the incremental cursor and the persisted
rows are part of the contract, so a fake would hide exactly the behaviour under
test. Only the account service and the coroutine game-history API are
deterministic fakes, which lets the generation fence, the cursor hand-off and
cancellation be driven precisely.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	AccountAuthStatus,
	AccountStateSnapshot,
	RequestPriority,
	SynchronizationState,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessConnectionError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.game_history import (
	parse_user_game_ndjson_summary,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.persistent_store import (
	PersistentLichessStore,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.repositories import (
	CompletedGamesRepository,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streams import (
	AccountEvent,
	AccountEventKind,
)

_NEWEST_TS = 1_700_000_000_000


def _summary(game_id: str, *, ts: int, opponent: str = "Opponent", white: str = "Me"):
	payload = {
		"id": game_id,
		"rated": True,
		"variant": "standard",
		"speed": "blitz",
		"createdAt": ts - 120_000,
		"lastMoveAt": ts,
		"status": "mate",
		"winner": "white",
		"players": {
			"white": {"user": {"name": white, "id": white.casefold()}, "rating": 1500},
			"black": {"user": {"name": opponent, "id": opponent.casefold()}, "rating": 1520},
		},
		"opening": {"eco": "C50", "name": "Italian Game"},
		"clock": {"initial": 300, "increment": 0},
	}
	return parse_user_game_ndjson_summary(json.loads(json.dumps(payload)), account_username=white, account_id="me")


class FakeAccountService:
	def __init__(self, *, account_id: str | None = "me", session_generation: int = 1) -> None:
		self._snapshot = AccountStateSnapshot(
			status=AccountAuthStatus.VERIFIED if account_id else AccountAuthStatus.SIGNED_OUT,
			account_id=account_id,
			username=account_id,
			session_generation=session_generation,
		)

	def state(self) -> AccountStateSnapshot:
		return self._snapshot

	def authenticated_client(self):
		return SimpleNamespace(token="test-token")

	def subscribe(self, listener):
		return lambda: None

	def subscribe_events(self, listener):
		return lambda: None

	def switch_session(self, session_generation: int) -> None:
		self._snapshot = AccountStateSnapshot(
			status=AccountAuthStatus.VERIFIED,
			account_id=self._snapshot.account_id,
			username=self._snapshot.username,
			session_generation=session_generation,
		)


class FakeAsyncHistory:
	def __init__(
		self,
		*,
		batches: list[tuple] | None = None,
		hold: threading.Event | None = None,
		error: Exception | None = None,
		summary: object | None = None,
		summary_error: Exception | None = None,
	) -> None:
		self.batches = list(batches or [])
		self.hold = hold
		self.error = error
		self.summary = summary
		self.summary_error = summary_error
		self.calls: list[dict[str, object]] = []
		self.summary_calls: list[str] = []
		self.should_stop = None
		self.entered = threading.Event()

	async def iter_user_game_summaries(
		self,
		username: str,
		*,
		limit: int = 50,
		since_ms: int | None = None,
		until_ms: int | None = None,
		account_id: str | None = None,
		priority: RequestPriority = RequestPriority.FOREGROUND,
		should_stop=None,
	) -> tuple:
		self.calls.append(
			{
				"username": username,
				"limit": limit,
				"since_ms": since_ms,
				"until_ms": until_ms,
				"account_id": account_id,
				"priority": priority,
			}
		)
		self.should_stop = should_stop
		self.entered.set()
		if self.hold is not None:
			while not self.hold.is_set():
				await asyncio.sleep(0.005)
		if self.error is not None:
			raise self.error
		return self.batches.pop(0) if self.batches else ()

	async def fetch_game_summary(
		self,
		game_id: str,
		*,
		account_username: str = "",
		account_id: str | None = None,
		priority: RequestPriority = RequestPriority.RECONCILIATION,
	):
		self.summary_calls.append(game_id)
		if self.summary_error is not None:
			raise self.summary_error
		return self.summary


class _InlineGateway:
	"""A gateway that runs the call inline, so the thread path needs no workers."""

	def execute(self, identity, work, **kwargs):
		return work()


class _FakeLines:
	def __init__(self, lines: list[str]) -> None:
		self._lines = lines

	def __enter__(self):
		return self

	def __exit__(self, *exc_info) -> bool:
		return False

	def iter_lines(self, cancel_event=None):
		return iter(self._lines)


class _SyncHistoryClient:
	token = "test-token"

	def __init__(self, lines: list[str]) -> None:
		self._lines = lines
		self.paths: list[str] = []

	def open_text_stream(self, path: str, *, accept: str):
		self.paths.append(path)
		return _FakeLines(self._lines)


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconCompletedGamesRepositoryRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


@pytest.fixture
def store(tmp_path: Path):
	instance = PersistentLichessStore(tmp_path / "completed_games.redb", wall_clock=lambda: 100.0)
	try:
		yield instance
	finally:
		instance.close()


def _repository(runtime, store, account, factory):
	def executor(work, name):
		raise AssertionError("the thread executor must not run when a runtime is available")

	return CompletedGamesRepository(
		account,
		store,
		_InlineGateway(),
		executor=executor,
		dispatch=None,
		wall_clock=lambda: 100.0,
		initial_batch_size=2,
		runtime=runtime,
		async_history_factory=factory,
	)


def _wait_for(predicate, timeout: float = 5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.01)
	return False


def test_a_recent_refresh_persists_and_publishes_from_a_runtime_task(runtime, store):
	api = FakeAsyncHistory(batches=[(_summary("game0001", ts=_NEWEST_TS),)])
	seen: list[tuple[str, str]] = []
	repository = _repository(
		runtime,
		store,
		FakeAccountService(),
		lambda token, account_id: (seen.append((token, account_id)) or api),
	)

	repository.refresh_recent(force=True)
	assert _wait_for(lambda: repository.snapshot().synchronization_state is SynchronizationState.FRESH)
	snapshot = repository.snapshot()
	assert snapshot.has_value is True
	assert snapshot.source == "network"
	assert snapshot.refresh_in_progress is False
	assert [game.game_id for game in repository.query()] == ["game0001"]
	assert seen == [("test-token", "me")]
	assert api.calls[0]["limit"] == 2
	assert api.calls[0]["since_ms"] is None
	cursor = repository.sync_cursor()
	# A short first page proves there is nothing older to load.
	assert cursor is not None and cursor.total_synced == 1 and cursor.exhausted_older is True
	repository.close()


def test_a_full_first_page_is_published_as_partial(runtime, store):
	api = FakeAsyncHistory(
		batches=[(_summary("game0002", ts=_NEWEST_TS), _summary("game0001", ts=_NEWEST_TS - 1000))]
	)
	repository = _repository(runtime, store, FakeAccountService(), lambda token, account_id: api)

	repository.refresh_recent(force=True)
	assert _wait_for(
		lambda: repository.snapshot().has_value and not repository.snapshot().refresh_in_progress
	)
	snapshot = repository.snapshot()
	# A full page means older games may still exist, so it is not "complete".
	assert snapshot.synchronization_state is SynchronizationState.PARTIAL
	assert snapshot.completeness == "partial"
	assert repository.sync_cursor().exhausted_older is False
	repository.close()


def test_the_next_batch_uses_the_persisted_boundary_as_its_since_window(runtime, store):
	api = FakeAsyncHistory(
		batches=[
			(_summary("game0002", ts=_NEWEST_TS), _summary("game0001", ts=_NEWEST_TS - 1000)),
			(_summary("game0003", ts=_NEWEST_TS + 60_000),),
		]
	)
	repository = _repository(runtime, store, FakeAccountService(), lambda token, account_id: api)

	repository.refresh_recent(force=True)
	assert _wait_for(
		lambda: repository.snapshot().has_value and not repository.snapshot().refresh_in_progress
	)
	repository.refresh_recent(force=True)
	assert _wait_for(lambda: len(api.calls) == 2)
	assert api.calls[1]["since_ms"] == _NEWEST_TS - repository._BOUNDARY_OVERLAP_MS
	# The second answer is shorter than the batch, so the "recent" window is done.
	assert _wait_for(
		lambda: [game.game_id for game in repository.query()] == ["game0003", "game0002", "game0001"]
	)
	# Exhaustion is only upgraded from the first page, so the window stays "partial".
	assert repository.snapshot().synchronization_state is SynchronizationState.PARTIAL
	repository.close()



def test_loading_older_uses_the_until_window_and_marks_exhaustion(runtime, store):
	api = FakeAsyncHistory(
		batches=[
			(_summary("game0004", ts=_NEWEST_TS), _summary("game0003", ts=_NEWEST_TS - 1000)),
			(_summary("game0003", ts=_NEWEST_TS - 1000), _summary("game0002", ts=_NEWEST_TS - 2000)),
			(_summary("game0001", ts=_NEWEST_TS - 3000),),
		]
	)
	repository = _repository(runtime, store, FakeAccountService(), lambda token, account_id: api)

	repository.refresh_recent(force=True)
	assert _wait_for(lambda: repository.snapshot().refresh_in_progress is False and repository.sync_cursor() is not None)
	repository.load_older(batch_size=2)
	assert _wait_for(lambda: len(api.calls) == 2)
	# The older page continues strictly below the oldest boundary (plus one ms).
	assert api.calls[1]["until_ms"] == _NEWEST_TS - 1000 + 1
	assert _wait_for(lambda: len(repository.query()) == 3)
	assert repository.sync_cursor().exhausted_older is False

	repository.load_older(batch_size=2)
	assert _wait_for(lambda: len(api.calls) == 3)
	assert api.calls[2]["until_ms"] == _NEWEST_TS - 2000 + 1
	# A short page means there is nothing older left.
	assert _wait_for(lambda: repository.sync_cursor().exhausted_older is True)
	assert [game.game_id for game in repository.query()] == ["game0004", "game0003", "game0002", "game0001"]
	repository.close()


def test_the_batch_checks_the_account_fence_between_rows(runtime, store):
	hold = threading.Event()
	api = FakeAsyncHistory(batches=[(_summary("game0001", ts=_NEWEST_TS),)], hold=hold)
	account = FakeAccountService()
	repository = _repository(runtime, store, account, lambda token, account_id: api)

	repository.refresh_recent(force=True)
	assert api.entered.wait(5.0)
	assert api.should_stop is not None and api.should_stop() is False
	account.switch_session(2)
	assert api.should_stop() is True
	hold.set()
	assert _wait_for(lambda: repository._sync_in_flight is False)
	# A superseded session cannot publish the rows it fetched.
	assert repository.snapshot().has_value is False
	assert repository.query() == ()
	repository.close()


def test_a_superseded_batch_cannot_publish_its_rows(runtime, store):
	hold = threading.Event()
	api = FakeAsyncHistory(batches=[(_summary("game0001", ts=_NEWEST_TS),)], hold=hold)
	repository = _repository(runtime, store, FakeAccountService(), lambda token, account_id: api)

	repository.refresh_recent(force=True)
	assert api.entered.wait(5.0)
	repository.invalidate()
	hold.set()
	assert _wait_for(lambda: repository._sync_in_flight is False)
	assert repository.snapshot().has_value is False
	assert repository.query() == ()
	repository.close()


def test_a_failed_batch_keeps_the_previous_rows_and_records_the_error(runtime, store):
	api = FakeAsyncHistory(batches=[(_summary("game0001", ts=_NEWEST_TS),)])
	repository = _repository(runtime, store, FakeAccountService(), lambda token, account_id: api)
	repository.refresh_recent(force=True)
	assert _wait_for(lambda: repository.snapshot().synchronization_state is SynchronizationState.FRESH)

	api.error = LichessConnectionError("Lichess is unreachable")
	repository.refresh_recent(force=True)
	assert _wait_for(lambda: repository.snapshot().last_error is not None)
	snapshot = repository.snapshot()
	assert snapshot.has_value is True
	assert [game.game_id for game in repository.query()] == ["game0001"]
	assert snapshot.synchronization_state in {
		SynchronizationState.OFFLINE,
		SynchronizationState.STALE,
	}
	assert snapshot.refresh_in_progress is False
	repository.close()


def test_close_cancels_an_in_flight_batch_and_clears_the_refreshing_flag(runtime, store):
	hold = threading.Event()
	api = FakeAsyncHistory(batches=[(_summary("game0001", ts=_NEWEST_TS),)], hold=hold)
	repository = _repository(runtime, store, FakeAccountService(), lambda token, account_id: api)
	repository.refresh_recent(force=True)
	assert api.entered.wait(5.0)
	assert repository.snapshot().refresh_in_progress is True

	repository.close()
	assert _wait_for(lambda: repository._sync_in_flight is False)
	assert repository.snapshot().refresh_in_progress is False
	assert repository.query() == ()
	hold.set()


def test_a_game_finish_event_inserts_one_game_through_the_runtime(runtime, store):
	finished = _summary("game0009", ts=_NEWEST_TS)
	api = FakeAsyncHistory(summary=finished)
	repository = _repository(runtime, store, FakeAccountService(), lambda token, account_id: api)

	repository._on_account_event(
		AccountEvent(
			AccountEventKind.GAME_FINISH,
			"game0009",
			{"type": "gameFinish", "game": {"id": "game0009"}},
			"fp",
		)
	)
	assert _wait_for(lambda: [game.game_id for game in repository.query()] == ["game0009"])
	assert api.summary_calls == ["game0009"]
	assert repository.snapshot().source == "event"
	assert repository.sync_cursor().total_synced == 1
	repository.close()


def test_a_failed_game_finish_falls_back_to_a_recent_refresh(runtime, store):
	api = FakeAsyncHistory(
		batches=[(_summary("game0001", ts=_NEWEST_TS),)],
		summary_error=LichessConnectionError("export unavailable"),
	)
	repository = _repository(runtime, store, FakeAccountService(), lambda token, account_id: api)

	repository._on_account_event(
		AccountEvent(
			AccountEventKind.GAME_FINISH,
			"game0009",
			{"type": "gameFinish", "game": {"id": "game0009"}},
			"fp",
		)
	)
	assert _wait_for(lambda: len(api.calls) == 1)
	assert [game.game_id for game in repository.query()] == ["game0001"]
	repository.close()


def test_a_forced_refresh_during_a_batch_runs_after_it_completes(runtime, store):
	hold = threading.Event()
	api = FakeAsyncHistory(
		batches=[
			(_summary("game0002", ts=_NEWEST_TS), _summary("game0001", ts=_NEWEST_TS - 1000)),
			(_summary("game0003", ts=_NEWEST_TS + 60_000),),
		],
		hold=hold,
	)
	repository = _repository(runtime, store, FakeAccountService(), lambda token, account_id: api)
	repository.refresh_recent(force=True)
	assert api.entered.wait(5.0)

	# A forced refresh that arrives mid-batch is remembered, not silently dropped.
	repository.refresh_recent(force=True)
	hold.set()

	assert _wait_for(lambda: len(api.calls) == 2)
	assert _wait_for(
		lambda: [game.game_id for game in repository.query()] == ["game0003", "game0002", "game0001"]
	)
	assert repository._pending_refresh is False
	repository.close()


def test_a_cancelled_batch_drops_its_deferred_refresh(runtime, store):
	hold = threading.Event()
	api = FakeAsyncHistory(batches=[(_summary("game0001", ts=_NEWEST_TS),)], hold=hold)
	repository = _repository(runtime, store, FakeAccountService(), lambda token, account_id: api)
	repository.refresh_recent(force=True)
	assert api.entered.wait(5.0)
	repository.refresh_recent(force=True)
	assert repository._pending_refresh is True

	repository.close()
	assert _wait_for(lambda: repository._sync_in_flight is False)
	assert repository._pending_refresh is False
	assert repository.query() == ()
	hold.set()


def test_a_repository_without_a_runtime_keeps_the_thread_path(store):
	account = FakeAccountService()
	calls: list[str] = []
	client = _SyncHistoryClient(
		[
			json.dumps({"id": "game0001", "lastMoveAt": _NEWEST_TS, "createdAt": _NEWEST_TS - 1000,
				"status": "resign", "winner": "white", "speed": "blitz", "variant": "standard",
				"players": {
					"white": {"user": {"name": "Me", "id": "me"}, "rating": 1500},
					"black": {"user": {"name": "Opponent", "id": "opponent"}, "rating": 1520},
				}})
		]
	)
	account.authenticated_client = lambda: client  # type: ignore[method-assign]

	def executor(work, name):
		calls.append(name)
		work()

	repository = CompletedGamesRepository(
		account,
		store,
		_InlineGateway(),
		executor=executor,
		dispatch=None,
		wall_clock=lambda: 100.0,
		initial_batch_size=2,
	)
	repository.refresh_recent(force=True)
	assert calls == ["ChessBeaconCompletedGamesSync"]
	assert repository.snapshot().synchronization_state is SynchronizationState.FRESH
	assert [game.game_id for game in repository.query()] == ["game0001"]
	assert "/api/games/user/me?" in client.paths[0]
	assert "max=2" in client.paths[0]
	repository.close()
