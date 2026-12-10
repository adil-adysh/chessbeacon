"""Tests for the application-owned asyncio runtime.

These tests are deliberately synchronous: the runtime is a *thread* boundary
that ordinary NVDA code uses, so the same API the UI thread uses is exercised
here. Deadlines are assertion targets, never the primary synchronisation
mechanism: work signals completion through ``threading.Event`` where possible.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import (
	ApplicationRuntime,
	RuntimeClosed,
	RuntimePhase,
	SubmissionState,
)


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconTestRuntime")
	instance.start(wait=True)
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


def test_task_runs_on_the_owned_loop_thread(runtime):
	seen: list[str] = []
	finished = threading.Event()

	async def work() -> None:
		seen.append(threading.current_thread().name)
		finished.set()

	submission = runtime.submit(work, name="probe", owner="tests")
	assert finished.wait(5.0), "the submitted coroutine never ran"
	assert runtime.wait_for_idle(5.0)

	assert seen == ["ChessBeaconTestRuntime-Loop"]
	assert submission.state is SubmissionState.COMPLETED
	assert submission.outcome == "completed"
	assert threading.current_thread().name != seen[0]


def test_loop_thread_is_not_the_calling_thread(runtime):
	ident: list[int] = []
	finished = threading.Event()

	async def work() -> None:
		ident.append(threading.get_ident())
		finished.set()

	runtime.submit(work, name="ident", owner="tests")
	assert finished.wait(5.0)
	assert ident and ident[0] != threading.get_ident()


def test_factory_is_not_called_when_admission_is_closed(runtime):
	called: list[bool] = []

	async def work() -> None:
		called.append(True)

	runtime.close_admission("test")
	assert runtime.phase is RuntimePhase.QUIESCING
	with pytest.raises(RuntimeClosed):
		runtime.submit(work, name="rejected", owner="tests")
	assert called == [], "a refused submission must not create or run a coroutine"


def test_submission_after_shutdown_is_rejected():
	instance = ApplicationRuntime(name="ChessBeaconShutdownRuntime")
	instance.start()
	report = instance.shutdown(timeout=1.0)
	assert report.accepting_closed is True

	async def work() -> None:  # pragma: no cover - must never run
		raise AssertionError("rejected task ran")

	with pytest.raises(RuntimeClosed):
		instance.submit(work, name="late", owner="tests")


def test_essential_work_is_admitted_after_close(runtime):
	ran = threading.Event()

	async def cleanup() -> None:
		ran.set()

	runtime.close_admission("test")
	submission = runtime.submit(cleanup, name="cleanup", owner="tests", essential=True)
	assert submission is not None
	assert ran.wait(5.0), "essential cleanup work must still run"


def test_quiet_submission_returns_none_instead_of_raising(runtime):
	async def work() -> None:  # pragma: no cover - refused
		return

	runtime.close_admission("test")
	assert runtime.submit_quietly(work, name="quiet", owner="tests") is None


def test_shutdown_cancels_a_long_running_task(runtime):
	started = threading.Event()
	cleaned_up = threading.Event()

	async def never_ends() -> None:
		started.set()
		try:
			await asyncio.Event().wait()
		finally:
			cleaned_up.set()

	runtime.submit(never_ends, name="long-lived", owner="tests")
	assert started.wait(5.0)

	report = runtime.shutdown(timeout=2.0)

	assert report.cancelled == 1
	assert report.survivors == ()
	assert report.loop_thread_exited is True
	assert report.loop_closed is True
	assert report.clean is True, report.summary()
	assert cleaned_up.is_set(), "the task's cleanup must run before the loop stops"


def test_shutdown_is_bounded_even_when_a_task_ignores_cancellation():
	instance = ApplicationRuntime(name="ChessBeaconStubbornRuntime")
	instance.start()
	started = threading.Event()
	release = threading.Event()

	async def stubborn() -> None:
		started.set()
		while not release.is_set():
			try:
				await asyncio.sleep(0.05)
			except asyncio.CancelledError:
				# Deliberately ignore cancellation: the runtime must still return.
				continue

	instance.submit(stubborn, name="stubborn", owner="tests")
	assert started.wait(5.0)

	began = time.monotonic()
	report = instance.shutdown(timeout=0.6)
	elapsed = time.monotonic() - began
	release.set()

	assert elapsed < 3.0, f"shutdown blocked for {elapsed:.2f}s"
	assert report.loop_thread_exited is True
	assert len(report.survivors) == 1
	assert report.survivors[0].state is SubmissionState.CANCEL_REQUESTED
	assert report.clean is False, "an unfinished task must never be reported as clean"


def test_repeated_shutdown_is_idempotent(runtime):
	report = runtime.shutdown(timeout=1.0)
	assert report.clean is True
	again = runtime.shutdown(timeout=1.0)
	assert again.survivors == ()
	assert again.elapsed_seconds < 1.0


def test_task_failure_is_recorded_without_stopping_the_loop(runtime):
	failed = threading.Event()

	async def boom() -> None:
		failed.set()
		raise ValueError("deliberate failure")

	submission = runtime.submit(boom, name="boom", owner="tests")
	assert failed.wait(5.0)
	assert runtime.wait_for_idle(5.0)

	assert submission.state is SubmissionState.FAILED
	assert submission.outcome == "ValueError"
	assert runtime.running is True

	still_works = threading.Event()

	async def healthy() -> None:
		still_works.set()

	runtime.submit(healthy, name="healthy", owner="tests")
	assert still_works.wait(5.0), "one failed task must not take the runtime down"


def test_generation_retirement_cancels_only_its_own_tasks(runtime):
	started = {"old": threading.Event(), "new": threading.Event()}

	def long_task(key: str):
		async def run() -> None:
			started[key].set()
			await asyncio.Event().wait()

		return run

	old_generation = runtime.generation
	runtime.submit(long_task("old"), name="old", owner="tests", generation=old_generation)
	assert started["old"].wait(5.0), "the old-generation task never started"

	runtime.begin_generation()
	new_submission = runtime.submit(long_task("new"), name="new", owner="tests")
	assert started["new"].wait(5.0), "the new-generation task never started"
	assert runtime.active_count() == 2

	runtime.retire_generation(old_generation)

	deadline = time.monotonic() + 3.0
	remaining = {"old", "new"}
	while time.monotonic() < deadline:
		remaining = {snapshot.name for snapshot in runtime.snapshot()}
		if "old" not in remaining:
			break
		time.sleep(0.01)

	assert "old" not in remaining, "retiring a generation must cancel its tasks"
	assert "new" in remaining, "retiring an old generation must not cancel the new one"
	assert new_submission.state is SubmissionState.RUNNING


def test_runtime_rearms_after_shutdown_for_an_addon_reload():
	instance = ApplicationRuntime(name="ChessBeaconReloadRuntime")
	instance.start(wait=True)
	first = instance.shutdown(timeout=1.0)
	assert first.loop_thread_exited is True

	ran = threading.Event()

	async def work() -> None:
		ran.set()

	assert instance.start(wait=True) is True
	assert instance.running is True
	instance.submit(work, name="reload", owner="tests")
	assert ran.wait(5.0), "a reloaded runtime must accept work again"
	second = instance.shutdown(timeout=1.0)
	assert second.clean is True
	assert second.survivors == ()


def test_start_is_idempotent_while_running(runtime):
	assert runtime.start() is False
	assert runtime.running is True


def test_default_executor_is_shut_down(runtime):
	ran = threading.Event()

	def blocking_work() -> None:
		ran.set()

	async def use_executor() -> None:
		loop = asyncio.get_running_loop()
		await loop.run_in_executor(None, blocking_work)

	runtime.submit(use_executor, name="executor", owner="tests")
	assert ran.wait(5.0)
	assert runtime.wait_for_idle(5.0)

	report = runtime.shutdown(timeout=2.0)
	assert report.default_executor_shutdown is True, report.summary()


def test_shutdown_hooks_run_in_reverse_registration_order():
	instance = ApplicationRuntime(name="ChessBeaconHookRuntime")
	instance.start()
	order: list[str] = []

	def hook(name: str):
		async def run() -> None:
			order.append(name)

		return run

	assert instance.add_shutdown_hook("first", hook("first")) is True
	assert instance.add_shutdown_hook("second", hook("second")) is True

	report = instance.shutdown(timeout=2.0)
	assert report.loop_thread_exited is True
	assert order == ["second", "first"], "resources must be released in reverse ownership order"


def test_failing_shutdown_hook_does_not_skip_the_others():
	instance = ApplicationRuntime(name="ChessBeaconHookFailureRuntime")
	instance.start()
	released: list[str] = []

	async def failing() -> None:
		raise ValueError("deliberate hook failure")

	async def release() -> None:
		released.append("client")

	assert instance.add_shutdown_hook("failing", failing) is True
	assert instance.add_shutdown_hook("release", release) is True

	report = instance.shutdown(timeout=2.0)
	assert released == ["client"], "a failing hook must not prevent resource release"
	assert report.loop_thread_exited is True


def test_shutdown_hooks_are_refused_after_the_hook_phase_started():
	instance = ApplicationRuntime(name="ChessBeaconHookClosedRuntime")
	instance.start()
	instance.shutdown(timeout=1.0)

	async def release() -> None:  # pragma: no cover - must be refused
		return None

	assert instance.add_shutdown_hook("late", release) is False


class RecordingSink:
    def __init__(self):
        self.events = []
        self.lock = threading.Lock()

    def record(self, event):
        with self.lock:
            self.events.append(event)

    def kinds(self):
        with self.lock:
            return [event.kind.value for event in self.events]


class ExplodingSink:
    def record(self, event):
        raise RuntimeError("sink failure")


def test_runtime_records_start_failure_and_shutdown_events():
    instance = ApplicationRuntime(name="ChessBeaconDiagnosticRuntime")
    sink = RecordingSink()
    instance.set_diagnostic_sink(sink)
    instance.start()

    boom = threading.Event()

    async def failing():
        boom.set()
        raise ValueError("deliberate")

    instance.submit(failing, name="diagnostic-failure", owner="tests")
    assert boom.wait(5.0)
    assert instance.wait_for_idle(5.0)

    report = instance.shutdown(timeout=2.0)
    assert report.clean is True

    kinds = sink.kinds()
    assert kinds[0] == "runtime_started"
    assert "task_failed" in kinds
    assert kinds[-1] == "runtime_shutdown"

    failed = next(event for event in sink.events if event.kind.value == "task_failed")
    assert failed.operation == "diagnostic-failure"
    assert failed.reason_code == "ValueError"
    shutdown = next(event for event in sink.events if event.kind.value == "runtime_shutdown")
    assert shutdown.outcome == "completed"


def test_diagnostics_record_the_cancellation_and_exit_window():
    instance = ApplicationRuntime(name="ChessBeaconExitDiagnosticRuntime")
    sink = RecordingSink()
    instance.set_diagnostic_sink(sink)
    instance.start()
    started = threading.Event()

    async def long_running():
        started.set()
        await asyncio.sleep(30)

    submission = instance.submit(long_running, name="long-running", owner="tests")
    assert started.wait(5.0)
    submission.cancel()
    assert instance.wait_for_idle(5.0)

    report = instance.shutdown(timeout=2.0)
    assert report.clean is True

    kinds = sink.kinds()
    assert kinds[0] == "runtime_started"
    assert "task_cancel_requested" in kinds
    assert "task_cancelled" in kinds
    assert "runtime_shutdown_started" in kinds
    assert kinds[-1] == "runtime_shutdown"

    requested = next(event for event in sink.events if event.kind.value == "task_cancel_requested")
    assert requested.operation == "long-running"
    assert requested.reason_code.startswith("tests:")
    cancelled = next(event for event in sink.events if event.kind.value == "task_cancelled")
    assert cancelled.operation == "long-running"
    assert cancelled.reason_code == "requested"
    exiting = next(event for event in sink.events if event.kind.value == "runtime_shutdown_started")
    assert exiting.operation == "ChessBeaconExitDiagnosticRuntime"
    assert exiting.reason_code == "tasks=0"


def test_runtime_marks_a_degraded_shutdown_in_diagnostics():
    instance = ApplicationRuntime(name="ChessBeaconDegradedRuntime")
    sink = RecordingSink()
    instance.set_diagnostic_sink(sink)
    instance.start()

    release = threading.Event()
    started = threading.Event()

    async def stubborn():
        started.set()
        while not release.is_set():
            try:
                await asyncio.sleep(0.02)
            except asyncio.CancelledError:
                continue

    instance.submit(stubborn, name="stubborn", owner="tests")
    assert started.wait(5.0)
    instance.shutdown(timeout=0.3)
    release.set()

    shutdown = next(event for event in sink.events if event.kind.value == "runtime_shutdown")
    assert shutdown.outcome == "incomplete"
    # The report names the services that survived, so an exit investigation can
    # tell which component was alive when NVDA finalized.
    assert shutdown.reason_code.startswith("survivors=1:")
    assert "stubborn" in shutdown.reason_code


def test_a_failing_diagnostic_sink_does_not_affect_the_runtime():
    instance = ApplicationRuntime(name="ChessBeaconBadSinkRuntime")
    instance.set_diagnostic_sink(ExplodingSink())
    instance.start()

    ran = threading.Event()

    async def work():
        ran.set()

    instance.submit(work, name="survives-bad-sink", owner="tests")
    assert ran.wait(5.0)
    assert instance.wait_for_idle(5.0)
    report = instance.shutdown(timeout=2.0)
    assert report.clean is True


def test_a_slow_shutdown_hook_cannot_exceed_the_shutdown_deadline():
    instance = ApplicationRuntime(name="ChessBeaconSlowHookRuntime")
    instance.start()

    async def slow_hook():
        await asyncio.sleep(10)

    assert instance.add_shutdown_hook("slow", slow_hook) is True
    began = time.monotonic()
    report = instance.shutdown(timeout=0.6)
    elapsed = time.monotonic() - began

    assert elapsed < 5.0, f"a slow hook extended shutdown to {elapsed:.2f}s"
    assert report.loop_thread_exited is True
    assert report.survivors == ()
