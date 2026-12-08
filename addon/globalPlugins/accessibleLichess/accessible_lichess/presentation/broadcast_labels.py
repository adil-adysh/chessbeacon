"""User-facing labels for broadcast data contracts."""

from __future__ import annotations

from datetime import datetime

from ..application.broadcast_models import BroadcastGame, BroadcastRound, BroadcastTournament
from .game_clock import format_clock_centiseconds


def format_broadcast_round(round_item: BroadcastRound) -> str:
	return f"{round_item.name}, {round_item.status.value.replace('_', ' ')}"


def format_broadcast_tournament(tournament: BroadcastTournament) -> str:
	return f"{tournament.name}, {len(tournament.rounds)} rounds"


def describe_broadcast_tournament_details(tournament: BroadcastTournament) -> str:
	parts = [tournament.name, f"{len(tournament.rounds)} rounds"]
	if tournament.description:
		parts.append(tournament.description)
	if tournament.dates:
		dates = []
		for value in tournament.dates:
			try:
				dates.append(datetime.fromtimestamp(value / 1000).astimezone().strftime("%B %d, %Y"))
			except (OSError, OverflowError, ValueError):
				continue
		if dates:
			parts.append(f"Scheduled dates: {', '.join(dates)}")
	if tournament.rounds:
		parts.append("Rounds: " + "; ".join(item.name for item in tournament.rounds))
	return ". ".join(parts)


def format_broadcast_game(game: BroadcastGame) -> str:
	return f"{_player_label(game.white, game.white_title, game.white_rating)} versus " \
		f"{_player_label(game.black, game.black_title, game.black_rating)}, {_result_label(game.result)}"


def describe_broadcast_game_details(game: BroadcastGame) -> str:
	white_clock = format_clock_centiseconds(game.white_clock_centiseconds)
	black_clock = format_clock_centiseconds(game.black_clock_centiseconds)
	parts = [
		f"White: {_player_details(game.white, game.white_title, game.white_rating, game.white_federation, game.white_fide_id, white_clock)}",
		f"Black: {_player_details(game.black, game.black_title, game.black_rating, game.black_federation, game.black_fide_id, black_clock)}",
		f"Result: {_result_label(game.result)}",
	]
	if game.board_number is not None:
		parts.append(f"Board {game.board_number}")
	return ". ".join(parts) + "."


def _player_label(name: str, title: str | None, rating: int | None) -> str:
	label = f"{title} {name}" if title else name
	return f"{label} ({rating})" if rating is not None else label


def _player_details(
	name: str,
	title: str | None,
	rating: int | None,
	federation: str | None,
	fide_id: int | None,
	clock: str | None,
) -> str:
	parts = [_player_label(name, title, rating)]
	if federation:
		parts.append(federation)
	if fide_id is not None:
		parts.append(f"FIDE ID {fide_id}")
	if clock:
		parts.append(f"clock {clock}")
	return ", ".join(parts)


def _result_label(result: str) -> str:
	return {
		"*": "unfinished",
		"1-0": "White won",
		"0-1": "Black won",
		"1/2-1/2": "draw",
		"½-½": "draw",
	}.get(result, "result unknown")
