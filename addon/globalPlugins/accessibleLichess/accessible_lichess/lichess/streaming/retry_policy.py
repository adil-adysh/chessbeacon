from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum

from ..client import (
	LichessConnectionError,
	LichessHTTPError,
	LichessRateLimitError,
	LichessTimeoutError,
)
from .rate_limit import rate_limit_cooldown


class StreamFailure(str, Enum):
	"""Stable classification of a stream failure, independent of any one stream."""

	AUTHENTICATION = "authentication"
	PERMISSION = "permission"
	NOT_FOUND = "not_found"
	RATE_LIMIT = "rate_limit"
	TRANSIENT = "transient"
	PROTOCOL = "protocol"
	END_OF_STREAM = "end_of_stream"


TERMINAL_FAILURES = frozenset({
	StreamFailure.AUTHENTICATION,
	StreamFailure.PERMISSION,
	StreamFailure.NOT_FOUND,
	StreamFailure.PROTOCOL,
})
RETRYABLE_FAILURES = frozenset({StreamFailure.RATE_LIMIT, StreamFailure.TRANSIENT})


class Backoff(str, Enum):
	FIXED = "fixed"
	EXPONENTIAL = "exponential"


def classify_stream_failure(error: BaseException) -> StreamFailure:
	"""Map an exception raised while opening or reading a stream to a policy decision."""
	if isinstance(error, LichessRateLimitError):
		return StreamFailure.RATE_LIMIT
	if isinstance(error, LichessHTTPError):
		status = error.status_code
		if status == 401:
			return StreamFailure.AUTHENTICATION
		if status == 403:
			return StreamFailure.PERMISSION
		if status == 404:
			return StreamFailure.NOT_FOUND
		if status == 429:
			return StreamFailure.RATE_LIMIT
		if status in {408, 425} or 500 <= status < 600:
			return StreamFailure.TRANSIENT
		return StreamFailure.PROTOCOL
	if isinstance(error, PermissionError):
		return StreamFailure.PERMISSION
	if isinstance(error, (LichessTimeoutError, LichessConnectionError, TimeoutError, OSError)):
		return StreamFailure.TRANSIENT
	if isinstance(error, ValueError):
		return StreamFailure.PROTOCOL
	if isinstance(error, RuntimeError):
		return StreamFailure.TRANSIENT
	return StreamFailure.PROTOCOL


@dataclass(frozen=True)
class RetryPolicy:
	"""Bounded consecutive-failure retry policy shared by every stream worker."""

	max_consecutive_failures: int | None = None
	base_delay: float = 1.0
	max_delay: float = 8.0
	backoff: Backoff = Backoff.FIXED
	rate_limit_floor: float = 60.0
	healthy_connection_seconds: float = 30.0

	def __post_init__(self) -> None:
		if self.max_consecutive_failures is not None and self.max_consecutive_failures < 0:
			raise ValueError("max_consecutive_failures cannot be negative")
		for name, value in (
			("base_delay", self.base_delay),
			("max_delay", self.max_delay),
			("rate_limit_floor", self.rate_limit_floor),
			("healthy_connection_seconds", self.healthy_connection_seconds),
		):
			if not math.isfinite(value) or value < 0:
				raise ValueError(f"{name} must be a finite non-negative number")
		if not isinstance(self.backoff, Backoff):
			raise TypeError("backoff must be a Backoff value")

	def failure_delay(
		self,
		failure: StreamFailure,
		*,
		attempt: int,
		retry_after: str | None = None,
	) -> float:
		"""Return the finite delay before the next attempt."""
		delay = self._backoff_delay(attempt)
		if failure is StreamFailure.RATE_LIMIT:
			cooldown = rate_limit_cooldown(retry_after, floor=self.rate_limit_floor)
			delay = max(delay, cooldown)
		return delay

	def _backoff_delay(self, attempt: int) -> float:
		if self.backoff is Backoff.EXPONENTIAL:
			return min(self.base_delay * (2 ** max(0, attempt - 1)), self.max_delay)
		return min(self.base_delay, self.max_delay)


class ConsecutiveFailureBudget:
	"""Count failures since the last healthy progress, not for the stream's lifetime."""

	def __init__(self) -> None:
		self._consecutive = 0

	@property
	def consecutive_failures(self) -> int:
		return self._consecutive

	def record_failure(self) -> int:
		self._consecutive += 1
		return self._consecutive

	def record_success(self) -> None:
		self._consecutive = 0

	def exhausted(self, policy: RetryPolicy) -> bool:
		maximum = policy.max_consecutive_failures
		return maximum is not None and self._consecutive > maximum
