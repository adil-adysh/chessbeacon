"""Owned synchronous execution contexts for genuinely blocking native work.

Almost all of ChessBeacon runs as coroutines on the application runtime loop. A
few operations cannot: redb transactions, Windows Credential Manager calls and
the small native helpers around them. They must not run on NVDA's UI thread,
because a slow write would freeze the screen reader, and they must not run on
the event loop either, because one blocking call stalls every other coroutine.

:class:`BlockingWorker` gives each such domain **one** owned operating-system
thread with:

* a bounded admission window (``capacity`` calls in flight), so a burst of
  refreshes cannot queue unbounded native work behind a slow transaction;
* serialized execution, so native state is never entered by two threads;
* cancellation that prevents *queued* work from starting, without pretending a
  native call already running can be interrupted;
* a deterministic close: admission stops, queued work drains, the thread
  answers on the loop when it has exited, and the caller learns whether it did.

Callers stay coroutines: they ``await worker.run(...)`` and the result is
delivered back to the loop thread. This replaces ``asyncio.to_thread`` for these
domains, so no dependency's thread-pool defaults, no per-repository executor
and no unbounded default-executor pool are involved.

Domains are named so diagnostics and shutdown reports identify the context
rather than a thread number. :class:`BlockingContexts` is the bundle the
composition root passes down: ``database`` for the persistent store and
``credentials`` for the credential guard. Either may be ``None``, in which case
callers fall back to the loop's default executor; only a composition without an
application runtime does that.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from .diagnostics import DiagnosticEvent, DiagnosticKind, record_diagnostic

log = logging.getLogger(__name__)

__all__ = [
	"BlockingContexts",
	"BlockingWorker",
	"BlockingWorkerPort",
	"WorkerClosed",
	"WorkerStats",
	"run_blocking",
]


class WorkerClosed(RuntimeError):
	"""Raised when work is submitted to a blocking worker that is stopping."""


class BlockingWorkerPort(Protocol):
	"""The part of :class:`BlockingWorker` its users depend on."""

	@property
	def name(self) -> str: ...

	async def run(self, function: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any: ...


@dataclass(frozen=True)
class WorkerStats:
	"""Privacy-free counters for diagnostics, shutdown reports and tests."""

	name: str
	running: bool
	closed: bool
	inflight: int
	submitted: int
	completed: int
	failed: int
	skipped: int
	dropped: int
	capacity: int = 0
	queued: int = 0
	active: int = 0
	reserved: int = 0


@dataclass(eq=False)
class _WorkItem:
	"""One accepted call and the future that must receive its outcome."""

	function: Callable[..., Any]
	args: tuple[Any, ...]
	kwargs: dict[str, Any]
	future: asyncio.Future[Any]
	loop: asyncio.AbstractEventLoop
	label: str
	skip_if_cancelled: bool
	started: bool = False
	retired: bool = False


@dataclass(eq=False)
class _AdmissionWaiter:
	"""One coroutine waiting for physical capacity on the worker."""

	loop: asyncio.AbstractEventLoop
	future: asyncio.Future[None]
	granted: bool = False
	consumed: bool = False


class BlockingWorker:
	"""One owned thread that serializes bounded synchronous work for coroutines."""

	def __init__(
		self,
		name: str,
		*,
		capacity: int = 16,
		diagnostic_sink: Any = None,
		on_close: Callable[[], None] | None = None,
	) -> None:
		if not name:
			raise ValueError("blocking worker name is required")
		if capacity < 1:
			raise ValueError("blocking worker capacity must be positive")
		self._name = name
		self._capacity = capacity
		self._sink = diagnostic_sink
		self._on_close = on_close
		self._lock = threading.Lock()
		self._item_cv = threading.Condition(self._lock)
		self._items: collections.deque[_WorkItem] = collections.deque()
		self._active_item: _WorkItem | None = None
		self._reserved_slots = 0
		self._admission_waiters: collections.deque[_AdmissionWaiter] = collections.deque()
		self._thread: threading.Thread | None = None
		self._closing = False
		self._stop_requested = False
		self._closed = False
		self._on_close_ran = False
		self._close_error: BaseException | None = None
		self._inflight = 0
		self._submitted = 0
		self._completed = 0
		self._failed = 0
		self._skipped = 0
		self._dropped = 0
		# Persistent completion primitive established before start/stop so a fast
		# worker exit can never race with ``aclose()``.
		self._thread_exited = threading.Event()
		self._exit_waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

	@property
	def name(self) -> str:
		return self._name

	@property
	def capacity(self) -> int:
		return self._capacity

	@property
	def closed(self) -> bool:
		with self._lock:
			return self._closed

	def set_on_close(self, on_close: Callable[[], None] | None) -> None:
		"""Register the owner close callback executed on the worker thread before exit."""
		with self._lock:
			self._on_close = on_close

	def stats(self) -> WorkerStats:
		with self._lock:
			return WorkerStats(
				name=self._name,
				running=self._thread is not None and not self._thread_exited.is_set(),
				closed=self._closed,
				inflight=self._inflight,
				submitted=self._submitted,
				completed=self._completed,
				failed=self._failed,
				skipped=self._skipped,
				dropped=self._dropped,
				capacity=self._capacity,
				queued=len(self._items),
				active=1 if self._active_item is not None else 0,
				reserved=self._reserved_slots,
			)

	def _outstanding_locked(self) -> int:
		return len(self._items) + (1 if self._active_item is not None else 0) + self._reserved_slots

	# -- lifecycle ------------------------------------------------------

	def start(self) -> bool:
		"""Start the owned thread. Idempotent; returns whether it started now."""
		with self._lock:
			if self._thread is not None or self._closed:
				return False
			self._closing = False
			self._stop_requested = False
			self._on_close_ran = False
			self._close_error = None
			self._thread_exited.clear()
			thread = threading.Thread(target=self._main, name=self._name, daemon=True)
			self._thread = thread
		try:
			thread.start()
		except BaseException:
			with self._lock:
				self._thread = None
				self._thread_exited.set()
			raise
		log.debug("ChessBeacon blocking worker %r started (capacity=%d)", self._name, self._capacity)
		return True

	async def aclose(self, *, timeout: float = 2.0) -> bool:
		"""Stop admission, drain accepted work, and report whether the thread exited.

		Must be awaited on an event loop. Work accepted before the call runs to
		completion, so a cancelled refresh never tears down a transaction
		half-way; work submitted afterwards raises :class:`WorkerClosed`.
		"""
		loop = asyncio.get_running_loop()
		exited = asyncio.Event()
		waiter_entry = (loop, exited)
		with self._lock:
			if self._closed:
				return self._close_error is None
			thread = self._thread
			if thread is None or self._thread_exited.is_set() or not thread.is_alive():
				self._closing = True
				self._closed = True
				self._thread = None
				self._wake_waiters_locked()
				return self._close_error is None
			self._closing = True
			self._stop_requested = True
			self._exit_waiters.append(waiter_entry)
			self._item_cv.notify_all()
			self._wake_waiters_locked()

		finished = False
		try:
			async with asyncio.timeout(max(0.0, timeout)):
				await exited.wait()
			finished = True
		except TimeoutError:
			with self._lock:
				finished = self._thread_exited.is_set()
			if not finished:
				log.warning(
					"ChessBeacon blocking worker %r did not exit within %.2fs (inflight=%d)",
					self._name,
					timeout,
					self.stats().inflight,
				)
				record_diagnostic(
					self._sink,
					DiagnosticEvent(
						kind=DiagnosticKind.BLOCKING_WORKER_SHUTDOWN_INCOMPLETE,
						operation=self._name,
						outcome="incomplete",
						reason_code="timeout",
					),
				)
		finally:
			with self._lock:
				try:
					self._exit_waiters.remove(waiter_entry)
				except ValueError:
					pass

		if not finished:
			return False

		with self._lock:
			self._closed = True
			self._thread = None
			close_error = self._close_error
		if close_error is not None:
			record_diagnostic(
				self._sink,
				DiagnosticEvent(
					kind=DiagnosticKind.BLOCKING_WORKER_SHUTDOWN_INCOMPLETE,
					operation=self._name,
					outcome="incomplete",
					reason_code=type(close_error).__name__,
				),
			)
			return False

		record_diagnostic(
			self._sink,
			DiagnosticEvent(
				kind=DiagnosticKind.BLOCKING_WORKER_TERMINATED,
				operation=self._name,
				outcome="terminated",
			),
		)
		log.debug("ChessBeacon blocking worker %r terminated", self._name)
		return True

	# -- work admission -------------------------------------------------

	async def run(
		self,
		function: Callable[..., Any],
		/,
		*args: Any,
		skip_if_cancelled: bool = True,
		**kwargs: Any,
	) -> Any:
		"""Run one call on the owned thread and return its result.

		Physical queue capacity covers queued items, the active running item,
		durable cancelled items, and granted admission slots. Capacity is only
		released when a queued non-durable item is removed on cancellation or
		when the worker physically completes the item.
		"""
		if not callable(function):
			raise TypeError("blocking worker needs a callable")
		loop = asyncio.get_running_loop()
		waiter: _AdmissionWaiter | None = None
		item: _WorkItem | None = None

		with self._lock:
			if self._closing or self._closed or self._thread is None or self._thread_exited.is_set():
				raise WorkerClosed(f"{self._name} is not accepting work")
			if self._outstanding_locked() < self._capacity and not self._admission_waiters:
				item = self._enqueue_item_locked(loop, function, args, kwargs, skip_if_cancelled)
			else:
				waiter = _AdmissionWaiter(loop=loop, future=loop.create_future())
				self._admission_waiters.append(waiter)

		if waiter is not None:
			try:
				await waiter.future
			except BaseException:
				with self._lock:
					try:
						self._admission_waiters.remove(waiter)
					except ValueError:
						pass
					if waiter.granted and not waiter.consumed:
						waiter.consumed = True
						self._reserved_slots = max(0, self._reserved_slots - 1)
						self._wake_waiters_locked()
				raise
			with self._lock:
				waiter.consumed = True
				if waiter.granted:
					self._reserved_slots = max(0, self._reserved_slots - 1)
				if self._closing or self._closed or self._thread is None or self._thread_exited.is_set():
					self._wake_waiters_locked()
					raise WorkerClosed(f"{self._name} is not accepting work")
				item = self._enqueue_item_locked(loop, function, args, kwargs, skip_if_cancelled)

		assert item is not None
		try:
			return await item.future
		except asyncio.CancelledError:
			self._cancel_item(item)
			raise

	def _enqueue_item_locked(
		self,
		loop: asyncio.AbstractEventLoop,
		function: Callable[..., Any],
		args: tuple[Any, ...],
		kwargs: dict[str, Any],
		skip_if_cancelled: bool,
	) -> _WorkItem:
		future: asyncio.Future[Any] = loop.create_future()
		item = _WorkItem(
			function=function,
			args=args,
			kwargs=kwargs,
			future=future,
			loop=loop,
			label=getattr(function, "__name__", "<callable>"),
			skip_if_cancelled=skip_if_cancelled,
		)
		self._items.append(item)
		self._inflight += 1
		self._submitted += 1
		self._item_cv.notify()
		return item

	def _cancel_item(self, item: _WorkItem) -> None:
		"""Retire an unstarted non-durable queued item on awaiter cancellation."""
		if not item.skip_if_cancelled:
			return
		with self._lock:
			if item.retired or item.started:
				return
			try:
				self._items.remove(item)
			except ValueError:
				return
			item.retired = True
			self._skipped += 1
			self._inflight = max(0, self._inflight - 1)
			self._wake_waiters_locked()
		log.debug("ChessBeacon blocking worker %r retired cancelled %s", self._name, item.label)

	def _wake_waiters_locked(self) -> None:
		while self._admission_waiters:
			if self._closing or self._closed or self._thread is None or self._thread_exited.is_set():
				while self._admission_waiters:
					waiter = self._admission_waiters.popleft()
					if not waiter.future.done():
						try:
							waiter.loop.call_soon_threadsafe(
								self._fail_waiter,
								waiter,
								WorkerClosed(f"{self._name} is not accepting work"),
							)
						except RuntimeError:
							pass
				return
			if self._outstanding_locked() >= self._capacity:
				return
			waiter = self._admission_waiters.popleft()
			if waiter.future.done():
				continue
			waiter.granted = True
			self._reserved_slots += 1
			try:
				waiter.loop.call_soon_threadsafe(self._grant_waiter, waiter)
			except RuntimeError:
				waiter.granted = False
				self._reserved_slots = max(0, self._reserved_slots - 1)

	@staticmethod
	def _grant_waiter(waiter: _AdmissionWaiter) -> None:
		if not waiter.future.done():
			waiter.future.set_result(None)

	@staticmethod
	def _fail_waiter(waiter: _AdmissionWaiter, error: BaseException) -> None:
		if not waiter.future.done():
			waiter.future.set_exception(error)

	# -- worker thread --------------------------------------------------

	def _main(self) -> None:
		try:
			while True:
				with self._lock:
					while not self._items and not self._stop_requested:
						self._item_cv.wait()
					if not self._items and self._stop_requested:
						break
					item = self._items.popleft()
					if item.skip_if_cancelled and item.future.cancelled():
						if not item.retired:
							item.retired = True
							self._skipped += 1
							self._inflight = max(0, self._inflight - 1)
							self._wake_waiters_locked()
						log.debug("ChessBeacon blocking worker %r skipped %s", self._name, item.label)
						continue
					item.started = True
					self._active_item = item

				result, error = self._execute_item(item)

				with self._lock:
					self._active_item = None
					item.retired = True
					self._inflight = max(0, self._inflight - 1)
					if item.future.cancelled():
						self._dropped += 1
					elif error is not None:
						self._failed += 1
					else:
						self._completed += 1
					self._wake_waiters_locked()

				self._deliver(item, result, error)

			with self._lock:
				on_close = self._on_close
			if on_close is not None:
				try:
					on_close()
				except BaseException as exc:
					with self._lock:
						self._close_error = exc
					log.exception("ChessBeacon blocking worker %r on_close failed", self._name)
				finally:
					with self._lock:
						self._on_close_ran = True
		finally:
			self._announce_exit()

	@staticmethod
	def _execute_item(item: _WorkItem) -> tuple[Any, BaseException | None]:
		try:
			return item.function(*item.args, **item.kwargs), None
		except BaseException as exc:  # noqa: BLE001 - handed to the awaiting coroutine
			return None, exc

	def _deliver(self, item: _WorkItem, result: Any, error: BaseException | None) -> None:
		def settle() -> None:
			if item.future.done():
				return
			if error is not None:
				item.future.set_exception(error)
			else:
				item.future.set_result(result)

		try:
			item.loop.call_soon_threadsafe(settle)
		except RuntimeError:
			with self._lock:
				self._dropped += 1
			log.debug(
				"ChessBeacon blocking worker %r dropped the result of %s",
				self._name,
				item.label,
			)

	def _announce_exit(self) -> None:
		with self._lock:
			self._thread_exited.set()
			if self._closing and self._close_error is None:
				self._closed = True
				self._thread = None
			leftover = list(self._items)
			self._items.clear()
			self._active_item = None
			self._inflight = 0
			waiters = list(self._exit_waiters)
			self._exit_waiters.clear()
			self._wake_waiters_locked()
		for item in leftover:
			self._deliver(item, None, WorkerClosed(f"{self._name} stopped before executing {item.label}"))
		for loop, exited in waiters:
			try:
				loop.call_soon_threadsafe(exited.set)
			except RuntimeError:
				log.debug("ChessBeacon blocking worker %r exited after its loop closed", self._name)

	def __repr__(self) -> str:
		stats = self.stats()
		return (
			f"<BlockingWorker {stats.name!r} running={stats.running} closed={stats.closed} "
			f"inflight={stats.inflight}>"
		)


@dataclass(frozen=True)
class BlockingContexts:
	"""The synchronous execution contexts one composition root owns.

	``database`` serializes persistent-store work and ``credentials`` serializes
	Windows Credential Manager work, so a long redb rebuild cannot delay a
	sign-out or the fair-play policy marker. Either may be ``None``: the caller
	then uses the loop's default executor, which only happens in a composition
	without an application runtime.
	"""

	database: BlockingWorkerPort | None = None
	credentials: BlockingWorkerPort | None = None

	async def run_database(
		self,
		function: Callable[..., Any],
		/,
		*args: Any,
		skip_if_cancelled: bool = True,
		**kwargs: Any,
	) -> Any:
		return await run_blocking(
			self.database, function, *args, skip_if_cancelled=skip_if_cancelled, **kwargs
		)

	async def run_credential(
		self,
		function: Callable[..., Any],
		/,
		*args: Any,
		skip_if_cancelled: bool = True,
		**kwargs: Any,
	) -> Any:
		return await run_blocking(
			self.credentials, function, *args, skip_if_cancelled=skip_if_cancelled, **kwargs
		)


#: The contexts of a composition without an application runtime.
EMPTY_CONTEXTS = BlockingContexts()


async def run_blocking(
	worker: BlockingWorkerPort | None,
	function: Callable[..., Any],
	/,
	*args: Any,
	skip_if_cancelled: bool = True,
	**kwargs: Any,
) -> Any:
	"""Run one synchronous call on ``worker``, or on the default executor.

	The default-executor fallback has no cancellation policy to offer: a call
	already handed to ``to_thread`` always runs, so ``skip_if_cancelled`` only
	takes effect on an owned worker.
	"""
	if worker is None:
		return await asyncio.to_thread(function, *args, **kwargs)
	return await worker.run(function, *args, skip_if_cancelled=skip_if_cancelled, **kwargs)

