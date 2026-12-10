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
import logging
import queue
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

#: Sentinel that tells the worker thread to finish the queue and exit. It is
#: queued *after* everything already accepted, so a close drains that work.
_STOP = object()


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


class BlockingWorker:
	"""One owned thread that serializes bounded synchronous work for coroutines."""

	def __init__(
		self,
		name: str,
		*,
		capacity: int = 16,
		diagnostic_sink: Any = None,
	) -> None:
		if not name:
			raise ValueError("blocking worker name is required")
		if capacity < 1:
			raise ValueError("blocking worker capacity must be positive")
		self._name = name
		self._capacity = capacity
		self._sink = diagnostic_sink
		self._items: queue.SimpleQueue[_WorkItem | object] = queue.SimpleQueue()
		# Created without a running loop (the composition root builds contexts on
		# NVDA's thread) and bound to the first loop that uses it.
		self._slots: asyncio.Semaphore | None = None
		self._slots_loop: asyncio.AbstractEventLoop | None = None
		self._lock = threading.Lock()
		self._thread: threading.Thread | None = None
		self._closing = False
		self._closed = False
		self._inflight = 0
		self._submitted = 0
		self._completed = 0
		self._failed = 0
		self._skipped = 0
		self._dropped = 0
		self._exit_loop: asyncio.AbstractEventLoop | None = None
		self._exited: asyncio.Event | None = None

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

	def stats(self) -> WorkerStats:
		with self._lock:
			return WorkerStats(
				name=self._name,
				running=self._thread is not None,
				closed=self._closed,
				inflight=self._inflight,
				submitted=self._submitted,
				completed=self._completed,
				failed=self._failed,
				skipped=self._skipped,
				dropped=self._dropped,
			)

	# -- lifecycle ------------------------------------------------------

	def start(self) -> bool:
		"""Start the owned thread. Idempotent; returns whether it started now."""
		with self._lock:
			if self._thread is not None or self._closed:
				return False
			thread = threading.Thread(target=self._main, name=self._name, daemon=True)
			self._thread = thread
			self._closing = False
		thread.start()
		log.debug("ChessBeacon blocking worker %r started (capacity=%d)", self._name, self._capacity)
		return True

	async def aclose(self, *, timeout: float = 2.0) -> bool:
		"""Stop admission, drain accepted work, and report whether the thread exited.

		Must be awaited on the runtime loop. Work accepted before the call runs
		to completion, so a cancelled refresh never tears down a transaction
		half-way; work submitted afterwards raises :class:`WorkerClosed`.
		"""
		with self._lock:
			if self._closed:
				return True
			thread = self._thread
			if thread is None or not thread.is_alive():
				# Never started, or a previous close reported a timeout and the
				# thread has since exited on its own.
				self._closed = True
				self._thread = None
				return True
			self._closing = True
			# Queued under the same lock as admission, so no item can land behind
			# the sentinel and wait forever.
			self._items.put(_STOP)

		loop = asyncio.get_running_loop()
		exited = asyncio.Event()
		self._exit_loop = loop
		self._exited = exited
		finished = False
		try:
			async with asyncio.timeout(timeout):
				await exited.wait()
			finished = True
		except TimeoutError:
			# A native call that refuses to return cannot be interrupted; the
			# thread is a daemon so it cannot block interpreter exit either.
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
			self._exit_loop = None
			self._exited = None

		with self._lock:
			self._closed = finished
			if finished:
				self._thread = None
		if finished:
			record_diagnostic(
				self._sink,
				DiagnosticEvent(
					kind=DiagnosticKind.BLOCKING_WORKER_TERMINATED,
					operation=self._name,
					outcome="terminated",
				),
			)
			log.debug("ChessBeacon blocking worker %r terminated", self._name)
		return finished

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

		``skip_if_cancelled=False`` keeps a call that must not be lost (the
		fair-play policy marker) running even when its awaiter was cancelled.
		Cancelling the awaiting coroutine never interrupts a native call already
		running; it only stops *queued* work from starting when
		``skip_if_cancelled`` is true.
		"""
		if not callable(function):
			raise TypeError("blocking worker needs a callable")
		loop = asyncio.get_running_loop()
		slots = self._slots_for(loop)
		await slots.acquire()
		try:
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
			with self._lock:
				if self._closing or self._closed or self._thread is None:
					raise WorkerClosed(f"{self._name} is not accepting work")
				self._inflight += 1
				self._submitted += 1
				self._items.put(item)
			return await future
		finally:
			slots.release()

	def _slots_for(self, loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
		"""Bind the admission window to the loop that uses this worker.

		Only ever called on the loop thread, so the (re)binding needs no lock. A
		second loop only appears when a caller misuses one worker across
		runtimes; a fresh window is then the safe interpretation.
		"""
		slots = self._slots
		if slots is None or self._slots_loop is not loop:
			if self._slots is not None:
				log.debug(
					"ChessBeacon blocking worker %r rebound to a new event loop", self._name
				)
			slots = asyncio.Semaphore(self._capacity)
			self._slots = slots
			self._slots_loop = loop
		return slots

	# -- worker thread --------------------------------------------------

	def _main(self) -> None:
		try:
			while True:
				item = self._items.get()
				if item is _STOP:
					break
				self._execute(item)  # type: ignore[arg-type]
		finally:
			self._announce_exit()

	def _execute(self, item: _WorkItem) -> None:
		if item.skip_if_cancelled and item.future.cancelled():
			# The awaiter gave up before dispatch: do not start native work whose
			# result nobody can use.
			self._note(skipped=1, inflight=-1)
			log.debug("ChessBeacon blocking worker %r skipped %s", self._name, item.label)
			return
		result: Any = None
		error: BaseException | None = None
		try:
			result = item.function(*item.args, **item.kwargs)
		except BaseException as exc:  # noqa: BLE001 - handed to the awaiting coroutine
			# Delivered, never swallowed: the coroutine awaiting this call raises.
			error = exc
		self._deliver(item, result, error)

	def _deliver(self, item: _WorkItem, result: Any, error: BaseException | None) -> None:
		def settle() -> None:
			if item.future.done():
				self._note(dropped=1, inflight=-1)
				return
			if error is not None:
				item.future.set_exception(error)
				self._note(failed=1, inflight=-1)
			else:
				item.future.set_result(result)
				self._note(completed=1, inflight=-1)

		try:
			item.loop.call_soon_threadsafe(settle)
		except RuntimeError:
			# The loop was closed while this call ran; the awaiter is already gone.
			self._note(dropped=1, inflight=-1)
			log.debug(
				"ChessBeacon blocking worker %r dropped the result of %s",
				self._name,
				item.label,
			)

	def _announce_exit(self) -> None:
		loop, exited = self._exit_loop, self._exited
		if loop is None or exited is None:
			return
		try:
			loop.call_soon_threadsafe(exited.set)
		except RuntimeError:
			log.debug("ChessBeacon blocking worker %r exited after its loop closed", self._name)

	def _note(
		self,
		*,
		submitted: int = 0,
		completed: int = 0,
		failed: int = 0,
		skipped: int = 0,
		dropped: int = 0,
		inflight: int = 0,
	) -> None:
		with self._lock:
			self._submitted += submitted
			self._completed += completed
			self._failed += failed
			self._skipped += skipped
			self._dropped += dropped
			self._inflight = max(0, self._inflight + inflight)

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

