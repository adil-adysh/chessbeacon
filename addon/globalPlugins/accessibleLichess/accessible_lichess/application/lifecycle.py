"""Application-owned background-worker lifecycle and shutdown admission control.

Every ChessBeacon background worker is reserved, started, cancelled and joined
through this module so that:

* the add-on knows how many workers it owns at any moment,
* no ordinary work can start once shutdown admission has closed,
* retry or reconnect schedulers cannot resurrect a retired service, and
* ``terminate()`` can wait for one shared, bounded deadline and then report an
  accurate outcome instead of claiming success while workers are still alive.

The registry is a process-wide singleton (:func:`runtime`). It is deliberately
module-level rather than per-plugin-instance: workers are created from modules
that have no composition root (stream primitives, engine adapters, wx helpers),
and an NVDA add-on reload creates a second ``GlobalPlugin`` in the *same*
process. A per-plugin registry would lose sight of the first plugin's surviving
workers. Instead the singleton keeps every record, tags it with the
``application_generation`` that created it, and
:func:`begin_application_generation` re-opens admission for the new instance
while old-generation workers remain visible and reportable. Nothing is silently
forgotten on reload.

Worker lifecycle::

	REGISTERED -> STARTING -> RUNNING -> TERMINATED
	                              |  \\-> FAILED
	                              \\-> CANCELLATION_REQUESTED -> TERMINATED

Application lifecycle::

	RUNNING -> QUIESCING -> TERMINATING -> TERMINATED

Daemon status is recorded for diagnosis but never used as a substitute for this
lifecycle: a daemon worker still executes Python during interpreter
finalization, and a non-daemon worker blocked in a socket read can keep the host
alive forever. Workers that cannot be bounded must run outside the NVDA process
(see the process-isolation contract in ``docs/architecture.md``).
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from time import monotonic

log = logging.getLogger(__name__)

__all__ = [
	"ApplicationPhase",
	"CancellationToken",
	"DelayedTask",
	"LifecycleClosed",
	"Reservation",
	"ShutdownOutcome",
	"WorkerInfo",
	"WorkerRegistry",
	"WorkerState",
	"abandon",
	"admission_open",
	"begin_application_generation",
	"begin_termination",
	"cancel_all",
	"close_admission",
	"describe_for_log",
	"generation",
	"join_all",
	"launch",
	"mark_terminated",
	"outstanding_count",
	"reserve",
	"reset_runtime",
	"runtime",
	"schedule",
	"snapshot",
	"start",
]


class LifecycleClosed(RuntimeError):
	"""Raised when ordinary background work is requested after admission closed."""


class ApplicationPhase(str, Enum):
	"""Process-wide application lifecycle phase."""

	RUNNING = "running"
	QUIESCING = "quiescing"
	TERMINATING = "terminating"
	TERMINATED = "terminated"

	@property
	def accepts_ordinary_work(self) -> bool:
		return self is ApplicationPhase.RUNNING


class WorkerState(str, Enum):
	"""Lifecycle state of one tracked background worker."""

	REGISTERED = "registered"
	STARTING = "starting"
	RUNNING = "running"
	CANCELLATION_REQUESTED = "cancellationRequested"
	CLEANING_UP = "cleaningUp"
	TERMINATED = "terminated"
	FAILED = "failed"

	@property
	def terminal(self) -> bool:
		return self in _TERMINAL_STATES


_TERMINAL_STATES = frozenset({WorkerState.TERMINATED, WorkerState.FAILED})


class CancellationToken:
	"""One-shot cooperative cancellation signal shared with one worker."""

	__slots__ = ("_event",)

	def __init__(self) -> None:
		self._event = threading.Event()

	def cancel(self) -> None:
		self._event.set()

	@property
	def cancelled(self) -> bool:
		return self._event.is_set()

	def wait(self, timeout: float | None = None) -> bool:
		"""Block until cancellation or ``timeout``; True when cancelled."""
		return self._event.wait(timeout)


@dataclass(frozen=True)
class Reservation:
	"""A registered but not yet started worker.

	Reserving before starting is what makes the shutdown race deterministic: the
	admission check happens under the registry lock, and a shutdown that closes
	admission afterwards still sees the reservation and can cancel it.
	"""

	identity: int
	name: str
	owner: str
	application_generation: int
	token: CancellationToken
	essential: bool


@dataclass(frozen=True)
class WorkerInfo:
	"""Immutable snapshot of one tracked worker, suitable for diagnostics."""

	identity: int
	name: str
	owner: str
	site: str
	state: WorkerState
	daemon: bool
	essential: bool
	application_generation: int
	account_generation: int | None
	activity_generation: int | None
	thread_ident: int | None
	started_at: float | None
	finished_at: float | None
	cancelled_at: float | None
	cancellation_requested: bool
	outcome: str | None
	stack: str | None = None

	@property
	def age_seconds(self) -> float | None:
		if self.started_at is None:
			return None
		return max(0.0, monotonic() - self.started_at)

	def as_fields(self) -> dict[str, object]:
		"""Return flat primitives for one structured log line."""
		return {
			"worker": self.identity,
			"name": self.name,
			"owner": self.owner,
			"site": self.site,
			"state": self.state.value,
			"daemon": self.daemon,
			"essential": self.essential,
			"application_generation": self.application_generation,
			"account_generation": self.account_generation,
			"activity_generation": self.activity_generation,
			"thread_ident": self.thread_ident,
			"cancellation_requested": self.cancellation_requested,
			"outcome": self.outcome,
		}

	def describe(self) -> str:
		age = self.age_seconds
		age_text = "not started" if age is None else f"age {age:.3f}s"
		return (
			f"#{self.identity} {self.name!r} owner={self.owner} site={self.site} "
			f"state={self.state.value} daemon={self.daemon} cancelled={self.cancellation_requested} "
			f"{age_text} outcome={self.outcome or 'none'}"
		)


@dataclass(frozen=True)
class ShutdownOutcome:
	"""Result of one bounded wait for worker termination.

	A timeout is a degraded outcome, never proof of safe termination:
	``all_terminated`` is False whenever any owned worker is still alive.
	"""

	all_terminated: bool
	remaining: tuple[WorkerInfo, ...]
	cleanup_failures: tuple[WorkerInfo, ...]
	admission_closed: bool
	late_registrations: int
	deadline_seconds: float
	elapsed_seconds: float
	application_generation: int
	phase: ApplicationPhase

	@property
	def degraded(self) -> bool:
		"""True when shutdown did not reach full worker termination."""
		return not self.all_terminated

	@property
	def registration_active_after_close(self) -> bool:
		return self.late_registrations > 0

	def summary(self) -> str:
		return (
			f"workers_terminated={self.all_terminated} "
			f"remaining={len(self.remaining)} "
			f"cleanup_failures={len(self.cleanup_failures)} "
			f"late_registrations={self.late_registrations} "
			f"elapsed={self.elapsed_seconds:.3f}s "
			f"budget={self.deadline_seconds:.3f}s "
			f"generation={self.application_generation} "
			f"phase={self.phase.value}"
		)

	def describe_remaining(self) -> str:
		"""Multi-line report including captured stacks for surviving workers."""
		if not self.remaining:
			return ""
		lines = ["ChessBeacon shutdown: workers still outstanding after the deadline:"]
		for info in self.remaining:
			lines.append(f"  {info.describe()}")
			if info.stack:
				lines.extend(f"    {line}" for line in info.stack.splitlines())
		return "\n".join(lines)


class _Record:
	"""Mutable registry entry; never handed to callers."""

	__slots__ = (
		"account_generation",
		"activity_generation",
		"application_generation",
		"cancelled_at",
		"daemon",
		"essential",
		"finished_at",
		"identity",
		"name",
		"outcome",
		"owner",
		"site",
		"started_at",
		"state",
		"thread",
		"token",
	)

	def __init__(
		self,
		*,
		identity: int,
		name: str,
		owner: str,
		site: str,
		daemon: bool,
		essential: bool,
		application_generation: int,
		account_generation: int | None,
		activity_generation: int | None,
	) -> None:
		self.identity = identity
		self.name = name
		self.owner = owner
		self.site = site
		self.daemon = daemon
		self.essential = essential
		self.application_generation = application_generation
		self.account_generation = account_generation
		self.activity_generation = activity_generation
		self.token = CancellationToken()
		self.thread: threading.Thread | None = None
		self.state = WorkerState.REGISTERED
		self.started_at: float | None = None
		self.finished_at: float | None = None
		self.cancelled_at: float | None = None
		self.outcome: str | None = None

	def info(self, *, stack: str | None = None) -> WorkerInfo:
		thread = self.thread
		return WorkerInfo(
			identity=self.identity,
			name=self.name,
			owner=self.owner,
			site=self.site,
			state=self.state,
			daemon=self.daemon,
			essential=self.essential,
			application_generation=self.application_generation,
			account_generation=self.account_generation,
			activity_generation=self.activity_generation,
			thread_ident=thread.ident if thread is not None else None,
			started_at=self.started_at,
			finished_at=self.finished_at,
			cancelled_at=self.cancelled_at,
			cancellation_requested=self.token.cancelled,
			outcome=self.outcome,
			stack=stack,
		)

	def reservation(self) -> Reservation:
		return Reservation(
			identity=self.identity,
			name=self.name,
			owner=self.owner,
			application_generation=self.application_generation,
			token=self.token,
			essential=self.essential,
		)


class DelayedTask:
	"""A scheduled callback that observes cancellation and generation retirement.

	The task shares its :class:`CancellationToken` with the registry record, so
	:meth:`cancel`, a generation change and :func:`cancel_all` all wake the same
	wait.
	"""

	__slots__ = ("_done", "_token")

	def __init__(self, token: CancellationToken) -> None:
		self._token = token
		self._done = threading.Event()

	def cancel(self) -> None:
		self._token.cancel()

	@property
	def cancelled(self) -> bool:
		return self._token.cancelled

	@property
	def finished(self) -> bool:
		return self._done.is_set()

	def wait(self, timeout: float | None = None) -> bool:
		"""Block until the task finished running (or was dropped); True when finished."""
		return self._done.wait(timeout)

	def _mark_done(self) -> None:
		self._done.set()


class WorkerRegistry:
	"""Single owner of every background worker in this process."""

	_HISTORY_LIMIT = 256
	_STACK_FRAME_LIMIT = 24
	_STACK_CHAR_LIMIT = 4000

	def __init__(self, *, clock: Callable[[], float] = monotonic) -> None:
		self._clock = clock
		self._condition = threading.Condition(threading.Lock())
		self._records: dict[int, _Record] = {}
		self._phase = ApplicationPhase.RUNNING
		self._generation = 1
		self._next_identity = 1
		self._admission_closed_at: float | None = None
		self._late_registrations = 0

	# -- phases ---------------------------------------------------------

	@property
	def phase(self) -> ApplicationPhase:
		return self._phase

	@property
	def generation(self) -> int:
		return self._generation

	@property
	def accepts_ordinary_work(self) -> bool:
		return self._phase.accepts_ordinary_work

	def begin_application_generation(self) -> int:
		"""Start a new application generation and re-open ordinary admission."""
		with self._condition:
			self._generation += 1
			self._phase = ApplicationPhase.RUNNING
			self._admission_closed_at = None
			self._late_registrations = 0
			generation = self._generation
			self._prune_locked()
			self._condition.notify_all()
		log.info(
			"ChessBeacon lifecycle: generation=%d application_lifecycle_started admission=open",
			generation,
		)
		return generation

	def close_admission(self, reason: str = "shutdown") -> bool:
		"""Stop admitting ordinary work. Idempotent; returns True on transition."""
		with self._condition:
			if not self._phase.accepts_ordinary_work:
				return False
			self._phase = ApplicationPhase.QUIESCING
			self._admission_closed_at = self._clock()
			active = self._active_locked()
			generation = self._generation
			self._condition.notify_all()
		log.info(
			"ChessBeacon lifecycle: generation=%d worker_admission_closed reason=%s active_workers=%d",
			generation,
			reason,
			len(active),
		)
		return True

	def begin_termination(self) -> bool:
		"""Move from QUIESCING to TERMINATING. Idempotent."""
		with self._condition:
			if self._phase is ApplicationPhase.TERMINATING:
				return False
			if self._phase is ApplicationPhase.TERMINATED:
				return False
			self._phase = ApplicationPhase.TERMINATING
			generation = self._generation
			self._condition.notify_all()
		log.info("ChessBeacon lifecycle: generation=%d application_terminating", generation)
		return True

	def mark_terminated(self) -> bool:
		"""Publish that application termination finished. Idempotent."""
		with self._condition:
			if self._phase is ApplicationPhase.TERMINATED:
				return False
			self._phase = ApplicationPhase.TERMINATED
			generation = self._generation
			self._condition.notify_all()
		log.info("ChessBeacon lifecycle: generation=%d application_terminated", generation)
		return True

	# -- registration ---------------------------------------------------

	def reserve(
		self,
		name: str,
		*,
		owner: str,
		account_generation: int | None = None,
		activity_generation: int | None = None,
		daemon: bool = True,
		essential: bool = False,
	) -> Reservation:
		"""Reserve one worker slot, enforcing shutdown admission.

		``essential=True`` marks work that must still run after admission closes
		(cleanup of resources the terminated services already own). It is the
		only way to create work during QUIESCING/TERMINATING.
		"""
		if not name:
			raise ValueError("worker name is required")
		site = _caller_site()
		with self._condition:
			if not self._phase.accepts_ordinary_work and not essential:
				self._late_registrations += 1
				phase = self._phase
				generation = self._generation
				thread_name = threading.current_thread().name
			else:
				identity = self._next_identity
				self._next_identity += 1
				record = _Record(
					identity=identity,
					name=name,
					owner=owner,
					site=site,
					daemon=daemon,
					essential=essential,
					application_generation=self._generation,
					account_generation=account_generation,
					activity_generation=activity_generation,
				)
				self._records[identity] = record
				self._condition.notify_all()
				return record.reservation()
		log.warning(
			"ChessBeacon lifecycle: worker_registration_rejected name=%s owner=%s site=%s "
			"phase=%s generation=%d thread=%s",
			name,
			owner,
			site,
			phase.value,
			generation,
			thread_name,
		)
		raise LifecycleClosed(
			f"background work {name!r} from {owner} requested while {phase.value}",
		)

	def launch(
		self,
		reservation: Reservation,
		work: Callable[[], None],
		*,
		daemon: bool | None = None,
	) -> threading.Thread:
		"""Start a reserved worker. The registry's admission was already checked."""
		if not callable(work):
			raise TypeError("work must be callable")
		with self._condition:
			record = self._records.get(reservation.identity)
			if record is None or record.state.terminal or record.thread is not None:
				raise LifecycleClosed(f"worker reservation {reservation.identity} is no longer startable")
			thread = threading.Thread(
				target=self._run,
				args=(record, work),
				name=reservation.name,
				daemon=record.daemon if daemon is None else daemon,
			)
			record.thread = thread
			record.daemon = thread.daemon
			record.state = WorkerState.STARTING
			record.started_at = self._clock()
			self._condition.notify_all()
		try:
			thread.start()
		except BaseException:
			with self._condition:
				record.state = WorkerState.FAILED
				record.finished_at = self._clock()
				record.outcome = "startFailed"
				self._condition.notify_all()
			raise
		log.debug(
			"ChessBeacon lifecycle: worker_started name=%s owner=%s generation=%d thread_ident=%s",
			record.name,
			record.owner,
			record.application_generation,
			thread.ident,
		)
		return thread

	def start(
		self,
		work: Callable[[], None],
		*,
		name: str,
		owner: str,
		account_generation: int | None = None,
		activity_generation: int | None = None,
		essential: bool = False,
	) -> threading.Thread:
		"""Reserve and start one worker in a single call."""
		reservation = self.reserve(
			name,
			owner=owner,
			account_generation=account_generation,
			activity_generation=activity_generation,
			essential=essential,
		)
		return self.launch(reservation, work)

	def abandon(self, reservation: Reservation) -> None:
		"""Release a reservation that will never start (failure path)."""
		with self._condition:
			record = self._records.get(reservation.identity)
			if record is None or record.state.terminal:
				return
			if record.thread is not None:
				raise LifecycleClosed("cannot abandon a worker that was already launched")
			record.state = WorkerState.TERMINATED
			record.finished_at = self._clock()
			record.outcome = "abandoned"
			self._prune_locked()
			self._condition.notify_all()

	def schedule(
		self,
		delay: float,
		work: Callable[[], None],
		*,
		name: str,
		owner: str,
		essential: bool = False,
		generation: int | None = None,
	) -> DelayedTask:
		"""Run ``work`` after ``delay`` unless cancelled, retired, or shut down.

		Used instead of ``threading.Timer`` so delayed retries and presentation
		callbacks are cancellable and cannot resurrect a retired service. The
		worker is reserved immediately, so admission control still applies.
		"""
		if delay < 0:
			raise ValueError("delay cannot be negative")
		captured_generation = self._generation if generation is None else generation
		reservation = self.reserve(name, owner=owner, essential=essential)
		task = DelayedTask(reservation.token)

		def run() -> None:
			try:
				if reservation.token.wait(delay):
					return
				if not essential:
					if captured_generation != self._generation or (
						captured_generation != reservation.application_generation
					):
						log.debug(
							"ChessBeacon lifecycle: scheduled_work_dropped name=%s reason=retired",
							name,
						)
						return
					if not self.accepts_ordinary_work:
						log.debug(
							"ChessBeacon lifecycle: scheduled_work_dropped name=%s reason=admissionClosed",
							name,
						)
						return
				work()
			finally:
				task._mark_done()

		self.launch(reservation, run)
		return task

	def _run(self, record: _Record, work: Callable[[], None]) -> None:
		with self._condition:
			if record.state in (WorkerState.REGISTERED, WorkerState.STARTING):
				record.state = (
					WorkerState.CANCELLATION_REQUESTED if record.token.cancelled else WorkerState.RUNNING
				)
			self._condition.notify_all()
		failure: BaseException | None = None
		try:
			work()
		except LifecycleClosed:
			record.outcome = "admissionClosed"
		except BaseException as exc:
			failure = exc
			record.outcome = type(exc).__name__
			log.exception(
				"ChessBeacon lifecycle: worker_failed name=%s owner=%s generation=%d",
				record.name,
				record.owner,
				record.application_generation,
			)
		finally:
			with self._condition:
				record.finished_at = self._clock()
				if failure is None:
					record.outcome = record.outcome or ("cancelled" if record.token.cancelled else "completed")
				record.state = WorkerState.FAILED if failure is not None else WorkerState.TERMINATED
				self._prune_locked()
				self._condition.notify_all()
			log.debug(
				"ChessBeacon lifecycle: worker_terminated name=%s owner=%s outcome=%s generation=%d",
				record.name,
				record.owner,
				record.outcome,
				record.application_generation,
			)

	# -- cancellation and termination ------------------------------------

	def cancel_all(self, *, include_essential: bool = True) -> int:
		"""Cooperatively cancel every active worker; returns how many were signalled."""
		with self._condition:
			targets = [
				record
				for record in self._records.values()
				if not record.state.terminal and (include_essential or not record.essential)
			]
		signalled = 0
		for record in targets:
			record.token.cancel()
			with self._condition:
				record.cancelled_at = self._clock()
				if not record.state.terminal:
					record.state = WorkerState.CANCELLATION_REQUESTED
				self._condition.notify_all()
			signalled += 1
		if signalled:
			log.info("ChessBeacon lifecycle: cancellation_requested workers=%d", signalled)
		return signalled

	def join_all(self, timeout: float, *, context: str = "shutdown") -> ShutdownOutcome:
		"""Wait up to one shared deadline for every tracked worker to terminate.

		The deadline is monotonic and shared: workers are not each given the full
		timeout. Registry locks are never held while joining. The current thread
		is never joined, and if it is itself a tracked worker it is reported as
		remaining so the caller cannot claim a clean shutdown.
		"""
		if timeout < 0:
			raise ValueError("timeout cannot be negative")
		started = self._clock()
		deadline = started + timeout
		current = threading.current_thread()
		while True:
			with self._condition:
				pending: list[threading.Thread] = []
				not_started: list[_Record] = []
				for record in self._records.values():
					thread = record.thread
					if thread is current:
						continue
					if thread is None:
						if not record.state.terminal:
							not_started.append(record)
						continue
					if thread.ident is None:
						if not record.state.terminal:
							not_started.append(record)
						continue
					if thread.is_alive():
						pending.append(thread)
				if not pending and not not_started:
					break
				budget = deadline - self._clock()
				if budget <= 0:
					break
				if not pending:
					# Reserved workers have not reached ``Thread.start()`` yet.
					# Wait for the registry notification instead of polling, and
					# let the shared deadline expire if they never start.
					self._condition.wait(budget)
					continue
			for thread in pending:
				budget = deadline - self._clock()
				if budget <= 0:
					break
				try:
					thread.join(budget)
				except RuntimeError:
					# Reported as "not started" by the next pass.
					continue
		elapsed = self._clock() - started
		with self._condition:
			frames = sys._current_frames()
			remaining_infos = self._remaining_locked(current, frames)
			cleanup_failures = [
				record.info() for record in self._records.values() if record.state is WorkerState.FAILED
			]
			outcome = ShutdownOutcome(
				all_terminated=not remaining_infos,
				remaining=tuple(remaining_infos),
				cleanup_failures=tuple(cleanup_failures),
				admission_closed=self._admission_closed_at is not None,
				late_registrations=self._late_registrations,
				deadline_seconds=timeout,
				elapsed_seconds=elapsed,
				application_generation=self._generation,
				phase=self._phase,
			)
		if outcome.all_terminated:
			log.info("ChessBeacon lifecycle: worker_shutdown_complete context=%s %s", context, outcome.summary())
		else:
			log.warning(
				"ChessBeacon lifecycle: worker_shutdown_deadline_exceeded context=%s %s",
				context,
				outcome.summary(),
			)
			report = outcome.describe_remaining()
			if report:
				log.warning("%s", report)
		return outcome

	def snapshot(self, *, include_stacks: bool = False) -> tuple[WorkerInfo, ...]:
		"""Return immutable worker snapshots, optionally with captured stacks."""
		with self._condition:
			records = list(self._records.values())
			frames = sys._current_frames() if include_stacks else {}
			return tuple(
				record.info(stack=self._stack_for(record.thread, frames) if include_stacks else None)
				for record in records
			)

	def outstanding_count(self) -> int:
		with self._condition:
			return len(self._active_locked())

	def _active_locked(self) -> list[_Record]:
		return [record for record in self._records.values() if not record.state.terminal]

	def _remaining_locked(self, current: threading.Thread, frames) -> list[WorkerInfo]:
		"""Workers still outstanding from the caller's point of view."""
		remaining: list[WorkerInfo] = []
		for record in self._records.values():
			thread = record.thread
			if thread is current:
				if not record.state.terminal:
					remaining.append(record.info(stack="this thread is the worker itself; it cannot self-join"))
				continue
			if thread is None or (thread.ident is None and not record.state.terminal):
				if not record.state.terminal:
					remaining.append(record.info(stack="not started"))
				continue
			if thread.is_alive():
				remaining.append(record.info(stack=self._stack_for(thread, frames)))
		return remaining

	def _stack_for(self, thread: threading.Thread | None, frames) -> str:
		if thread is None or thread.ident is None:
			return "not started"
		frame = frames.get(thread.ident)
		if frame is None:
			return "stack unavailable"
		try:
			lines = traceback.format_stack(frame, limit=self._STACK_FRAME_LIMIT)
		except Exception:  # noqa: BLE001 - diagnostics must never fail shutdown
			return "stack capture failed"
		text = "".join(line.rstrip() for line in lines)
		if len(text) > self._STACK_CHAR_LIMIT:
			text = text[: self._STACK_CHAR_LIMIT] + "\n... truncated"
		return text

	def _prune_locked(self) -> None:
		"""Drop old dead records so long sessions stay bounded."""
		if len(self._records) <= self._HISTORY_LIMIT:
			return
		dead = [
			(record.identity, record)
			for record in self._records.values()
			if record.state.terminal and (record.thread is None or not record.thread.is_alive())
		]
		dead.sort()
		for identity, _record in dead[: len(self._records) - self._HISTORY_LIMIT]:
			self._records.pop(identity, None)


