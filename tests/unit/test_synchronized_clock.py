from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.application.clock_models import (
	ClockFreshness,
	ClockMeasurement,
	ClockSource,
	ClockState,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.synchronized_clock import (
	SynchronizedClock,
)


class FakeMonotonic:
	def __init__(self, value: float = 0.0):
		self.value = value

	def __call__(self) -> float:
		return self.value

	def advance(self, seconds: float) -> None:
		self.value += seconds


def measurement(
	*,
	revision: int = 1,
	measurement_id: str = "event-1",
	white_ms: int | None = 60_000,
	black_ms: int | None = 90_000,
	active_color: str | None = "white",
	running: bool | None = True,
	source: ClockSource = ClockSource.ONLINE_BOARD,
	game_id: str = "game-1",
	freshness: ClockFreshness = ClockFreshness.FRESH,
) -> ClockMeasurement:
	return ClockMeasurement(
		game_id=game_id,
		white_ms=white_ms,
		black_ms=black_ms,
		active_color=active_color,
		revision=revision,
		measurement_id=measurement_id,
		received_at=None,
		running=running,
		source=source,
		freshness=freshness,
	)


def test_active_white_clock_decrements_and_inactive_clock_remains_constant() -> None:
	mono = FakeMonotonic()
	clock = SynchronizedClock(monotonic=mono)
	clock.synchronize(measurement())
	mono.advance(4.25)

	reading = clock.reading()

	assert reading.white_ms == 55_750
	assert reading.black_ms == 90_000
	assert reading.state is ClockState.RUNNING


def test_active_black_clock_decrements() -> None:
	mono = FakeMonotonic()
	clock = SynchronizedClock(monotonic=mono)
	clock.synchronize(measurement(active_color="black"))
	mono.advance(3)

	assert clock.reading().black_ms == 87_000


def test_delayed_timer_uses_elapsed_time_from_baseline_and_never_goes_negative() -> None:
	mono = FakeMonotonic()
	clock = SynchronizedClock(monotonic=mono)
	clock.synchronize(measurement(white_ms=1_000))
	mono.advance(20)

	assert clock.reading().white_ms == 0
	assert clock.reading().white_ms == 0


def test_duplicate_measurement_does_not_restart_countdown() -> None:
	mono = FakeMonotonic()
	clock = SynchronizedClock(monotonic=mono)
	initial = measurement()
	assert clock.synchronize(initial) is True
	mono.advance(5)

	assert clock.synchronize(initial) is False
	assert clock.reading().white_ms == 55_000


def test_duplicate_replayed_after_reconnect_does_not_rebase_or_clear_stale_state() -> None:
	mono = FakeMonotonic()
	clock = SynchronizedClock(monotonic=mono)
	initial = measurement()
	clock.synchronize(initial)
	mono.advance(2)
	clock.mark_reconnecting()
	replayed = measurement(revision=2, freshness=ClockFreshness.FRESH)
	assert clock.synchronize(replayed) is False
	reading = clock.reading()
	assert reading.white_ms == 58_000
	assert reading.freshness is ClockFreshness.STALE


def test_stale_revision_is_rejected_without_rebasing_clock() -> None:
	mono = FakeMonotonic()
	clock = SynchronizedClock(monotonic=mono)
	clock.synchronize(measurement(revision=4, measurement_id="new"))
	mono.advance(2)

	assert clock.synchronize(measurement(revision=3, measurement_id="old")) is False
	assert clock.reading().white_ms == 58_000


def test_authoritative_correction_can_increase_a_clock_and_switch_turn() -> None:
	mono = FakeMonotonic()
	clock = SynchronizedClock(monotonic=mono)
	clock.synchronize(measurement())
	mono.advance(10)
	clock.synchronize(measurement(
		revision=2, measurement_id="event-2", white_ms=72_000, black_ms=88_000, active_color="black",
	))
	mono.advance(2)

	reading = clock.reading()
	assert reading.white_ms == 72_000
	assert reading.black_ms == 86_000
	assert reading.active_color == "black"


def test_reading_samples_both_clocks_using_one_monotonic_instant() -> None:
	class CountedMonotonic(FakeMonotonic):
		calls = 0

		def __call__(self) -> float:
			self.calls += 1
			return super().__call__()

	mono = CountedMonotonic()
	clock = SynchronizedClock(monotonic=mono)
	clock.synchronize(measurement())
	mono.calls = 0

	clock.reading()

	assert mono.calls == 1


def test_missing_clock_is_not_treated_as_zero() -> None:
	clock = SynchronizedClock(monotonic=FakeMonotonic())
	clock.synchronize(measurement(white_ms=None, black_ms=12_000, active_color="black"))

	reading = clock.reading()
	assert reading.white_ms is None
	assert reading.black_ms == 12_000
	assert reading.freshness is ClockFreshness.FRESH


def test_lifecycle_freezes_terminal_clock_and_marks_disconnect_stale() -> None:
	mono = FakeMonotonic()
	clock = SynchronizedClock(monotonic=mono)
	clock.synchronize(measurement())
	clock.mark_disconnected()
	mono.advance(3)
	assert clock.reading().freshness is ClockFreshness.STALE

	clock.synchronize(measurement(revision=2, measurement_id="event-2"))
	clock.finish()
	remaining = clock.reading().white_ms
	mono.advance(10)

	assert clock.reading().white_ms == remaining
	assert clock.reading().state is ClockState.COMPLETED


def test_source_replacement_clears_obsolete_clock() -> None:
	clock = SynchronizedClock(monotonic=FakeMonotonic())
	clock.synchronize(measurement())
	assert clock.synchronize(measurement(source=ClockSource.OFFICIAL_BROADCAST, game_id="board-2")) is True

	reading = clock.reading()
	assert reading.game_id == "board-2"
	assert reading.source is ClockSource.OFFICIAL_BROADCAST


def test_spectator_measurement_without_known_running_side_does_not_guess_from_position() -> None:
	mono = FakeMonotonic()
	clock = SynchronizedClock(monotonic=mono)
	clock.synchronize(measurement(
		source=ClockSource.PUBLIC_SPECTATOR,
		active_color=None,
		freshness=ClockFreshness.ESTIMATED,
	))
	mono.advance(15)

	reading = clock.reading()
	assert reading.white_ms == 60_000
	assert reading.black_ms == 90_000
	assert reading.active_color is None
	assert reading.freshness is ClockFreshness.ESTIMATED
