from globalPlugins.accessibleLichess.accessible_lichess.lichess.challenges import (
	default_opponent_rating_range,
	perf_type_for_time_control,
)


def test_clock_uses_lichess_estimated_duration_thresholds() -> None:
	assert perf_type_for_time_control(2, 0) == "bullet"
	assert perf_type_for_time_control(3, 0) == "blitz"
	assert perf_type_for_time_control(8, 0) == "rapid"
	assert perf_type_for_time_control(25, 0) == "classical"
	assert perf_type_for_time_control(5, 3) == "blitz"


def test_default_rating_range_uses_selected_performance_rating_plus_or_minus_100() -> None:
	ratings = (("bullet", 1300), ("blitz", 1500), ("rapid", 1700), ("classical", 1800))
	assert default_opponent_rating_range(ratings, 10, 0) == (1600, 1800)
	assert default_opponent_rating_range(ratings, 3, 0) == (1400, 1600)


def test_default_rating_range_clamps_to_control_bounds_and_handles_missing_rating() -> None:
	assert default_opponent_rating_range((("bullet", 50),), 1, 0) == (0, 150)
	assert default_opponent_rating_range((("classical", 3990),), 30, 0) == (3890, 4000)
	assert default_opponent_rating_range((), 10, 0) is None


def test_invalid_clock_parameters_are_rejected() -> None:
	for minutes, increment in ((0, 0), (True, 0), (5, -1), (5, True)):
		try:
			perf_type_for_time_control(minutes, increment)
		except ValueError:
			pass
		else:
			raise AssertionError("invalid time control should be rejected")
