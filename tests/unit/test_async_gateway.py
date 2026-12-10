"""Tests for the coroutine request scheduler.

The runtime is real (a thread with an owned loop) because that is the boundary
the product uses; the scheduled work is a plain coroutine, so ordering,
deduplication, cancellation and cooldown can be driven without any network.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	RequestPriority,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import ApplicationRuntime
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_gateway import (
	AsyncLichessApiGateway,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessRateLimitError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.gateway import (
	LichessRequestCancelledError,
	RequestIdentity,
)


def _identity(
	endpoint: str = "/api/tournament",
	*,
	method: str = "GET",
	semantics: str = "read",
) -> RequestIdentity:
	return RequestIdentity(
		method=method,
		endpoint=endpoint,
		accept="application/json",
		account_partition="public",
		auth_partition="public",
		semantics=semantics,
	)


async def _value(value: object) -> object:
	return value


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconGatewayTestRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


def _gateway(runtime: ApplicationRuntime, **kwargs) -> AsyncLichessApiGateway:
	gateway = AsyncLichessApiGateway(runtime, **kwargs)
	gateway.start()
	return gateway


def _run(runtime: ApplicationRuntime, factory, timeout: float = 5.0):
	"""Await a coroutine on the runtime and re-raise its outcome on this thread."""
	box: dict[str, object] = {}
	done = threading.Event()

	async def wrapper() -> None:
		try:
			box["result"] = await factory()
		except BaseException as error:  # noqa: BLE001 - reported to the test thread
			box["error"] = error
		finally:
			done.set()

	runtime.submit(wrapper, name="gateway-test", owner="tests")
	if not done.wait(timeout):
		raise AssertionError("the gateway test scenario did not finish")
	if "error" in box:
		raise box["error"]  # type: ignore[misc]
	return box.get("result")


async def _wait_until(predicate, timeout: float = 5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		await asyncio.sleep(0.01)
	return False


def test_a_scheduled_read_returns_its_result(runtime):
	gateway = _gateway(runtime)

	async def scenario():
		return await gateway.execute(_identity(), lambda: _value("tournaments"))

	assert _run(runtime, scenario) == "tournaments"
	metrics = gateway.metrics()
	assert metrics["network_requests"] == 1
	assert metrics["failed_requests"] == 0
	gateway.close()


def test_identical_reads_share_one_network_call(runtime):
	gateway = _gateway(runtime)
	calls = 0

	async def scenario():
		gate = asyncio.Event()

		async def work():
			nonlocal calls
			calls += 1
			await gate.wait()
			return "shared"

		first = asyncio.create_task(gateway.execute(_identity(), work))
		second = asyncio.create_task(gateway.execute(_identity(), work))
		assert await _wait_until(lambda: gateway.metrics()["deduplicated_requests"] == 1)
		gate.set()
		return await asyncio.gather(first, second)

	assert _run(runtime, scenario) == ["shared", "shared"]
	assert calls == 1
	assert gateway.metrics()["network_requests"] == 1
	gateway.close()


def test_mutations_are_never_deduplicated(runtime):
	gateway = _gateway(runtime)
	calls = 0

	async def scenario():
		gate = asyncio.Event()

		async def work():
			nonlocal calls
			calls += 1
			await gate.wait()
			return "done"

		post = _identity("/api/board/game/1/move", method="POST", semantics="write")
		first = asyncio.create_task(gateway.execute(post, work))
		second = asyncio.create_task(gateway.execute(post, work))
		assert await _wait_until(lambda: gateway.metrics()["pending_calls"] == 2)
		gate.set()
		return await asyncio.gather(first, second)

	assert _run(runtime, scenario) == ["done", "done"]
	assert calls == 2
	assert gateway.metrics()["deduplicated_requests"] == 0
	gateway.close()


def test_priority_order_is_respected(runtime):
	gateway = _gateway(runtime, max_concurrent_finite=1)
	order: list[str] = []

	async def scenario():
		gate = asyncio.Event()

		async def active_work():
			await gate.wait()
			order.append("active")
			return "active"

		async def background_work():
			order.append("warmup")
			return "warmup"

		async def foreground_work():
			order.append("foreground")
			return "foreground"

		active = asyncio.create_task(gateway.execute(_identity("/active"), active_work))
		assert await _wait_until(lambda: gateway.metrics()["network_requests"] == 1)
		warm = asyncio.create_task(
			gateway.execute(_identity("/warm"), background_work, priority=RequestPriority.WARMUP)
		)
		front = asyncio.create_task(
			gateway.execute(_identity("/front"), foreground_work, priority=RequestPriority.FOREGROUND)
		)
		assert await _wait_until(lambda: gateway.metrics()["pending_calls"] == 3)
		gate.set()
		return await asyncio.gather(active, warm, front)

	assert _run(runtime, scenario) == ["active", "warmup", "foreground"]
	assert order == ["active", "foreground", "warmup"]
	gateway.close()


def test_joining_a_queued_read_can_raise_its_priority(runtime):
	gateway = _gateway(runtime, max_concurrent_finite=1)
	order: list[str] = []

	async def scenario():
		gate = asyncio.Event()

		async def active_work():
			await gate.wait()
			order.append("active")
			return "active"

		async def shared_work():
			order.append("shared")
			return "shared"

		active = asyncio.create_task(gateway.execute(_identity("/active"), active_work))
		assert await _wait_until(lambda: gateway.metrics()["network_requests"] == 1)
		warm = asyncio.create_task(
			gateway.execute(_identity("/shared"), shared_work, priority=RequestPriority.WARMUP)
		)
		assert await _wait_until(lambda: gateway.metrics()["background_queue_length"] == 1)
		# A foreground reader deduplicates onto the queued warm-up read and lifts it.
		joined = asyncio.create_task(
			gateway.execute(_identity("/shared"), shared_work, priority=RequestPriority.FOREGROUND)
		)
		assert await _wait_until(lambda: gateway.metrics()["background_queue_length"] == 0)
		gate.set()
		return await asyncio.gather(active, warm, joined)

	assert _run(runtime, scenario) == ["active", "shared", "shared"]
	assert order == ["active", "shared"]
	gateway.close()


def test_concurrency_is_bounded(runtime):
	gateway = _gateway(runtime, max_concurrent_finite=2)
	peak = 0
	active = 0

	async def scenario():
		nonlocal active, peak

		async def work(index: int):
			nonlocal active, peak
			active += 1
			peak = max(peak, active)
			await asyncio.sleep(0.01)
			active -= 1
			return index

		return await asyncio.gather(
			*(
				gateway.execute(_identity(f"/item/{index}"), lambda index=index: work(index))
				for index in range(6)
			)
		)

	assert _run(runtime, scenario) == [0, 1, 2, 3, 4, 5]
	assert peak == 2
	gateway.close()


def test_a_cooldown_rejects_new_requests_without_running_them(runtime):
	gateway = _gateway(runtime)
	ran = False

	async def scenario():
		async def work():
			nonlocal ran
			ran = True
			return "unexpected"

		return await gateway.execute(_identity(), work)

	assert gateway.record_rate_limit("1") >= 1.0
	with pytest.raises(LichessRateLimitError):
		_run(runtime, scenario)
	assert ran is False
	assert gateway.metrics()["rate_limit_events"] == 1
	assert gateway.cooldown_remaining_seconds() > 0
	gateway.close()


def test_a_rate_limit_from_the_work_opens_the_cooldown(runtime):
	gateway = _gateway(runtime)

	async def scenario():
		async def work():
			raise LichessRateLimitError("2")

		return await gateway.execute(_identity(), work)

	with pytest.raises(LichessRateLimitError):
		_run(runtime, scenario)
	assert gateway.metrics()["failed_requests"] == 1
	assert gateway.cooldown_remaining_seconds() > 0
	gateway.close()


def test_cancelling_the_only_waiter_cancels_the_work(runtime):
	gateway = _gateway(runtime)
	work_cancelled = threading.Event()

	async def scenario():
		started = asyncio.Event()

		async def work():
			started.set()
			try:
				await asyncio.sleep(30)
			except asyncio.CancelledError:
				work_cancelled.set()
				raise

		task = asyncio.create_task(gateway.execute(_identity(), work))
		await started.wait()
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task
		assert await _wait_until(work_cancelled.is_set)

	_run(runtime, scenario)
	assert gateway.metrics()["network_requests"] == 1
	gateway.close()


def test_cancelling_one_waiter_keeps_the_shared_call_alive(runtime):
	gateway = _gateway(runtime)
	work_cancelled = threading.Event()

	async def scenario():
		gate = asyncio.Event()

		async def work():
			try:
				await gate.wait()
			except asyncio.CancelledError:
				work_cancelled.set()
				raise
			return "shared"

		first = asyncio.create_task(gateway.execute(_identity(), work))
		second = asyncio.create_task(gateway.execute(_identity(), work))
		assert await _wait_until(lambda: gateway.metrics()["deduplicated_requests"] == 1)
		first.cancel()
		with pytest.raises(asyncio.CancelledError):
			await first
		gate.set()
		return await second

	assert _run(runtime, scenario) == "shared"
	assert work_cancelled.is_set() is False
	gateway.close()


def test_a_full_queue_refuses_work_instead_of_growing(runtime):
	gateway = _gateway(runtime, max_concurrent_finite=1, queue_limit=1)

	async def scenario():
		gate = asyncio.Event()

		async def work():
			await gate.wait()
			return "ok"

		active = asyncio.create_task(gateway.execute(_identity("/one"), work))
		assert await _wait_until(lambda: gateway.metrics()["network_requests"] == 1)
		queued = asyncio.create_task(gateway.execute(_identity("/two"), work))
		assert await _wait_until(lambda: gateway.metrics()["pending_calls"] == 2)
		with pytest.raises(LichessRequestCancelledError):
			await gateway.execute(_identity("/three"), work)
		gate.set()
		return await asyncio.gather(active, queued)

	assert _run(runtime, scenario) == ["ok", "ok"]
	gateway.close()


def test_close_from_another_thread_cancels_work_and_refuses_new_requests(runtime):
	gateway = _gateway(runtime)
	started = threading.Event()
	done = threading.Event()
	outcome: dict[str, object] = {}

	async def scenario() -> None:
		async def work():
			started.set()
			await asyncio.sleep(30)
			return "never"

		try:
			await gateway.execute(_identity(), work)
		except LichessRequestCancelledError as error:
			outcome["error"] = error
		finally:
			done.set()

	runtime.submit(scenario, name="gateway-close-test", owner="tests")
	assert started.wait(5.0), "the scheduled work never started"
	gateway.close()
	assert done.wait(5.0), "the in-flight request was not cancelled by close()"
	assert isinstance(outcome.get("error"), LichessRequestCancelledError)

	async def new_request():
		return await gateway.execute(_identity(), lambda: _value("new"))

	with pytest.raises(LichessRequestCancelledError):
		_run(runtime, new_request)


def test_the_gateway_stops_cleanly_with_the_runtime():
	local_runtime = ApplicationRuntime(name="ChessBeaconGatewayShutdownRuntime")
	local_runtime.start()
	gateway = _gateway(local_runtime)

	async def scenario():
		return await gateway.execute(_identity(), lambda: _value("ok"))

	assert _run(local_runtime, scenario) == "ok"
	gateway.close()
	report = local_runtime.shutdown(timeout=2.0)
	assert report.clean is True, report.summary()
	assert report.loop_thread_exited is True


def test_metrics_match_the_thread_gateway_contract(runtime):
	gateway = _gateway(runtime)
	metrics = gateway.metrics()
	gateway.close()
	assert set(metrics) >= {
		"network_requests",
		"deduplicated_requests",
		"rate_limit_events",
		"failed_requests",
		"background_queue_length",
		"last_request_duration_ms",
	}
