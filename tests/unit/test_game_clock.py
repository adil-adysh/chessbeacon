from globalPlugins.accessibleLichess.accessible_lichess.application.clock_models import (
	ClockFreshness,
	ClockMeasurement,
	ClockSource,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.synchronized_clock import (
	SynchronizedClock,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.game_clock import (
	format_clock_centiseconds,
	format_clock_seconds,
	project_clock_reading,
)


def test_clock_seconds_format_as_minutes_and_zero_padded_seconds() -> None:
	assert format_clock_seconds(0) == "0:00"
	assert format_clock_seconds(5.9) == "0:05"
	assert format_clock_seconds(60) == "1:00"
	assert format_clock_seconds(3599) == "59:59"
	assert format_clock_seconds(3600) == "1:00:00"
	assert format_clock_seconds(5457) == "1:30:57"


def test_negative_or_missing_clocks_are_handled_predictably() -> None:
	assert format_clock_seconds(-1.5) == "0:00"
	assert format_clock_seconds(None) is None


def test_centisecond_clocks_share_the_same_output() -> None:
	assert format_clock_centiseconds(0) == "0:00"
	assert format_clock_centiseconds(590) == "0:05"
	assert format_clock_centiseconds(6000) == "1:00"
	assert format_clock_centiseconds(None) is None


def test_clock_projection_distinguishes_estimated_stale_and_historical_readings() -> None:
	measurement = ClockMeasurement(
		game_id="game-1",
		white_ms=744_000,
		black_ms=490_000,
		active_color="white",
		revision=1,
		measurement_id="event-1",
		received_at=10,
		running=True,
		source=ClockSource.OFFICIAL_BROADCAST,
		freshness=ClockFreshness.ESTIMATED,
	)
	clock = SynchronizedClock(monotonic=lambda: 10)
	clock.synchronize(measurement)
	projection = project_clock_reading(clock.reading())
	assert projection.display_text == "Estimated clocks: White 12:24, Black 8:10"
	assert "White, 12 minutes 24 seconds" in projection.spoken_text
	assert "White's clock is running" in projection.spoken_text

	clock.mark_disconnected()
	assert "Stale clock readings" in project_clock_reading(clock.reading()).display_text

	historical = ClockMeasurement(
		game_id="game-1", white_ms=744_000, black_ms=490_000, active_color=None,
		revision=1, measurement_id="history-1", received_at=10, running=False,
		source=ClockSource.OFFICIAL_BROADCAST, freshness=ClockFreshness.HISTORICAL,
	)
	clock.reset()
	clock.synchronize(historical)
	assert "Historical clocks at move 18" in project_clock_reading(clock.reading(), historical_move=18).display_text
	public_historical = ClockMeasurement(
		game_id="game-2", white_ms=270_000, black_ms=299_000, active_color=None,
		revision=1, measurement_id="public-history-1", received_at=10, running=False,
		source=ClockSource.PUBLIC_SPECTATOR, freshness=ClockFreshness.HISTORICAL, history_ply=1,
	)
	clock.reset()
	clock.synchronize(public_historical)
	projection = project_clock_reading(clock.reading(), historical_move=1)
	assert "Historical clocks at move 1" in projection.display_text
	assert "delayed public stream" in projection.display_text
