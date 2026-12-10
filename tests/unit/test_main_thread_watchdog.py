"""Tests for the NVDA UI-thread watchdog and its bounded stall report."""

from __future__ import annotations

import inspect
import threading

from globalPlugins.accessibleLichess.accessible_lichess.ui.main_thread_watchdog import (
	MainThreadWatchdog,
	format_stall_report,
)


class FakeClock:
	def __init__(self) -> None:
		self.now = 0.0

	def __call__(self) -> float:
		return self.now


def _watchdog(reports: list[str], clock: FakeClock) -> MainThreadWatchdog:
	main = threading.main_thread()
	frame = inspect.currentframe()
	return MainThreadWatchdog(
		threshold_seconds=2.0,
		clock=clock,
		logger=reports.append,
		frame_provider=lambda: {main.ident: frame},
		thread_provider=lambda: [main],
	)


def test_stall_is_reported_once_per_episode_and_again_after_a_beat() -> None:
	clock = FakeClock()
	reports: list[str] = []
	watchdog = _watchdog(reports, clock)

	clock.now = 1.0
	assert watchdog.poll() is False  # Below the threshold.

	clock.now = 2.5
	assert watchdog.poll() is True
	assert len(reports) == 1
	assert "stalled" in reports[0]
	assert watchdog.stall_count == 1

	clock.now = 3.0
	assert watchdog.poll() is False, "a continuing stall must not flood the log"
	assert len(reports) == 1

	watchdog.beat()
	clock.now = 10.0
	assert watchdog.poll() is True, "a new stall after recovery is reported again"
	assert watchdog.stall_count == 2


def test_beat_below_threshold_does_not_report() -> None:
	clock = FakeClock()
	reports: list[str] = []
	watchdog = _watchdog(reports, clock)

	clock.now = 5.0
	watchdog.beat()
	clock.now = 6.0
	assert watchdog.poll() is False
	assert reports == []


def test_report_is_bounded_and_names_the_stalled_thread() -> None:
	main = threading.main_thread()
	frame = inspect.currentframe()
	extra = [threading.Thread(name=f"worker-{index}") for index in range(20)]

	report = format_stall_report(
		7.5,
		{main.ident: frame},
		[main, *extra],
		main_ident=main.ident,
	)

	assert "stalled for 7.5 seconds" in report
	assert "(UI)" in report
	assert "more threads omitted" in report
	assert len(report.splitlines()) <= 40 + 12 * 40 + 4


def test_missing_frame_is_reported_without_raising() -> None:
	main = threading.main_thread()
	report = format_stall_report(3.0, {}, [main], main_ident=main.ident)
	assert "no Python frame available" in report


def test_reporting_failure_never_breaks_the_watchdog() -> None:
	clock = FakeClock()
	reports: list[str] = []

	class ExplodingFrames(dict):
		def get(self, key, default=None):
			raise RuntimeError("frame collection failed")

	watchdog = MainThreadWatchdog(
		threshold_seconds=1.0,
		clock=clock,
		logger=reports.append,
		frame_provider=lambda: ExplodingFrames(),
		thread_provider=lambda: [threading.main_thread()],
	)

	clock.now = 5.0
	assert watchdog.poll() is True
	assert reports and "failed" in reports[0]
