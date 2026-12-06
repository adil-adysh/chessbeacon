from __future__ import annotations

import math

DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS = 60.0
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
	floor: float,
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
