from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.online_game_recovery import (
	apply_recovered_terminal_event,
	terminal_event_from_pgn,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.models import OnlineGameSnapshot
from globalPlugins.accessibleLichess.accessible_lichess.lichess.online_session import OnlineGameSession


def _current(*, moves: tuple[str, ...] = ("e2e4",)) -> OnlineGameSnapshot:
	return OnlineGameSnapshot(
		game_id="recover01",
		player_color="white",
		opponent="Opponent",
		variant="standard",
		rated=True,
		moves=moves,
		fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
		turn="black",
		status="started",
		winner=None,
		draw_offered_by=None,
		revision=2,
	)


def _pgn(*, result: str = "1-0", site: str = "https://lichess.org/recover01") -> str:
	return (
		'[Event "Rated Blitz game"]\n'
		f'[Site "{site}"]\n'
		'[Variant "Standard"]\n'
		f'[Result "{result}"]\n\n'
		"1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 1-0\n"
	)


def test_completed_pgn_recovery_requires_matching_identity_and_extends_history() -> None:
	event = terminal_event_from_pgn("recover01", _current(), _pgn())
	assert event == {
		"type": "gameState",
		"moves": "e2e4 e7e5 g1f3 b8c6 f1b5 a7a6",
		"status": "unknownFinish",
		"winner": "white",
	}


@pytest.mark.parametrize(
	"game_id,current,pgn",
	[
		("different", _current(), _pgn()),
		("recover01", _current(), _pgn(site="https://lichess.org/other001")),
		("recover01", _current(moves=("d2d4",)), _pgn()),
		("recover01", _current(), _pgn(result="*").replace("a6 1-0", "a6 *")),
	],
)
def test_completed_pgn_recovery_rejects_unverified_exports(game_id, current, pgn) -> None:
	with pytest.raises(ValueError):
		terminal_event_from_pgn(game_id, current, pgn)


def test_completed_pgn_recovery_maps_authoritative_termination_reason() -> None:
	pgn = _pgn().replace('[Result "1-0"]', '[Result "1-0"]\n[Termination "Time forfeit"]')
	event = terminal_event_from_pgn("recover01", _current(), pgn)
	assert event["status"] == "outoftime"
	assert event["winner"] == "white"


def test_recovered_export_completes_a_finalizing_session() -> None:
	session = OnlineGameSession(object(), "me")
	assert session.apply_event({
		"type": "gameFull",
		"id": "recover01",
		"rated": True,
		"variant": {"key": "standard"},
		"clock": {"initial": 300_000, "increment": 0},
		"white": {"id": "me", "name": "Local"},
		"black": {"id": "opponent", "name": "Opponent"},
		"state": {"moves": "e2e4", "wtime": 299_000, "btime": 300_000, "status": "started"},
	})
	current = session.snapshot
	assert current is not None
	session.mark_finalizing()
	event = terminal_event_from_pgn("recover01", current, _pgn())
	completed = apply_recovered_terminal_event(session, "recover01", event)
	assert completed.status == "unknownFinish"
	assert completed.winner == "white"
	assert completed.moves == ("e2e4", "e7e5", "g1f3", "b8c6", "f1b5", "a7a6")
