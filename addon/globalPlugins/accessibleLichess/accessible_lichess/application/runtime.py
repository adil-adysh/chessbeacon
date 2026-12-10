"""The application-owned asynchronous runtime.

ChessBeacon runs *one* asyncio event loop in one background thread for all
network, synchronization and streaming work. Nothing else creates an event loop,
and nothing runs the loop on NVDA's UI thread.

Why a dedicated runtime instead of letting services call ``asyncio.run()``:

* NVDA already owns a wx event loop on the UI thread, so asyncio cannot own that
  thread. One loop must be started once, in a thread the application controls.
* An add-on reload creates a second ``GlobalPlugin`` in the *same* process, so the
  loop must survive a plugin instance and be retired per *application
  generation*, not per dialog.
* Shutdown must be able to cancel every task, await their cleanup within one
  deadline, run dependency-ordered cleanup hooks, finalize async generators and
  the default executor, and report any surviving tasks, workers, or failed hooks
  truthfully.

Ownership model::

	NVDA UI thread                    async runtime thread
	------------------                --------------------
	widgets, speech, focus            tasks, sockets, HTTP
	submit(...) --------- call_soon -> asyncio.Task
	wx.CallAfter(...) <--- publish --- result / snapshot

Rules enforced here:

* Submission after admission closes raises :class:`RuntimeClosed` (cleanup work
  may pass ``essential=True``).
* ``submit`` takes a *coroutine factory*, so a refused or cancelled submission
  never leaves an un-awaited coroutine behind.
* Callers receive a :class:`Submission`, never a blocking future; the UI must not
  call ``.result()``.
* Structured :class:`TaskScope` instances group tasks by application lifetime
  (infrastructure, public data, account, activity) so retiring one scope cancels
  only its own tasks.
* ``shutdown`` cancels, awaits with one shared deadline, finalizes async
  generators, runs shutdown hooks in reverse order, shuts down the default
  executor, then stops and closes the loop.
"""

from __future__ import annotations

import asyncio
import collections
import inspect
import logging
import threading
import traceback
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass, field
from enum import Enum
from time import monotonic
from typing import Any

from .blocking import BlockingWorker, WorkerStats
from .diagnostics import DiagnosticEvent, DiagnosticKind, record_diagnostic

log = logging.getLogger(__name__)

__all__ = [
	"ApplicationRuntime",
	"CleanupHookResult",
	"CleanupRecoveryReport",
	"CleanupStatus",
	"RuntimeClosed",
	"RuntimePhase",
	"RuntimeReadinessSnapshot",
	"RuntimeShutdownReport",
	"Submission",
	"SubmissionState",
	"TaskScope",
	"TaskScopeKind",
	"TaskSnapshot",
	"current_runtime",
	"reset_runtime",
	"runtime",
]

CoroutineFactory = Callable[[], Awaitable[object]]
_DEFERRED_SUBMISSION_LIMIT = 256


class RuntimeClosed(RuntimeError):
	"""Raised when ordinary asynchronous work is submitted after quiescing or failure."""


class RuntimePhase(str, Enum):
	"""Lifecycle of the runtime that owns the event loop."""

	CREATED = "created"
	STARTING = "starting"
	RUNNING = "running"
	QUIESCING = "quiescing"
	TERMINATING = "terminating"
	TERMINATED = "terminated"
	FAILED = "failed"

	@property
	def accepts_ordinary_work(self) -> bool:
		return self in {RuntimePhase.STARTING, RuntimePhase.RUNNING}


class TaskScopeKind(str, Enum):
	"""Logical ownership scope for structured task cancellation."""

	INFRASTRUCTURE = "infrastructure"
	PUBLIC_DATA = "publicData"
	ACCOUNT = "account"
	ACTIVITY = "activity"


class CleanupStatus(str, Enum):
	"""Typed outcome of a single runtime shutdown hook."""

	SUCCEEDED = "succeeded"
	FAILED = "failed"
	TIMED_OUT = "timedOut"
	INCOMPLETE = "incomplete"


@dataclass(frozen=True)
class CleanupHookResult:
	"""Outcome of one registered cleanup hook."""

	name: str
	status: CleanupStatus
	elapsed_seconds: float = 0.0
	detail: str | None = None

	@property
	def ok(self) -> bool:
		return self.status is CleanupStatus.SUCCEEDED


@dataclass(frozen=True)
class RuntimeReadinessSnapshot:
	"""Immutable startup readiness snapshot safe to consume on the UI thread."""

	phase: RuntimePhase
	generation: int
	ready: bool
	error: str | None = None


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
	scope_id: str | None = None
	stack: str | None = None

	@property
	def age_seconds(self) -> float | None:
		if self.started_at is None:
			return None
		return max(0.0, monotonic() - self.started_at)

	def describe(self) -> str:
		age = self.age_seconds
		age_text = "not started" if age is None else f"age {age:.3f}s"
		scope_text = f" scope={self.scope_id}" if self.scope_id else ""
		return (
			f"#{self.identity} {self.name!r} owner={self.owner} generation={self.generation}"
			f"{scope_text} state={self.state.value} {age_text} outcome={self.outcome or 'none'}"
		)


