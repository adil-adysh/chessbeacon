"""Clearing the downloaded cache as a runtime task.

"Clear downloaded cache" is a menu command, so it runs on NVDA's UI thread. The
clear itself is one redb transaction, which used to run there too. These tests
pin the fix: the transaction runs on the owned database context, the in-memory
invalidation still happens, and the completion carries the count (or the error)
back through the injected dispatcher.

The store is a fake because the subject is where the call runs and who owns it,
not the redb schema (the persistent store has its own suite).
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.blocking import (
	BlockingContexts,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import (
	ApplicationRuntime,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.sync_service import (
	LichessSynchronizationService,
)


class FakeStore:
	"""Records the thread the clear ran on and what it was asked to do."""

	def __init__(self, *, removed: int = 7, error: Exception | None = None) -> None:
		self.removed = removed
		self.error = error
		self.calls: list[tuple[str, bool]] = []

	def clear_downloaded_data(self, *, include_game_library: bool = False) -> int:
		self.calls.append((threading.current_thread().name, include_game_library))
		if self.error is not None:
			raise self.error
		return self.removed


class FakeRepository:
	def __init__(self) -> None:
		self.invalidations = 0

	def invalidate_memory(self) -> None:
		self.invalidations += 1

	def invalidate_after_clear(self) -> None:
		self.invalidations += 1

	def invalidate(self) -> None:
		self.invalidations += 1


class FakeMemoryCache:
	def __init__(self) -> None:
		self.clears = 0

	def clear(self) -> None:
		self.clears += 1


def _service(store, *, runtime=None, dispatch=None, blocking=None):
	return LichessSynchronizationService(
		account_service=SimpleNamespace(
			subscribe=lambda listener: (lambda: None),
			subscribe_stream_state=lambda listener: (lambda: None),
		),
		store=store,
		gateway=SimpleNamespace(cooldown_remaining_seconds=lambda: 0.0),
		memory_cache=FakeMemoryCache(),
		active_games=SimpleNamespace(),
		challenges=SimpleNamespace(),
		completed_games=FakeRepository(),
		game_exports=FakeRepository(),
		arena=FakeRepository(),
		broadcasts=FakeRepository(),
		runtime=runtime,
		dispatch=dispatch,
		blocking=blocking or BlockingContexts(),
	)


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconCacheClearRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


def _wait_for(predicate, timeout: float = 5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.005)
	return predicate()


def test_the_clear_runs_on_the_owned_database_context(runtime):
	store = FakeStore(removed=7)
	database = runtime.blocking_worker("ChessBeacon database", capacity=2)
	completions: list[tuple[object, object]] = []
	service = _service(
		store,
		runtime=runtime,
		dispatch=lambda callback: callback(),
		blocking=BlockingContexts(database=database),
	)

	submission = service.submit_clear_downloaded_data(
		lambda removed, error: completions.append((removed, error))
	)

	assert submission is not None
	assert _wait_for(lambda: completions)
	removed, error = completions[0]
	assert (removed, error) == (7, None)
	# The native call ran on the database thread, never on the loop or the caller.
	assert store.calls == [("ChessBeacon database", False)]
	# The in-memory caches were invalidated on the loop afterwards.
	assert service._memory.clears == 1
	assert service._game_exports.invalidations == 1
	assert service._arena.invalidations == 1
	assert service._broadcasts.invalidations == 1
	assert service._completed_games.invalidations == 0


def test_a_game_library_clear_also_invalidates_the_history(runtime):
	store = FakeStore(removed=3)
	completions: list[tuple[object, object]] = []
	service = _service(store, runtime=runtime, dispatch=lambda callback: callback())

	assert service.submit_clear_downloaded_data(
		lambda removed, error: completions.append((removed, error)),
		include_game_library=True,
	) is not None
	assert _wait_for(lambda: completions)
	assert completions[0] == (3, None)
	assert store.calls[0][1] is True
	assert service._completed_games.invalidations == 1


def test_a_store_failure_reaches_the_completion_instead_of_raising(runtime):
	store = FakeStore(error=RuntimeError("database is closing"))
	completions: list[tuple[object, object]] = []
	service = _service(store, runtime=runtime, dispatch=lambda callback: callback())

	assert service.submit_clear_downloaded_data(
		lambda removed, error: completions.append((removed, error))
	) is not None
	assert _wait_for(lambda: completions)
	removed, error = completions[0]
	assert removed is None
	assert isinstance(error, RuntimeError)
	# Nothing was invalidated, so a failed clear does not discard usable memory.
	assert service._memory.clears == 0


def test_without_a_runtime_the_caller_gets_the_inline_answer():
	store = FakeStore(removed=5)
	service = _service(store)

	assert service.submit_clear_downloaded_data(lambda removed, error: None) is None
	# The synchronous entry point still works for a runtime-less composition.
	assert service.clear_downloaded_data() == 5
	assert store.calls == [(threading.current_thread().name, False)]
	assert service._memory.clears == 1


def test_a_submission_refused_by_shutdown_reports_that_it_could_not_submit(runtime):
	store = FakeStore(removed=1)
	completions: list[tuple[object, object]] = []
	service = _service(store, runtime=runtime, dispatch=lambda callback: callback())
	runtime.shutdown(timeout=2.0)

	# Admission is closed, so the caller must fall back to its inline path.
	assert service.submit_clear_downloaded_data(
		lambda removed, error: completions.append((removed, error))
	) is None
	assert completions == []
	assert store.calls == []
