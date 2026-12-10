"""Coroutine request scheduler for finite Lichess requests.

``LichessApiGateway`` coordinates finite requests with a worker thread, a
condition variable and per-waiter events. This module keeps the same observable
behaviour — single-flight reads, priority order, one coordinated 429 cooldown
and the same metrics — but the scheduler is one supervisor task on the
application runtime:

    execute() -> priority entry -> worker coroutine -> await work() -> future

Everything below runs on the runtime loop, so there is no worker thread, no
blocking hand-off, and cancelling the caller's task is the only coordination
needed. Only ``close()``, ``metrics()`` and ``cooldown_remaining_seconds()`` are
callable from other threads; they read plain counters and never touch an asyncio
object except through ``loop.call_soon_threadsafe``.

A 429 still fails the current request fast (``LichessRateLimitError``) and opens
the cooldown, exactly as the thread gateway does: callers keep their cache-first
behaviour instead of being parked for seconds inside a request. Deliberate retry
delays stay with the callers that own them (``AsyncStreamRunner``), where they
are cancellation-aware.

The gateway schedules work; it does not own HTTP clients. A caller passes the
coroutine that performs the request, so public and authenticated traffic keep
their existing client ownership and credential partitioning.

The thread gateway remains the no-runtime fallback until every call site is a
coroutine; the composition root chooses between them, never the UI.
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, TypeVar

from ..application.lichess_platform import RequestPriority
from ..application.runtime import ApplicationRuntime, Submission
from .client import LichessRateLimitError
from .gateway import LichessRequestCancelledError, RequestIdentity
from .streaming.rate_limit import rate_limit_cooldown

__all__ = ["AsyncLichessApiGateway"]

_T = TypeVar("_T")
_BACKGROUND_PRIORITY = int(RequestPriority.WARMUP)
_READINESS_YIELDS = 100

log = logging.getLogger(__name__)


@dataclass(eq=False)
class _FiniteCall:
	"""One scheduled finite request, shared by every waiter that deduplicated onto it."""

	identity: RequestIdentity
	priority: int
	seq: int
	work: Callable[[], Coroutine[Any, Any, object]]
	deduplicable: bool
	background: bool
	waiter_count: int = 0
	future: asyncio.Future[object] | None = field(default=None, repr=False)
	task: asyncio.Task[object] | None = field(default=None, repr=False)
	started: bool = False
	finished: bool = False
	aborted: bool = False


class AsyncLichessApiGateway:
	"""Priority-scheduled, single-flight coroutine gateway for finite Lichess requests."""

	def __init__(
		self,
		runtime: ApplicationRuntime,
		*,
		clock: Callable[[], float] = monotonic,
		max_concurrent_finite: int = 1,
		queue_limit: int = 64,
		task_name: str = "ChessBeaconAsyncGateway",
	) -> None:
		if max_concurrent_finite < 1:
			raise ValueError("max_concurrent_finite must be at least 1")
		if queue_limit < 1:
			raise ValueError("queue_limit must be at least 1")
		self._runtime = runtime
		self._clock = clock
		self._max_concurrent_finite = max_concurrent_finite
		self._queue_limit = queue_limit
		self._task_name = task_name
		self._lock = threading.Lock()
		self._cooldown_until: float | None = None
		self._closed = False
		self._loop: asyncio.AbstractEventLoop | None = None
		self._queue: asyncio.PriorityQueue[tuple[int, int, _FiniteCall]] | None = None
		self._submission: Submission | None = None
		self._stopped: asyncio.Future[None] | None = None
		self._workers: list[asyncio.Task[None]] = []
		self._live: set[_FiniteCall] = set()
		self._in_flight_by_key: dict[RequestIdentity, _FiniteCall] = {}
		self._next_seq = 0
		self._pending_background = 0

		# Sanitized metrics, matching ``LichessApiGateway.metrics()``.
		self._network_requests = 0
		self._deduplicated_requests = 0
		self._rate_limit_events = 0
		self._failed_requests = 0
		self._last_request_duration_ms: float | None = None

	# -- lifecycle -------------------------------------------------------

	def start(self) -> None:
		"""Start the scheduler on the runtime loop. Idempotent.

		Raises ``RuntimeClosed`` when the runtime refuses new work, which happens
		only when the application is already shutting down.
		"""
		if self._closed or self._submission is not None:
			return
		self._submission = self._runtime.submit(
			self._supervise,
			name=self._task_name,
			owner="lichess.async_gateway",
		)

	def close(self) -> None:
		"""Stop accepting work and cancel everything queued; safe from any thread."""
		self._closed = True
		loop = self._loop
		submission = self._submission
		if loop is not None and not loop.is_closed():
			try:
				loop.call_soon_threadsafe(self._cancel_all)
			except RuntimeError:
				pass
		if submission is not None:
			submission.cancel()

	async def aclose(self) -> None:
		"""Async shutdown hook: cancel the scheduler and wait for its workers."""
		self._closed = True
		self._cancel_all()
		stopped = self._stopped
		if stopped is not None and not stopped.done():
			try:
				await asyncio.wait_for(asyncio.shield(stopped), timeout=0.5)
			except (TimeoutError, asyncio.CancelledError):
				log.warning("Async gateway workers did not stop within the shutdown budget")

	# -- public surface (parity with LichessApiGateway) -------------------

	def cooldown_remaining_seconds(self) -> float:
		with self._lock:
			return self._cooldown_remaining_locked()

	def record_rate_limit(self, retry_after: str | None) -> float:
		"""Open (or extend) the shared 429 cooldown and return its duration."""
		delay = rate_limit_cooldown(retry_after, floor=1.0)
		with self._lock:
			until = self._clock() + delay
			if self._cooldown_until is None or until > self._cooldown_until:
				self._cooldown_until = until
			self._rate_limit_events += 1
		return delay

	def metrics(self) -> dict[str, object]:
		with self._lock:
			return {
				"network_requests": self._network_requests,
				"deduplicated_requests": self._deduplicated_requests,
				"rate_limit_events": self._rate_limit_events,
				"failed_requests": self._failed_requests,
				"background_queue_length": self._pending_background,
				"last_request_duration_ms": self._last_request_duration_ms,
				"cooldown_remaining_seconds": self._cooldown_remaining_locked(),
				"pending_calls": len(self._live),
			}

	async def execute(
		self,
		identity: RequestIdentity,
		work: Callable[[], Coroutine[Any, Any, _T]],
		*,
		priority: RequestPriority = RequestPriority.FOREGROUND,
		deduplicable: bool | None = None,
	) -> _T:
		"""Run one finite request through the scheduler and await its shared result."""
		loop = asyncio.get_running_loop()
		if self._closed:
			raise LichessRequestCancelledError("The Lichess API gateway is not running.")
		if self._queue is None:
			# ``start()`` submits the supervisor; if the caller runs before the loop
			# has reached it, yield until the scheduler exists instead of dropping
			# the request. The loop is bounded so a gateway that was never started
			# fails instead of waiting forever.
			for _ in range(_READINESS_YIELDS):
				if self._queue is not None or self._closed:
					break
				await asyncio.sleep(0)
		queue = self._queue
		if self._closed or queue is None or loop is not self._loop:
			raise LichessRequestCancelledError("The Lichess API gateway is not running.")
		remaining = self.cooldown_remaining_seconds()
		if remaining > 0:
			raise LichessRateLimitError(str(max(1, math.ceil(remaining))))
		can_dedupe = (
			(identity.method == "GET" and identity.semantics == "read")
			if deduplicable is None
			else bool(deduplicable)
		)
		call = self._in_flight_by_key.get(identity) if can_dedupe else None
		if call is not None and (call.finished or call.aborted or call.waiter_count <= 0):
			call = None
		if call is not None:
			self._deduplicated_requests += 1
			call.waiter_count += 1
			if int(priority) < call.priority and not call.started:
				self._upgrade(call, int(priority))
		else:
			self._next_seq += 1
			call = _FiniteCall(
				identity=identity,
				priority=int(priority),
				seq=self._next_seq,
				work=work,
				deduplicable=can_dedupe,
				background=int(priority) >= _BACKGROUND_PRIORITY,
			)
			call.waiter_count = 1
			call.future = loop.create_future()
			self._live.add(call)
			if call.background:
				self._pending_background += 1
			if can_dedupe:
				self._in_flight_by_key[identity] = call
			self._enqueue(call)
		future = call.future
		assert future is not None
		try:
			return await asyncio.shield(future)  # type: ignore[return-value]
		finally:
			call.waiter_count -= 1
			if call.waiter_count <= 0 and not call.finished:
				self._abandon(call)

	# -- scheduler -------------------------------------------------------

	async def _supervise(self) -> None:
		"""Own the queue and the worker coroutines for the runtime's lifetime."""
		self._loop = asyncio.get_running_loop()
		self._queue = asyncio.PriorityQueue(maxsize=self._queue_limit)
		self._stopped = self._loop.create_future()
		try:
			async with asyncio.TaskGroup() as group:
				self._workers = [
					group.create_task(
						self._worker(),
						name=f"{self._task_name}Worker-{index}",
					)
					for index in range(self._max_concurrent_finite)
				]
		except Exception:
			log.exception("ChessBeacon async gateway scheduler failed")
		finally:
			self._fail_live(LichessRequestCancelledError("The Lichess API gateway stopped."))
			self._workers = []
			self._queue = None
			stopped = self._stopped
			self._stopped = None
			self._loop = None
			if stopped is not None and not stopped.done():
				stopped.set_result(None)

	async def _worker(self) -> None:
		queue = self._queue
		assert queue is not None
		while True:
			priority, seq, call = await queue.get()
			if call.aborted or call.finished or call.started:
				continue
			if (priority, seq) != (call.priority, call.seq):
				# Stale heap entry left behind by a priority upgrade.
				continue
			if call.waiter_count <= 0:
				call.aborted = True
				self._forget(call)
				continue
			call.started = True
			self._dequeue_background(call)
			started_at = self._clock()
			self._network_requests += 1
			call.task = asyncio.create_task(
				call.work(),
				name=f"{self._task_name}Call-{call.seq}",
			)
			# ``asyncio.wait`` never propagates the inner task's failure, and a
			# cancellation here is unambiguously the *worker* being cancelled, so
			# the scheduler can never swallow its own cancellation by mistake.
			try:
				await asyncio.wait({call.task})
			except asyncio.CancelledError:
				call.task.cancel()
				self._resolve(
					call,
					error=LichessRequestCancelledError("The Lichess API gateway was closed."),
					started_at=started_at,
				)
				raise
			if call.task.cancelled():
				# Every waiter stopped caring, so the work itself was cancelled.
				call.aborted = True
				self._resolve(
					call,
					error=LichessRequestCancelledError("The Lichess request was cancelled."),
					started_at=started_at,
				)
				continue
			error = call.task.exception()
			if error is None:
				self._resolve(call, result=call.task.result(), started_at=started_at)
				continue
			if not isinstance(error, Exception):
				# KeyboardInterrupt-level failures must not be hidden in a Future.
				call.aborted = True
				self._resolve(
					call,
					error=LichessRequestCancelledError("The Lichess request failed."),
					started_at=started_at,
				)
				raise error
			self._failed_requests += 1
			if isinstance(error, LichessRateLimitError):
				self.record_rate_limit(error.retry_after)
			self._resolve(call, error=error, started_at=started_at)

	def _enqueue(self, call: _FiniteCall) -> None:
		queue = self._queue
		if queue is None:
			self._resolve(
				call,
				error=LichessRequestCancelledError("The Lichess API gateway is closed."),
				started_at=self._clock(),
			)
			return
		try:
			queue.put_nowait((call.priority, call.seq, call))
		except asyncio.QueueFull:
			# The bounded queue is the admission limit: refuse rather than grow
			# without bound or park the caller.
			self._resolve(
				call,
				error=LichessRequestCancelledError("The Lichess API gateway queue is full."),
				started_at=self._clock(),
			)

	def _upgrade(self, call: _FiniteCall, priority: int) -> None:
		"""Re-queue a not-yet-started call at a more urgent priority."""
		queue = self._queue
		if queue is None or priority >= call.priority:
			return
		previous_priority, previous_seq = call.priority, call.seq
		call.priority = priority
		self._next_seq += 1
		call.seq = self._next_seq
		try:
			queue.put_nowait((call.priority, call.seq, call))
		except asyncio.QueueFull:
			call.priority, call.seq = previous_priority, previous_seq
			return
		if call.priority < _BACKGROUND_PRIORITY:
			self._dequeue_background(call)

	def _abandon(self, call: _FiniteCall) -> None:
		"""Drop a call that no waiter wants any more."""
		if call.finished:
			return
		if call.started:
			task = call.task
			if task is not None and not task.done():
				task.cancel()
			return
		call.aborted = True
		self._forget(call)

	def _resolve(
		self,
		call: _FiniteCall,
		*,
		result: object = None,
		error: Exception | None = None,
		started_at: float,
	) -> None:
		call.finished = True
		self._last_request_duration_ms = max(0.0, (self._clock() - started_at) * 1000.0)
		self._dequeue_background(call)
		self._forget(call)
		future = call.future
		if future is None or future.done():
			return
		if call.waiter_count <= 0:
			future.cancel()
		elif error is not None:
			future.set_exception(error)
		else:
			future.set_result(result)

	def _forget(self, call: _FiniteCall) -> None:
		self._live.discard(call)
		if call.deduplicable and self._in_flight_by_key.get(call.identity) is call:
			self._in_flight_by_key.pop(call.identity, None)

	def _dequeue_background(self, call: _FiniteCall) -> None:
		if call.background:
			call.background = False
			self._pending_background = max(0, self._pending_background - 1)

	def _fail_live(self, error: Exception) -> None:
		for call in tuple(self._live):
			if call.finished:
				continue
			task = call.task
			if task is not None and not task.done():
				task.cancel()
			self._resolve(call, error=error, started_at=self._clock())

	def _cancel_all(self) -> None:
		self._closed = True
		self._fail_live(LichessRequestCancelledError("The Lichess API gateway was closed."))
		for worker in self._workers:
			worker.cancel()

	def _cooldown_remaining_locked(self) -> float:
		if self._cooldown_until is None:
			return 0.0
		remaining = self._cooldown_until - self._clock()
		if remaining <= 0:
			self._cooldown_until = None
			return 0.0
		return remaining
