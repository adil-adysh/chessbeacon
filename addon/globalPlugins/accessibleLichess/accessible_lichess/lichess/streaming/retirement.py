"""Off-thread retirement for resources whose ``close()`` can block.

Closing a buffered HTTP response that another thread is reading waits for that
thread's in-flight socket read. On Windows ``shutdown()`` and ``closesocket()``
do not reliably wake a blocked ``recv``, so the wait can last until the socket
read timeout (300 seconds for the broadcast PGN stream). Any caller — including
the NVDA UI thread — can retire such a close here instead of performing it.

This is transitional infrastructure: it exists only for the *synchronous*
streams that have not moved to the runtime yet. Every worker is registered with
the application lifecycle registry so shutdown can see and join them, and
:func:`shutdown` stops the pool deterministically before interpreter
finalization.

Contract: ``retire()`` only enqueues work. It never waits, never raises, and
never touches the caller's thread. After :func:`shutdown` the pool no longer
accepts work: the process is terminating, so the kernel reclaims the handles and
a warning records the dropped close.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from time import monotonic

from ...application import lifecycle

__all__ = ["retire", "shutdown", "wait_until_idle"]

_WORKER_COUNT = 4
_QUEUE: queue.Queue[Callable[[], None] | None] = queue.Queue()
_LOCK = threading.Lock()
_STARTED = False
_CLOSED = False
_WORKERS: list[threading.Thread] = []
_ACTIVE = 0
_ACTIVE_LOCK = threading.Lock()
_IDLE = threading.Condition(_ACTIVE_LOCK)

log = logging.getLogger(__name__)


def retire(close: Callable[[], None]) -> None:
	"""Run ``close`` on a daemon retirement worker instead of the caller."""
	global _ACTIVE
	if not callable(close):
		raise TypeError("close must be callable")
	if not _ensure_started():
		# The application finished retiring resources: the process is shutting
		# down, so a blocking close cannot be run anywhere and is not useful.
		log.warning("Stream retirement requested after the retirement pool stopped; close dropped")
		return
	with _IDLE:
		_ACTIVE += 1
	_QUEUE.put(close)


def wait_until_idle(timeout: float) -> bool:
	"""Test/diagnostic helper; never call this from the NVDA UI thread."""
	if timeout < 0:
		raise ValueError("timeout cannot be negative")
	with _IDLE:
		return _IDLE.wait_for(lambda: _ACTIVE == 0, timeout=timeout)


def shutdown(timeout: float = 1.0) -> int:
	"""Stop the pool and return how many workers are still alive afterwards.

	Bounded: each worker gets the remaining time from one monotonic deadline. A
	worker stuck in an uninterruptible close keeps running and is reported, which
	is the honest outcome; it is never silently forgotten.
	"""
	global _CLOSED
	if timeout < 0:
		raise ValueError("timeout cannot be negative")
	with _LOCK:
		if _CLOSED:
			return _alive_count()
		_CLOSED = True
		workers = list(_WORKERS)
	started = bool(workers)
	for _ in workers:
		_QUEUE.put(None)
	deadline = monotonic() + timeout
	for worker in workers:
		remaining = deadline - monotonic()
		if remaining <= 0:
			break
		worker.join(remaining)
	alive = _alive_count()
	if started:
		if alive:
			log.warning("Stream retirement pool stopped with %d worker(s) still busy", alive)
		else:
			log.debug("Stream retirement pool stopped")
	return alive


def _alive_count() -> int:
	return sum(1 for worker in list(_WORKERS) if worker.is_alive())


def _reset_for_tests() -> None:
	"""Re-open the pool after :func:`shutdown`. Tests only; production never calls it."""
	global _STARTED, _CLOSED
	with _LOCK:
		# A worker that was just released may still be unwinding; give it a brief
		# grace period so a teardown does not fail on a passing test.
		for worker in _WORKERS:
			worker.join(1.0)
		if _alive_count():
			raise RuntimeError("cannot reset the retirement pool while workers are alive")
		_WORKERS.clear()
		_STARTED = False
		_CLOSED = False


def _ensure_started() -> bool:
	global _STARTED
	with _LOCK:
		if _CLOSED:
			return False
		if _STARTED:
			return True
		for index in range(_WORKER_COUNT):
			try:
				thread = lifecycle.start(
					_run,
					name=f"ChessBeaconStreamRetire-{index}",
					owner="lichess.streaming.retirement",
					essential=True,
				)
			except lifecycle.LifecycleClosed:
				log.warning("Stream retirement pool could not start: application lifecycle closed")
				return False
			_WORKERS.append(thread)
		_STARTED = True
		return True


def _run() -> None:
	global _ACTIVE
	while True:
		item = _QUEUE.get()
		try:
			if item is None:
				return
			try:
				item()
			except Exception:
				log.warning("Stream retirement callback failed", exc_info=True)
		finally:
			if item is not None:
				with _IDLE:
					_ACTIVE -= 1
					if _ACTIVE <= 0:
						_IDLE.notify_all()
