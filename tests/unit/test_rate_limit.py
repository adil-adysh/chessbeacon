from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming.rate_limit import (
	DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
	MAX_RATE_LIMIT_COOLDOWN_SECONDS,
	parse_retry_after,
	rate_limit_cooldown,
)


@pytest.mark.parametrize(
	("value", "expected"),
	[
		(None, None),
		("", None),
		("   ", None),
		("abc", None),
		("nan", None),
		("inf", None),
		("Infinity", None),
		("-inf", None),
		("-1", None),
		("0", 0.0),
		("10", 10.0),
		("10.5", 10.5),
		(str(MAX_RATE_LIMIT_COOLDOWN_SECONDS + 500), MAX_RATE_LIMIT_COOLDOWN_SECONDS),
	],
)
def test_parse_retry_after_returns_only_finite_non_negative_seconds(value, expected) -> None:
	assert parse_retry_after(value) == expected


def test_rate_limit_cooldown_applies_floor_default_and_cap() -> None:
	assert rate_limit_cooldown(None, floor=1.0) == DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
	assert rate_limit_cooldown("10", floor=60.0) == 60.0
	assert rate_limit_cooldown("120", floor=60.0) == 120.0
	assert rate_limit_cooldown("Infinity", floor=1.0) == DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
	assert rate_limit_cooldown("1e9", floor=1.0) == MAX_RATE_LIMIT_COOLDOWN_SECONDS


def test_rate_limit_cooldown_rejects_invalid_floor_or_default() -> None:
	with pytest.raises(ValueError):
		rate_limit_cooldown("10", floor=-1)
	with pytest.raises(ValueError):
		rate_limit_cooldown("10", floor=float("inf"))
	with pytest.raises(ValueError):
		rate_limit_cooldown("10", floor=1.0, default=float("nan"))
