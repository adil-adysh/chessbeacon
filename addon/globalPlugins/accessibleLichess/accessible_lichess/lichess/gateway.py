"""Centralized Lichess API gateway with priority scheduling, deduplication, and 429 coordination."""

from __future__ import annotations

import heapq
import math
import threading
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from typing import TypeVar

from ..application.lichess_platform import RequestPriority
from .client import (
	AuthenticatedLichessClient,
	LichessAPIError,
	LichessClient,
	LichessConnectionError,
	LichessHTTPError,
	LichessRateLimitError,
	LichessTimeoutError,
)
from .streaming.rate_limit import RateLimitAuthority
from .transport import RequestTransport, urllib_request_transport

_T = TypeVar("_T")


class LichessRequestCancelledError(LichessAPIError):
	"""Raised when an individual request caller or the gateway cancels a call."""


@dataclass(frozen=True)
class RequestIdentity:
	"""Sanitized identity for request deduplication and diagnostics (never holds secrets)."""

	method: str
	endpoint: str
	params: tuple[tuple[str, str], ...] = ()
	accept: str = "application/json"
	account_partition: str = "public"
	auth_partition: str = "public"
	semantics: str = "read"

	def __post_init__(self) -> None:
		object.__setattr__(self, "method", self.method.upper())
		object.__setattr__(self, "params", tuple(sorted((str(k), str(v)) for k, v in self.params)))


@dataclass
class _Waiter:
	done: threading.Event
	cancel_event: threading.Event | None
	cancelled: bool = False


class _InFlightCall:
	def __init__(
		self,
		identity: RequestIdentity,
		priority: RequestPriority,
		seq: int,
		work: Callable[[threading.Event], object],
		deduplicable: bool,
	) -> None:
		self.identity = identity
		self.priority = int(priority)
		self.seq = seq
		self.work = work
		self.deduplicable = deduplicable
		self.worker_cancel = threading.Event()
		self.started = False
		self.finished = False
		self.aborted = False
		self.result: object = None
		self.error: Exception | None = None
		self.waiters: list[_Waiter] = []

	def all_waiters_cancelled(self) -> bool:
		return all(
			w.cancelled or (w.cancel_event is not None and w.cancel_event.is_set())
			for w in self.waiters
		)


