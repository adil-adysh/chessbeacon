"""The official broadcast index refresh as a runtime task.

The dataset write and the generation fence are the contract, so the store is a
small recorder and the generation fence is driven directly. The coroutine client
is faked; the real one is covered by the coroutine-client test below.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	SynchronizationState,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import (
	AsyncLichessBroadcastClient,
	parse_official_broadcast,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.cache import LichessDataCache
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessConnectionError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.repositories import BroadcastRepository

_EVENTS = (
	{
		"tour": {
			"id": "abcd1234",
			"name": "Test Broadcast",
			"slug": "test-broadcast",
			"url": "https://lichess.org/broadcast/test-broadcast/abcd1234",
			"description": "Test description",
		},
		"rounds": [],
		"defaultRoundId": None,
	},
)
_TOURNAMENTS = (parse_official_broadcast(_EVENTS[0]),)


class FakeStore:
	def __init__(self) -> None:
		self.index_writes: list[tuple] = []

	def load_broadcast_index(self, *, namespace, dataset_key):
		return None

	def save_broadcast_index(
		self,
		*,
		namespace,
		dataset_key,
		dataset_kind,
		events,
		revision,
		ttl_seconds,
		max_retention_seconds=None,
	):
		self.index_writes.append((namespace, dataset_key, events, revision))
		return SimpleNamespace(revision=revision)


class FakeAsyncIndex:
	def __init__(self, *, events=_TOURNAMENTS, hold: threading.Event | None = None, error=None) -> None:
		self.events = events
		self.hold = hold
		self.error = error
		self.calls = 0
		self.entered = threading.Event()

	async def list_official(self, *, force_refresh: bool = False, priority=None):
		self.calls += 1
		self.entered.set()
		if self.hold is not None:
			while not self.hold.is_set():
				await asyncio.sleep(0.005)
		if self.error is not None:
			raise self.error
		return self.events


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconBroadcastIndexRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


def _repository(runtime, store, factory):
	def executor(work, name):
		raise AssertionError("the thread executor must not run when a runtime is available")

	return BroadcastRepository(
		SimpleNamespace(account_id="me"),
		store,
		SimpleNamespace(public_client=object()),
		executor=executor,
		dispatch=None,
		wall_clock=lambda: 100.0,
		runtime=runtime,
		async_index_factory=factory,
	)


def _wait_for(predicate, timeout: float = 5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.01)
	return False


def test_the_index_refresh_publishes_and_persists_from_a_runtime_task(runtime):
	store = FakeStore()
	api = FakeAsyncIndex()
	repository = _repository(runtime, store, lambda: api)

	repository.refresh_official_index(force=True)

	assert _wait_for(lambda: repository.official_index_snapshot().synchronization_state is SynchronizationState.FRESH)
	snapshot = repository.official_index_snapshot()
	assert snapshot.has_value is True
	assert [event.id for event in snapshot.items] == ["abcd1234"]
	assert snapshot.source == "network"
	assert snapshot.refresh_in_progress is False
	assert api.calls == 1
	assert store.index_writes and store.index_writes[0][2][0].id == "abcd1234"
	repository.close()


def test_a_superseded_index_refresh_cannot_publish(runtime):
	store = FakeStore()
	hold = threading.Event()
	api = FakeAsyncIndex(hold=hold)
	repository = _repository(runtime, store, lambda: api)

	repository.refresh_official_index(force=True)
	assert api.entered.wait(5.0)
	repository.invalidate_after_clear()
	hold.set()

	assert _wait_for(lambda: repository._index_refresh_in_flight is False)
	assert repository.official_index_snapshot().has_value is False
	assert store.index_writes == []
	repository.close()


def test_a_failed_index_refresh_keeps_the_rows_and_records_the_error(runtime):
	store = FakeStore()
	api = FakeAsyncIndex()
	repository = _repository(runtime, store, lambda: api)
	repository.refresh_official_index(force=True)
	assert _wait_for(lambda: repository.official_index_snapshot().synchronization_state is SynchronizationState.FRESH)

	api.error = LichessConnectionError("Lichess is unreachable")
	repository.refresh_official_index(force=True)
	assert _wait_for(lambda: repository.official_index_snapshot().last_error is not None)
	snapshot = repository.official_index_snapshot()
	assert snapshot.has_value is True
	assert [event.id for event in snapshot.items] == ["abcd1234"]
	assert snapshot.synchronization_state in {
		SynchronizationState.OFFLINE,
		SynchronizationState.STALE,
	}
	assert snapshot.refresh_in_progress is False
	repository.close()


def test_close_cancels_an_in_flight_index_refresh(runtime):
	store = FakeStore()
	hold = threading.Event()
	api = FakeAsyncIndex(hold=hold)
	repository = _repository(runtime, store, lambda: api)
	repository.refresh_official_index(force=True)
	assert api.entered.wait(5.0)
	assert repository.official_index_snapshot().refresh_in_progress is True

	repository.close()
	assert _wait_for(lambda: repository._index_refresh_in_flight is False)
	assert repository.official_index_snapshot().refresh_in_progress is False
	assert store.index_writes == []
	hold.set()


def test_a_repository_without_a_runtime_keeps_the_executor_path():
	store = FakeStore()
	calls: list[str] = []

	class _SyncClient:
		def list_official(self, cancel_event, *, force_refresh: bool = False):
			return _TOURNAMENTS

	repository = BroadcastRepository(
		SimpleNamespace(account_id="me"),
		store,
		SimpleNamespace(
			public_client=object(),
			execute=lambda *args, **kwargs: _TOURNAMENTS,
		),
		executor=lambda work, name: (calls.append(name), work()),
		dispatch=None,
		wall_clock=lambda: 100.0,
	)
	# The thread path builds its own LichessBroadcastClient, so patch the gateway
	# call it makes rather than the client class.
	import globalPlugins.accessibleLichess.accessible_lichess.lichess.repositories as module

	original = module.LichessBroadcastClient
	module.LichessBroadcastClient = lambda *args, **kwargs: _SyncClient()
	try:
		repository.refresh_official_index(force=True)
	finally:
		module.LichessBroadcastClient = original

	assert calls == ["ChessBeaconBroadcastIndexSync"]
	assert repository.official_index_snapshot().synchronization_state is SynchronizationState.FRESH
	assert store.index_writes and store.index_writes[0][2][0].id == "abcd1234"


class FakeNdjsonClient:
	def __init__(self, events) -> None:
		self.events = list(events)
		self.paths: list[str] = []

	async def iter_ndjson(self, path, **kwargs):
		self.paths.append(path)
		for event in self.events:
			yield event


def test_the_coroutine_index_client_reuses_the_shared_cache():
	client = FakeNdjsonClient(_EVENTS)
	cache = LichessDataCache(capacity=8)
	index = AsyncLichessBroadcastClient(client, cache=cache)

	first = asyncio.run(index.list_official(force_refresh=True))
	second = asyncio.run(index.list_official())

	assert [event.id for event in first] == ["abcd1234"]
	assert [event.id for event in second] == ["abcd1234"]
	# The second read is cache-only: one wire request for two calls.
	assert client.paths == ["/api/broadcast?nb=100"]
