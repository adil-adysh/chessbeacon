"""The completed-game PGN export as a runtime task.

The store is a small fake because this repository's contract is the cache/memory
protocol and the validation, not the redb schema (the persistent store has its
own suite). The real runtime is used because the coroutine path, its admission
slot and its cancellation are the subject here.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.repositories import (
	GameExportRepository,
)

_PGN = '[Event "Test"]\n[Site "https://lichess.org/game0001"]\n\n1. e4 e5 2. Nf3 *\n'


class FakeStore:
	def __init__(self) -> None:
		self.rows: dict[tuple[str, str | None], str] = {}
		self.writes: list[tuple[str, str | None]] = []

	def get_game_pgn(self, game_id: str, *, account_id: str | None = None):
		pgn = self.rows.get((game_id, account_id))
		if pgn is None:
			return None
		return (pgn, 100.0)

	def save_game_pgn(self, game_id: str, pgn: str, *, account_id: str | None = None) -> None:
		self.writes.append((game_id, account_id))
		self.rows[(game_id, account_id)] = pgn


class _SyncClient:
	token = "test-token"

	def get_text(self, path: str, *, accept: str = "text/plain") -> str:
		return _PGN


class FakeAccountService:
	def __init__(self, *, token: str | None = "test-token") -> None:
		self._token = token

	def authenticated_client(self):
		return _SyncClient() if self._token else None


class _InlineGateway:
	"""Runs scheduled sync work inline and exposes the public client."""

	public_client = SimpleNamespace(get_text=lambda path, accept=None: _PGN)

	def execute(self, identity, work, **kwargs):
		return work()


class FakeAsyncExport:
	def __init__(self, *, text: str = _PGN, hold: threading.Event | None = None, error=None) -> None:
		self.text = text
		self.hold = hold
		self.error = error
		self.calls: list[str] = []
		self.entered = threading.Event()

	async def fetch_pgn(self, game_id, *, priority=None) -> str:
		self.calls.append(game_id)
		self.entered.set()
		if self.hold is not None:
			while not self.hold.is_set():
				await asyncio.sleep(0.005)
		if self.error is not None:
			raise self.error
		return self.text


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconGameExportRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


def _repository(runtime, store, factory, *, token: str | None = "test-token"):
	return GameExportRepository(
		FakeAccountService(token=token),
		store,
		_InlineGateway(),
		clock=lambda: 100.0,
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


def test_a_download_persists_and_serves_the_next_call_from_cache(runtime):
	store = FakeStore()
	api = FakeAsyncExport()
	seen: list[tuple[str | None, str | None]] = []
	repository = _repository(
		runtime,
		store,
		lambda token, account_id: (seen.append((token, account_id)) or api),
	)

	pgn = asyncio.run(repository.fetch_pgn_async("game0001", account_id="me"))

	assert pgn == _PGN
	assert seen == [("test-token", "me")]
	assert api.calls == ["game0001"]
	assert store.rows[("game0001", "me")] == _PGN
	# The second read is served from the memory cache: no second download.
	assert repository.get_cached_pgn("game0001", account_id="me") == _PGN
	assert repository.supports_async is True


def test_a_cached_game_is_returned_without_a_request(runtime):
	store = FakeStore()
	store.rows[("game0001", None)] = _PGN
	api = FakeAsyncExport()
	repository = _repository(runtime, store, lambda token, account_id: api)

	pgn = asyncio.run(repository.fetch_pgn_async("game0001", account_id=None))

	assert pgn == _PGN
	assert api.calls == []


def test_force_refresh_bypasses_the_cache(runtime):
	store = FakeStore()
	store.rows[("game0001", None)] = '[Event "Old"]\n[Site "https://lichess.org/game0001"]\n\n1. d4 *\n'
	api = FakeAsyncExport()
	repository = _repository(runtime, store, lambda token, account_id: api)

	pgn = asyncio.run(repository.fetch_pgn_async("game0001", force_refresh=True))

	assert pgn == _PGN
	assert api.calls == ["game0001"]
	assert store.rows[("game0001", None)] == _PGN


def test_a_signed_out_download_uses_a_public_client(runtime):
	store = FakeStore()
	api = FakeAsyncExport()
	seen: list[tuple[str | None, str | None]] = []
	repository = _repository(
		runtime,
		store,
		lambda token, account_id: (seen.append((token, account_id)) or api),
		token=None,
	)

	asyncio.run(repository.fetch_pgn_async("game0001", account_id=None))

	# No credential is borrowed for a public export.
	assert seen == [(None, None)]


def test_an_empty_export_is_rejected_and_not_persisted(runtime):
	store = FakeStore()
	api = FakeAsyncExport(text="   \n")
	repository = _repository(runtime, store, lambda token, account_id: api)

	with pytest.raises(ValueError):
		asyncio.run(repository.fetch_pgn_async("game0001", account_id="me"))
	assert store.writes == []
	assert repository.get_cached_pgn("game0001", account_id="me") is None


def test_an_invalid_pgn_is_rejected_and_not_persisted(runtime):
	store = FakeStore()
	api = FakeAsyncExport(text="not a pgn at all")
	repository = _repository(runtime, store, lambda token, account_id: api)

	with pytest.raises(ValueError):
		asyncio.run(repository.fetch_pgn_async("game0001", account_id="me"))
	assert store.writes == []
	assert repository.get_cached_pgn("game0001", account_id="me") is None


def test_cancelling_the_task_abandons_the_download_and_persists_nothing(runtime):
	store = FakeStore()
	hold = threading.Event()
	api = FakeAsyncExport(hold=hold)
	repository = _repository(runtime, store, lambda token, account_id: api)
	outcome: list[str] = []

	async def run() -> None:
		try:
			await repository.fetch_pgn_async("game0001", account_id="me")
		except asyncio.CancelledError:
			outcome.append("cancelled")
			raise

	submission = runtime.submit(run, name="ChessBeaconGameExportTest", owner="tests")
	assert api.entered.wait(5.0)
	submission.cancel()
	assert _wait_for(lambda: submission.done)
	hold.set()

	assert outcome == ["cancelled"]
	assert store.writes == []
	assert repository.get_cached_pgn("game0001", account_id="me") is None


def test_a_repository_without_a_runtime_keeps_the_synchronous_path():
	store = FakeStore()
	repository = GameExportRepository(
		FakeAccountService(),
		store,
		_InlineGateway(),
		clock=lambda: 100.0,
	)

	assert repository.supports_async is False
	pgn = repository.fetch_pgn("game0001", account_id="me")
	assert pgn == _PGN
	assert store.rows[("game0001", "me")] == _PGN

def test_save_pgn_async_writes_the_export_atomically(runtime, tmp_path):
	store = FakeStore()
	api = FakeAsyncExport()
	repository = _repository(runtime, store, lambda token, account_id: api)
	destination = tmp_path / "game.pgn"

	saved = asyncio.run(
		repository.save_pgn_async("game0001", destination, account_id="me")
	)

	assert saved == _PGN
	assert destination.read_text(encoding="utf-8") == _PGN
	assert api.calls == ["game0001"]
	# A save is a real read, so the export is cached exactly like a download.
	assert repository.get_cached_pgn("game0001", account_id="me") == _PGN


def test_a_failed_save_writes_nothing(runtime, tmp_path):
	api = FakeAsyncExport(text="not a PGN")
	repository = _repository(runtime, FakeStore(), lambda token, account_id: api)
	destination = tmp_path / "game.pgn"

	with pytest.raises(ValueError):
		asyncio.run(repository.save_pgn_async("game0001", destination))

	assert destination.exists() is False
