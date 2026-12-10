"""Shared formatting for game clocks across offline, online, spectator and broadcast sources."""

from __future__ import annotations

from dataclasses import dataclass

from ..application.clock_models import (
	ClockFreshness,
	ClockReading,
	ClockSource,
	ClockState,
)
from ..chess_core.time_control import parse_pgn_time_control

__all__ = [
	"ClockProjection",
	"format_clock_centiseconds",
	"format_clock_seconds",
	"format_time_control",
	"project_clock_reading",
]


@dataclass(frozen=True)
class ClockProjection:
	display_text: str
	spoken_text: str


def format_clock_seconds(seconds: float | None) -> str | None:
	"""Format remaining seconds as h:mm:ss or m:ss, clamping negative values to zero."""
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


def format_time_control(tag: str | None) -> str | None:
	control = parse_pgn_time_control(tag)
	if control is None:
		return None
	if control.hourglass_seconds is not None:
		seconds = control.hourglass_seconds
		return f"{seconds // 60}-minute hourglass" if seconds % 60 == 0 else f"{seconds}-second hourglass"
	if not control.stages:
		return "No time limit"
	labels = []
	for stage in control.stages:
		minutes, seconds = divmod(stage.seconds, 60)
		if minutes and seconds == 0:
			label = f"{minutes} minute{'s' if minutes != 1 else ''}"
		else:
			label = _spoken_duration(stage.seconds * 1000) or "0 seconds"
		if stage.moves:
			label += f" for {stage.moves} moves"
		if stage.increment:
			label += f" + {stage.increment:g} seconds per move"
		elif stage.delay:
			label += f" with a {stage.delay:g} second delay"
		labels.append(label)
	return ", then ".join(labels)


def _historical_spoken_label(reading: ClockReading | None, historical_move: int | None) -> str:
	if reading is not None and reading.move_number is not None:
		color = f", {reading.move_color.capitalize()}'s move" if reading.move_color else ""
		return f"Clocks after move {reading.move_number}{color}"
	ply = historical_move if historical_move is not None else (reading.history_ply if reading is not None else None)
	if ply is not None and ply > 0:
		move_num = (ply + 1) // 2
		color = "White's move" if ply % 2 == 1 else "Black's move"
		return f"Clocks after move {move_num}, {color}"
	return "Historical clocks"


def project_clock_reading(
	reading: ClockReading | None,
	*,
	historical_move: int | None = None,
	detailed: bool = False,
) -> ClockProjection:
	"""Create concise visual and spoken descriptions from one atomic reading."""
	if reading is None:
		if historical_move is not None:
			return ClockProjection(
				"Historical clock unavailable",
				"No clock was recorded at this position.",
			)
		return ClockProjection("Clock unavailable", "Clock information is not available yet.")

	if reading.untimed:
		return ClockProjection("No clock", "This game has no clock.")

	if reading.white_ms is None and reading.black_ms is None:
		if historical_move is not None or reading.freshness is ClockFreshness.HISTORICAL:
			return ClockProjection(
				"Historical clock unavailable",
				"No clock was recorded at this position.",
			)
		return ClockProjection("Clock unavailable", "Clock information is not available yet.")

	white_display = format_clock_seconds(reading.white_ms / 1000) if reading.white_ms is not None else "unavailable"
	black_display = format_clock_seconds(reading.black_ms / 1000) if reading.black_ms is not None else "unavailable"
	white_spoken = _spoken_duration(reading.white_ms) or "clock unavailable"
	black_spoken = _spoken_duration(reading.black_ms) or "clock unavailable"

	display_pair = f"White {white_display}, Black {black_display}"
	spoken_pair = f"White, {white_spoken}. Black, {black_spoken}."

	is_historical = historical_move is not None or reading.freshness is ClockFreshness.HISTORICAL
	is_stale = reading.freshness is ClockFreshness.STALE or reading.state in {ClockState.STALE, ClockState.RECONNECTING}

	if is_historical:
		move_number = reading.move_number if reading.move_number is not None else historical_move
		move = f" at move {move_number}" if move_number is not None else ""
		display = f"Historical clocks{move}: {display_pair}"
		spoken = f"{_historical_spoken_label(reading, historical_move)}. {spoken_pair}"
	elif reading.state is ClockState.COMPLETED:
		display = f"Final recorded clocks: {display_pair}"
		spoken = f"Final recorded clocks. {spoken_pair}"
	elif is_stale:
		display = f"Stale clock readings: {display_pair}"
		spoken = f"Connection lost. Last confirmed clocks. {spoken_pair}"
	elif reading.source is ClockSource.OFFICIAL_BROADCAST and reading.freshness is ClockFreshness.RETAINED:
		display = f"Last reported clocks: {display_pair}"
		spoken = f"Last reported clocks. {spoken_pair}"
	elif reading.source is ClockSource.OFFICIAL_BROADCAST:
		display = f"Estimated clocks: {display_pair}"
		spoken = f"Estimated clocks. {spoken_pair}"
		if reading.active_color is not None and reading.state in {ClockState.RUNNING, ClockState.ESTIMATED}:
			spoken += f" {reading.active_color.capitalize()}'s clock is running."
	elif reading.source in {ClockSource.PUBLIC_SPECTATOR, ClockSource.ARENA_SPECTATOR}:
		display = f"Delayed clock readings: {display_pair}"
		spoken = f"Delayed clock readings. {spoken_pair}"
	elif reading.state is ClockState.PAUSED:
		display = f"{display_pair}, paused"
		if reading.source is ClockSource.OFFLINE_LOCAL:
			spoken = f"Clock paused. {spoken_pair}"
		else:
			spoken = f"{spoken_pair} The clock is stopped."
	elif reading.state is ClockState.RUNNING and reading.active_color is not None:
		active_cap = reading.active_color.capitalize()
		display = f"{display_pair}, {active_cap} running"
		spoken = f"{spoken_pair} {active_cap}'s clock is running."
	elif reading.freshness is ClockFreshness.ESTIMATED or reading.state is ClockState.ESTIMATED:
		display = f"Estimated clocks: {display_pair}"
		spoken = f"Estimated clocks. {spoken_pair}"
	else:
		display = f"Last clock reading: {display_pair}"
		spoken = spoken_pair

	if reading.source is ClockSource.PUBLIC_SPECTATOR:
		display += " (delayed public stream)"

	if detailed:
		age_s = round((reading.observation_age_ms or 0) / 1000.0, 1)
		spoken += (
			f" Source: {reading.source.value}. Freshness: {reading.freshness.value}. "
			f"Age: {age_s:g} seconds."
		)
	return ClockProjection(display, spoken)


def _spoken_duration(milliseconds: int | None) -> str | None:
	if milliseconds is None:
		return None
	if 0 < milliseconds < 1000:
		tenths = max(1, round(milliseconds / 100))
		return f"{tenths / 10:.1f} seconds"
	seconds = max(0, milliseconds // 1000)
	hours, remainder = divmod(seconds, 3600)
	minutes, secs = divmod(remainder, 60)
	parts = []
	if hours:
		parts.append(f"{hours} hour" + ("s" if hours != 1 else ""))
	if minutes:
		parts.append(f"{minutes} minute" + ("s" if minutes != 1 else ""))
	if secs or not parts:
		parts.append(f"{secs} second" + ("s" if secs != 1 else ""))
	return " ".join(parts)
