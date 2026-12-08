from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_models import (
	BroadcastEventStatus,
	BroadcastGame,
	BroadcastGameStatus,
	BroadcastGameSummary,
	BroadcastLinkKind,
	BroadcastPlayer,
	BroadcastRound,
	BroadcastRoundStatus,
	BroadcastTournament,
	MetadataCompleteness,
	parse_broadcast_url,
)


def _round(**kwargs) -> BroadcastRound:
	ongoing = kwargs.pop("ongoing", False)
	return BroadcastRound(
		"round001",
		"Round 1",
		"round-1",
		"https://lichess.org/broadcast/round/round001",
		ongoing,
		**kwargs,
	)


def test_round_status_distinguishes_live_scheduled_waiting_and_finished() -> None:
	assert _round(ongoing=True).status is BroadcastRoundStatus.LIVE
	assert _round(starts_at=100).status is BroadcastRoundStatus.UPCOMING
	assert _round(awaiting_previous_round=True).status is BroadcastRoundStatus.AWAITING_PREVIOUS_ROUND
	assert _round(finished_at=100).status is BroadcastRoundStatus.COMPLETED
	assert _round().status is BroadcastRoundStatus.UNKNOWN


def test_event_status_comes_from_available_rounds_and_preview_is_explicit() -> None:
	event = BroadcastTournament("tour0001", "Event", "event", "https://lichess.org", (_round(ongoing=True),))
	preview = BroadcastTournament(
		"tour0001", "Event", "event", "https://lichess.org", (), metadata_completeness=MetadataCompleteness.PREVIEW
	)

	assert event.status is BroadcastEventStatus.LIVE
	assert preview.status is BroadcastEventStatus.UNKNOWN
	assert preview.rounds_complete is False


def test_game_summary_has_no_authoritative_chess_history() -> None:
	summary = BroadcastGameSummary(
		game_id="game0001",
		white=BroadcastPlayer("Player A", title="GM", rating=2700),
		black=BroadcastPlayer("Player B", federation="USA"),
		status=BroadcastGameStatus.UNFINISHED,
		white_clock_centiseconds=120000,
	)

	assert summary.white.name == "Player A"
	assert summary.white.rating == 2700
	assert not hasattr(summary, "fens")
	assert not hasattr(summary, "uci_moves")


def test_validated_game_history_retains_initial_position_and_starting_turn() -> None:
	game = BroadcastGame(
		game_id="game0001",
		white="Player A",
		black="Player B",
		fen="fen",
		fens=("fen",),
		uci_moves=(),
		last_move_san=None,
		result="*",
		pgn="*",
		initial_fen="fen",
		starting_turn="black",
	)

	assert game.initial_fen == "fen"
	assert game.starting_turn == "black"


def test_broadcast_url_parser_accepts_event_round_and_game_routes() -> None:
	event = parse_broadcast_url("https://lichess.org/broadcast/fide-world-championship/laGyMZbx")
	assert event.kind is BroadcastLinkKind.EVENT
	assert event.tournament_id == "laGyMZbx"
	round_link = parse_broadcast_url(
		"https://www.lichess.org/broadcast/fide-world-championship/round-1/02SIFgEq"
	)
	assert round_link.kind is BroadcastLinkKind.ROUND
	assert round_link.round_id == "02SIFgEq"
	game = parse_broadcast_url(
		"https://lichess.org/broadcast/fide-world-championship/round-1/02SIFgEq/DPdTyRPt"
	)
	assert game.kind is BroadcastLinkKind.GAME
	assert game.game_id == "DPdTyRPt"


@pytest.mark.parametrize(
	"value",
	(
		"http://lichess.org/broadcast/event/laGyMZbx",
		"https://lichess.org.evil.example/broadcast/event/laGyMZbx",
		"https://user@lichess.org/broadcast/event/laGyMZbx",
		"https://lichess.org:8443/broadcast/event/laGyMZbx",
		"https://lichess.org/broadcast/event/laGyMZbx?next=https://example.com",
		"https://lichess.org/broadcast/event/not-an-id",
		"https://lichess.org/game/game0001",
	),
)
def test_broadcast_url_parser_rejects_untrusted_or_malformed_routes(value: str) -> None:
	with pytest.raises(ValueError):
		parse_broadcast_url(value)