class LichessApiGateway:
	"""Single-flight, priority-scheduled coordinator for finite Lichess HTTP requests."""

	def __init__(
		self,
		*,
		transport: RequestTransport | None = None,
		stream_transport: RequestTransport | None = None,
		clock: Callable[[], float] = monotonic,
		timeout: float = 10.0,
		max_concurrent_finite: int = 1,
		rate_limit_authority: RateLimitAuthority | None = None,
		lazy_workers: bool = False,
	) -> None:
		if max_concurrent_finite < 1:
			raise ValueError("max_concurrent_finite must be at least 1")
		self._transport = transport or urllib_request_transport
		self._stream_transport = stream_transport
		self._clock = clock
		self._timeout = timeout
		self._max_concurrent_finite = max_concurrent_finite
		self._authority = rate_limit_authority or RateLimitAuthority(clock=clock)
		self._lazy_workers = lazy_workers
		self._lock = threading.Condition()
		self._queue: list[tuple[int, int, _InFlightCall]] = []
		self._in_flight_by_key: dict[RequestIdentity, _InFlightCall] = {}
		self._active_calls = 0
		self._next_seq = 0
		self._closed = False
		self._public_client = LichessClient(
			transport=lambda url, timeout, headers: self._transport(url, timeout, headers, "GET", None),
			timeout=timeout,
		)

		self._workers: list[threading.Thread] = []
		if not lazy_workers:
			self._ensure_workers_locked()

	def _ensure_workers_locked(self) -> None:
		if self._workers or self._closed:
			return
		for index in range(self._max_concurrent_finite):
			worker = threading.Thread(
				target=self._scheduler_loop,
				name=f"ChessBeaconApiGateway-{index}",
				daemon=True,
			)
			worker.start()
			self._workers.append(worker)

	@property
	def rate_limit_authority(self) -> RateLimitAuthority:
		return self._authority

	@property
	def public_client(self) -> LichessClient:
		return self._public_client

	@property
	def transport(self) -> RequestTransport:
		return self._transport

	@property
	def stream_transport(self) -> RequestTransport | None:
		return self._stream_transport

	def make_authenticated_client(self, token: str, *, timeout: float | None = None) -> AuthenticatedLichessClient:
		"""Create an authenticated client sharing this gateway's transport and clock."""
		return AuthenticatedLichessClient(
			token,
			transport=self._transport,
			timeout=self._timeout if timeout is None else timeout,
			clock=self._clock,
		)

	def cooldown_remaining_seconds(self) -> float:
		return self._authority.cooldown_remaining_seconds()

	def record_rate_limit(self, retry_after: str | None) -> float:
		return self._authority.record_rate_limit(retry_after)

	def execute(
		self,
		identity: RequestIdentity,
		work: Callable[[], _T] | Callable[[threading.Event], _T],
		*,
		priority: RequestPriority = RequestPriority.FOREGROUND,
		deduplicable: bool | None = None,
		cancel_event: threading.Event | None = None,
		supports_cancel_arg: bool = False,
	) -> _T:
		"""Execute one finite Lichess request via priority scheduling and optional deduplication."""
		can_dedupe = (identity.method == "GET" and identity.semantics == "read") if deduplicable is None else bool(deduplicable)
		if cancel_event is not None and cancel_event.is_set():
			raise LichessRequestCancelledError("The Lichess request was cancelled.")

		wrapped_work: Callable[[threading.Event], object]
		if supports_cancel_arg:
			wrapped_work = work  # type: ignore[assignment]
		else:
			wrapped_work = lambda _cancel: work()  # type: ignore[call-arg, misc]

		waiter = _Waiter(done=threading.Event(), cancel_event=cancel_event)
		with self._lock:
			if self._closed:
				raise LichessRequestCancelledError("The Lichess API gateway is closed.")
			remaining = self._authority.cooldown_remaining_seconds()
			if remaining > 0:
				raise LichessRateLimitError(str(max(1, math.ceil(remaining))))
			self._ensure_workers_locked()

			call: _InFlightCall | None = self._in_flight_by_key.get(identity) if can_dedupe else None
			if call is not None and not call.finished and not call.aborted:
				self._authority.record_deduplicated_request()
				call.waiters.append(waiter)
				if int(priority) < call.priority and not call.started:
					call.priority = int(priority)
					self._next_seq += 1
					call.seq = self._next_seq
					heapq.heappush(self._queue, (call.priority, call.seq, call))
					self._lock.notify_all()
			else:
				self._next_seq += 1
				call = _InFlightCall(
					identity=identity,
					priority=priority,
					seq=self._next_seq,
					work=wrapped_work,
					deduplicable=can_dedupe,
				)
				call.waiters.append(waiter)
				if can_dedupe:
					self._in_flight_by_key[identity] = call
				heapq.heappush(self._queue, (call.priority, call.seq, call))
				self._lock.notify_all()

		while not waiter.done.wait(timeout=0.05):
			if cancel_event is not None and cancel_event.is_set():
				with self._lock:
					waiter.cancelled = True
					if call.all_waiters_cancelled():
						call.aborted = True
						call.worker_cancel.set()
						if call.deduplicable and self._in_flight_by_key.get(call.identity) is call:
							self._in_flight_by_key.pop(call.identity, None)
				raise LichessRequestCancelledError("The Lichess request was cancelled.")

		with self._lock:
			if waiter.cancelled or (cancel_event is not None and cancel_event.is_set()):
				raise LichessRequestCancelledError("The Lichess request was cancelled.")
			if call.error is not None:
				raise call.error
			return call.result  # type: ignore[return-value]

	def metrics(self) -> dict[str, object]:
		base = self._authority.metrics_snapshot()
		with self._lock:
			background_count = sum(
				1
				for _prio, _seq, call in self._queue
				if not call.started and not call.aborted and call.priority >= int(RequestPriority.WARMUP)
			)
		return {
			**base,
			"background_queue_length": background_count,
		}

	def close(self, *, timeout: float = 1.0) -> None:
		with self._lock:
			if self._closed:
				return
			self._closed = True
			while self._queue:
				_prio, _seq, call = heapq.heappop(self._queue)
				call.aborted = True
				call.worker_cancel.set()
				call.error = LichessRequestCancelledError("The Lichess API gateway was closed.")
				call.finished = True
				for waiter in call.waiters:
					waiter.done.set()
			for call in tuple(self._in_flight_by_key.values()):
				call.worker_cancel.set()
			self._in_flight_by_key.clear()
			self._lock.notify_all()
			workers = list(self._workers)
		deadline = monotonic() + max(0.0, timeout)
		for worker in workers:
			worker.join(timeout=max(0.0, deadline - monotonic()))

	def _scheduler_loop(self) -> None:
		while True:
			call: _InFlightCall | None = None
			with self._lock:
				while not self._closed:
					if self._queue:
						prio, seq, candidate = heapq.heappop(self._queue)
						if candidate.started or candidate.aborted or candidate.finished:
							continue
						if candidate.priority != prio or candidate.seq != seq:
							# Stale heap entry after priority upgrade.
							continue
						if candidate.all_waiters_cancelled():
							candidate.aborted = True
							candidate.finished = True
							if candidate.deduplicable and self._in_flight_by_key.get(candidate.identity) is candidate:
								self._in_flight_by_key.pop(candidate.identity, None)
							for waiter in candidate.waiters:
								waiter.cancelled = True
								waiter.done.set()
							continue
						candidate.started = True
						self._active_calls += 1
						call = candidate
						break
					self._lock.wait(timeout=0.5)
				if self._closed and call is None:
					return

			assert call is not None
			self._run_call(call)

	def _run_call(self, call: _InFlightCall) -> None:
		started_at = self._clock()
		result: object = None
		error: Exception | None = None
		try:
			remaining = self.cooldown_remaining_seconds()
			if remaining > 0:
				raise LichessRateLimitError(str(max(1, math.ceil(remaining))))
			self._authority.record_network_request()
			result = call.work(call.worker_cancel)
		except LichessRateLimitError as exc:
			error = exc
			self.record_rate_limit(exc.retry_after)
			self._authority.record_failed_request()
		except (LichessAPIError, LichessConnectionError, LichessHTTPError, LichessTimeoutError, OSError, TimeoutError, ValueError) as exc:
			error = exc
			self._authority.record_failed_request()
		except Exception as exc:  # noqa: BLE001 - forward any worker failure to waiters and release scheduler slot
			error = exc
			self._authority.record_failed_request()
		finally:
			duration_ms = max(0.0, (self._clock() - started_at) * 1000.0)
			self._authority.record_duration_ms(duration_ms)
			with self._lock:
				self._active_calls = max(0, self._active_calls - 1)
				call.result = result
				call.error = error
				call.finished = True
				if call.deduplicable and self._in_flight_by_key.get(call.identity) is call:
					self._in_flight_by_key.pop(call.identity, None)
				for waiter in call.waiters:
					waiter.done.set()
				self._lock.notify_all()
