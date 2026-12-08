from globalPlugins.accessibleLichess.accessible_lichess.presentation.game_clock import (
	format_clock_centiseconds,
	format_clock_seconds,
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
