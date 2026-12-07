import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import resolve_move_notation
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineOptions
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.models import (
	ClockExpired,
	ClockSnapshot,
	GameEnded,
	MoveAccepted,
	MoveRejected,
	PlayerKind,
	SessionAction,
	SessionClosed,
	SessionStatus,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.offline import (
	OfflineGameSession,
	RestoredSessionState,
)


def _settings(opponent: OpponentKind = OpponentKind.HUMAN, color: PlayerColor = PlayerColor.WHITE, **kwargs):
	options = EngineOptions(path="stockfish.exe") if opponent is OpponentKind.ENGINE else None
	return GameSettings(opponent, color, engine_options=options, **kwargs)


def _moves(session: OfflineGameSession, *moves: str) -> None:
	events = []
	session.subscribe(events.append)
	for move in moves:
		request_id = session.request_move(move, session.snapshot.position_revision)
		assert any(isinstance(event, MoveAccepted) and event.request_id == request_id for event in events)


def test_session_starts_with_selected_color_and_engine_turn_when_human_is_black() -> None:
	session = OfflineGameSession(_settings(OpponentKind.ENGINE, PlayerColor.BLACK), random_color=lambda: True)
	assert session.snapshot.white.kind is PlayerKind.ENGINE
	assert session.snapshot.black.kind is PlayerKind.HUMAN
	assert session.snapshot.turn == "white"


def test_random_color_chooser_is_deterministic_and_starts_engine_when_needed() -> None:
	black_session = OfflineGameSession(_settings(OpponentKind.ENGINE, PlayerColor.RANDOM), random_color=lambda: False)
	white_session = OfflineGameSession(_settings(OpponentKind.ENGINE, PlayerColor.RANDOM), random_color=lambda: True)
	assert black_session.snapshot.turn == "white"
	assert black_session.snapshot.white.kind is PlayerKind.ENGINE
	assert white_session.snapshot.turn == "white"
	assert white_session.snapshot.white.kind is PlayerKind.HUMAN


def test_local_human_session_accepts_both_turns_and_rejects_stale_revision() -> None:
	session = OfflineGameSession(_settings())
	events = []
	session.subscribe(events.append)
	request_id = session.request_move("e2e4", 0)
	assert isinstance(events[-2], MoveAccepted)
	assert events[-2].request_id == request_id
	assert session.snapshot.position_revision == 1
	fen = session.snapshot.fen
	stale_request = session.request_move("e7e5", 0)
	assert isinstance(events[-1], MoveRejected)
	assert events[-1].request_id == stale_request
	assert session.snapshot.fen == fen
	_moves(session, "e7e5")
	assert session.snapshot.position_revision == 2


def test_lowercase_san_command_move_is_submitted_to_offline_session() -> None:
	session = OfflineGameSession(_settings())
	move = resolve_move_notation(session.snapshot.to_board_state().board, "nf3")

	session.request_move(move.uci(), session.snapshot.position_revision)

	assert session.snapshot.move_uci == ("g1f3",)
	assert session.snapshot.position_revision == 1


def test_engine_role_cannot_move_as_human_and_engine_actor_can_move() -> None:
	session = OfflineGameSession(_settings(OpponentKind.ENGINE, PlayerColor.BLACK))
	events = []
	session.subscribe(events.append)
	session.request_move("e2e4", 0)
	assert isinstance(events[-1], MoveRejected)
	assert session.snapshot.position_revision == 0
	session.request_move("e2e4", 0, actor=PlayerKind.ENGINE)
	assert isinstance(events[-2], MoveAccepted)
	assert session.snapshot.turn == "black"


@pytest.mark.parametrize("promotion", ["q", "r", "b", "n"])
def test_session_accepts_each_promotion_choice(promotion: str) -> None:
	session = OfflineGameSession(
		_settings(), initial_fen="4k3/P7/8/8/8/8/8/4K3 w - - 0 1"
	)
	events = []
	session.subscribe(events.append)
	request_id = session.request_move(f"a7a8{promotion}", 0)
	assert session.snapshot.move_uci == (f"a7a8{promotion}",)
	assert any(isinstance(event, MoveAccepted) and event.request_id == request_id for event in events)


def test_session_accepts_castling_and_en_passant() -> None:
	castle = OfflineGameSession(_settings(), initial_fen="r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1")
	castle.request_move("e1g1", 0)
	assert castle.snapshot.to_board_state().describe_square("f1").piece == "white rook"

	en_passant = OfflineGameSession(_settings(), initial_fen="4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 1")
	en_passant.request_move("e5d6", 0)
	assert en_passant.snapshot.to_board_state().describe_square("d5").piece is None
	assert en_passant.snapshot.move_history[-1].capture is True


def test_session_ends_on_checkmate_stalemate_and_insufficient_material() -> None:
	checkmate = OfflineGameSession(_settings())
	_moves(checkmate, "f2f3", "e7e5", "g2g4", "d8h4")
	assert checkmate.snapshot.status is SessionStatus.COMPLETED
	assert checkmate.snapshot.result is not None
	assert checkmate.snapshot.result.result == "0-1"
	assert checkmate.snapshot.result.termination == "checkmate"

	stalemate = OfflineGameSession(_settings(), initial_fen="7k/5Q2/6K1/8/8/8/8/8 b - - 0 1")
	assert stalemate.snapshot.result is not None
	assert stalemate.snapshot.result.termination == "stalemate"

	insufficient = OfflineGameSession(_settings(), initial_fen="4k3/8/8/8/8/8/8/4K3 w - - 0 1")
	assert insufficient.snapshot.result is not None
	assert insufficient.snapshot.result.termination == "insufficient material"


def test_claimable_draw_stays_active_until_explicit_claim() -> None:
	session = OfflineGameSession(_settings(), initial_fen="r3k3/8/8/8/8/8/8/R3K3 w - - 99 50")
	assert session.snapshot.status is SessionStatus.ACTIVE
	assert session.snapshot.result is None
	assert SessionAction.CLAIM_DRAW in session.snapshot.actions
	session.perform_action(SessionAction.CLAIM_DRAW)
	assert session.snapshot.result is not None
	assert session.snapshot.result.result == "1/2-1/2"
	assert session.snapshot.result.termination == "fifty-move rule"


def test_resignation_pause_resume_restart_and_terminal_move_rejection() -> None:
	session = OfflineGameSession(_settings())
	events = []
	session.subscribe(events.append)
	session.perform_action(SessionAction.PAUSE)
	assert session.snapshot.status is SessionStatus.PAUSED
	session.request_move("e2e4", session.snapshot.position_revision)
	assert isinstance(events[-1], MoveRejected)
	session.perform_action(SessionAction.RESUME)
	session.request_move("e2e4", session.snapshot.position_revision)
	session.perform_action(SessionAction.RESIGN)
	assert session.snapshot.result is not None
	assert session.snapshot.result.result == "1-0"
	events = []
	session.subscribe(events.append)
	session.request_move("e7e5", session.snapshot.position_revision)
	assert isinstance(events[-1], MoveRejected)
	session.perform_action(SessionAction.RESTART)
	assert session.snapshot.status is SessionStatus.ACTIVE
	assert session.snapshot.result is None
	assert session.snapshot.move_uci == ()


def test_undo_removes_one_local_ply_and_restores_previous_snapshot() -> None:
	session = OfflineGameSession(_settings())
	_moves(session, "e2e4", "e7e5")
	session.perform_action(SessionAction.UNDO)
	assert session.snapshot.move_uci == ("e2e4",)
	assert session.snapshot.turn == "black"


def test_engine_game_undo_removes_human_and_engine_plies_together() -> None:
	session = OfflineGameSession(_settings(OpponentKind.ENGINE, PlayerColor.WHITE))
	session.request_move("e2e4", 0)
	session.request_move("e7e5", 1, actor=PlayerKind.ENGINE)
	session.perform_action(SessionAction.UNDO)
	assert session.snapshot.move_uci == ()
	assert session.snapshot.turn == "white"


def test_clock_expiration_ends_once_and_rejects_later_moves() -> None:
	now = [5.0]
	session = OfflineGameSession(_settings(initial_seconds=2), monotonic=lambda: now[0])
	events = []
	session.subscribe(events.append)
	now[0] += 2
	session.poll_clock()
	assert session.snapshot.status is SessionStatus.COMPLETED
	assert session.snapshot.result is not None
	assert session.snapshot.result.result == "0-1"
	assert sum(isinstance(event, ClockExpired) for event in events) == 1
	ended = [event for event in events if isinstance(event, GameEnded)]
	assert len(ended) == 1
	session.poll_clock()
	assert len([event for event in events if isinstance(event, GameEnded)]) == 1


def test_session_close_is_idempotent_and_rejects_later_moves() -> None:
	session = OfflineGameSession(_settings())
	events = []
	session.subscribe(events.append)
	session.close()
	session.close()
	assert session.snapshot.status is SessionStatus.CLOSED
	assert session.snapshot.actions == frozenset()
	assert len([event for event in events if isinstance(event, SessionClosed)]) == 1
	session.request_move("e2e4", session.snapshot.position_revision)
	assert isinstance(events[-1], MoveRejected)


def _clock(white: float, black: float, active_side: str | None, increment: float = 0.0) -> ClockSnapshot:
	return ClockSnapshot(white, black, active_side, True, increment)


def _no_clock_reads() -> float:
	raise AssertionError("Restoring a session must not read the clock")


def test_restore_rebuilds_history_paused_without_reading_the_clock() -> None:
	state = RestoredSessionState(
		initial_fen=chess.STARTING_FEN,
		moves=("e2e4", "e7e5", "g1f3"),
		clock_history=(
			_clock(40.0, 60.0, "black", 2),
			_clock(40.0, 55.0, "white", 2),
			_clock(38.0, 55.0, "black", 2),
		),
		clock=_clock(38.0, 55.0, "black", 2),
	)

	session = OfflineGameSession.restore(_settings(initial_seconds=60, increment_seconds=2), state=state, monotonic=_no_clock_reads)

	assert session.snapshot.status is SessionStatus.PAUSED
	assert session.snapshot.move_uci == ("e2e4", "e7e5", "g1f3")
	assert session.snapshot.position_revision == 0
	assert session.snapshot.clock == _clock(38.0, 55.0, "black", 2)
	assert session.clock_history[1] == _clock(40.0, 55.0, "white", 2)
	session.perform_action(SessionAction.UNDO)
	assert session.snapshot.move_uci == ("e2e4", "e7e5")
	assert session.snapshot.clock is not None
	assert session.snapshot.clock.white_seconds == 40.0


def test_restore_normalizes_an_absent_active_side_so_the_clock_runs_after_resume() -> None:
	now = [0.0]
	state = RestoredSessionState(
		initial_fen=chess.STARTING_FEN,
		moves=("e2e4",),
		clock_history=(_clock(30.0, 30.0, None),),
		clock=_clock(30.0, 30.0, None),
	)
	session = OfflineGameSession.restore(_settings(initial_seconds=30), state=state, monotonic=lambda: now[0])

	assert session.snapshot.clock is not None and session.snapshot.clock.active_side == "black"
	session.perform_action(SessionAction.RESUME)
	now[0] = 3.0
	assert session.snapshot.clock is not None
	assert session.snapshot.clock.black_seconds == pytest.approx(27.0)


def test_restore_rejects_a_clock_active_on_the_wrong_side() -> None:
	state = RestoredSessionState(
		initial_fen=chess.STARTING_FEN,
		moves=("e2e4",),
		clock_history=(None,),
		clock=_clock(30.0, 30.0, "white"),
	)
	with pytest.raises(ValueError, match="active side"):
		OfflineGameSession.restore(_settings(initial_seconds=30), state=state)


def test_restore_rejects_a_clock_history_that_contradicts_the_board() -> None:
	state = RestoredSessionState(
		initial_fen=chess.STARTING_FEN,
		moves=("e2e4",),
		clock_history=(_clock(30.0, 30.0, "white"),),
		clock=_clock(30.0, 30.0, "white"),
	)
	with pytest.raises(ValueError, match="clock history"):
		OfflineGameSession.restore(_settings(initial_seconds=30), state=state)


def test_restore_rejects_illegal_or_partial_history() -> None:
	with pytest.raises(ValueError):
		RestoredSessionState(
			initial_fen=chess.STARTING_FEN,
			moves=("e2e4",),
			clock_history=(),
			clock=None,
		)
	state = RestoredSessionState(
		initial_fen=chess.STARTING_FEN,
		moves=("e2e4", "e2e4"),
		clock_history=(_clock(30.0, 30.0, "black"), _clock(30.0, 30.0, "white")),
		clock=_clock(30.0, 30.0, "white"),
	)
	with pytest.raises(ValueError, match="illegal"):
		OfflineGameSession.restore(_settings(initial_seconds=30), state=state)


def test_restore_rejects_clock_data_without_clock_settings() -> None:
	state = RestoredSessionState(
		initial_fen=chess.STARTING_FEN,
		moves=("e2e4",),
		clock_history=(_clock(30.0, 30.0, "black"),),
		clock=_clock(30.0, 30.0, "black"),
	)
	with pytest.raises(ValueError, match="clock settings"):
		OfflineGameSession.restore(_settings(), state=state)
