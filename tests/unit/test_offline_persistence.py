import os

import globalPlugins.accessibleLichess  # noqa: F401 - adds the bundled chess package to sys.path
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import InvalidPGNError, PGNReview
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineOptions
from globalPlugins.accessibleLichess.accessible_lichess.offline.archive import OfflineGameArchive
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.offline.persistence import (
	UnsupportedResumeError,
	_format_pgn_clock,
	parse_pgn_collection,
	resume_game,
	serialize_session,
	serialize_session_state,
	write_pgn_atomically,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.models import SessionStatus
from globalPlugins.accessibleLichess.accessible_lichess.sessions.offline import OfflineGameSession


def test_save_load_round_trip_preserves_moves_players_result_and_clock_metadata():
	now = [0.0]
	settings = GameSettings(
		OpponentKind.HUMAN,
		PlayerColor.WHITE,
		initial_seconds=60,
		increment_seconds=2,
		white_name="Ada",
		black_name="Turing",
	)
	session = OfflineGameSession(settings, monotonic=lambda: now[0])
	now[0] = 4
	session.request_move("e2e4", 0)
	now[0] = 9
	session.request_move("e7e5", 1)
	session.perform_action("pause")

	pgn = serialize_session(session)
	loaded = parse_pgn_collection(pgn)[0]

	assert loaded.error is None
	assert loaded.headers["White"] == "Ada"
	assert loaded.headers["Black"] == "Turing"
	assert loaded.headers["Result"] == "*"
	assert loaded.headers["TimeControl"] == "60+2"
	assert loaded.resumable is True
	assert loaded.review is not None
	assert loaded.review.move_count == 2
	assert loaded.review.move_history[0].san == "e4"
	assert loaded.review.move_history[1].san == "e5"
	assert "[%clk " in pgn
	assert "ChessBeaconWhiteSeconds" in pgn
	assert "ChessBeaconBlackSeconds" in pgn


def test_saved_engine_game_records_the_selected_engine_installation():
	settings = GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.WHITE,
		engine_options=EngineOptions(path="engine.exe", installation_id="opponent-engine"),
	)
	loaded = parse_pgn_collection(serialize_session(OfflineGameSession(settings)))[0]

	assert loaded.headers["ChessBeaconEngineInstallationId"] == "opponent-engine"


def test_load_collection_keeps_games_independent_and_reports_malformed_entries():
	collection = """
[Event "First"]
[Result "*"]

1. e4 *

[Event "Broken"]
[Result "*"]

1. e4 e5 2. e5 *

[Event "Third"]
[Result "*"]

1. d4 *
"""

	games = parse_pgn_collection(collection)

	assert len(games) == 3
	assert games[0].review is not None and games[0].review.move_count == 1
	assert games[1].error is not None
	assert games[1].resumable is False
	assert games[2].review is not None and games[2].review.move_count == 1
	assert games[0].review.move_history[0].san == "e4"
	assert games[2].review.move_history[0].san == "d4"


def test_collection_and_single_game_entry_points_agree_on_dropped_tokens():
	pgn = '[Event "Garbage"]\n[Result "*"]\n\n1. e4 e5 XyZ *'

	with pytest.raises(InvalidPGNError):
		PGNReview.from_text(pgn)

	games = parse_pgn_collection(pgn)

	assert len(games) == 1
	assert games[0].review is None
	assert games[0].error is not None


def test_collection_stops_after_untokenisable_movetext():
	collection = '[Event "First"]\n[Result "*"]\n\n1. e4 *\n\n[Event "Bad"]\n[Result "*"]\n\n1. d4 ZzZ **\n'

	games = parse_pgn_collection(collection)

	assert len(games) == 2
	assert games[0].review is not None and games[0].review.move_count == 1
	assert games[1].error is not None


