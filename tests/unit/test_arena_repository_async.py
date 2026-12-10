"""The Arena tournament index refresh as a runtime task.

The persisted dataset is part of the contract here: the payload written by a
refresh must be the payload a later start can restore, so both directions are
asserted against the current tournament model.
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
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessConnectionError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.repositories import ArenaRepository
from globalPlugins.accessibleLichess.accessible_lichess.lichess.tournament_watch import ArenaTournament

_TOURNAMENTS = (
	ArenaTournament("abcd1234", "Test Arena", "Standard", 5, 180, 0),
	ArenaTournament("efgh5678", "Second Arena", None, None, 300, 2),
)
_PAYLOAD_KEYS = {"id", "name", "variant", "players", "clock_seconds", "increment_seconds"}


class FakeStore:
	def __init__(self, record=None) -> None:
		self.record = record
		self.writes: list[dict[str, object]] = []

	def get_dataset(self, *, namespace, dataset_key):
		return self.record

	def put_dataset(
		self,
		*,
		namespace,
		dataset_key,
		dataset_kind,
		payload,
		revision,
		ttl_seconds,
		max_retention_seconds=None,
	):
		self.writes.append(
			{
				"namespace": namespace,
				"dataset_key": dataset_key,
				"payload": payload,
				"revision": revision,
			}
		)
		return SimpleNamespace(revision=revision)


class FakeAsyncTournamentClient:
	def __init__(self, *, hold: threading.Event | None = None, error: Exception | None = None) -> None:
		self.hold = hold
		self.error = error
		self.calls = 0
		self.entered = threading.Event()

	async def current_tournaments(self, *, force_refresh: bool = False, refresh_generation=None):
		self.calls += 1
		self.entered.set()
		if self.hold is not None:
			while not self.hold.is_set():
				await asyncio.sleep(0.005)
		if self.error is not None:
			raise self.error
		return _TOURNAMENTS


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconArenaRepositoryRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


def _repository(runtime, store, factory):
	def executor(work, name):
		raise AssertionError("the thread executor must not run when a runtime is available")

	return ArenaRepository(
		store,
		SimpleNamespace(transport=object()),
		executor=executor,
		dispatch=None,
		wall_clock=lambda: 100.0,
		runtime=runtime,
		async_client_factory=factory,
	)


def _wait_for(predicate, timeout: float = 5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.01)
	return False


def test_a_refresh_publishes_and_persists_the_current_model(runtime):
	store = FakeStore()
	api = FakeAsyncTournamentClient()
	repository = _repository(runtime, store, lambda: api)

	repository.refresh(force=True)
	assert _wait_for(lambda: repository.snapshot().has_value and store.writes)
	snapshot = repository.snapshot()
	assert snapshot.synchronization_state is SynchronizationState.FRESH
	assert [tournament.id for tournament in snapshot.items] == ["abcd1234", "efgh5678"]
	payload = store.writes[0]["payload"]
	assert [set(item) for item in payload] == [_PAYLOAD_KEYS, _PAYLOAD_KEYS]
	assert payload[0] == {
		"id": "abcd1234",
		"name": "Test Arena",
		"variant": "Standard",
		"players": 5,
		"clock_seconds": 180,
		"increment_seconds": 0,
	}
	assert payload[1]["variant"] is None
	assert api.calls == 1
	repository.close()


def test_a_restored_dataset_matches_what_a_refresh_writes():
	payload = [
		{
			"id": "abcd1234",
			"name": "Test Arena",
			"variant": "Standard",
			"players": 5,
			"clock_seconds": 180,
			"increment_seconds": 0,
		}
	]
	record = SimpleNamespace(payload=payload, expires_at=200.0, fetched_at=100.0, revision=3)
	repository = ArenaRepository(
		FakeStore(record),
		SimpleNamespace(transport=object()),
		dispatch=None,
		wall_clock=lambda: 100.0,
	)
	snapshot = repository.snapshot()
	assert snapshot.has_value is True
	assert snapshot.source == "persistent"
	assert snapshot.synchronization_state is SynchronizationState.FRESH
	assert snapshot.items[0].id == "abcd1234"
	assert snapshot.items[0].clock_seconds == 180
	repository.close()


def test_an_old_payload_shape_restores_as_empty_instead_of_failing():
	record = SimpleNamespace(
		payload=[{"id": "abcd1234", "status": "started", "minutes": 3}],
		expires_at=200.0,
		fetched_at=100.0,
		revision=3,
	)
	repository = ArenaRepository(
		FakeStore(record),
		SimpleNamespace(transport=object()),
		dispatch=None,
		wall_clock=lambda: 100.0,
	)
	assert repository.snapshot().has_value is False
	repository.close()


def test_a_failed_refresh_keeps_the_rows_and_records_the_error(runtime):
	store = FakeStore()
	api = FakeAsyncTournamentClient()
	repository = _repository(runtime, store, lambda: api)
	repository.refresh(force=True)
	assert _wait_for(lambda: repository.snapshot().has_value)

	api.error = LichessConnectionError("Lichess is unreachable")
	repository.refresh(force=True)
	assert _wait_for(lambda: repository.snapshot().last_error is not None)
	snapshot = repository.snapshot()
	assert [tournament.id for tournament in snapshot.items] == ["abcd1234", "efgh5678"]
	assert snapshot.synchronization_state in {
		SynchronizationState.STALE,
		SynchronizationState.OFFLINE,
	}
	assert len(store.writes) == 1
	repository.close()


def test_a_superseded_refresh_cannot_publish_or_persist(runtime):
	store = FakeStore()
	hold = threading.Event()
	api = FakeAsyncTournamentClient(hold=hold)
	repository = _repository(runtime, store, lambda: api)

	repository.refresh(force=True)
	assert api.entered.wait(5.0)
	repository.invalidate()
	hold.set()
	assert _wait_for(lambda: repository._refresh_in_flight is False)
	assert repository.snapshot().synchronization_state is not SynchronizationState.FRESH
	assert store.writes == []
	repository.close()


def test_close_cancels_an_in_flight_refresh(runtime):
	store = FakeStore()
	hold = threading.Event()
	api = FakeAsyncTournamentClient(hold=hold)
	repository = _repository(runtime, store, lambda: api)
	repository.refresh(force=True)
	assert api.entered.wait(5.0)

	repository.close()
	assert _wait_for(lambda: repository._refresh_in_flight is False)
	assert store.writes == []
	hold.set()


def test_a_repository_without_a_runtime_keeps_the_thread_path():
	store = FakeStore()
	calls: list[str] = []

	def executor(work, name):
		calls.append(name)
		work()

	repository = ArenaRepository(
		store,
		SimpleNamespace(transport=object()),
		executor=executor,
		dispatch=None,
		wall_clock=lambda: 100.0,
	)
	repository._client = SimpleNamespace(current_tournaments=lambda force_refresh: _TOURNAMENTS)
	repository.refresh(force=True)
	assert calls == ["ChessBeaconArenaIndexSync"]
	assert repository.snapshot().synchronization_state is SynchronizationState.FRESH
	assert store.writes[0]["payload"][0]["id"] == "abcd1234"
	repository.close()
