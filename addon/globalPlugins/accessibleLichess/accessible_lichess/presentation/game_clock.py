"""Shared formatting for game clocks."""

from __future__ import annotations

__all__ = ["format_clock_centiseconds", "format_clock_seconds"]


def format_clock_seconds(seconds: float | None) -> str | None:
	"""Format remaining seconds as m:ss, clamping negative server values to zero."""
	if seconds is None:
		return None
	whole_seconds = max(0, int(seconds))
	minutes, remainder = divmod(whole_seconds, 60)
	return f"{minutes}:{remainder:02d}"


def format_clock_centiseconds(centiseconds: int | None) -> str | None:
	"""Format Lichess centisecond clocks as m:ss."""
	if centiseconds is None:
		return None
	return format_clock_seconds(centiseconds / 100)