def test_resume_unfinished_local_game_restores_paused_clock_and_full_move_stack():
	settings = GameSettings(
		OpponentKind.HUMAN,
		PlayerColor.WHITE,
		initial_seconds=90,
		increment_seconds=3,
		white_name="White",
		black_name="Black",
	)
	session = OfflineGameSession(settings)
	session.request_move("e2e4", 0)
	session.request_move("e7e5", 1)
	session.perform_action("pause")
	loaded = parse_pgn_collection(serialize_session(session))[0]

	resumed = resume_game(loaded, settings)

	assert resumed.snapshot.status is SessionStatus.PAUSED
	assert resumed.snapshot.move_uci == ("e2e4", "e7e5")
	assert resumed.snapshot.fen == session.snapshot.fen
	assert resumed.snapshot.clock is not None and resumed.snapshot.clock.paused
	assert resumed.snapshot.clock.white_seconds == pytest.approx(session.snapshot.clock.white_seconds)
	assert resumed.snapshot.clock.black_seconds == pytest.approx(session.snapshot.clock.black_seconds)
	assert len(resumed.clock_history) == 2
	assert resumed.clock_history[0] is not None
	assert resumed.clock_history[0].white_seconds == pytest.approx(session.clock_history[0].white_seconds, abs=0.01)
	assert resumed.clock_history[0].black_seconds == pytest.approx(session.clock_history[0].black_seconds, abs=0.01)
	assert resumed.clock_history[1] is not None
	assert resumed.clock_history[1].white_seconds == pytest.approx(session.clock_history[1].white_seconds, abs=0.01)
	assert resumed.clock_history[1].black_seconds == pytest.approx(session.clock_history[1].black_seconds, abs=0.01)
	resumed.perform_action("undo")
	session.perform_action("undo")
	assert resumed.snapshot.fen == session.snapshot.fen
	assert resumed.snapshot.clock.white_seconds == pytest.approx(session.snapshot.clock.white_seconds, abs=0.01)
	assert resumed.snapshot.clock.black_seconds == pytest.approx(session.snapshot.clock.black_seconds, abs=0.01)


def test_completed_or_unsupported_game_cannot_be_resumed():
	completed = parse_pgn_collection('[Event "Done"]\n[Result "1-0"]\n\n1. f3 e5 2. g4 Qh4# 1-0')[0]
	assert completed.resumable is False
	with pytest.raises(UnsupportedResumeError):
		resume_game(completed, GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	terminal_with_unfinished_header = parse_pgn_collection(
		'[Event "Terminal"]\n[Result "*"]\n\n1. f3 e5 2. g4 Qh4# *'
	)[0]
	assert terminal_with_unfinished_header.resumable is False

	unsupported = parse_pgn_collection(
		'[Event "Remote"]\n[Result "*"]\n[ChessBeaconSessionType "online"]\n\n1. e4 *'
	)[0]
	assert unsupported.resumable is False
	with pytest.raises(UnsupportedResumeError):
		resume_game(unsupported, GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))


def test_completed_game_serialization_preserves_result_and_termination():
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	for uci in ("f2f3", "e7e5", "g2g4", "d8h4"):
		snapshot = session.snapshot
		role = snapshot.white if snapshot.turn == "white" else snapshot.black
		session.request_move(uci, snapshot.position_revision, actor=role.kind)

	loaded = parse_pgn_collection(serialize_session(session))[0]

	assert loaded.headers["Result"] == "0-1"
	assert loaded.headers["Termination"] == "checkmate"
	assert loaded.resumable is False


def test_review_seek_and_return_do_not_mutate_live_session():
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	session.request_move("e2e4", 0)
	session.request_move("e7e5", 1)
	before = session.snapshot
	loaded = parse_pgn_collection(serialize_session(session))[0]

	assert loaded.review is not None
	loaded.review.seek(0)
	loaded.review.seek(2)
	assert session.snapshot == before


def test_resumed_analysis_board_is_paused_but_can_resume_without_a_clock():
	session = OfflineGameSession(GameSettings(
		OpponentKind.HUMAN,
		PlayerColor.WHITE,
		analysis_only=True,
	))
	session.request_move("e2e4", 0)
	session.perform_action("pause")
	loaded = parse_pgn_collection(serialize_session(session))[0]

	resumed = resume_game(loaded, GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))

	assert resumed.settings.analysis_only is True
	assert resumed.snapshot.status is SessionStatus.PAUSED
	assert resumed.snapshot.clock is None
	resumed.perform_action("resume")
	resumed.request_move("e7e5", resumed.snapshot.position_revision)
	assert resumed.snapshot.move_uci == ("e2e4", "e7e5")


def test_engine_game_can_resume_only_with_an_engine_configuration():
	settings = GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.WHITE,
		engine_options=EngineOptions(path="stockfish.exe"),
	)
	session = OfflineGameSession(settings)
	session.request_move("e2e4", 0)
	session.request_move("e7e5", 1, actor="engine")
	session.perform_action("pause")
	loaded = parse_pgn_collection(serialize_session(session))[0]

	assert resume_game(loaded, settings).snapshot.move_uci == ("e2e4", "e7e5")
	with pytest.raises(ValueError):
		resume_game(loaded, GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))


