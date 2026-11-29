import pytest

from globalPlugins.accessibleLichess.accessible_lichess.offline.clock import GameClock
from globalPlugins.accessibleLichess.accessible_lichess.sessions.models import ClockSnapshot


class FakeMonotonic:
	def __init__(self) -> None:
		self.now = 10.0

	def __call__(self) -> float:
		return self.now

def test_clock_charges_only_active_side_and_adds_increment_after_move() -> None:
	time = FakeMonotonic()
	clock = GameClock(60, 5, monotonic=time)
	clock.start("white")
	time.now += 8
	clock.switch_turn("black")
	assert clock.remaining("white") == 57
	assert clock.remaining("black") == 60
	time.now += 4
	clock.switch_turn("white")
	assert clock.remaining("black") == 61
	assert clock.remaining("white") == 57


def test_clock_pause_resume_and_restore_preserve_remaining_time() -> None:
	time = FakeMonotonic()
	clock = GameClock(30, 2, monotonic=time)
	clock.start("black")
	time.now += 7
	clock.pause()
	snapshot = clock.snapshot()
	assert snapshot.black_seconds == 23
	assert snapshot.paused is True
	time.now += 60
	assert clock.remaining("black") == 23
	clock.resume()
	time.now += 4
	assert clock.remaining("black") == 19

	restored = GameClock(99, 0, monotonic=time)
	restored.restore(snapshot)
	assert restored.remaining("black") == 23
	assert restored.snapshot().paused is True


def test_clock_reports_flag_fall_once_at_zero() -> None:
	time = FakeMonotonic()
	clock = GameClock(3, monotonic=time)
	clock.start("white")
	time.now += 3
	assert clock.flag_fallen() == "white"
	assert clock.flag_fallen() is None
	assert clock.snapshot().white_seconds == 0


def test_clock_rejects_invalid_sides_and_negative_controls() -> None:
	with pytest.raises(ValueError, match="initial time"):
		GameClock(0)
	with pytest.raises(ValueError, match="increment"):
		GameClock(1, -1)
	clock = GameClock(5)
	with pytest.raises(ValueError, match="side"):
		clock.start("red")

