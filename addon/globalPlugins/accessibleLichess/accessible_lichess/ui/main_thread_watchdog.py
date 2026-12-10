"""Detect NVDA UI-thread stalls and collect a bounded Python stack report.

The watchdog runs on its own daemon thread. It never touches wx: it only reads
Python frames and writes one log entry per stall episode. If the UI thread is
blocked in native code, the report still shows the last Python frame that
entered that call, which is what the historical NVDA log could not provide.
"""

from __future__ import annotations

import sys
import threading
import traceback
from collections.abc import Callable, Iterable, Mapping
from time import monotonic

__all__ = ["MainThreadWatchdog", "format_stall_report"]

_FRAME_LINE_LIMIT = 40
_THREAD_LIMIT = 12


def _short_name(thread: threading.Thread, main_ident: int | None) -> str:
	name = thread.name or "unnamed"
	if main_ident is not None and thread.ident == main_ident:
		return f"{name} (UI)"
	return name


def format_stall_report(
	stalled_seconds: float,
	frames: Mapping[int, object],
	threads: Iterable[threading.Thread],
	*,
	main_ident: int | None,
) -> str:
	"""Render one bounded, log-safe stall report. Pure function for tests."""
	lines = [f"ChessBeacon watchdog: NVDA UI thread stalled for {stalled_seconds:.1f} seconds."]
	ordered = list(threads)
	ordered.sort(key=lambda thread: thread.ident != main_ident)
	for index, thread in enumerate(ordered):
		if index >= _THREAD_LIMIT:
			lines.append(f"... {len(ordered) - _THREAD_LIMIT} more threads omitted")
			break
		frame = frames.get(thread.ident)
		lines.append(f"--- thread {thread.ident} '{_short_name(thread, main_ident)}' ---")
		if frame is None:
			lines.append("(no Python frame available; blocked outside Python)")
			continue
		try:
			stack = traceback.format_stack(frame, limit=_FRAME_LINE_LIMIT)
		except Exception:  # noqa: BLE001 - diagnostics must never fail the watchdog
			lines.append("(stack could not be formatted)")
			continue
		lines.extend(line.rstrip() for line in stack)
	return "\n".join(lines)


class MainThreadWatchdog:
	"""Heartbeat consumer that reports the first stall of each episode."""

	def __init__(
		self,
		*,
		threshold_seconds: float = 2.5,
		interval_seconds: float = 0.25,
		logger: Callable[[str], None] | None = None,
		clock: Callable[[], float] = monotonic,
		frame_provider: Callable[[], Mapping[int, object]] | None = None,
		thread_provider: Callable[[], Iterable[threading.Thread]] | None = None,
	):
		if threshold_seconds <= 0:
			raise ValueError("threshold_seconds must be greater than zero")
		if interval_seconds <= 0:
			raise ValueError("interval_seconds must be greater than zero")
		self._threshold = threshold_seconds
		self._interval = interval_seconds
		self._logger = logger
		self._clock = clock
		self._frames = frame_provider or sys._current_frames
		self._threads = thread_provider or threading.enumerate
		self._last_beat = clock()
		self._stalled = False
		self._stop = threading.Event()
		self._thread: threading.Thread | None = None
		self.stall_count = 0
		self.last_report: str | None = None

	@property
	def running(self) -> bool:
		return self._thread is not None and self._thread.is_alive()

	def start(self) -> None:
		if self._thread is not None:
			return
		self._last_beat = self._clock()
		self._stop.clear()
		thread = threading.Thread(target=self._run, name="ChessBeaconUiWatchdog", daemon=True)
		self._thread = thread
		thread.start()

	def stop(self) -> None:
		self._stop.set()
		thread = self._thread
		self._thread = None
		if thread is not None and thread is not threading.current_thread():
			thread.join(timeout=0.2)

	def beat(self) -> None:
		"""Called from the UI thread; proves it is still servicing work."""
		self._last_beat = self._clock()
		self._stalled = False

	def poll(self) -> bool:
		"""Check the current stall state once. Returns True when a new stall is reported."""
		elapsed = self._clock() - self._last_beat
		if elapsed < self._threshold:
			self._stalled = False
			return False
		if self._stalled:
			return False
		self._stalled = True
		self.stall_count += 1
		self._report(elapsed)
		return True

	def _run(self) -> None:
		while not self._stop.wait(self._interval):
			try:
				self.poll()
			except Exception:  # noqa: BLE001, S112 - a diagnostic thread must keep running
				continue

	def _report(self, elapsed: float) -> None:
		try:
			frames = self._frames()
			threads = self._threads()
			report = format_stall_report(
				elapsed,
				frames,
				threads,
				main_ident=threading.main_thread().ident,
			)
		except Exception:  # noqa: BLE001 - never let reporting break the watchdog
			report = "ChessBeacon watchdog: UI stall detected, but the stack report failed."
		self.last_report = report
		logger = self._logger
		if logger is None:
			logger = _default_logger()
		try:
			logger(report)
		except Exception:  # noqa: BLE001, S110 - a logging failure must not kill the watchdog
			pass


def _default_logger() -> Callable[[str], None]:
	from logHandler import log  # NVDA runtime only; imported lazily for tests

	return log.error
