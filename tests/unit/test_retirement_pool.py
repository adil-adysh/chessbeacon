"""Lifecycle tests for the transitional stream-retirement pool.

The pool is a process-wide singleton, so each test re-opens it afterwards; the
shutdown path must leave no worker behind and must refuse work once it has run.
"""

from __future__ import annotations

import threading
import time

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application import lifecycle
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming import retirement


@pytest.fixture(autouse=True)
def pool():
	retirement.shutdown(0.5)
	retirement._reset_for_tests()
	try:
		yield retirement
	finally:
		retirement.shutdown(0.5)
		retirement._reset_for_tests()


def _wait(predicate, timeout=5.0):
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.01)
	return predicate()


def test_the_pool_starts_no_worker_until_a_close_is_retired(pool):
	"""A production session never reaches this pool, so it must cost no thread."""
	assert pool._alive_count() == 0
	assert not [
		thread for thread in threading.enumerate() if thread.name.startswith("ChessBeaconStreamRetire-")
	]

	ran = threading.Event()
	pool.retire(ran.set)

	assert ran.wait(5.0)
	# Only a retired close creates the workers; they stay bounded to the pool size.
	workers = [
		thread for thread in threading.enumerate() if thread.name.startswith("ChessBeaconStreamRetire-")
	]
	assert len(workers) == pool._WORKER_COUNT
	assert pool.wait_until_idle(5.0)


def test_retire_runs_the_close_off_the_calling_thread(pool):
	ran = threading.Event()
	threads: list[str] = []

	def close() -> None:
		threads.append(threading.current_thread().name)
		ran.set()

	pool.retire(close)
	assert ran.wait(5.0)
	assert threads and threads[0].startswith("ChessBeaconStreamRetire-")
	assert pool.wait_until_idle(5.0)


def test_retirement_workers_are_registered_with_the_lifecycle_registry(pool):
	pool.retire(lambda: None)
	assert pool.wait_until_idle(5.0)

	names = {snapshot.name for snapshot in lifecycle.snapshot()}
	assert {"ChessBeaconStreamRetire-0", "ChessBeaconStreamRetire-1"} <= names


def test_shutdown_joins_every_worker(pool):
	pool.retire(lambda: None)
	assert pool.wait_until_idle(5.0)

	alive = pool.shutdown(timeout=2.0)

	assert alive == 0
	assert not any(
		snapshot.name.startswith("ChessBeaconStreamRetire") and not snapshot.state.terminal
		for snapshot in lifecycle.snapshot()
	), "no retirement worker may survive shutdown"


def test_retire_after_shutdown_is_dropped_without_raising(pool):
	pool.retire(lambda: None)
	assert pool.wait_until_idle(5.0)
	pool.shutdown(timeout=1.0)

	ran = threading.Event()
	pool.retire(ran.set)

	assert not ran.wait(0.2), "a retired close must not run after the pool stopped"


def test_second_shutdown_is_idempotent(pool):
	pool.retire(lambda: None)
	assert pool.wait_until_idle(5.0)
	assert pool.shutdown(timeout=1.0) == 0
	assert pool.shutdown(timeout=1.0) == 0


def test_shutdown_is_bounded_when_a_close_never_returns(pool):
	blocked = threading.Event()
	release = threading.Event()

	def stuck() -> None:
		blocked.set()
		release.wait(30)

	pool.retire(stuck)
	assert blocked.wait(5.0)

	began = time.monotonic()
	alive = pool.shutdown(timeout=0.5)
	elapsed = time.monotonic() - began
	release.set()

	assert elapsed < 3.0, f"shutdown blocked for {elapsed:.2f}s"
	assert alive >= 1, "a worker stuck in an uninterruptible close must be reported"
