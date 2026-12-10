"""Coroutine request scheduler for finite Lichess requests.

``AsyncLichessApiGateway`` coordinates finite requests as one supervisor task on
the application runtime:

    execute() -> priority entry -> worker coroutine -> dispatch cooldown check -> await work() -> future

Key invariants:
* Both admission and dispatch check the shared :class:`RateLimitAuthority`, so
  requests queued before an HTTP 429 response cannot bypass the active 60-second
  Lichess cooldown.
* Every admitted call reaches exactly one terminal outcome (completed, failed,
  cancelled, abandoned, rejected, superseded), releasing background queue
  accounting and deduplication entries exactly once.
* Priority upgrades never duplicate queue accounting.
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from enum import Enum
from time import monotonic
from typing import Any, TypeVar

from ..application.lichess_platform import RequestPriority
from ..application.runtime import ApplicationRuntime, Submission
from .client import LichessRateLimitError
from .gateway import LichessRequestCancelledError, RequestIdentity
from .streaming.rate_limit import RateLimitAuthority

__all__ = ["AsyncLichessApiGateway", "TerminalOutcome"]

_T = TypeVar("_T")
_BACKGROUND_PRIORITY = int(RequestPriority.WARMUP)
_READINESS_YIELDS = 100

log = logging.getLogger(__name__)


class TerminalOutcome(str, Enum):
	"""Terminal resolution outcome for one admitted finite request."""

	COMPLETED = "completed"
	FAILED = "failed"
	CANCELLED = "cancelled"
	ABANDONED = "abandoned"
	REJECTED = "rejected"
	SUPERSEDED = "superseded"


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
	terminated: bool = False
	terminal_outcome: TerminalOutcome | None = None
	background_counted: bool = False
	queued_entry: bool = False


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
		rate_limit_authority: RateLimitAuthority | None = None,
	) -> None:
		if max_concurrent_finite < 1:
			raise ValueError("max_concurrent_finite must be at least 1")
		if queue_limit < 1:
			raise ValueError("queue_limit must be at least 1")
		self._runtime = runtime
		self._clock = clock
		self._authority = rate_limit_authority or RateLimitAuthority(clock=clock)
		self._max_concurrent_finite = max_concurrent_finite
		self._queue_limit = queue_limit
		self._task_name = task_name
		self._lock = threading.Lock()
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
		self._active_operations = 0
		self._queued_entries = 0
		self._abandoned_requests = 0
		self._cancelled_requests = 0

	@property
	def rate_limit_authority(self) -> RateLimitAuthority:
		return self._authority

	# -- lifecycle -------------------------------------------------------

	def start(self) -> None:
		"""Start the scheduler on the runtime loop. Idempotent."""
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

	# -- public surface --------------------------------------------------

	def cooldown_remaining_seconds(self) -> float:
		return self._authority.cooldown_remaining_seconds()

	def record_rate_limit(self, retry_after: str | None) -> float:
		"""Open (or extend) the shared 429 cooldown and return its duration."""
		return self._authority.record_rate_limit(retry_after)

	def metrics(self) -> dict[str, object]:
		base = self._authority.metrics_snapshot()
		with self._lock:
			pending_calls = len(self._live)
			active_ops = self._active_operations
			queued_calls = self._queued_entries
			background_len = self._pending_background
			abandoned = self._abandoned_requests
			cancelled = self._cancelled_requests
		return {
			**base,
			"background_queue_length": background_len,
			"pending_calls": pending_calls,
			"active_network_operations": active_ops,
			"queued_calls": queued_calls,
			"abandoned_requests": abandoned,
			"cancelled_requests": cancelled,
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
		if call is not None and (call.terminated or call.finished or call.aborted or call.waiter_count <= 0):
			call = None
		if call is not None:
			self._authority.record_deduplicated_request()
			call.waiter_count += 1
			if int(priority) < call.priority and not call.started:
				self._upgrade(call, int(priority))
		else:
			with self._lock:
				if self._queued_entries >= self._queue_limit:
					raise LichessRequestCancelledError("The Lichess API gateway queue is full.")
				self._next_seq += 1
				is_background = int(priority) >= _BACKGROUND_PRIORITY
				call = _FiniteCall(
					identity=identity,
					priority=int(priority),
					seq=self._next_seq,
					work=work,
					deduplicable=can_dedupe,
					background=is_background,
					background_counted=is_background,
				)
				call.waiter_count = 1
				call.future = loop.create_future()
				self._live.add(call)
				if is_background:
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
			if call.waiter_count <= 0 and not call.terminated:
				self._abandon(call)

	# -- scheduler -------------------------------------------------------

	async def _supervise(self) -> None:
		"""Own the queue and the worker coroutines for the runtime's lifetime."""
		self._loop = asyncio.get_running_loop()
		# Capacity is enforced deterministically on ``len(self._live)`` so priority
		# upgrades never fail spuriously because of superseded heap tuples.
		self._queue = asyncio.PriorityQueue()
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
			if call.terminated or call.aborted or call.finished or call.started:
				continue
			if (priority, seq) != (call.priority, call.seq):
				# Stale heap entry left behind by a priority upgrade.
				continue
			if call.waiter_count <= 0:
				call.aborted = True
				self._terminate_call(
					call,
					TerminalOutcome.ABANDONED,
					error=LichessRequestCancelledError("The Lichess request was cancelled."),
					started_at=self._clock(),
				)
				continue

			# Authoritative dispatch-time cooldown check: requests queued before a
			# 429 occurred must never dispatch to the network during cooldown.
			remaining = self.cooldown_remaining_seconds()
			if remaining > 0:
				self._terminate_call(
					call,
					TerminalOutcome.REJECTED,
					error=LichessRateLimitError(str(max(1, math.ceil(remaining)))),
					started_at=self._clock(),
				)
				continue

			call.started = True
			with self._lock:
				if call.queued_entry:
					call.queued_entry = False
					self._queued_entries = max(0, self._queued_entries - 1)
				self._dequeue_background_locked(call)
				self._active_operations += 1

			started_at = self._clock()
			self._authority.record_network_request()
			call.task = asyncio.create_task(
				call.work(),
				name=f"{self._task_name}Call-{call.seq}",
			)
			try:
				await asyncio.wait({call.task})
			except asyncio.CancelledError:
				call.task.cancel()
				with self._lock:
					self._active_operations = max(0, self._active_operations - 1)
				self._terminate_call(
					call,
					TerminalOutcome.CANCELLED,
					error=LichessRequestCancelledError("The Lichess API gateway was closed."),
					started_at=started_at,
				)
				raise

			with self._lock:
				self._active_operations = max(0, self._active_operations - 1)

			if call.task.cancelled():
				call.aborted = True
				self._terminate_call(
					call,
					TerminalOutcome.CANCELLED,
					error=LichessRequestCancelledError("The Lichess request was cancelled."),
					started_at=started_at,
				)
				continue
			error = call.task.exception()
			if error is None:
				self._terminate_call(
					call,
					TerminalOutcome.COMPLETED,
					result=call.task.result(),
					started_at=started_at,
				)
				continue
			if not isinstance(error, Exception):
				call.aborted = True
				self._terminate_call(
					call,
					TerminalOutcome.FAILED,
					error=LichessRequestCancelledError("The Lichess request failed."),
					started_at=started_at,
				)
				raise error
			self._authority.record_failed_request()
			if isinstance(error, LichessRateLimitError):
				self.record_rate_limit(error.retry_after)
			self._terminate_call(
				call,
				TerminalOutcome.FAILED,
				error=error,
				started_at=started_at,
			)

	def _enqueue(self, call: _FiniteCall) -> None:
		queue = self._queue
		if queue is None:
			self._terminate_call(
				call,
				TerminalOutcome.REJECTED,
				error=LichessRequestCancelledError("The Lichess API gateway is closed."),
				started_at=self._clock(),
			)
			return
		with self._lock:
			call.queued_entry = True
			self._queued_entries += 1
		queue.put_nowait((call.priority, call.seq, call))

	def _upgrade(self, call: _FiniteCall, priority: int) -> None:
		"""Re-queue a not-yet-started call at a more urgent priority without duplicating accounting."""
		queue = self._queue
		if queue is None or priority >= call.priority or call.terminated:
			return
		with self._lock:
			call.priority = priority
			self._next_seq += 1
			call.seq = self._next_seq
			if call.priority < _BACKGROUND_PRIORITY:
				self._dequeue_background_locked(call)
		queue.put_nowait((call.priority, call.seq, call))

	def _abandon(self, call: _FiniteCall) -> None:
		"""Drop a call that no waiter wants any more."""
		if call.terminated or call.finished:
			return
		if call.started:
			task = call.task
			if task is not None and not task.done():
				task.cancel()
			return
		call.aborted = True
		self._terminate_call(
			call,
			TerminalOutcome.ABANDONED,
			error=LichessRequestCancelledError("The Lichess request was cancelled."),
			started_at=None,
		)

	def _terminate_call(
		self,
		call: _FiniteCall,
		outcome: TerminalOutcome,
		*,
		result: object = None,
		error: Exception | None = None,
		started_at: float | None = None,
	) -> None:
		"""Centralized terminal accounting: every admitted call resolves here exactly once."""
		with self._lock:
			if call.terminated:
				return
			call.terminated = True
			call.finished = True
			call.terminal_outcome = outcome
			if call.queued_entry:
				call.queued_entry = False
				self._queued_entries = max(0, self._queued_entries - 1)
			self._dequeue_background_locked(call)
			self._live.discard(call)
			if call.deduplicable and self._in_flight_by_key.get(call.identity) is call:
				self._in_flight_by_key.pop(call.identity, None)
			if outcome is TerminalOutcome.ABANDONED:
				self._abandoned_requests += 1
			elif outcome is TerminalOutcome.CANCELLED:
				self._cancelled_requests += 1
		if started_at is not None:
			self._authority.record_duration_ms(max(0.0, (self._clock() - started_at) * 1000.0))
		future = call.future
		if future is None or future.done():
			return
		if call.waiter_count <= 0:
			future.cancel()
		elif error is not None:
			future.set_exception(error)
		else:
			future.set_result(result)

	def _dequeue_background_locked(self, call: _FiniteCall) -> None:
		if call.background_counted:
			call.background_counted = False
			call.background = False
			self._pending_background = max(0, self._pending_background - 1)

	def _fail_live(self, error: Exception) -> None:
		with self._lock:
			live = tuple(self._live)
		for call in live:
			if call.terminated:
				continue
			task = call.task
			if task is not None and not task.done():
				task.cancel()
			self._terminate_call(
				call,
				TerminalOutcome.CANCELLED,
				error=error,
				started_at=self._clock(),
			)

	def _cancel_all(self) -> None:
		self._closed = True
		self._fail_live(LichessRequestCancelledError("The Lichess API gateway was closed."))
		for worker in self._workers:
			worker.cancel()
