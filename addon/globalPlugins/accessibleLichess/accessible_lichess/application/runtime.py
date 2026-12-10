"""The application-owned asynchronous runtime.

ChessBeacon runs *one* asyncio event loop in one background thread for all
network, synchronization and streaming work. Nothing else creates an event loop,
and nothing runs the loop on NVDA's UI thread.

Why a dedicated runtime instead of letting services call ``asyncio.run()``:

* NVDA already owns a wx event loop on the UI thread, so asyncio cannot own that
  thread. One loop must be started once, in a thread the application controls.
* An add-on reload creates a second ``GlobalPlugin`` in the same process, so the
  loop must survive a plugin instance and be retired per *application
  generation*, not per dialog.
* Shutdown must be able to cancel every task, await their cleanup within one
  deadline, close HTTP clients and stop the loop thread deterministically.

Ownership model::

	NVDA UI thread                    async runtime thread
	------------------                --------------------
	widgets, speech, focus            tasks, sockets, HTTP
	submit(...) --------- call_soon -> asyncio.Task
	wx.CallAfter(...) <--- publish --- result / snapshot

Rules enforced here:

* Submission after admission closes raises :class:`RuntimeClosed` (cleanup work
  may pass ``essential=True``).
* ``submit`` takes a *coroutine factory*, so a refused submission never creates
  an un-awaited coroutine.
* Callers receive a :class:`Submission`, never a blocking future; the UI must not
  call ``.result()``.
* Every task records name, owner, generation, state and outcome for diagnostics.
* ``shutdown`` cancels, awaits with one shared deadline, shuts down async
  generators and the default executor, then stops and closes the loop.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import Enum
from time import monotonic

from .blocking import BlockingWorker
from .diagnostics import DiagnosticEvent, DiagnosticKind, record_diagnostic

log = logging.getLogger(__name__)

__all__ = [
	"ApplicationRuntime",
	"RuntimeClosed",
	"RuntimePhase",
	"RuntimeShutdownReport",
	"Submission",
	"SubmissionState",
	"TaskSnapshot",
	"current_runtime",
	"reset_runtime",
	"runtime",
]

CoroutineFactory = Callable[[], Awaitable[object]]


class RuntimeClosed(RuntimeError):
	"""Raised when ordinary asynchronous work is submitted after quiescing."""


class RuntimePhase(str, Enum):
	"""Lifecycle of the runtime that owns the event loop."""

	CREATED = "created"
	STARTING = "starting"
	RUNNING = "running"
	QUIESCING = "quiescing"
	TERMINATED = "terminated"

	@property
	def accepts_ordinary_work(self) -> bool:
		return self is RuntimePhase.RUNNING


class SubmissionState(str, Enum):
	"""State of one submitted coroutine."""

	QUEUED = "queued"
	STARTING = "starting"
	RUNNING = "running"
	CANCEL_REQUESTED = "cancelRequested"
	COMPLETED = "completed"
	CANCELLED = "cancelled"
	FAILED = "failed"
	REJECTED = "rejected"

	@property
	def terminal(self) -> bool:
		return self in _TERMINAL_STATES


_TERMINAL_STATES = frozenset(
	{
		SubmissionState.COMPLETED,
		SubmissionState.CANCELLED,
		SubmissionState.FAILED,
		SubmissionState.REJECTED,
	}
)


@dataclass(frozen=True)
class TaskSnapshot:
	"""Immutable view of one submission, safe to log or cross threads."""

	identity: int
	name: str
	owner: str
	generation: int
	essential: bool
	state: SubmissionState
	started_at: float | None
	finished_at: float | None
	outcome: str | None
	stack: str | None = None

	@property
	def age_seconds(self) -> float | None:
		if self.started_at is None:
			return None
		return max(0.0, monotonic() - self.started_at)

	def describe(self) -> str:
		age = self.age_seconds
		age_text = "not started" if age is None else f"age {age:.3f}s"
		return (
			f"#{self.identity} {self.name!r} owner={self.owner} generation={self.generation} "
			f"state={self.state.value} {age_text} outcome={self.outcome or 'none'}"
		)


@dataclass(frozen=True)
class RuntimeShutdownReport:
	"""Result of one bounded runtime shutdown.

	A report with ``survivors`` or ``loop_thread_exited=False`` is a degraded
	outcome and must never be reported to the user as a clean shutdown.
	"""

	started: bool
	accepting_closed: bool
	cancelled: int
	completed: int
	failed: int
	survivors: tuple[TaskSnapshot, ...]
	deadline_seconds: float
	elapsed_seconds: float
	loop_thread_exited: bool
	default_executor_shutdown: bool
	loop_closed: bool

	@property
	def clean(self) -> bool:
		return not self.survivors and self.loop_thread_exited and self.loop_closed

	def summary(self) -> str:
		return (
			f"runtime_started={self.started} clean={self.clean} "
			f"cancelled={self.cancelled} completed={self.completed} failed={self.failed} "
			f"survivors={len(self.survivors)} elapsed={self.elapsed_seconds:.3f}s "
			f"budget={self.deadline_seconds:.3f}s loop_exited={self.loop_thread_exited} "
			f"executor_stopped={self.default_executor_shutdown} loop_closed={self.loop_closed}"
		)

	def describe_survivors(self) -> str:
		if not self.survivors:
			return ""
		lines = ["ChessBeacon runtime: tasks still alive after the shutdown deadline:"]
		for snapshot in self.survivors:
			lines.append(f"  {snapshot.describe()}")
			if snapshot.stack:
				lines.extend(f"    {line}" for line in snapshot.stack.splitlines())
		return "\n".join(lines)


@dataclass
class _Slot:
	"""Mutable submission record; never handed to callers."""

	identity: int
	name: str
	owner: str
	generation: int
	essential: bool
	state: SubmissionState = SubmissionState.QUEUED
	task: asyncio.Task[object] | None = None
	started_at: float | None = None
	finished_at: float | None = None
	outcome: str | None = None
	cancel_requested: bool = False
	lock: threading.Lock = field(default_factory=threading.Lock)

	def snapshot(self, *, stack: str | None = None) -> TaskSnapshot:
		return TaskSnapshot(
			identity=self.identity,
			name=self.name,
			owner=self.owner,
			generation=self.generation,
			essential=self.essential,
			state=self.state,
			started_at=self.started_at,
			finished_at=self.finished_at,
			outcome=self.outcome,
			stack=stack,
		)


class Submission:
	"""Handle for one submitted coroutine. Never blocks the caller."""

	__slots__ = ("_runtime", "_slot")

	def __init__(self, runtime: ApplicationRuntime, slot: _Slot) -> None:
		self._runtime = runtime
		self._slot = slot

	@property
	def identity(self) -> int:
		return self._slot.identity

	@property
	def name(self) -> str:
		return self._slot.name

	@property
	def state(self) -> SubmissionState:
		return self._slot.state

	@property
	def done(self) -> bool:
		return self._slot.state.terminal

	@property
	def outcome(self) -> str | None:
		return self._slot.outcome

	def cancel(self) -> None:
		"""Request cancellation; safe to call from any thread."""
		self._runtime.cancel(self._slot)

	def snapshot(self) -> TaskSnapshot:
		return self._runtime.snapshot_of(self._slot)

	def __repr__(self) -> str:
		return f"<Submission #{self._slot.identity} {self._slot.name!r} {self._slot.state.value}>"


_SURVIVOR_NAME_LIMIT = 6


def _shutdown_reason(report: RuntimeShutdownReport) -> str:
	"""Compact description of an incomplete shutdown for the diagnostic sink.

	Only task *names* are included: they are static identifiers chosen by the
	code that submitted the task, never payloads, usernames or tokens. Knowing
	which service was still alive when NVDA exited is exactly what a native
	finalization investigation needs.
	"""
	names = [snapshot.name for snapshot in report.survivors[:_SURVIVOR_NAME_LIMIT]]
	reason = f"survivors={len(report.survivors)}"
	if names:
		reason = f"{reason}:{','.join(names)}"
	if len(report.survivors) > _SURVIVOR_NAME_LIMIT:
		reason = f"{reason},+{len(report.survivors) - _SURVIVOR_NAME_LIMIT}"
	return reason


class ApplicationRuntime:
	"""Owns the single ChessBeacon event loop and the tasks running on it."""

	_STACK_FRAME_LIMIT = 20
	_STACK_CHAR_LIMIT = 4000
	_HISTORY_LIMIT = 128

	def __init__(self, *, name: str = "ChessBeaconRuntime", clock: Callable[[], float] = monotonic) -> None:
		if not name:
			raise ValueError("runtime name is required")
		self._name = name
		self._clock = clock
		self._lock = threading.Lock()
		self._phase = RuntimePhase.CREATED
		self._loop: asyncio.AbstractEventLoop | None = None
		self._thread: threading.Thread | None = None
		self._generation = 1
		self._next_identity = 1
		self._slots: dict[int, _Slot] = {}
		self._finished: list[TaskSnapshot] = []
		self._rejected = 0
		self._loop_closed = threading.Event()
		self._loop_ready = threading.Event()
		self._thread_exited = threading.Event()
		self._drain_deadline = 0.0
		self._drain_task: asyncio.Task[None] | None = None
		self._hooks: list[tuple[str, Callable[[], Awaitable[object]]]] = []
		self._hooks_closed = False
		self._default_executor_stopped = False
		self._started_at: float | None = None
		self._diagnostic_sink: object | None = None

	# -- lifecycle ------------------------------------------------------

	@property
	def name(self) -> str:
		return self._name

	@property
	def phase(self) -> RuntimePhase:
		return self._phase

	@property
	def generation(self) -> int:
		return self._generation

	@property
	def running(self) -> bool:
		return self._phase is RuntimePhase.RUNNING and self._loop is not None

	@property
	def loop(self) -> asyncio.AbstractEventLoop | None:
		"""The owned loop, for ``call_soon_threadsafe`` and loop-thread assertions."""
		return self._loop

	def start(self) -> bool:
		"""Start the loop thread. Idempotent; returns True when it started now.

		``start`` may be called again after :meth:`shutdown`: an NVDA add-on reload
		reuses the same process, so the same runtime object re-arms with a fresh
		loop instead of leaving a terminated singleton behind.
		"""
		with self._lock:
			if self._phase in (RuntimePhase.RUNNING, RuntimePhase.STARTING):
				return False
			if self._phase is RuntimePhase.QUIESCING:
				raise RuntimeClosed("the ChessBeacon runtime is quiescing; wait for shutdown to finish")
			rearming = self._phase is RuntimePhase.TERMINATED
			if rearming:
				thread = self._thread
				if thread is not None and thread.is_alive():
					raise RuntimeClosed("the previous ChessBeacon runtime loop thread is still alive")
				self._loop_closed.clear()
				self._thread_exited.clear()
				self._loop_ready.clear()
				self._default_executor_stopped = False
				self._drain_task = None
				self._drain_deadline = 0.0
				# The lock is already held by start(); never re-acquire it here.
				self._hooks.clear()
				self._hooks_closed = False
			self._phase = RuntimePhase.STARTING
			loop = asyncio.new_event_loop()
			thread = threading.Thread(
				target=self._run_loop,
				args=(loop,),
				name=f"{self._name}-Loop",
				daemon=True,
			)
			self._loop = loop
			self._thread = thread
		try:
			thread.start()
		except BaseException:
			with self._lock:
				self._phase = RuntimePhase.TERMINATED
				self._loop = None
				self._thread = None
			loop.close()
			raise
		if not self._loop_ready.wait(5.0):
			log.error("ChessBeacon runtime: loop thread did not become ready")
		with self._lock:
			self._phase = RuntimePhase.RUNNING
			self._started_at = self._clock()
		log.info("ChessBeacon runtime: started name=%s generation=%d", self._name, self._generation)
		self._record_diagnostic(DiagnosticKind.RUNTIME_STARTED, operation=self._name, outcome="started")
		return True

	def set_diagnostic_sink(self, sink: object | None) -> None:
		"""Attach the application diagnostic sink (``None`` detaches it).

		The runtime never depends on a sink: a missing or failing sink cannot
		change task behaviour (``record_diagnostic`` already contains failures).
		"""
		with self._lock:
			self._diagnostic_sink = sink

	def _record_diagnostic(
		self,
		kind: DiagnosticKind,
		*,
		operation: str | None = None,
		outcome: str | None = None,
		reason_code: str | None = None,
	) -> None:
		with self._lock:
			sink = self._diagnostic_sink
		if sink is None:
			return
		record_diagnostic(
			sink,  # type: ignore[arg-type]
			DiagnosticEvent(kind=kind, operation=operation, outcome=outcome, reason_code=reason_code),
		)

	def _run_loop(self, loop: asyncio.AbstractEventLoop) -> None:
		asyncio.set_event_loop(loop)
		self._loop_ready.set()
		try:
			loop.run_forever()
		except BaseException:
			log.exception("ChessBeacon runtime: event loop failed")
		finally:
			self._finalise_loop(loop)

	def _finalise_loop(self, loop: asyncio.AbstractEventLoop) -> None:
		"""Cancel leftovers, close the loop, and publish that the thread is done.

		Leftover tasks are *not* awaited here: a task that ignores cancellation
		must not be able to block interpreter shutdown indefinitely, and the
		survivors were already reported by :meth:`shutdown`.
		"""
		try:
			pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
			for task in pending:
				task.cancel()
			if pending:
				log.warning(
					"ChessBeacon runtime: closing the loop with %d unfinished task(s): %s",
					len(pending),
					", ".join(task.get_name() for task in pending),
				)
		except BaseException:
			log.exception("ChessBeacon runtime: could not enumerate leftover tasks")
		finally:
			try:
				loop.close()
			except BaseException:
				log.exception("ChessBeacon runtime: could not close the event loop")
			self._loop_closed.set()
			self._thread_exited.set()
			log.info(
				"ChessBeacon runtime: loop thread exited name=%s closed=%s",
				self._name,
				self._loop_closed.is_set(),
			)

	def begin_generation(self) -> int:
		"""Open a new application generation (add-on reload) and accept work again."""
		with self._lock:
			if self._phase is RuntimePhase.TERMINATED:
				raise RuntimeClosed("the ChessBeacon runtime was already terminated")
			self._generation += 1
			generation = self._generation
			if self._phase is RuntimePhase.QUIESCING:
				# An add-on reload reuses the same process and loop.
				self._phase = RuntimePhase.RUNNING
		log.info("ChessBeacon runtime: generation=%d started", generation)
		return generation

	def close_admission(self, reason: str = "shutdown") -> bool:
		"""Stop accepting ordinary work. Idempotent; True on transition."""
		with self._lock:
			if not self._phase.accepts_ordinary_work:
				return False
			self._phase = RuntimePhase.QUIESCING
			active = len(self._slots)
			generation = self._generation
		log.info(
			"ChessBeacon runtime: admission closed reason=%s generation=%d active_tasks=%d",
			reason,
			generation,
			active,
		)
		return True

	# -- submission -----------------------------------------------------

	def submit(
		self,
		factory: CoroutineFactory,
		*,
		name: str,
		owner: str,
		essential: bool = False,
		generation: int | None = None,
	) -> Submission:
		"""Schedule ``factory()`` on the owned loop.

		``factory`` is called on the loop thread, so refusing a submission never
		creates an un-awaited coroutine.
		"""
		if not callable(factory):
			raise TypeError("factory must be callable")
		if not name:
			raise ValueError("task name is required")
		with self._lock:
			if not self._phase.accepts_ordinary_work and not essential:
				self._rejected += 1
				phase = self._phase
				loop = self._loop
			else:
				phase = None
				loop = self._loop
				slot = _Slot(
					identity=self._next_identity,
					name=name,
					owner=owner,
					generation=self._generation if generation is None else generation,
					essential=essential,
				)
				self._next_identity += 1
				self._slots[slot.identity] = slot
		if phase is not None:
			log.warning(
				"ChessBeacon runtime: submission rejected name=%s owner=%s phase=%s",
				name,
				owner,
				phase.value,
			)
			raise RuntimeClosed(f"task {name!r} from {owner} submitted while {phase.value}")
		if loop is None or not loop.is_running():
			with self._lock:
				self._slots.pop(slot.identity, None)
			raise RuntimeClosed(f"task {name!r} from {owner} submitted before the runtime started")
		try:
			loop.call_soon_threadsafe(self._start_slot, slot, factory)
		except RuntimeError as error:  # loop closed between the checks and the call
			with self._lock:
				self._slots.pop(slot.identity, None)
			raise RuntimeClosed(f"task {name!r} from {owner} submitted to a closed loop") from error
		return Submission(self, slot)

	def submit_quietly(
		self,
		factory: CoroutineFactory,
		*,
		name: str,
		owner: str,
		essential: bool = False,
	) -> Submission | None:
		"""Submit, returning None instead of raising when admission is closed."""
		try:
			return self.submit(factory, name=name, owner=owner, essential=essential)
		except RuntimeClosed:
			return None

	def _start_slot(self, slot: _Slot, factory: CoroutineFactory) -> None:
		"""Create and register the task. Runs on the loop thread."""
		loop = asyncio.get_running_loop()
		with self._lock:
			if slot.state.terminal:
				return
			if slot.cancel_requested:
				slot.state = SubmissionState.CANCELLED
				slot.finished_at = self._clock()
				slot.outcome = "cancelledBeforeStart"
				self._retire(slot)
				return
			slot.state = SubmissionState.STARTING
			slot.started_at = self._clock()
		try:
			coroutine = factory()
		except BaseException as error:
			self._finish_slot(slot, outcome=f"factoryFailed:{type(error).__name__}", failed=True)
			log.exception("ChessBeacon runtime: task factory failed name=%s owner=%s", slot.name, slot.owner)
			return
		if not asyncio.iscoroutine(coroutine):
			self._finish_slot(slot, outcome="factoryDidNotReturnCoroutine", failed=True)
			log.error(
				"ChessBeacon runtime: task factory returned %s name=%s",
				type(coroutine).__name__,
				slot.name,
			)
			return
		try:
			task = loop.create_task(coroutine, name=f"{slot.name}#{slot.identity}")
		except BaseException:
			coroutine.close()
			self._finish_slot(slot, outcome="createTaskFailed", failed=True)
			log.exception("ChessBeacon runtime: could not create task name=%s", slot.name)
			return
		with self._lock:
			slot.task = task
			slot.state = SubmissionState.RUNNING if not slot.cancel_requested else SubmissionState.CANCEL_REQUESTED
		task.add_done_callback(lambda finished: self._on_task_done(slot, finished))

	def _on_task_done(self, slot: _Slot, task: asyncio.Task[object]) -> None:
		"""Record the outcome of a finished task. Runs on the loop thread."""
		if task.cancelled():
			requested = slot.cancel_requested
			self._finish_slot(slot, outcome="cancelled", cancelled=True)
			self._record_diagnostic(
				DiagnosticKind.TASK_CANCELLED,
				operation=slot.name,
				outcome="cancelled",
				reason_code="requested" if requested else "external",
			)
			return
		error = task.exception()
		if error is not None:
			self._finish_slot(slot, outcome=type(error).__name__, failed=True)
			log.error(
				"ChessBeacon runtime: task failed name=%s owner=%s generation=%d",
				slot.name,
				slot.owner,
				slot.generation,
				exc_info=(type(error), error, error.__traceback__),
			)
			self._record_diagnostic(
				DiagnosticKind.TASK_FAILED,
				operation=slot.name,
				outcome="failed",
				reason_code=type(error).__name__,
			)
			return
		self._finish_slot(slot, outcome="completed")

	def _finish_slot(
		self,
		slot: _Slot,
		*,
		outcome: str,
		cancelled: bool = False,
		failed: bool = False,
	) -> None:
		state = (
			SubmissionState.CANCELLED
			if cancelled
			else SubmissionState.FAILED
			if failed
			else SubmissionState.COMPLETED
		)
		with self._lock:
			if slot.state.terminal:
				return
			slot.state = state
			slot.outcome = outcome
			slot.finished_at = self._clock()
			self._retire(slot)

	def _retire(self, slot: _Slot) -> None:
		"""Move a finished slot from the active map to bounded history (lock held)."""
		self._slots.pop(slot.identity, None)
		self._finished.append(slot.snapshot())
		if len(self._finished) > self._HISTORY_LIMIT:
			del self._finished[: len(self._finished) - self._HISTORY_LIMIT]

	def cancel(self, slot: _Slot) -> None:
		"""Request cancellation of one submission from any thread."""
		loop = self._loop
		with self._lock:
			if slot.state.terminal:
				return
			slot.cancel_requested = True
			task = slot.task
			slot.state = SubmissionState.CANCEL_REQUESTED
			owner, generation = slot.owner, slot.generation
		# Recorded outside the lock: a diagnostic sink must never run under it.
		self._record_diagnostic(
			DiagnosticKind.TASK_CANCEL_REQUESTED,
			operation=slot.name,
			outcome="requested",
			reason_code=f"{owner}:{generation}",
		)
		if task is None or loop is None or not loop.is_running():
			# A queued slot is cancelled by ``_start_slot`` when the loop reaches it.
			return
		try:
			loop.call_soon_threadsafe(task.cancel)
		except RuntimeError:
			log.debug("ChessBeacon runtime: loop closed while cancelling %s", slot.name)

	def retire_generation(self, generation: int) -> int:
		"""Cancel every task created by ``generation`` (account/activity retirement)."""
		with self._lock:
			targets = [slot for slot in self._slots.values() if slot.generation == generation]
		for slot in targets:
			self.cancel(slot)
		if targets:
			log.info(
				"ChessBeacon runtime: retired generation=%d tasks=%d",
				generation,
				len(targets),
			)
		return len(targets)

	# -- shutdown hooks -------------------------------------------------

	def add_shutdown_hook(self, name: str, close: Callable[[], Awaitable[object]]) -> bool:
		"""Register an async cleanup callback to run on the loop during shutdown.

		Hooks are awaited *after* tasks are cancelled and before the loop stops, in
		reverse registration order, so a shared HTTP client outlives the tasks that
		use it. Register from the loop thread (inside a task) or through
		:meth:`call_soon_threadsafe`; registration after the hook phase started is
		refused and returns False.
		"""
		if not name:
			raise ValueError("shutdown hook name is required")
		with self._lock:
			if self._hooks_closed:
				return False
			self._hooks.append((name, close))
		return True

	async def _run_shutdown_hooks(self, deadline: float) -> None:
		with self._lock:
			self._hooks_closed = True
			hooks = list(reversed(self._hooks))
			self._hooks.clear()
		for name, close in hooks:
			budget = max(0.05, deadline - monotonic())
			try:
				async with asyncio.timeout(budget):
					await close()
			except TimeoutError:
				log.warning("ChessBeacon runtime: shutdown hook %r exceeded the deadline", name)
			except Exception:
				log.exception("ChessBeacon runtime: shutdown hook %r failed", name)

	# -- synchronous execution contexts ---------------------------------

	def blocking_worker(self, name: str, *, capacity: int = 16) -> BlockingWorker:
		"""Create, start and own one synchronous execution context.

		The worker is registered as a shutdown hook when it is created, so hooks
		registered later (the request scheduler, the HTTP clients) are retired
		*before* it: native store work is the last thing the runtime stops. A
		caller that arrives after the hook phase started gets
		:class:`RuntimeClosed` instead of a thread nothing would ever retire.
		"""
		worker = BlockingWorker(name, capacity=capacity, diagnostic_sink=self._diagnostic_sink)
		if not self.add_shutdown_hook(name, worker.aclose):
			raise RuntimeClosed(f"the ChessBeacon runtime is shutting down; no worker for {name!r}")
		worker.start()
		self._record_diagnostic(
			DiagnosticKind.BLOCKING_WORKER_STARTED,
			operation=name,
			outcome="started",
			reason_code=f"capacity={capacity}",
		)
		return worker

	# -- observation ----------------------------------------------------

	def snapshot(self, *, include_stacks: bool = False) -> tuple[TaskSnapshot, ...]:
		"""Return active task snapshots; stacks are only meaningful on the loop thread."""
		with self._lock:
			slots = list(self._slots.values())
		snapshots: list[TaskSnapshot] = []
		for slot in slots:
			stack = self._stack_of(slot) if include_stacks else None
			snapshots.append(slot.snapshot(stack=stack))
		return tuple(snapshots)

	def snapshot_of(self, slot: _Slot) -> TaskSnapshot:
		return slot.snapshot()

	def finished_snapshot(self) -> tuple[TaskSnapshot, ...]:
		with self._lock:
			return tuple(self._finished)

	def active_count(self) -> int:
		with self._lock:
			return len(self._slots)

	def describe(self) -> str:
		with self._lock:
			active = len(self._slots)
			finished = len(self._finished)
			rejected = self._rejected
			generation = self._generation
			phase = self._phase
		return (
			f"phase={phase.value} generation={generation} active={active} "
			f"finished={finished} rejected={rejected}"
		)

	def _active_slots(self) -> list[_Slot]:
		return list(self._slots.values())

	def _stack_of(self, slot: _Slot) -> str:
		task = slot.task
		if task is None:
			return "not started"
		try:
			frames = task.get_stack(limit=self._STACK_FRAME_LIMIT)
		except Exception:  # noqa: BLE001 - diagnostics must never raise
			return "stack unavailable"
		if not frames:
			return "no Python frame (awaiting outside Python?)"
		text = "".join(traceback.format_stack(frames[-1], limit=self._STACK_FRAME_LIMIT))
		if len(text) > self._STACK_CHAR_LIMIT:
			text = text[: self._STACK_CHAR_LIMIT] + "\n... truncated"
		return text

	def wait_for_idle(self, timeout: float) -> bool:
		"""Test/diagnostic helper: wait until no task is active. Never call from the UI."""
		deadline = monotonic() + timeout
		while monotonic() < deadline:
			if self.active_count() == 0:
				return True
			thread = self._thread
			if thread is not None and thread.is_alive():
				thread.join(0.005)
			else:
				return self.active_count() == 0
		return self.active_count() == 0

	# -- shutdown -------------------------------------------------------

	def request_shutdown(self) -> None:
		"""Begin shutdown without blocking (safe from wx callbacks)."""
		self.close_admission("requestShutdown")
		self._drain_deadline = monotonic() + 2.0
		self._start_drain()

	def shutdown(self, timeout: float = 2.0) -> RuntimeShutdownReport:
		"""Cancel all tasks, await cleanup within ``timeout`` and stop the loop.

		Blocking: only ever call this from NVDA's termination path or from tests,
		never from ordinary navigation.
		"""
		if timeout < 0:
			raise ValueError("timeout cannot be negative")
		started_at = self._clock()
		deadline = started_at + timeout
		with self._lock:
			was_started = self._started_at is not None
			was_accepting = self._phase.accepts_ordinary_work
			if self._phase is not RuntimePhase.TERMINATED:
				self._phase = RuntimePhase.QUIESCING
			thread = self._thread
			loop = self._loop
			watched = list(self._slots.values())
		self._drain_deadline = started_at + timeout
		# The exit window is what a native finalization crash has to be correlated
		# with, so it is recorded even when the sink is only a log file.
		self._record_diagnostic(
			DiagnosticKind.RUNTIME_SHUTDOWN_STARTED,
			operation=self._name,
			outcome="started",
			reason_code=f"tasks={len(watched)}",
		)
		if was_started and loop is not None and loop.is_running():
			self._call_drain(loop)
			if thread is not None:
				thread.join(timeout=max(0.0, deadline - self._clock()))
		exited = thread is None or not thread.is_alive()
		with self._lock:
			self._phase = RuntimePhase.TERMINATED
		cancelled = sum(1 for slot in watched if slot.state is SubmissionState.CANCELLED)
		failed = sum(1 for slot in watched if slot.state is SubmissionState.FAILED)
		completed = sum(1 for slot in watched if slot.state is SubmissionState.COMPLETED)
		survivors = tuple(
			slot.snapshot(stack=self._stack_of(slot) if slot.task is not None else "not started")
			for slot in watched
			if not slot.state.terminal
		)
		report = RuntimeShutdownReport(
			started=was_started,
			accepting_closed=was_accepting or not self._phase.accepts_ordinary_work,
			cancelled=cancelled,
			completed=completed,
			failed=failed,
			survivors=survivors,
			deadline_seconds=timeout,
			elapsed_seconds=self._clock() - started_at,
			loop_thread_exited=exited,
			default_executor_shutdown=self._default_executor_stopped,
			loop_closed=self._loop_closed.is_set() or loop is None,
		)
		if report.clean:
			log.info("ChessBeacon runtime: shutdown complete %s", report.summary())
			self._record_diagnostic(
				DiagnosticKind.RUNTIME_SHUTDOWN,
				operation=self._name,
				outcome="completed",
			)
		else:
			log.warning("ChessBeacon runtime: shutdown degraded %s", report.summary())
			detail = report.describe_survivors()
			if detail:
				log.warning("%s", detail)
			self._record_diagnostic(
				DiagnosticKind.RUNTIME_SHUTDOWN,
				operation=self._name,
				outcome="incomplete",
				reason_code=_shutdown_reason(report),
			)
		return report

	def _call_drain(self, loop: asyncio.AbstractEventLoop) -> None:
		try:
			loop.call_soon_threadsafe(self._begin_drain)
		except RuntimeError:
			log.debug("ChessBeacon runtime: loop already closed before drain")

	def _start_drain(self) -> None:
		loop = self._loop
		if loop is not None and loop.is_running():
			self._call_drain(loop)

	def _begin_drain(self) -> None:
		"""Runs on the loop thread: schedule the drain coroutine once."""
		if self._drain_task is not None:
			return
		loop = asyncio.get_running_loop()
		self._drain_task = loop.create_task(self._drain(loop), name=f"{self._name}-drain")

	async def _drain(self, loop: asyncio.AbstractEventLoop) -> None:
		deadline = self._drain_deadline or (monotonic() + 2.0)

		def remaining() -> float:
			return max(0.0, deadline - monotonic())

		with self._lock:
			slots = [slot for slot in self._slots.values() if slot.task is not None and not slot.task.done()]
		for slot in slots:
			with self._lock:
				if not slot.state.terminal:
					slot.state = SubmissionState.CANCEL_REQUESTED
					slot.cancel_requested = True
			task = slot.task
			if task is not None:
				task.cancel()
		tasks = [slot.task for slot in slots if slot.task is not None]
		if tasks:
			budget = max(0.01, remaining() * 0.6)
			try:
				# ``asyncio.wait`` returns at its timeout even when a task ignores
				# cancellation. ``gather`` would wait for the child regardless, and a
				# task that swallows CancelledError must not be able to block shutdown.
				_done, pending = await asyncio.wait(tasks, timeout=budget)
			except (RuntimeError, ValueError):  # e.g. a task from a closed loop
				pending = {task for task in tasks if not task.done()}
			if pending:
				log.warning(
					"ChessBeacon runtime: %d task(s) ignored cancellation within %.2fs",
					len(pending),
					budget,
				)
		# Ownership-ordered cleanup: shared clients (HTTP) close before the
		# executor and async generators they may use.
		# Hooks may not consume the whole remaining budget: after them the loop
		# still has to stop the default executor, finalise async generators and
		# close. Reserving half keeps the whole shutdown inside the deadline.
		hook_deadline = monotonic() + max(0.05, remaining() * 0.5)
		await self._run_shutdown_hooks(hook_deadline)
		try:
			async with asyncio.timeout(max(0.02, remaining())):
				await loop.shutdown_default_executor()
			self._default_executor_stopped = True
		except (TimeoutError, RuntimeError):
			log.warning("ChessBeacon runtime: default executor did not stop within the deadline")
		except Exception:
			log.exception("ChessBeacon runtime: default executor shutdown failed")
		try:
			async with asyncio.timeout(max(0.02, remaining())):
				await loop.shutdown_asyncgens()
		except (TimeoutError, RuntimeError):
			log.warning("ChessBeacon runtime: async generators were not finalised in time")
		except Exception:
			log.exception("ChessBeacon runtime: async generator finalisation failed")
		loop.call_soon(loop.stop)

	# -- thread-safe helpers --------------------------------------------

	def call_soon_threadsafe(self, callback: Callable[..., object], *args: object) -> bool:
		"""Run ``callback`` on the loop thread. False when the loop is gone."""
		loop = self._loop
		if loop is None or not loop.is_running() or loop.is_closed():
			return False
		try:
			loop.call_soon_threadsafe(callback, *args)
		except RuntimeError:
			return False
		return True


# ---------------------------------------------------------------------------
# Process-wide runtime
#
# One runtime per process, created eagerly so a plugin instance can submit
# before its own constructor finishes, and so an add-on reload finds the same
# loop instead of starting a second one.
# ---------------------------------------------------------------------------

_RUNTIME = ApplicationRuntime()


def runtime() -> ApplicationRuntime:
	return _RUNTIME


def current_runtime() -> ApplicationRuntime | None:
	"""The started runtime, or None during early import/teardown."""
	return _RUNTIME if _RUNTIME.running else None


def reset_runtime() -> ApplicationRuntime:
	"""Replace the process runtime (tests only)."""
	global _RUNTIME
	previous = _RUNTIME
	_RUNTIME = ApplicationRuntime()
	return previous
