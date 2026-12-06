from dataclasses import FrozenInstanceError

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import MoveRecord
from globalPlugins.accessibleLichess.accessible_lichess.sessions.base import SessionEventBus
from globalPlugins.accessibleLichess.accessible_lichess.sessions.models import (
	ClockSnapshot,
	GameResult,
	PlayerKind,
	PlayerRole,
	PositionChanged,
	SessionAction,
	SessionSnapshot,
	SessionStatus,
	SessionType,
)


def test_session_snapshot_freezes_move_and_action_collections() -> None:
	move = MoveRecord("e2e4", "e4", "e2", "e4", "white", False, None, "white pawn", ("e2", "e4"))
	snapshot = SessionSnapshot(
		session_id="game-1",
		session_type=SessionType.OFFLINE,
		position_revision=1,
		initial_fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
		move_uci=["e2e4"],
		move_history=[move],
		white=PlayerRole("white", PlayerKind.HUMAN, "You"),
		black=PlayerRole("black", PlayerKind.HUMAN, "Opponent"),
		turn="black",
		status=SessionStatus.ACTIVE,
		result=None,
		actions={SessionAction.PAUSE},
		clock=ClockSnapshot(300, 300, active_side="black", paused=False),
	)
	assert snapshot.move_uci == ("e2e4",)
	assert snapshot.move_history == (move,)
	assert snapshot.actions == frozenset({SessionAction.PAUSE})
	with pytest.raises(FrozenInstanceError):
		snapshot.position_revision = 2
	with pytest.raises(AttributeError):
		snapshot.actions.add(SessionAction.RESIGN)


def test_event_unsubscribe_stops_future_delivery() -> None:
	bus = SessionEventBus()
	received = []
	listener = lambda event: received.append(event)
	unsubscribe = bus.subscribe(listener)
	bus.publish(PositionChanged("game-1", 1))
	unsubscribe()
	bus.publish(PositionChanged("game-1", 2))
	assert [(event.session_id, event.position_revision) for event in received] == [("game-1", 1)]


def test_failing_event_listener_does_not_block_other_subscribers(caplog) -> None:
	bus = SessionEventBus()
	received = []
	bus.subscribe(lambda _event: (_ for _ in ()).throw(RuntimeError("broken listener")))
	bus.subscribe(received.append)
	event = PositionChanged("game-1", 1)
	bus.publish(event)
	assert received == [event]
	assert "Session event listener failed" in caplog.text


def test_snapshot_rebuilds_an_independent_board_with_move_stack() -> None:
	move = MoveRecord("e2e4", "e4", "e2", "e4", "white", False, None, "white pawn", ("e2", "e4"))
	snapshot = SessionSnapshot(
		session_id="game-1",
		session_type=SessionType.OFFLINE,
		position_revision=1,
		initial_fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
		move_uci=("e2e4",),
		move_history=(move,),
		white=PlayerRole("white", PlayerKind.HUMAN, "You"),
		black=PlayerRole("black", PlayerKind.HUMAN, "Opponent"),
		turn="black",
		status=SessionStatus.ACTIVE,
		result=None,
		actions=frozenset(),
		clock=None,
	)
	board = snapshot.to_board_state()
	assert board.fen == snapshot.fen
	assert board.last_move is not None and board.last_move.uci == "e2e4"
	board.push_uci("e7e5")
	assert snapshot.fen.endswith("b KQkq - 0 1")


@pytest.mark.parametrize("seconds", [float("nan"), float("inf"), float("-inf"), True, "30"])
def test_clock_snapshot_rejects_non_finite_values(seconds: object) -> None:
	with pytest.raises(ValueError, match="finite"):
		ClockSnapshot(seconds, 30.0, "white", False)


@pytest.mark.parametrize(
	("result", "winner"),
	[
		("1-0", None),
		("1-0", "black"),
		("0-1", "white"),
		("1/2-1/2", "white"),
	],
)
def test_game_result_rejects_a_winner_that_contradicts_the_score(result: str, winner: str | None) -> None:
	with pytest.raises(ValueError, match="Winner"):
		GameResult(result, "resignation", winner)


@pytest.mark.parametrize(
	("result", "winner"),
	[("1-0", "white"), ("0-1", "black"), ("1/2-1/2", None)],
)
def test_game_result_accepts_consistent_scores(result: str, winner: str | None) -> None:
	assert GameResult(result, "resignation", winner).result == result

