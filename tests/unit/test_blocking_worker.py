"""The owned synchronous execution contexts.

These tests use a real loop and a real thread, because the subjects are
serialization, bounded admission, cancellation of queued work and the
deterministic close. A mock cannot demonstrate any of them: the whole point of
the worker is which operating-system thread runs the call and whether the
close actually waits for it.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.blocking import (
	BlockingContexts,
	BlockingWorker,
	WorkerClosed,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import (
	ApplicationRuntime,
	RuntimeClosed,
)

_NAME = "ChessBeacon test worker"


async def _until(predicate, timeout: float = 5.0) -> bool:
	"""Wait for a predicate without blocking the loop the worker reports to."""
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		await asyncio.sleep(0.002)
	return predicate()


@contextlib.asynccontextmanager
async def _worker(*, capacity: int = 16, name: str = _NAME):
	worker = BlockingWorker(name, capacity=capacity)
	worker.start()
	try:
		yield worker
	finally:
		assert await worker.aclose(timeout=5.0) is True


def test_run_executes_on_the_worker_thread_and_reports_counters():
	async def main() -> None:
		async with _worker() as worker:
			def work() -> tuple[str, int]:
				return threading.current_thread().name, threading.get_ident()

			thread_name, ident = await worker.run(work)

			assert thread_name == _NAME
			assert ident != threading.get_ident()
			stats = worker.stats()
			assert (stats.submitted, stats.completed, stats.failed) == (1, 1, 0)
			assert stats.inflight == 0
			assert stats.running is True
			assert stats.closed is False

	asyncio.run(main())


def test_calls_are_serialized_on_the_single_owned_thread():
	async def main() -> None:
		async with _worker() as worker:
			lock = threading.Lock()
			gate = threading.Event()
			active = 0
			peak = 0
			started: list[str] = []

			def work(label: str) -> None:
				nonlocal active, peak
				with lock:
					active += 1
					peak = max(peak, active)
					started.append(label)
				gate.wait(5.0)
				with lock:
					active -= 1

			first = asyncio.create_task(worker.run(work, "first"))
			second = asyncio.create_task(worker.run(work, "second"))
			assert await _until(lambda: len(started) == 1)
			# The second call is queued, not running: one thread, no overlap.
			assert started == ["first"]
			gate.set()
			await asyncio.gather(first, second)

			assert started == ["first", "second"]
			assert peak == 1

	asyncio.run(main())


def test_admission_is_bounded_by_capacity():
	async def main() -> None:
		async with _worker(capacity=1) as worker:
			release = threading.Event()
			entered = threading.Event()

			def slow() -> None:
				entered.set()
				release.wait(5.0)

			first = asyncio.create_task(worker.run(slow))
			assert await _until(entered.is_set)
			second = asyncio.create_task(worker.run(lambda: "second"))
			await asyncio.sleep(0.02)

			assert not second.done(), "a second call must wait for the admission window"
			assert worker.stats().inflight == 1

			release.set()
			await first
			assert await second == "second"

	asyncio.run(main())


def test_an_exception_reaches_the_awaiting_coroutine():
	class Boom(RuntimeError):
		pass

	def fail() -> None:
		raise Boom("native call failed")

	async def main() -> None:
		async with _worker() as worker:
			with pytest.raises(Boom, match="native call failed"):
				await worker.run(fail)
			stats = worker.stats()
			assert (stats.completed, stats.failed) == (0, 1)
			assert stats.inflight == 0

	asyncio.run(main())


def test_cancellation_before_dispatch_skips_the_queued_call():
	async def main() -> None:
		async with _worker(capacity=4) as worker:
			release = threading.Event()
			entered = threading.Event()
			calls: list[int] = []

			def blocking() -> None:
				entered.set()
				release.wait(5.0)

			first = asyncio.create_task(worker.run(blocking))
			assert await _until(entered.is_set)
			queued = asyncio.create_task(worker.run(calls.append, 1))
			assert await _until(lambda: worker.stats().submitted == 2)

			queued.cancel()
			with pytest.raises(asyncio.CancelledError):
				await queued
			release.set()
			await first

			assert await _until(lambda: worker.stats().skipped == 1)
			assert calls == []

	asyncio.run(main())


def test_a_durable_call_still_runs_after_its_awaiter_is_cancelled():
	async def main() -> None:
		async with _worker(capacity=4) as worker:
			release = threading.Event()
			entered = threading.Event()
			calls: list[int] = []

			def blocking() -> None:
				entered.set()
				release.wait(5.0)

			first = asyncio.create_task(worker.run(blocking))
			assert await _until(entered.is_set)
			durable = asyncio.create_task(
				worker.run(calls.append, 1, skip_if_cancelled=False)
			)
			assert await _until(lambda: worker.stats().submitted == 2)

			durable.cancel()
			with pytest.raises(asyncio.CancelledError):
				await durable
			release.set()
			await first

			assert await _until(lambda: calls == [1])
			assert worker.stats().skipped == 0

	asyncio.run(main())


def test_close_drains_accepted_work_and_refuses_new_work():
	runtime = ApplicationRuntime(name="ChessBeaconCloseRuntime")
	runtime.start()
	worker = BlockingWorker(_NAME, capacity=4)
	worker.start()
	release = threading.Event()
	ran: list[str] = []

	def slow() -> None:
		ran.append("first")
		release.wait(5.0)

	async def scenario() -> None:
		first = asyncio.create_task(worker.run(slow))
		assert await _until(lambda: worker.stats().inflight == 1)
		second = asyncio.create_task(worker.run(ran.append, "second"))
		assert await _until(lambda: worker.stats().submitted == 2)
		release.set()

		assert await worker.aclose(timeout=5.0) is True

		# Accepted work ran to completion before the close returned; nothing was
		# abandoned half-way through a transaction.
		assert ran == ["first", "second"]
		assert worker.stats().closed is True
		assert worker.stats().running is False
		with pytest.raises(WorkerClosed):
			await worker.run(ran.append, "third")
		await first
		await second

	try:
		asyncio.run(scenario())
	finally:
		runtime.shutdown(timeout=1.0)


def test_close_reports_an_uninterruptible_call_instead_of_claiming_success():
	worker = BlockingWorker(_NAME, capacity=1)
	worker.start()
	release = threading.Event()

	async def scenario() -> None:
		call = asyncio.create_task(worker.run(lambda: release.wait(5.0)))
		assert await _until(lambda: worker.stats().inflight == 1)

		assert await worker.aclose(timeout=0.05) is False
		assert worker.stats().closed is False

		release.set()
		await call
		# A later close observes the thread has gone and settles the worker.
		assert await worker.aclose(timeout=2.0) is True
		assert worker.stats().closed is True

	try:
		asyncio.run(scenario())
	finally:
		release.set()


def test_start_is_idempotent_and_a_stopped_worker_refuses_work():
	worker = BlockingWorker(_NAME)

	async def scenario() -> None:
		with pytest.raises(WorkerClosed):
			await worker.run(lambda: None)
		assert worker.start() is True
		assert worker.start() is False
		assert worker.stats().running is True
		assert await worker.aclose() is True
		assert await worker.aclose() is True
		assert worker.stats().running is False
		assert worker.stats().closed is True

	asyncio.run(scenario())


def test_contexts_fall_back_to_the_default_executor_without_a_runtime():
	async def main() -> None:
		contexts = BlockingContexts()
		assert await contexts.run_database(lambda: 7) == 7
		assert await contexts.run_credential(lambda: 8) == 8

	asyncio.run(main())


def test_contexts_route_each_domain_to_its_own_thread():
	async def main() -> None:
		database = BlockingWorker("ChessBeacon database")
		credentials = BlockingWorker("ChessBeacon credentials")
		database.start()
		credentials.start()
		contexts = BlockingContexts(database=database, credentials=credentials)
		try:
			assert (
				await contexts.run_database(lambda: threading.current_thread().name)
				== "ChessBeacon database"
			)
			assert (
				await contexts.run_credential(lambda: threading.current_thread().name)
				== "ChessBeacon credentials"
			)
		finally:
			assert await credentials.aclose()
			assert await database.aclose()

	asyncio.run(main())


def test_the_runtime_creates_a_worker_and_retires_it_on_shutdown():
	runtime = ApplicationRuntime(name="ChessBeaconOwnerRuntime")
	runtime.start()
	outcomes: list[str] = []
	try:
		worker = runtime.blocking_worker("ChessBeacon database", capacity=4)
		assert worker.stats().running is True
		runtime.submit(
			lambda: _use_worker(worker, outcomes),
			name="worker-probe",
			owner="tests",
		)
		deadline = time.monotonic() + 5.0
		while time.monotonic() < deadline and not outcomes:
			time.sleep(0.005)
	finally:
		runtime.shutdown(timeout=5.0)

	assert outcomes == ["ChessBeacon database"]
	assert worker.stats().closed is True
	assert worker.stats().running is False
	with pytest.raises(RuntimeClosed):
		runtime.blocking_worker("ChessBeacon late")


async def _use_worker(worker: BlockingWorker, outcomes: list[str]) -> None:
	outcomes.append(await worker.run(lambda: threading.current_thread().name))
