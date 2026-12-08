from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_models import (
	BroadcastGame,
	BroadcastRound,
	BroadcastTournament,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.broadcast_labels import (
	describe_broadcast_game_details,
	format_broadcast_game,
	format_broadcast_round,
	format_broadcast_tournament,
)


def test_broadcast_labels_are_derived_in_presentation_layer() -> None:
	round_item = BroadcastRound(
		"round001", "Round 1", "round-1", "https://lichess.org", True
	)
	tournament = BroadcastTournament(
		"tour0001", "Championship", "championship", "https://lichess.org", (round_item,)
	)
	game = BroadcastGame(
		"game0001", "White", "Black", "fen", (), (), None, "1-0", "*",
		white_title="GM", white_rating=2750, white_federation="IND", white_clock_centiseconds=6150,
	)

	assert format_broadcast_round(round_item) == "Round 1, live"
	assert format_broadcast_tournament(tournament) == "Championship, 1 rounds"
	assert format_broadcast_game(game) == "GM White (2750) versus Black, White won"
	assert "game0001" not in format_broadcast_game(game)
	assert describe_broadcast_game_details(game) == (
		"White: GM White (2750), IND, clock 1:01. Black: Black. Result: White won."
	)
