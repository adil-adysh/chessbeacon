from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import (
	LichessConnectionError,
	LichessHTTPError,
	LichessRateLimitError,
	LichessTimeoutError,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming.retry_policy import (
	RETRYABLE_FAILURES,
	TERMINAL_FAILURES,
	Backoff,
	ConsecutiveFailureBudget,
	RetryPolicy,
	StreamFailure,
	classify_stream_failure,
)


@pytest.mark.parametrize(
	("error", "expected"),
	[
		(LichessRateLimitError("10"), StreamFailure.RATE_LIMIT),
		(LichessHTTPError(401), StreamFailure.AUTHENTICATION),
		(LichessHTTPError(403), StreamFailure.PERMISSION),
		(LichessHTTPError(404), StreamFailure.NOT_FOUND),
		(LichessHTTPError(429), StreamFailure.RATE_LIMIT),
		(LichessHTTPError(408), StreamFailure.TRANSIENT),
		(LichessHTTPError(500), StreamFailure.TRANSIENT),
		(LichessHTTPError(502), StreamFailure.TRANSIENT),
		(LichessHTTPError(503), StreamFailure.TRANSIENT),
		(LichessHTTPError(504), StreamFailure.TRANSIENT),
		(LichessHTTPError(400), StreamFailure.PROTOCOL),
		(LichessHTTPError(409), StreamFailure.PROTOCOL),
		(LichessTimeoutError("slow"), StreamFailure.TRANSIENT),
		(LichessConnectionError("down"), StreamFailure.TRANSIENT),
		(TimeoutError("slow"), StreamFailure.TRANSIENT),
		(ConnectionResetError("reset"), StreamFailure.TRANSIENT),
		(PermissionError("denied"), StreamFailure.PERMISSION),
		(ValueError("bad payload"), StreamFailure.PROTOCOL),
		(RuntimeError("worker closed"), StreamFailure.TRANSIENT),
		(KeyError("unexpected"), StreamFailure.PROTOCOL),
	],
)
def test_classify_stream_failure_maps_transport_and_http_outcomes(error, expected) -> None:
	assert classify_stream_failure(error) is expected


def test_failure_classes_are_disjoint_terminal_or_retryable() -> None:
	assert TERMINAL_FAILURES.isdisjoint(RETRYABLE_FAILURES)
	assert StreamFailure.END_OF_STREAM not in TERMINAL_FAILURES | RETRYABLE_FAILURES


def test_consecutive_budget_resets_after_success() -> None:
	budget = ConsecutiveFailureBudget()
	policy = RetryPolicy(max_consecutive_failures=2)
	for _ in range(2):
		budget.record_failure()
	assert not budget.exhausted(policy)
	budget.record_failure()
	assert budget.exhausted(policy)

	budget.record_success()
	assert budget.consecutive_failures == 0
	assert not budget.exhausted(policy)


def test_unlimited_budget_never_exhausts() -> None:
	budget = ConsecutiveFailureBudget()
	policy = RetryPolicy(max_consecutive_failures=None)
	for _ in range(100):
		budget.record_failure()
	assert not budget.exhausted(policy)


def test_fixed_and_exponential_delays_are_finite_and_bounded() -> None:
	fixed = RetryPolicy(base_delay=2.0, max_delay=8.0, backoff=Backoff.FIXED)
	exponential = RetryPolicy(base_delay=1.0, max_delay=8.0, backoff=Backoff.EXPONENTIAL)
	assert [fixed.failure_delay(StreamFailure.TRANSIENT, attempt=n) for n in (1, 5)] == [2.0, 2.0]
	assert [exponential.failure_delay(StreamFailure.TRANSIENT, attempt=n) for n in (1, 3, 9)] == [1.0, 4.0, 8.0]


def test_rate_limit_delay_respects_sanitized_retry_after_above_backoff_cap() -> None:
	policy = RetryPolicy(base_delay=1.0, max_delay=8.0, backoff=Backoff.EXPONENTIAL, rate_limit_floor=1.0)
	assert policy.failure_delay(StreamFailure.RATE_LIMIT, attempt=1, retry_after="120") == 120.0
	assert policy.failure_delay(StreamFailure.RATE_LIMIT, attempt=1, retry_after="inf") == 60.0
	assert policy.failure_delay(StreamFailure.RATE_LIMIT, attempt=1, retry_after=None) == 60.0
	assert policy.failure_delay(StreamFailure.RATE_LIMIT, attempt=1, retry_after="0") == 1.0


def test_retry_policy_validates_limits() -> None:
	with pytest.raises(ValueError):
		RetryPolicy(max_consecutive_failures=-1)
	with pytest.raises(ValueError):
		RetryPolicy(base_delay=-1.0)
	with pytest.raises(ValueError):
		RetryPolicy(max_delay=float("inf"))
