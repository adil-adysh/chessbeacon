"""Shared formatting for game clocks."""

from __future__ import annotations

from dataclasses import dataclass

from ..application.clock_models import ClockFreshness, ClockReading, ClockState

__all__ = [
	"ClockProjection",
	"format_clock_centiseconds",
	"format_clock_seconds",
	"project_clock_reading",
]


@dataclass(frozen=True)
class ClockProjection:
	display_text: str
	spoken_text: str


def format_clock_seconds(seconds: float | None) -> str | None:
	"""Format remaining seconds as h:mm:ss or m:ss, clamping negative server values to zero."""
	if seconds is None:
		return None
	whole_seconds = max(0, int(seconds))
	hours, remainder = divmod(whole_seconds, 3600)
	minutes, secs = divmod(remainder, 60)
	if hours:
		return f"{hours}:{minutes:02d}:{secs:02d}"
	return f"{minutes}:{secs:02d}"


def format_clock_centiseconds(centiseconds: int | None) -> str | None:
	"""Format Lichess centisecond clocks as m:ss."""
	if centiseconds is None:
		return None
	return format_clock_seconds(centiseconds / 100)


def project_clock_reading(reading: ClockReading | None, *, historical_move: int | None = None) -> ClockProjection:
	"""Create concise visual and spoken descriptions from one atomic reading."""
	if reading is None or reading.white_ms is None and reading.black_ms is None:
		return ClockProjection("Clock unavailable", "Clock information is unavailable.")
	white_display = format_clock_seconds(reading.white_ms / 1000 if reading.white_ms is not None else None)
	black_display = format_clock_seconds(reading.black_ms / 1000 if reading.black_ms is not None else None)
	white_spoken = _spoken_duration(reading.white_ms)
	black_spoken = _spoken_duration(reading.black_ms)
	values = []
	if white_display is not None:
		values.append(f"White {white_display}")
	if black_display is not None:
		values.append(f"Black {black_display}")
	spoken_values = []
	if white_spoken is not None:
		spoken_values.append(f"White, {white_spoken}")
	if black_spoken is not None:
		spoken_values.append(f"Black, {black_spoken}")
	if historical_move is not None or reading.freshness is ClockFreshness.HISTORICAL:
		move = f" at move {historical_move}" if historical_move is not None else ""
		prefix_display = "Historical clocks" + move
		prefix_spoken = "Historical clocks" + move
	elif reading.freshness is ClockFreshness.STALE or reading.state is ClockState.RECONNECTING:
		prefix_display = "Stale clock readings"
		prefix_spoken = "Connection lost. Last confirmed clock readings"
	elif reading.freshness is ClockFreshness.RETAINED or reading.state is ClockState.WAITING:
		prefix_display = "Last clock reading"
		prefix_spoken = "Last available clock readings"
	elif reading.freshness is ClockFreshness.ESTIMATED or reading.state is ClockState.ESTIMATED:
		prefix_display = "Estimated clocks"
		prefix_spoken = "Estimated clocks"
	else:
		prefix_display = "Server-synchronized clocks"
		prefix_spoken = "Server-synchronized clocks"
	display = f"{prefix_display}: " + ", ".join(values)
	spoken = prefix_spoken + ": " + ". ".join(spoken_values)
	if reading.active_color is not None and reading.state in {ClockState.RUNNING, ClockState.ESTIMATED, ClockState.STALE}:
		spoken += f". {reading.active_color.capitalize()}'s clock is running."
	elif reading.state is ClockState.PAUSED:
		spoken += ". The clock is stopped."
	elif reading.state is ClockState.COMPLETED:
		spoken += ". The game is complete and both clocks are stopped."
	if reading.source.value == "publicSpectator" and reading.freshness is not ClockFreshness.HISTORICAL:
		display += " (delayed public stream)"
		spoken += ". The public spectator stream is delayed; these are not exact live clocks."
	return ClockProjection(display, spoken)


def _spoken_duration(milliseconds: int | None) -> str | None:
	if milliseconds is None:
		return None
	seconds = max(0, milliseconds // 1000)
	hours, remainder = divmod(seconds, 3600)
	minutes, seconds = divmod(remainder, 60)
	parts = []
	if hours:
		parts.append(f"{hours} hour" + ("s" if hours != 1 else ""))
	if minutes:
		parts.append(f"{minutes} minute" + ("s" if minutes != 1 else ""))
	if seconds or not parts:
		parts.append(f"{seconds} second" + ("s" if seconds != 1 else ""))
	return " ".join(parts)
