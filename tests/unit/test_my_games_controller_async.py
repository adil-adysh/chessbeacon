"""My Games downloads a completed-game PGN as a runtime task.

The composition root decides the execution model: with a runtime and a dispatch
the download is a coroutine whose completion is marshalled to the UI thread, and
without one the controller keeps the executor contract. The fakes here are the
ports, so the test exercises exactly the code the dialog uses.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	AccountAuthStatus,
	AccountStateSnapshot,
	CompletedGameSort,
	DataSnapshot,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.my_games import MyGamesController
from globalPlugins.accessibleLichess.accessible_lichess.application.operations import OperationCoordinator
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime

_PGN = '[Event "Test"]\n[Site "https://lichess.org/game0001"]\n\n1. e4 e5 *\n'


class FakeAccountPort:
	def __init__(self) -> None:
		self._snapshot = AccountStateSnapshot(
			status=AccountAuthStatus.VERIFIED,
			account_id="me",
			username="Me",
			session_generation=1,
		)

	def state(self) -> AccountStateSnapshot:
		return self._snapshot

	def subscribe(self, listener):
		return lambda: None


class FakeCompletedGames:
	def __init__(self) -> None:
		self._snapshot = DataSnapshot(
			items=(),
			has_value=True,
			dataset_identity="completed_games",
			account_identity="me",
		)

	def snapshot(self):
		return self._snapshot

	def subscribe(self, listener):
		return lambda: None

	def query(self, criteria=None, sort=CompletedGameSort.RECENT):
		return ()

	def sync_cursor(self):
		return SimpleNamespace(exhausted_older=True)


class FakeExports:
	def __init__(
		self,
		*,
		cached: str | None = None,
		pgn: str = _PGN,
		hold: threading.Event | None = None,
		error: Exception | None = None,
	) -> None:
		self.supports_async = True
		self.cached = cached
		self.pgn = pgn
		self.hold = hold
		self.error = error
		self.sync_calls = 0
		self.async_calls = 0
		self.entered = threading.Event()

	def get_cached_pgn(self, game_id: str, *, account_id: str | None = None) -> str | None:
		return self.cached

	def fetch_pgn(self, game_id: str, *, account_id=None, force_refresh=False, priority=None) -> str:
		self.sync_calls += 1
		raise AssertionError("the blocking download must not run when a runtime is available")

	async def fetch_pgn_async(self, game_id: str, *, account_id=None, force_refresh=False, priority=None) -> str:
		self.async_calls += 1
		self.entered.set()
		if self.hold is not None:
			while not self.hold.is_set():
				await asyncio.sleep(0.005)
		if self.error is not None:
			raise self.error
		return self.pgn


class RecordingExecutor:
	def __init__(self) -> None:
		self.calls: list[str] = []

	def submit(self, work, on_complete) -> None:
		self.calls.append("submit")
		try:
			result = work()
		except Exception as error:  # noqa: BLE001 - test double mirrors the real executor
			on_complete(None, error)
		else:
			on_complete(result, None)


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconMyGamesRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


def _controller(runtime, exports, executor, *, dispatch=None):
	return MyGamesController(
		FakeAccountPort(),
		FakeCompletedGames(),
		exports,
		OperationCoordinator("test-my-games-async"),
		executor,
		runtime=runtime,
		dispatch=dispatch if dispatch is not None else (lambda callback: callback()),
	)


def _wait_for(predicate, timeout: float = 5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.01)
	return False


def test_a_download_runs_as_a_runtime_task(runtime):
	exports = FakeExports()
	executor = RecordingExecutor()
	loaded: list[tuple[str, str]] = []
	errors: list[tuple[str, str]] = []
	controller = _controller(runtime, exports, executor)

	controller.open_game_pgn("game0001", on_loaded=lambda gid, pgn: loaded.append((gid, pgn)), on_error=lambda gid, msg: errors.append((gid, msg)))

	assert _wait_for(lambda: len(loaded) == 1)
	assert loaded == [("game0001", _PGN)]
	assert errors == []
	# The blocking method was never used, and the executor never started either.
	assert exports.sync_calls == 0
	assert executor.calls == []
	assert controller.state().opening_game_id is None
	controller.close()


def test_a_cached_game_is_opened_without_a_task(runtime):
	exports = FakeExports(cached=_PGN)
	controller = _controller(runtime, exports, RecordingExecutor())
	loaded: list[str] = []

	controller.open_game_pgn("game0001", on_loaded=lambda gid, _pgn: loaded.append(gid), on_error=lambda *_: None)

	assert loaded == ["game0001"]
	assert exports.async_calls == 0
	controller.close()


def test_a_failed_download_reports_an_error(runtime):
	exports = FakeExports(error=ValueError("Lichess is unreachable"))
	controller = _controller(runtime, exports, RecordingExecutor())
	errors: list[tuple[str, str]] = []

	controller.open_game_pgn("game0001", on_loaded=lambda *_: None, on_error=lambda gid, msg: errors.append((gid, msg)))

	assert _wait_for(lambda: len(errors) == 1)
	assert errors[0][0] == "game0001"
	assert "unreachable" in errors[0][1]
	assert controller.state().opening_game_id is None
	controller.close()


def test_close_cancels_an_in_flight_download(runtime):
	hold = threading.Event()
	exports = FakeExports(hold=hold)
	controller = _controller(runtime, exports, RecordingExecutor())
	loaded: list[str] = []

	controller.open_game_pgn("game0001", on_loaded=lambda gid, _pgn: loaded.append(gid), on_error=lambda *_: None)
	assert exports.entered.wait(5.0)

	controller.close()
	hold.set()

	assert _wait_for(lambda: not controller._submissions)
	assert loaded == []


def test_a_controller_without_a_runtime_uses_the_executor():
	exports = FakeExports()
	exports.supports_async = False
	executor = RecordingExecutor()

	def blocking_fetch(game_id, *, account_id=None, force_refresh=False, priority=None):
		exports.sync_calls += 1
		return _PGN

	exports.fetch_pgn = blocking_fetch  # type: ignore[method-assign]
	controller = MyGamesController(
		FakeAccountPort(),
		FakeCompletedGames(),
		exports,
		OperationCoordinator("test-my-games-sync"),
		executor,
	)
	loaded: list[str] = []

	controller.open_game_pgn("game0001", on_loaded=lambda gid, _pgn: loaded.append(gid), on_error=lambda *_: None)

	assert executor.calls == ["submit"]
	assert exports.sync_calls == 1
	assert loaded == ["game0001"]
	controller.close()