def _caller_site() -> str:
	"""Best-effort creation site for diagnostics and the worker inventory."""
	try:
		frame = sys._getframe(2)
		while frame is not None and frame.f_code.co_filename == __file__:
			frame = frame.f_back
		if frame is None:
			return "unknown"
		return f"{os.path.basename(frame.f_code.co_filename)}:{frame.f_lineno} in {frame.f_code.co_name}"
	except Exception:  # noqa: BLE001 - diagnostics only
		return "unknown"


# ---------------------------------------------------------------------------
# Process-wide runtime
#
# One registry per process, created eagerly (a plain global read on the hot
# paths that gate reconnect/retry loops). ``reset_runtime`` exists for tests and
# for an explicit add-on reload; production code never calls it.
# ---------------------------------------------------------------------------

_RUNTIME = WorkerRegistry()


def runtime() -> WorkerRegistry:
	return _RUNTIME


def reset_runtime() -> WorkerRegistry:
	"""Replace the process registry (tests and explicit reload only)."""
	global _RUNTIME
	previous = _RUNTIME
	_RUNTIME = WorkerRegistry()
	return previous


def generation() -> int:
	return _RUNTIME.generation


def admission_open() -> bool:
	"""True while new ordinary background work may start."""
	return _RUNTIME.accepts_ordinary_work


