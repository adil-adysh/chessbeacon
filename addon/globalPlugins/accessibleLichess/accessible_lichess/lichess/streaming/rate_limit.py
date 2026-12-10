from __future__ import annotations

import math
import threading
from collections.abc import Callable
from time import monotonic

DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS = 60.0
LICHESS_RATE_LIMIT_FLOOR_SECONDS = 60.0
MAX_RATE_LIMIT_COOLDOWN_SECONDS = 300.0


def parse_retry_after(value: str | None) -> float | None:
	"""Return a finite, non-negative Retry-After duration in seconds, or None.

	Lichess normally sends integer seconds. Anything malformed, negative, infinite
	or NaN is rejected here so it can never reach a socket or threading timeout.
	"""
	if not isinstance(value, str):
		return None
	try:
		seconds = float(value.strip())
	except (TypeError, ValueError):
		return None
	if not math.isfinite(seconds) or seconds < 0:
		return None
	return min(seconds, MAX_RATE_LIMIT_COOLDOWN_SECONDS)


def rate_limit_cooldown(
	value: str | None,
	*,
	floor: float = LICHESS_RATE_LIMIT_FLOOR_SECONDS,
	default: float = DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
) -> float:
	"""Return one finite cooldown duration for an HTTP 429 response."""
	if not math.isfinite(floor) or floor < 0:
		raise ValueError("floor must be a finite non-negative number")
	if not math.isfinite(default) or default < 0:
		raise ValueError("default must be a finite non-negative number")
	parsed = parse_retry_after(value)
	requested = default if parsed is None else parsed
	return max(float(floor), min(requested, MAX_RATE_LIMIT_COOLDOWN_SECONDS))


class RateLimitAuthority:
	"""Single thread-safe rate-limit and network metrics authority shared across gateways and streams.

	Official Lichess API guidance mandates waiting a full 60 seconds after any
	HTTP 429 response before resuming requests.
	"""

	def __init__(
		self,
		*,
		clock: Callable[[], float] = monotonic,
		floor_seconds: float = LICHESS_RATE_LIMIT_FLOOR_SECONDS,
	) -> None:
		if not math.isfinite(floor_seconds) or floor_seconds < 0:
			raise ValueError("floor_seconds must be finite and non-negative")
		self._clock = clock
		self._floor_seconds = float(floor_seconds)
		self._lock = threading.Lock()
		self._cooldown_until: float | None = None
		self._rate_limit_events = 0
		self._network_requests = 0
		self._deduplicated_requests = 0
		self._failed_requests = 0
		self._last_request_duration_ms: float | None = None

	@property
	def clock(self) -> Callable[[], float]:
		return self._clock

	def cooldown_remaining_seconds(self) -> float:
		with self._lock:
			return self._cooldown_remaining_locked()

	def record_rate_limit(self, retry_after: str | None) -> float:
		"""Open or extend the shared 429 cooldown and return its duration."""
		delay = rate_limit_cooldown(retry_after, floor=self._floor_seconds)
		with self._lock:
			until = self._clock() + delay
			if self._cooldown_until is None or until > self._cooldown_until:
				self._cooldown_until = until
			self._rate_limit_events += 1
		return delay

	def record_network_request(self) -> None:
		with self._lock:
			self._network_requests += 1

	def record_deduplicated_request(self) -> None:
		with self._lock:
			self._deduplicated_requests += 1

	def record_failed_request(self) -> None:
		with self._lock:
			self._failed_requests += 1

	def record_duration_ms(self, duration_ms: float) -> None:
		with self._lock:
			self._last_request_duration_ms = max(0.0, float(duration_ms))

	def metrics_snapshot(self) -> dict[str, object]:
		with self._lock:
			return {
				"network_requests": self._network_requests,
				"deduplicated_requests": self._deduplicated_requests,
				"rate_limit_events": self._rate_limit_events,
				"failed_requests": self._failed_requests,
				"last_request_duration_ms": self._last_request_duration_ms,
				"cooldown_remaining_seconds": self._cooldown_remaining_locked(),
			}

	def _cooldown_remaining_locked(self) -> float:
		if self._cooldown_until is None:
			return 0.0
		remaining = self._cooldown_until - self._clock()
		if not math.isfinite(remaining) or remaining <= 0:
			self._cooldown_until = None
			return 0.0
		return remaining