def test_resumed_game_is_not_charged_time_for_restoring_a_long_short_clock_game():
	"""A save with one second on the clock and many moves must resume at the saved values."""
	settings = GameSettings(
		OpponentKind.HUMAN,
		PlayerColor.WHITE,
		initial_seconds=1,
		increment_seconds=0,
	)
	source_moves = ["e2e4", "e7e5", "g1f3", "b8c6", "f1c4", "g8f6", "d2d3", "f8c5"]
	session = OfflineGameSession(settings)
	for move in source_moves:
		session.request_move(move, session.snapshot.position_revision)
	session.perform_action("pause")
	saved_clock = session.snapshot.clock

	loaded = parse_pgn_collection(serialize_session(session))[0]

	assert loaded.clock_snapshot is not None
	assert loaded.clock_snapshot.white_seconds <= 1.0
	resumed = resume_game(loaded, settings)

	assert resumed.snapshot.status is SessionStatus.PAUSED
	assert resumed.snapshot.move_uci == tuple(source_moves)
	assert resumed.snapshot.clock is not None
	assert resumed.snapshot.clock.white_seconds == pytest.approx(saved_clock.white_seconds)
	assert resumed.snapshot.clock.black_seconds == pytest.approx(saved_clock.black_seconds)
	assert resumed.snapshot.result is None


def test_resume_rejects_a_saved_clock_active_on_the_other_side():
	settings = GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, initial_seconds=60, increment_seconds=1)
	session = OfflineGameSession(settings)
	session.request_move("e2e4", session.snapshot.position_revision)
	session.perform_action("pause")
	pgn = serialize_session(session).replace(
		'[ChessBeaconClockActiveSide "black"]',
		'[ChessBeaconClockActiveSide "white"]',
	)

	loaded = parse_pgn_collection(pgn)[0]

	assert loaded.clock_snapshot is not None and loaded.clock_snapshot.active_side == "white"
	with pytest.raises(UnsupportedResumeError, match="active side"):
		resume_game(loaded, settings)


def test_resume_normalizes_a_missing_active_side_header():
	settings = GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, initial_seconds=60, increment_seconds=1)
	session = OfflineGameSession(settings)
	session.request_move("e2e4", session.snapshot.position_revision)
	session.perform_action("pause")
	pgn = serialize_session(session).replace('[ChessBeaconClockActiveSide "black"]', '[ChessBeaconClockActiveSide ""]')

	resumed = resume_game(parse_pgn_collection(pgn)[0], settings)

	assert resumed.snapshot.clock is not None
	assert resumed.snapshot.clock.active_side == "black"
	assert resumed.snapshot.clock.paused


def test_failed_parse_leaves_active_session_unchanged():
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	session.request_move("e2e4", 0)
	before = session.snapshot

	games = parse_pgn_collection('[Event "Bad"]\n[Result "*"]\n\n1. e4 e5 2. e5 *')

	assert games[0].error is not None
	assert session.snapshot == before

@pytest.mark.parametrize(
	("seconds", "expected"),
	[
		(0, "0:00:00.00"),
		(0.006, "0:00:00.01"),
		(59.999, "0:01:00.00"),
		(60, "0:01:00.00"),
		(3599.999, "1:00:00.00"),
		(3600, "1:00:00.00"),
		(-1, "0:00:00.00"),
	],
)
def test_pgn_clock_rounds_centiseconds_before_splitting(seconds, expected):
	assert _format_pgn_clock(seconds) == expected


def test_serialize_session_state_matches_serialize_session():
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	assert serialize_session_state(session.persistence_state()) == serialize_session(session)


def test_atomic_pgn_write_replaces_destination_without_leftover_temp_files(tmp_path):
	path = tmp_path / "game.pgn"
	path.write_text("old", encoding="utf-8")

	write_pgn_atomically(path, "new")

	assert path.read_text(encoding="utf-8") == "new"
	assert [entry.name for entry in tmp_path.iterdir()] == ["game.pgn"]


def test_atomic_pgn_write_failure_preserves_the_previous_file(tmp_path, monkeypatch):
	path = tmp_path / "game.pgn"
	path.write_text("old", encoding="utf-8")

	def fail_replace(*_args):
		raise OSError("disk full")

	monkeypatch.setattr(os, "replace", fail_replace)
	with pytest.raises(OSError):
		write_pgn_atomically(path, "new")

	assert path.read_text(encoding="utf-8") == "old"
	assert [entry.name for entry in tmp_path.iterdir()] == ["game.pgn"]


def test_offline_archive_persists_games_for_later_review(tmp_path):
	session = OfflineGameSession(
		GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, white_name="Ada", black_name="Turing"),
		session_id="local-session-1",
	)
	session.request_move("e2e4", 0)
	session.perform_action("resign")
	archive = OfflineGameArchive(tmp_path / "offline_games")

	path = archive.save_state(session.snapshot.session_id, session.persistence_state())
	loaded = archive.load_all()

	assert path.exists()
	assert len(loaded) == 1
	assert loaded[0].headers["White"] == "Ada"
	assert loaded[0].headers["Result"] != "*"
	assert loaded[0].review is not None
	assert loaded[0].review.move_count == 1


def test_offline_archive_returns_empty_when_no_games_are_saved(tmp_path):
	assert OfflineGameArchive(tmp_path / "missing").load_all() == ()
