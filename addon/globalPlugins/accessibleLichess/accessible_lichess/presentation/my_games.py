"""Accessible speech and list-item formatting for My Games."""

from __future__ import annotations

from datetime import datetime

from ..application.lichess_platform import CompletedGameSummary

_RESULT_LABELS = {
	"win": "Won",
	"loss": "Lost",
	"draw": "Draw",
	"unfinished": "Unfinished",
}


def _format_local_date(timestamp_ms: int) -> str:
	if timestamp_ms <= 0:
		return "Unknown date"
	dt = datetime.fromtimestamp(timestamp_ms / 1000.0).astimezone()
	return f"{dt.strftime('%B')} {dt.day}"


def _format_full_local_datetime(timestamp_ms: int) -> str:
	if timestamp_ms <= 0:
		return "Unknown time"
	dt = datetime.fromtimestamp(timestamp_ms / 1000.0).astimezone()
	return f"{dt.strftime('%B')} {dt.day}, {dt.year} at {dt.strftime('%H:%M')}"


def format_completed_game_summary(game: CompletedGameSummary) -> str:
	"""Format a concise, screen-reader-friendly game list item."""
	date_text = _format_local_date(game.last_move_at_ms or game.created_at_ms)
	opponent = game.opponent_name or "Anonymous"
	color = game.user_color.capitalize() if game.user_color else "Unknown color"
	result = _RESULT_LABELS.get(game.user_result, game.user_result.capitalize())
	speed = game.speed.capitalize() if game.speed else game.perf.capitalize()
	rated = "Rated" if game.rated else "Casual"
	parts = [f"{date_text}.", f"Against {opponent}.", f"{color}.", f"{result}."]
	if speed:
		parts.append(f"{speed}.")
	parts.append(f"{rated}.")
	if game.variant and game.variant.casefold() != "standard":
		parts.append(f"{game.variant}.")
	return " ".join(parts)


def describe_completed_game_details(game: CompletedGameSummary) -> str:
	"""Format detailed on-demand metadata for one completed Lichess game."""
	date_text = _format_full_local_datetime(game.last_move_at_ms or game.created_at_ms)
	white_rating = f" ({game.white_rating})" if game.white_rating is not None else ""
	black_rating = f" ({game.black_rating})" if game.black_rating is not None else ""
	result = _RESULT_LABELS.get(game.user_result, game.user_result.capitalize())
	rated = "Rated" if game.rated else "Casual"
	lines = [
		f"Game ID: {game.game_id}",
		f"Played: {date_text}",
		f"White: {game.white_name}{white_rating}",
		f"Black: {game.black_name}{black_rating}",
		f"Your color: {game.user_color.capitalize()}",
		f"Result: {result} ({game.status})",
		f"Type: {rated} {game.speed or game.perf} ({game.variant})",
	]
	if game.clock_initial_seconds is not None:
		minutes, rem = divmod(game.clock_initial_seconds, 60)
		clock_text = f"{minutes} minutes" if rem == 0 else f"{game.clock_initial_seconds} seconds"
		increment = game.clock_increment_seconds or 0
		lines.append(f"Time control: {clock_text} plus {increment} seconds")
	elif game.days_per_turn is not None:
		lines.append(f"Correspondence: {game.days_per_turn} days per move")
	if game.opening_name:
		eco = f"{game.opening_eco} " if game.opening_eco else ""
		lines.append(f"Opening: {eco}{game.opening_name}")
	if game.turns is not None:
		lines.append(f"Plies: {game.turns}")
	lines.append("PGN cached locally: Yes" if game.has_pgn else "PGN cached locally: No")
	return "\n".join(lines)