def begin_application_generation() -> int:
	return _RUNTIME.begin_application_generation()


def close_admission(reason: str = "shutdown") -> bool:
	return _RUNTIME.close_admission(reason)


def begin_termination() -> bool:
	return _RUNTIME.begin_termination()


def mark_terminated() -> bool:
	return _RUNTIME.mark_terminated()


def reserve(
	name: str,
	*,
	owner: str,
	account_generation: int | None = None,
	activity_generation: int | None = None,
	daemon: bool = True,
	essential: bool = False,
) -> Reservation:
	return _RUNTIME.reserve(
		name,
		owner=owner,
		account_generation=account_generation,
		activity_generation=activity_generation,
		daemon=daemon,
		essential=essential,
	)


def launch(reservation: Reservation, work: Callable[[], None], *, daemon: bool | None = None) -> threading.Thread:
	return _RUNTIME.launch(reservation, work, daemon=daemon)


def start(
	work: Callable[[], None],
	*,
	name: str,
	owner: str,
	account_generation: int | None = None,
	activity_generation: int | None = None,
	essential: bool = False,
) -> threading.Thread:
	return _RUNTIME.start(
		work,
		name=name,
		owner=owner,
		account_generation=account_generation,
		activity_generation=activity_generation,
		essential=essential,
	)


