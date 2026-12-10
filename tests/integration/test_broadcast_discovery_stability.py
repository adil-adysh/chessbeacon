"""Repeated broadcast-discovery cycles must not accumulate tasks or threads.

The browser's detail, PGN and search reads now run as runtime tasks that a user
can supersede or cancel at any moment. This drives many cycles through the real
runtime — completing, superseding and closing mid-read — and asserts after every
cycle that the runtime is idle again and that the process holds no extra thread,
which is what the old daemon-thread-per-read design could not promise.

The discovery is a fake: this test is about lifecycle accounting, while the wire
behaviour and the parsing have their own suites.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_browser import (
	BroadcastAccountState,
	BroadcastBrowserController,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.operations import (
	OperationCoordinator,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import (
	ApplicationRuntime,
)

_CYCLES = 12


async def _until(predicate, timeout: float = 5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		await asyncio.sleep(0.002)
	return predicate()


class SlowDiscovery:
	"""Every read parks until the test releases it, so cancellation is observable."""

	def __init__(self) -> None:
		self.calls: list[str] = []
		self.release = threading.Event()
		self.entered = 0

	async def get_round(self, round_id: str, *, force_refresh: bool = False):
		self.calls.append(f"round:{round_id}")
		self.entered += 1
		while not self.release.is_set():
			await asyncio.sleep(0.002)
		return SimpleNamespace(round=SimpleNamespace(id=round_id))

	async def get_tournament(self, tournament_id: str, *, force_refresh: bool = False):
		self.calls.append(f"tournament:{tournament_id}")
		self.entered += 1
		while not self.release.is_set():
			await asyncio.sleep(0.002)
		return SimpleNamespace(id=tournament_id)

	async def get_round_pgn(self, round_id: str, *, force_refresh: bool = False):
		self.calls.append(f"pgn:{round_id}")
		self.entered += 1
		while not self.release.is_set():
			await asyncio.sleep(0.002)
		return ()

	async def list_official(self, *, force_refresh: bool = False):
		return ()

	async def search(self, query: str, page: int = 1, *, force_refresh: bool = False):
		return SimpleNamespace(events=(), query=query)


class RecordingExecutor:
	"""The thread fallback must never be reached once the runtime path exists."""

	def __init__(self) -> None:
		self.submissions = 0

	def submit(self, task, complete) -> None:
		self.submissions += 1


def test_repeated_browser_reads_do_not_accumulate_tasks_or_threads():
	runtime = ApplicationRuntime(name="ChessBeaconDiscoveryStabilityRuntime")
	runtime.start()
	discovery = SlowDiscovery()
	executor = RecordingExecutor()
	completions: list[object] = []
	threads_before = threading.active_count()
	controller = BroadcastBrowserController(
		discovery,
		OperationCoordinator("broadcast-discovery-stability"),
		executor=executor,
		account=BroadcastAccountState(account_id="me", client=SimpleNamespace(token="t")),
		runtime=runtime,
		dispatch=lambda callback: callback(),
		async_discovery_factory=lambda client, account_id: discovery,
	)

	try:
		for cycle in range(_CYCLES):
			# 1. Supersede: the first read is cancelled when the second starts.
			discovery.release.clear()
			first = controller.submit_round_load(f"round{cycle:04d}", lambda r, e: None)
			assert first is not None
			second = controller.submit_round_load(
				f"round{cycle + 1:04d}",
				lambda r, e, cycle=cycle: completions.append((cycle, r, e)),
			)
			assert second is not None
			# The superseded read finishes cancelled; its sibling stays parked
			# until the release below, so the runtime is legitimately busy here.
			assert _wait_for(lambda first=first: first.done)
			assert first.snapshot().state.value == "cancelled"

			# 2. Complete: the newest read finishes and reports exactly one result.
			discovery.release.set()
			expected = cycle + 1
			assert _wait_for(lambda expected=expected: len(completions) == expected)
			assert completions[cycle][2] is None

			# 3. Close mid-read: a parked read is cancelled, not abandoned.
			discovery.release.clear()
			pending = controller.submit_round_pgn(f"round{cycle:04d}", lambda r, e: None)
			assert pending is not None
			assert _wait_for(
				lambda pending=pending: pending.snapshot().state.value in {"running", "starting"}
			)
			pending.cancel()
			assert _wait_for(lambda pending=pending: pending.done)

			# The runtime returns to idle after every cycle, and no thread is left.
			assert runtime.wait_for_idle(5.0) is True
			assert runtime.active_count() == 0
			assert threading.active_count() == threads_before
			# A task per submission was actually created: this is not vacuous.
			assert runtime.finished_snapshot()
	finally:
		discovery.release.set()
		controller.close()
		report = runtime.shutdown(timeout=5.0)

	# The thread fallback was never used, so every read was a coroutine.
	assert executor.submissions == 0
	assert report.clean is True, report.summary()
	assert report.loop_thread_exited is True
	assert len(report.survivors) == 0
	assert all(
		not thread.name.startswith("ChessBeaconDiscoveryStabilityRuntime")
		for thread in threading.enumerate()
	)


def _wait_for(predicate, timeout: float = 5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.002)
	return predicate()
