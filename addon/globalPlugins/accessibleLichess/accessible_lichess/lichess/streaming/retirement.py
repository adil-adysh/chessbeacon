"""Off-thread retirement for resources whose ``close()`` can block.

Closing a buffered HTTP response that another thread is reading waits for that
thread's in-flight socket read. On Windows ``shutdown()`` and ``closesocket()``
do not reliably wake a blocked ``recv``, so the wait can last until the socket
read timeout (300 seconds for the broadcast PGN stream). The NVDA UI thread runs
stream teardown, so this module owns the blocking part on daemon workers.

Contract: ``retire()`` only enqueues work. It never waits, never raises, and
never touches the caller's thread.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable

__all__ = ["retire", "wait_until_idle"]

_WORKER_COUNT = 4
_QUEUE: queue.Queue[Callable[[], None] | None] = queue.Queue()
_LOCK = threading.Lock()
_STARTED = False
_ACTIVE = 0
_ACTIVE_LOCK = threading.Lock()
_IDLE = threading.Condition(_ACTIVE_LOCK)

log = logging.getLogger(__name__)


def retire(close: Callable[[], None]) -> None:
	"""Run ``close`` on a daemon retirement worker instead of the caller."""
	global _ACTIVE
	if not callable(close):
		raise TypeError("close must be callable")
	_ensure_started()
	with _IDLE:
		_ACTIVE += 1
	_QUEUE.put(close)


def wait_until_idle(timeout: float) -> bool:
	"""Test/diagnostic helper; never call this from the NVDA UI thread."""
	with _IDLE:
		return _IDLE.wait_for(lambda: _ACTIVE == 0, timeout=timeout)


def _ensure_started() -> None:
	global _STARTED
	with _LOCK:
		if _STARTED:
			return
		for index in range(_WORKER_COUNT):
			thread = threading.Thread(
				target=_run,
				name=f"ChessBeaconStreamRetire-{index}",
				daemon=True,
			)
			thread.start()
		_STARTED = True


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