def abandon(reservation: Reservation) -> None:
	_RUNTIME.abandon(reservation)


def schedule(
	delay: float,
	work: Callable[[], None],
	*,
	name: str,
	owner: str,
	essential: bool = False,
	generation: int | None = None,
) -> DelayedTask:
	return _RUNTIME.schedule(
		delay,
		work,
		name=name,
		owner=owner,
		essential=essential,
		generation=generation,
	)


def cancel_all(*, include_essential: bool = True) -> int:
	return _RUNTIME.cancel_all(include_essential=include_essential)


def join_all(timeout: float, *, context: str = "shutdown") -> ShutdownOutcome:
	return _RUNTIME.join_all(timeout, context=context)


def snapshot(*, include_stacks: bool = False) -> tuple[WorkerInfo, ...]:
	return _RUNTIME.snapshot(include_stacks=include_stacks)


def outstanding_count() -> int:
	return _RUNTIME.outstanding_count()


def describe_for_log() -> str:
	"""One-line inventory summary used by shutdown diagnostics."""
	infos = _RUNTIME.snapshot()
	if not infos:
		return "no tracked workers"
	active = sum(1 for info in infos if not info.state.terminal)
	failed = sum(1 for info in infos if info.state is WorkerState.FAILED)
	return f"tracked={len(infos)} active={active} failed={failed}"