@dataclass(frozen=True)
class RuntimeShutdownReport:
	"""Result of one bounded runtime shutdown.

	A clean shutdown requires all tasks and synchronous workers to terminate,
	all registered cleanup hooks to succeed, async-generator finalization and
	default-executor shutdown to complete, the event-loop thread to exit, the
	loop to close, and no remaining resources or exceeded cleanup deadlines.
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
	application_generation: int = 1
	admission_state: RuntimePhase = RuntimePhase.TERMINATED
	active_at_shutdown: int = 0
	active_workers: tuple[WorkerStats, ...] = ()
	surviving_workers: tuple[WorkerStats, ...] = ()
	asyncgens_shutdown: bool = True
	hook_results: tuple[CleanupHookResult, ...] = ()
	http_clients_closed: bool | None = None
	database_closed: bool | None = None
	engine_processes_terminated: bool | None = None
	native_resources_closed: bool = True
	deadline_exceeded: bool = False
	remaining_resources: tuple[str, ...] = ()

	@property
	def failed_hooks(self) -> tuple[CleanupHookResult, ...]:
		return tuple(hook for hook in self.hook_results if not hook.ok)

	@property
	def clean(self) -> bool:
		return (
			not self.survivors
			and self.loop_thread_exited
			and self.loop_closed
			and self.default_executor_shutdown
			and self.asyncgens_shutdown
			and not self.surviving_workers
			and not self.failed_hooks
			and self.native_resources_closed
			and not self.deadline_exceeded
			and not self.remaining_resources
			and self.engine_processes_terminated is not False
			and self.http_clients_closed is not False
			and self.database_closed is not False
		)

	def with_external_outcomes(
		self,
		*,
		engine_processes_terminated: bool | None = None,
		database_closed: bool | None = None,
		extra_remaining_resources: Sequence[str] = (),
		native_resources_closed: bool | None = None,
		deadline_exceeded: bool | None = None,
	) -> RuntimeShutdownReport:
		remaining = tuple(dict.fromkeys((*self.remaining_resources, *extra_remaining_resources)))
		native_ok = self.native_resources_closed if native_resources_closed is None else (
			self.native_resources_closed and native_resources_closed
		)
		return RuntimeShutdownReport(
			started=self.started,
			accepting_closed=self.accepting_closed,
			cancelled=self.cancelled,
			completed=self.completed,
			failed=self.failed,
			survivors=self.survivors,
			deadline_seconds=self.deadline_seconds,
			elapsed_seconds=self.elapsed_seconds,
			loop_thread_exited=self.loop_thread_exited,
			default_executor_shutdown=self.default_executor_shutdown,
			loop_closed=self.loop_closed,
			application_generation=self.application_generation,
			admission_state=self.admission_state,
			active_at_shutdown=self.active_at_shutdown,
			active_workers=self.active_workers,
			surviving_workers=self.surviving_workers,
			asyncgens_shutdown=self.asyncgens_shutdown,
			hook_results=self.hook_results,
			http_clients_closed=self.http_clients_closed,
			database_closed=self.database_closed if database_closed is None else database_closed,
			engine_processes_terminated=(
				self.engine_processes_terminated
				if engine_processes_terminated is None
				else engine_processes_terminated
			),
			native_resources_closed=native_ok,
			deadline_exceeded=(
				self.deadline_exceeded
				if deadline_exceeded is None
				else (self.deadline_exceeded or deadline_exceeded)
			),
			remaining_resources=remaining,
		)

	def summary(self) -> str:
		return (
			f"runtime_started={self.started} clean={self.clean} "
			f"generation={self.application_generation} phase={self.admission_state.value} "
			f"cancelled={self.cancelled} completed={self.completed} failed={self.failed} "
			f"survivors={len(self.survivors)} surviving_workers={len(self.surviving_workers)} "
			f"failed_hooks={len(self.failed_hooks)} asyncgens_stopped={self.asyncgens_shutdown} "
			f"executor_stopped={self.default_executor_shutdown} loop_exited={self.loop_thread_exited} "
			f"loop_closed={self.loop_closed} deadline_exceeded={self.deadline_exceeded} "
			f"elapsed={self.elapsed_seconds:.3f}s budget={self.deadline_seconds:.3f}s"
		)

	def describe_survivors(self) -> str:
		lines: list[str] = []
		if self.survivors:
			lines.append("ChessBeacon runtime: tasks still alive after the shutdown deadline:")
			for snapshot in self.survivors:
				lines.append(f"  {snapshot.describe()}")
				if snapshot.stack:
					lines.extend(f"    {line}" for line in snapshot.stack.splitlines())
		if self.surviving_workers:
			lines.append("ChessBeacon runtime: synchronous workers still active after shutdown:")
			for worker in self.surviving_workers:
				lines.append(
					f"  worker={worker.name!r} running={worker.running} closed={worker.closed} inflight={worker.inflight}"
				)
		if self.failed_hooks:
			lines.append("ChessBeacon runtime: cleanup hooks did not succeed:")
			for hook in self.failed_hooks:
				lines.append(
					f"  hook={hook.name!r} status={hook.status.value} detail={hook.detail or 'none'}"
				)
		if self.remaining_resources:
			lines.append(f"ChessBeacon runtime: remaining resources={', '.join(self.remaining_resources)}")
		return "\n".join(lines)


@dataclass(frozen=True)
class CleanupRecoveryReport:
	"""Observation of resources recovered after an incomplete shutdown without altering initial evidence."""

	initial_report: RuntimeShutdownReport
	recovered_workers: tuple[str, ...]
	still_surviving_workers: tuple[WorkerStats, ...]
	loop_thread_exited: bool
	remaining_resources: tuple[str, ...]

	@property
	def fully_recovered(self) -> bool:
		return (
			self.loop_thread_exited
			and not self.still_surviving_workers
			and not self.remaining_resources
		)


@dataclass
class _Slot:
	"""Mutable submission record; never handed to callers."""

	identity: int
	name: str
	owner: str
	generation: int
	essential: bool
	scope_id: str | None = None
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
			scope_id=self.scope_id,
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


class TaskScope:
	"""Structured ownership scope for a coherent group of runtime tasks."""

	def __init__(
		self,
		runtime: ApplicationRuntime,
		scope_id: str,
		*,
		kind: TaskScopeKind,
		generation: int,
		parent: TaskScope | None = None,
	) -> None:
		self._runtime = runtime
		self._scope_id = scope_id
		self._kind = kind
		self._generation = generation
		self._parent = parent
		self._lock = threading.Lock()
		self._closed = False
		self._children: list[TaskScope] = []
		if parent is not None:
			parent._register_child(self)

	@property
	def scope_id(self) -> str:
		return self._scope_id

	@property
	def kind(self) -> TaskScopeKind:
		return self._kind

	@property
	def generation(self) -> int:
		return self._generation

	@property
	def closed(self) -> bool:
		with self._lock:
			closed = self._closed
		return closed or (self._parent is not None and self._parent.closed)

	def _register_child(self, child: TaskScope) -> None:
		with self._lock:
			if self._closed:
				child.close()
				return
			self._children.append(child)

	def create_child(
		self,
		scope_id: str,
		*,
		kind: TaskScopeKind = TaskScopeKind.ACTIVITY,
		generation: int | None = None,
	) -> TaskScope:
		return self._runtime.create_scope(
			scope_id,
			kind=kind,
			generation=self._generation if generation is None else generation,
			parent=self,
		)

	def submit(
		self,
		factory: CoroutineFactory,
		*,
		name: str,
		owner: str,
		essential: bool = False,
	) -> Submission:
		if self.closed and not essential:
			raise RuntimeClosed(f"scope {self._scope_id!r} is closed")
		return self._runtime.submit(
			factory,
			name=name,
			owner=owner,
			essential=essential,
			generation=self._generation,
			scope_id=self._scope_id,
		)

	def submit_quietly(
		self,
		factory: CoroutineFactory,
		*,
		name: str,
		owner: str,
		essential: bool = False,
	) -> Submission | None:
		try:
			return self.submit(factory, name=name, owner=owner, essential=essential)
		except RuntimeClosed:
			return None

	def close(self) -> int:
		"""Close this scope and any child scopes, cancelling only tasks in those scopes."""
		with self._lock:
			if self._closed:
				return 0
			self._closed = True
			children = list(self._children)
		cancelled = self._runtime.retire_scope(self._scope_id)
		for child in children:
			cancelled += child.close()
		return cancelled


_SURVIVOR_NAME_LIMIT = 6


def _shutdown_reason(report: RuntimeShutdownReport) -> str:
	"""Compact description of an incomplete shutdown for the diagnostic sink."""
	parts: list[str] = []
	if report.survivors:
		names = [snapshot.name for snapshot in report.survivors[:_SURVIVOR_NAME_LIMIT]]
		reason = f"survivors={len(report.survivors)}"
		if names:
			reason = f"{reason}:{','.join(names)}"
		if len(report.survivors) > _SURVIVOR_NAME_LIMIT:
			reason = f"{reason},+{len(report.survivors) - _SURVIVOR_NAME_LIMIT}"
		parts.append(reason)
	if report.surviving_workers:
		parts.append(
			f"workers={','.join(w.name for w in report.surviving_workers[:_SURVIVOR_NAME_LIMIT])}"
		)
	if report.failed_hooks:
		parts.append(
			f"hooks={','.join(h.name for h in report.failed_hooks[:_SURVIVOR_NAME_LIMIT])}"
		)
	if not report.asyncgens_shutdown:
		parts.append("asyncgens_incomplete")
	if not report.default_executor_shutdown:
		parts.append("executor_incomplete")
	if not report.loop_thread_exited:
		parts.append("loop_thread_alive")
	return ";".join(parts) if parts else "incomplete"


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
		self._deferred_submissions: collections.deque[tuple[_Slot, CoroutineFactory]] = collections.deque()
		self._finished: list[TaskSnapshot] = []
		self._rejected = 0
		self._loop_closed = threading.Event()
		self._loop_ready = threading.Event()
		self._ready_event = threading.Event()
		self._thread_exited = threading.Event()
		self._drain_deadline = 0.0
		self._drain_task: asyncio.Task[None] | None = None
		self._drain_started = False
		self._shutdown_requested = False
		self._startup_error: str | None = None
		self._hooks: list[tuple[str, Callable[..., Awaitable[object]]]] = []
		self._hooks_closed = False
		self._hook_results: list[CleanupHookResult] = []
		self._workers: list[BlockingWorker] = []
		self._scopes: dict[str, TaskScope] = {}
		self._default_executor_stopped = False
		self._asyncgens_stopped = False
		self._drain_deadline_exceeded = False
		self._finalise_unfinished_tasks = 0
		self._started_at: float | None = None
		self._diagnostic_sink: object | None = None
		self._readiness_listeners: list[Callable[[RuntimeReadinessSnapshot], None]] = []
		self._first_incomplete_report: RuntimeShutdownReport | None = None

	# -- lifecycle ------------------------------------------------------

	@property
	def name(self) -> str:
		return self._name

	@property
	def phase(self) -> RuntimePhase:
		with self._lock:
			return self._phase

	@property
	def generation(self) -> int:
		with self._lock:
			return self._generation

	@property
	def running(self) -> bool:
		with self._lock:
			return self._phase is RuntimePhase.RUNNING and self._loop is not None

	@property
	def loop(self) -> asyncio.AbstractEventLoop | None:
		"""The owned loop, for ``call_soon_threadsafe`` and loop-thread assertions."""
		return self._loop

	def readiness_snapshot(self) -> RuntimeReadinessSnapshot:
		with self._lock:
			return self._readiness_snapshot_locked()

	def _readiness_snapshot_locked(self) -> RuntimeReadinessSnapshot:
		return RuntimeReadinessSnapshot(
			phase=self._phase,
			generation=self._generation,
			ready=self._phase is RuntimePhase.RUNNING,
			error=self._startup_error,
		)

	def subscribe_readiness(
		self, listener: Callable[[RuntimeReadinessSnapshot], None]
	) -> Callable[[], None]:
		with self._lock:
			if listener not in self._readiness_listeners:
				self._readiness_listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._readiness_listeners:
					self._readiness_listeners.remove(listener)

		return unsubscribe

	def _notify_readiness(
		self, snapshot: RuntimeReadinessSnapshot, listeners: tuple[Callable[[RuntimeReadinessSnapshot], None], ...]
	) -> None:
		for listener in listeners:
			try:
				listener(snapshot)
			except Exception:
				log.exception("ChessBeacon runtime: readiness listener failed")

	def wait_for_ready(self, timeout: float = 5.0) -> bool:
		"""Non-UI/test helper: wait for startup to transition to RUNNING or FAILED."""
		self._ready_event.wait(timeout=max(0.0, timeout))
		return self.phase is RuntimePhase.RUNNING

	def start(self, *, wait: bool = False, wait_timeout: float = 5.0) -> bool:
		"""Start the loop thread without blocking NVDA's main thread by default.

		``start`` may be called again after :meth:`shutdown` or a failed startup:
		an NVDA add-on reload reuses the same process, so the same runtime object
		re-arms with a fresh loop instead of leaving a terminated singleton behind.
		"""
		with self._lock:
			if self._phase in (RuntimePhase.RUNNING, RuntimePhase.STARTING):
				return False
			if self._phase in (RuntimePhase.QUIESCING, RuntimePhase.TERMINATING):
				raise RuntimeClosed("the ChessBeacon runtime is quiescing; wait for shutdown to finish")
			rearming = self._phase in (RuntimePhase.TERMINATED, RuntimePhase.FAILED)
			if rearming:
				thread = self._thread
				if thread is not None and thread.is_alive():
					raise RuntimeClosed("the previous ChessBeacon runtime loop thread is still alive")
				self._loop_closed.clear()
				self._thread_exited.clear()
				self._loop_ready.clear()
				self._ready_event.clear()
				self._default_executor_stopped = False
				self._asyncgens_stopped = False
				self._drain_deadline_exceeded = False
				self._finalise_unfinished_tasks = 0
				self._drain_task = None
				self._drain_started = False
				self._shutdown_requested = False
				self._drain_deadline = 0.0
				self._startup_error = None
				self._hooks.clear()
				self._hooks_closed = False
				self._hook_results.clear()
				self._workers.clear()
				self._scopes.clear()
				self._deferred_submissions.clear()
				self._started_at = None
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
			starting_snapshot = self._readiness_snapshot_locked()
			listeners = tuple(self._readiness_listeners)
		self._notify_readiness(starting_snapshot, listeners)
		try:
			thread.start()
		except BaseException as exc:
			with self._lock:
				self._phase = RuntimePhase.FAILED
				self._startup_error = f"{type(exc).__name__}: {exc}"
				self._loop = None
				self._thread = None
				failed_snapshot = self._readiness_snapshot_locked()
				listeners = tuple(self._readiness_listeners)
			self._ready_event.set()
			self._notify_readiness(failed_snapshot, listeners)
			loop.close()
			raise
		if wait:
			self.wait_for_ready(wait_timeout)
		return True

	def set_diagnostic_sink(self, sink: object | None) -> None:
		"""Attach the application diagnostic sink (``None`` detaches it)."""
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
		try:
			loop.create_task(self._root_supervisor(loop), name=f"{self._name}-root-supervisor")
			loop.run_forever()
		except BaseException as exc:
			log.exception("ChessBeacon runtime: event loop failed")
			with self._lock:
				if self._phase is RuntimePhase.STARTING:
					self._phase = RuntimePhase.FAILED
					self._startup_error = f"{type(exc).__name__}: {exc}"
					deferred = list(self._deferred_submissions)
					self._deferred_submissions.clear()
					snapshot = self._readiness_snapshot_locked()
					listeners = tuple(self._readiness_listeners)
				else:
					deferred = []
					snapshot = None
					listeners = ()
			self._ready_event.set()
			for slot, _factory in deferred:
				self._finish_slot(slot, outcome="runtimeStartFailed", failed=True)
			if snapshot is not None:
				self._notify_readiness(snapshot, listeners)
		finally:
			self._finalise_loop(loop)

	async def _root_supervisor(self, loop: asyncio.AbstractEventLoop) -> None:
		"""Verify loop readiness, transition to RUNNING, and drain deferred startup submissions."""
		with self._lock:
			if self._phase is not RuntimePhase.STARTING or self._shutdown_requested:
				deferred = list(self._deferred_submissions)
				self._deferred_submissions.clear()
				should_drain = self._shutdown_requested
				listeners = ()
				snapshot = None
			else:
				self._phase = RuntimePhase.RUNNING
				self._started_at = self._clock()
				deferred = list(self._deferred_submissions)
				self._deferred_submissions.clear()
				should_drain = False
				snapshot = self._readiness_snapshot_locked()
				listeners = tuple(self._readiness_listeners)

		if should_drain:
			for slot, _factory in deferred:
				self._finish_slot(slot, outcome="cancelledBeforeStart", cancelled=True)
			self._ready_event.set()
			self._begin_drain()
			return

		self._loop_ready.set()
		self._ready_event.set()
		log.info("ChessBeacon runtime: started name=%s generation=%d", self._name, self._generation)
		self._record_diagnostic(DiagnosticKind.RUNTIME_STARTED, operation=self._name, outcome="started")
		if snapshot is not None:
			self._notify_readiness(snapshot, listeners)
		for slot, factory in deferred:
			self._start_slot(slot, factory)

	def _finalise_loop(self, loop: asyncio.AbstractEventLoop) -> None:
		"""Cancel any straggler tasks, close the loop, and record unfinished work."""
		try:
			pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
			if pending:
				self._finalise_unfinished_tasks = len(pending)
				for task in pending:
					task.cancel()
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
			else:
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
			if self._phase in (RuntimePhase.TERMINATED, RuntimePhase.FAILED):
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

	# -- structured scopes ----------------------------------------------

	def create_scope(
		self,
		scope_id: str,
		*,
		kind: TaskScopeKind = TaskScopeKind.ACTIVITY,
		generation: int | None = None,
		parent: TaskScope | None = None,
	) -> TaskScope:
		if not scope_id:
			raise ValueError("scope_id is required")
		with self._lock:
			gen = self._generation if generation is None else generation
			scope = TaskScope(self, scope_id, kind=kind, generation=gen, parent=parent)
			self._scopes[scope_id] = scope
		return scope

	def retire_scope(self, scope_id: str) -> int:
		"""Cancel every active or queued task belonging to ``scope_id``."""
		with self._lock:
			targets = [slot for slot in self._slots.values() if slot.scope_id == scope_id]
		for slot in targets:
			self.cancel(slot)
		if targets:
			log.info("ChessBeacon runtime: retired scope=%s tasks=%d", scope_id, len(targets))
		return len(targets)

	# -- submission -----------------------------------------------------

	def submit(
		self,
		factory: CoroutineFactory,
		*,
		name: str,
		owner: str,
		essential: bool = False,
		generation: int | None = None,
		scope_id: str | None = None,
	) -> Submission:
		"""Schedule ``factory()`` on the owned loop.

		``factory`` is called on the loop thread, so refusing or cancelling a
		submission before start never creates an un-awaited coroutine.
		"""
		if not callable(factory):
			raise TypeError("factory must be callable")
		if not name:
			raise ValueError("task name is required")
		defer = False
		with self._lock:
			phase = self._phase
			loop = self._loop
			if (
				not phase.accepts_ordinary_work and not essential
			) or (
				essential and phase in (RuntimePhase.CREATED, RuntimePhase.TERMINATED, RuntimePhase.FAILED)
			):
				self._rejected += 1
				rejected_phase = phase
			elif phase is RuntimePhase.STARTING:
				if len(self._deferred_submissions) >= _DEFERRED_SUBMISSION_LIMIT:
					self._rejected += 1
					rejected_phase = phase
				else:
					rejected_phase = None
					slot = _Slot(
						identity=self._next_identity,
						name=name,
						owner=owner,
						generation=self._generation if generation is None else generation,
						essential=essential,
						scope_id=scope_id,
					)
					self._next_identity += 1
					self._slots[slot.identity] = slot
					self._deferred_submissions.append((slot, factory))
					defer = True
			else:
				rejected_phase = None
				slot = _Slot(
					identity=self._next_identity,
					name=name,
					owner=owner,
					generation=self._generation if generation is None else generation,
					essential=essential,
					scope_id=scope_id,
				)
				self._next_identity += 1
				self._slots[slot.identity] = slot

		if rejected_phase is not None:
			log.warning(
				"ChessBeacon runtime: submission rejected name=%s owner=%s phase=%s",
				name,
				owner,
				rejected_phase.value,
			)
			raise RuntimeClosed(f"task {name!r} from {owner} submitted while {rejected_phase.value}")

		if defer:
			return Submission(self, slot)

		if loop is None or not loop.is_running():
			with self._lock:
				self._slots.pop(slot.identity, None)
			raise RuntimeClosed(f"task {name!r} from {owner} submitted before the runtime started")
		try:
			loop.call_soon_threadsafe(self._start_slot, slot, factory)
		except RuntimeError as error:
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
		generation: int | None = None,
		scope_id: str | None = None,
	) -> Submission | None:
		"""Submit, returning None instead of raising when admission is closed."""
		try:
			return self.submit(
				factory,
				name=name,
				owner=owner,
				essential=essential,
				generation=generation,
				scope_id=scope_id,
			)
		except RuntimeClosed:
			return None

	def _start_slot(self, slot: _Slot, factory: CoroutineFactory) -> None:
		"""Create and register the task atomically with cancellation checks. Runs on loop thread."""
		loop = asyncio.get_running_loop()
		with self._lock:
			if slot.state.terminal:
				return
			if slot.cancel_requested or (self._shutdown_requested and not slot.essential):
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

		async def _run_guarded(coro: Coroutine[Any, Any, object]) -> object:
			with self._lock:
				cancelled = slot.cancel_requested or slot.state.terminal
			if cancelled:
				coro.close()
				raise asyncio.CancelledError()
			return await coro

		wrapped = _run_guarded(coroutine)
		task: asyncio.Task[object] | None = None
		cancelled_before_create = False
		with self._lock:
			if slot.state.terminal or slot.cancel_requested or (self._shutdown_requested and not slot.essential):
				cancelled_before_create = True
			else:
				try:
					task = loop.create_task(wrapped, name=f"{slot.name}#{slot.identity}")
				except RuntimeError:
					task = None
				else:
					slot.task = task
					slot.state = SubmissionState.RUNNING
					task.add_done_callback(lambda finished: self._on_task_done(slot, finished))

		if cancelled_before_create:
			wrapped.close()
			coroutine.close()
			self._finish_slot(slot, outcome="cancelledBeforeStart", cancelled=True)
			return
		if task is None:
			wrapped.close()
			coroutine.close()
			self._finish_slot(slot, outcome="createTaskFailed", failed=True)
			log.error("ChessBeacon runtime: could not create task name=%s", slot.name)
			return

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
		emit_diag = False
		with self._lock:
			if slot.state.terminal:
				return
			already_requested = slot.cancel_requested
			slot.cancel_requested = True
			task = slot.task
			if slot.state is not SubmissionState.CANCEL_REQUESTED:
				slot.state = SubmissionState.CANCEL_REQUESTED
				emit_diag = not already_requested
			owner, generation = slot.owner, slot.generation
		if emit_diag:
			self._record_diagnostic(
				DiagnosticKind.TASK_CANCEL_REQUESTED,
				operation=slot.name,
				outcome="requested",
				reason_code=f"{owner}:{generation}",
			)
		if task is None or loop is None or not loop.is_running():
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

	def add_shutdown_hook(self, name: str, close: Callable[..., Awaitable[object]]) -> bool:
		"""Register an async cleanup callback to run on the loop during shutdown."""
		if not name:
			raise ValueError("shutdown hook name is required")
		with self._lock:
			if self._hooks_closed:
				return False
			self._hooks.append((name, close))
		return True

	@staticmethod
	def _accepts_timeout_kwarg(close: Callable[..., Awaitable[object]]) -> bool:
		try:
			sig = inspect.signature(close)
		except (TypeError, ValueError):
			return False
		param = sig.parameters.get("timeout")
		return param is not None and param.kind in (
			inspect.Parameter.POSITIONAL_OR_KEYWORD,
			inspect.Parameter.KEYWORD_ONLY,
		)

	async def _run_shutdown_hooks(self, deadline: float) -> None:
		with self._lock:
			self._hooks_closed = True
			hooks = list(reversed(self._hooks))
			self._hooks.clear()
		results: list[CleanupHookResult] = []
		for name, close in hooks:
			started = self._clock()
			budget = max(0.05, deadline - self._clock())
			try:
				async with asyncio.timeout(budget + 0.02 if self._accepts_timeout_kwarg(close) else budget):
					if self._accepts_timeout_kwarg(close):
						outcome = close(timeout=budget)
					else:
						outcome = close()
					if inspect.isawaitable(outcome):
						outcome = await outcome
				elapsed = max(0.0, self._clock() - started)
				if isinstance(outcome, CleanupHookResult):
					results.append(outcome)
				elif outcome is False:
					results.append(
						CleanupHookResult(
							name=name,
							status=CleanupStatus.INCOMPLETE,
							elapsed_seconds=elapsed,
							detail="returned False",
						)
					)
				else:
					results.append(
						CleanupHookResult(
							name=name,
							status=CleanupStatus.SUCCEEDED,
							elapsed_seconds=elapsed,
						)
					)
			except TimeoutError:
				elapsed = max(0.0, self._clock() - started)
				log.warning("ChessBeacon runtime: shutdown hook %r exceeded the deadline", name)
				results.append(
					CleanupHookResult(
						name=name,
						status=CleanupStatus.TIMED_OUT,
						elapsed_seconds=elapsed,
						detail="exceeded deadline",
					)
				)
			except Exception as error:
				elapsed = max(0.0, self._clock() - started)
				log.exception("ChessBeacon runtime: shutdown hook %r failed", name)
				results.append(
					CleanupHookResult(
						name=name,
						status=CleanupStatus.FAILED,
						elapsed_seconds=elapsed,
						detail=f"{type(error).__name__}: {error}",
					)
				)
		with self._lock:
			self._hook_results = results

	# -- synchronous execution contexts ---------------------------------

	def blocking_worker(
		self,
		name: str,
		*,
		capacity: int = 16,
		on_close: Callable[[], None] | None = None,
	) -> BlockingWorker:
		"""Create, start and own one synchronous execution context."""
		worker = BlockingWorker(
			name,
			capacity=capacity,
			diagnostic_sink=self._diagnostic_sink,
			on_close=on_close,
		)
		if not self.add_shutdown_hook(name, worker.aclose):
			raise RuntimeClosed(f"the ChessBeacon runtime is shutting down; no worker for {name!r}")
		worker.start()
		with self._lock:
			self._workers.append(worker)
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
		with self._lock:
			self._shutdown_requested = True
		self._drain_deadline = self._clock() + 2.0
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
			was_started = self._started_at is not None or self._phase is RuntimePhase.STARTING
			was_accepting = self._phase.accepts_ordinary_work
			self._shutdown_requested = True
			term_snap = None
			term_listeners: tuple[Callable[[RuntimeReadinessSnapshot], None], ...] = ()
			if self._phase not in (RuntimePhase.TERMINATED, RuntimePhase.FAILED):
				self._phase = RuntimePhase.TERMINATING
				term_snap = self._readiness_snapshot_locked()
				term_listeners = tuple(self._readiness_listeners)
			thread = self._thread
			loop = self._loop
			generation = self._generation
			watched = list(self._slots.values())
			workers = list(self._workers)
			deferred = list(self._deferred_submissions)
			self._deferred_submissions.clear()
			active_workers = tuple(worker.stats() for worker in workers if worker.stats().running)

		if term_snap is not None and term_listeners:
			self._notify_readiness(term_snap, term_listeners)

		# Retire any deferred submissions before they ever run factories.
		for slot, _factory in deferred:
			self._finish_slot(slot, outcome="cancelledBeforeStart", cancelled=True)

		self._drain_deadline = deadline
		self._record_diagnostic(
			DiagnosticKind.RUNTIME_SHUTDOWN_STARTED,
			operation=self._name,
			outcome="started",
			reason_code=f"tasks={len(watched)}",
		)

		if was_started and loop is not None and not loop.is_closed():
			if self._loop_ready.is_set() and loop.is_running():
				self._call_drain(loop)
			elif thread is not None and thread.is_alive():
				# Wait up to the shared deadline for the loop to reach _root_supervisor
				# (which immediately observes _shutdown_requested and starts _begin_drain).
				self._ready_event.wait(timeout=max(0.0, deadline - self._clock()))
				if loop.is_running():
					self._call_drain(loop)
			if thread is not None:
				thread.join(timeout=max(0.0, deadline - self._clock()))

		exited = thread is None or not thread.is_alive()
		with self._lock:
			final_snap = None
			final_listeners: tuple[Callable[[RuntimeReadinessSnapshot], None], ...] = ()
			if self._phase is not RuntimePhase.FAILED:
				self._phase = RuntimePhase.TERMINATED
				final_snap = self._readiness_snapshot_locked()
				final_listeners = tuple(self._readiness_listeners)
			hook_results = tuple(self._hook_results)
			asyncgens_stopped = self._asyncgens_stopped if was_started else True
			default_exec_stopped = self._default_executor_stopped if was_started else True
			drain_exceeded = self._drain_deadline_exceeded or self._finalise_unfinished_tasks > 0
			final_phase = self._phase
			admission_closed = was_accepting or not final_phase.accepts_ordinary_work
		if final_snap is not None and final_listeners:
			self._notify_readiness(final_snap, final_listeners)

		cancelled = sum(1 for slot in watched if slot.state is SubmissionState.CANCELLED)
		failed = sum(1 for slot in watched if slot.state is SubmissionState.FAILED)
		completed = sum(1 for slot in watched if slot.state is SubmissionState.COMPLETED)
		survivors = tuple(
			slot.snapshot(stack=self._stack_of(slot) if slot.task is not None else "not started")
			for slot in watched
			if not slot.state.terminal
		)
		surviving_workers = tuple(
			worker.stats()
			for worker in workers
			if (st := worker.stats()).running or not st.closed
		)
		http_hook = next((h for h in hook_results if h.name == "lichess-http-clients"), None)
		db_hook = next((h for h in hook_results if h.name == "ChessBeacon database"), None)
		db_worker = next((w for w in workers if w.name == "ChessBeacon database"), None)
		http_closed = http_hook.ok if http_hook is not None else None
		db_closed = (
			(db_hook.ok and not db_worker.stats().running and db_worker.closed)
			if db_hook is not None and db_worker is not None
			else None
		)
		remaining_resources: list[str] = []
		if not exited:
			remaining_resources.append("runtime-loop-thread")
		for w in surviving_workers:
			remaining_resources.append(f"worker:{w.name}")
		for h in hook_results:
			if not h.ok:
				remaining_resources.append(f"hook:{h.name}")
		if was_started and not default_exec_stopped:
			remaining_resources.append("default-executor")
		if was_started and not asyncgens_stopped:
			remaining_resources.append("async-generators")

		any_hook_timeout = any(h.status is CleanupStatus.TIMED_OUT for h in hook_results)
		report = RuntimeShutdownReport(
			started=was_started,
			accepting_closed=admission_closed,
			cancelled=cancelled,
			completed=completed,
			failed=failed,
			survivors=survivors,
			deadline_seconds=timeout,
			elapsed_seconds=self._clock() - started_at,
			loop_thread_exited=exited,
			default_executor_shutdown=default_exec_stopped,
			loop_closed=self._loop_closed.is_set() or loop is None,
			application_generation=generation,
			admission_state=final_phase,
			active_at_shutdown=len(watched),
			active_workers=active_workers,
			surviving_workers=surviving_workers,
			asyncgens_shutdown=asyncgens_stopped,
			hook_results=hook_results,
			http_clients_closed=http_closed,
			database_closed=db_closed,
			native_resources_closed=not surviving_workers and all(h.ok for h in hook_results),
			deadline_exceeded=drain_exceeded or not exited or any_hook_timeout,
			remaining_resources=tuple(remaining_resources),
		)
		with self._lock:
			if not report.clean and self._first_incomplete_report is None:
				self._first_incomplete_report = report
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

	def check_recovery(self) -> CleanupRecoveryReport | None:
		"""Observe whether previously incomplete workers/threads have since exited without mutating history."""
		with self._lock:
			initial = self._first_incomplete_report
			workers = list(self._workers)
			thread = self._thread
		if initial is None:
			return None
		exited = thread is None or not thread.is_alive()
		still_surviving = tuple(
			worker.stats()
			for worker in workers
			if (st := worker.stats()).running or not st.closed
		)
		initial_surviving_names = {w.name for w in initial.surviving_workers}
		still_names = {w.name for w in still_surviving}
		recovered = tuple(sorted(initial_surviving_names - still_names))
		remaining: list[str] = []
		if not exited:
			remaining.append("runtime-loop-thread")
		for w in still_surviving:
			remaining.append(f"worker:{w.name}")
		return CleanupRecoveryReport(
			initial_report=initial,
			recovered_workers=recovered,
			still_surviving_workers=still_surviving,
			loop_thread_exited=exited,
			remaining_resources=tuple(remaining),
		)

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
		if self._drain_started:
			return
		self._drain_started = True
		loop = asyncio.get_running_loop()
		self._drain_task = loop.create_task(self._drain(loop), name=f"{self._name}-drain")

	async def _drain(self, loop: asyncio.AbstractEventLoop) -> None:
		deadline = self._drain_deadline or (self._clock() + 2.0)

		def remaining() -> float:
			return max(0.0, deadline - self._clock())

		# Cancel every active/queued/starting slot atomically before awaiting so
		# no queued slot can sneak past drain and start uncancelled.
		with self._lock:
			slots = [slot for slot in self._slots.values() if not slot.state.terminal]
			for slot in slots:
				slot.cancel_requested = True
				if slot.state is not SubmissionState.CANCEL_REQUESTED:
					slot.state = SubmissionState.CANCEL_REQUESTED
		tasks: list[asyncio.Task[object]] = []
		for slot in slots:
			task = slot.task
			if task is not None and not task.done():
				task.cancel()
				tasks.append(task)
		if tasks:
			budget = max(0.01, remaining() * 0.5)
			try:
				_done, pending = await asyncio.wait(tasks, timeout=budget)
			except (RuntimeError, ValueError):
				pending = {task for task in tasks if not task.done()}
			if pending:
				self._drain_deadline_exceeded = True
				log.warning(
					"ChessBeacon runtime: %d task(s) ignored cancellation within %.2fs",
					len(pending),
					budget,
				)

		# Finalize open async generators (e.g. cancelled HTTP stream generators)
		# while shared HTTP clients are still alive to close responses cleanly.
		try:
			async with asyncio.timeout(max(0.02, remaining() * 0.4)):
				await loop.shutdown_asyncgens()
			self._asyncgens_stopped = True
		except (TimeoutError, RuntimeError):
			self._drain_deadline_exceeded = True
			log.warning("ChessBeacon runtime: async generators were not finalised in time")
		except Exception:
			log.exception("ChessBeacon runtime: async generator finalisation failed")

		# Ownership-ordered cleanup: gateway -> HTTP clients -> credentials -> database.
		hook_budget = max(0.05, remaining() * 0.85)
		await self._run_shutdown_hooks(self._clock() + hook_budget)

		try:
			async with asyncio.timeout(max(0.02, remaining())):
				await loop.shutdown_default_executor()
			self._default_executor_stopped = True
		except (TimeoutError, RuntimeError):
			self._drain_deadline_exceeded = True
			log.warning("ChessBeacon runtime: default executor did not stop within the deadline")
		except Exception:
			log.exception("ChessBeacon runtime: default executor shutdown failed")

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
# ---------------------------------------------------------------------------

_RUNTIME = ApplicationRuntime()


def runtime() -> ApplicationRuntime:
	return _RUNTIME


def current_runtime() -> ApplicationRuntime | None:
	"""The started runtime, or None during early import/teardown."""
	return _RUNTIME if _RUNTIME.phase in {RuntimePhase.STARTING, RuntimePhase.RUNNING} else None


def reset_runtime() -> ApplicationRuntime:
	"""Replace the process runtime (tests only)."""
	global _RUNTIME
	previous = _RUNTIME
	_RUNTIME = ApplicationRuntime()
	return previous
