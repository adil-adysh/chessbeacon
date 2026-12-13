"""A watched broadcast board must never freeze while the round keeps moving."""

from __future__ import annotations

import sys

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import (
	parse_broadcast_pgn,
	parse_broadcast_round_details,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import SpectatorSession
from globalPlugins.accessibleLichess.accessible_lichess.sessions.broadcast_round import BroadcastRoundSession
from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorCursor

from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda
from tests.unit.test_broadcast_round_session import FakeExecutor, FakeScheduler, _championship_game

_ensure_fake_wx_and_nvda()

URL = "https://lichess.org/broadcast/event/round001/game0001"


def _game(moves: str, revision: int):
	from dataclasses import replace

	game = parse_broadcast_pgn(
		f'[Event "Round"]\n[GameURL "{URL}"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n{moves} *\n'
	)
	return replace(game, revision=revision)


class _Service:
	def start(self):
		pass

	def close(self, join_timeout=1.0):
		pass


def _dialog(round_session: BroadcastRoundSession):
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	from tests.support.analysis_intent import AnalysisIntentStub

	dialog = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dialog._broadcast_mode = True
	dialog._closing = False
	dialog.session = SpectatorSession("game0001")
	dialog.cursor = SpectatorCursor("game0001")
	dialog._broadcast_session = round_session
	dialog._last_snapshot = None
	dialog._speech_session_id = "broadcast-viewer"
	dialog._analysis_mode_state = type("Modes", (), {"mode": InteractionMode.VIEW})()
	dialog._analysis_branch = None
	dialog.analysis_orchestrator = AnalysisIntentStub()
	dialog._spectator_history = None
	dialog._pgn_text = ""
	dialog._time_control = None
	dialog.status_info = sys.modules["wx"].StaticText()
	dialog.connection_info = sys.modules["wx"].StaticText()
	dialog._broadcast_connection_status = "Connected."
	dialog._ensure_position_source = lambda: None
	dialog._is_displaying_live_source = lambda: True
	dialog._render_position = lambda **_kwargs: None
	dialog._update_game_info = lambda _snapshot: None
	dialog._update_history_controls = lambda: None
	dialog.stream = None
	dialog._sound_feedback = None
	dialog._last_connection = dialog.session.connection_state
	dialog._connection_revision = 0
	dialog._last_clock_render_at = float("-inf")
	dialog.spoken = []
	dialog._announce = lambda text, **_kwargs: dialog.spoken.append(text)
	return dialog


def _round_session():
	session = BroadcastRoundSession(lambda *_args: _Service())
	session.open_round(object(), "round001", account_id="user1")
	return session


def test_a_shorter_broadcast_snapshot_catches_the_board_up_instead_of_freezing(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", type("Config", (), {"conf": {}})())
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	session = _round_session()
	dialog = _dialog(session)
	base = session.apply_confirmed_game(_game("1. e4 e5", revision=1))
	assert base is not None
	spectator_dialogs.WatchGameDialog.apply_broadcast_game(dialog, base)
	assert dialog.cursor.validated_history().moves == ("e2e4", "e7e5")

	# Lichess rewrote the game and the new snapshot is shorter than what is shown;
	# the old code rejected it silently and the board stayed frozen forever.
	rewritten = _game("1. d4", revision=2)
	spectator_dialogs.WatchGameDialog.apply_broadcast_game(dialog, rewritten)

	assert dialog.cursor.validated_history().moves == ("d2d4",)
	assert dialog._last_snapshot is not None
	assert dialog._last_snapshot.revision == 2
	assert any("corrected this game" in text for text in dialog.spoken)


def test_the_timer_reconciles_a_broadcast_push_that_was_never_applied(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", type("Config", (), {"conf": {}})())
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	session = _round_session()
	dialog = _dialog(session)
	first = session.apply_confirmed_game(_game("1. e4", revision=1))
	assert first is not None
	spectator_dialogs.WatchGameDialog.apply_broadcast_game(dialog, first)

	# The round moves on and the pushed snapshot never reaches this dialog.
	second = session.apply_confirmed_game(_game("1. e4 e5", revision=2))
	assert second is not None
	assert dialog._last_snapshot.revision == first.revision

	spectator_dialogs.WatchGameDialog._poll_stream(dialog, None)

	assert dialog._last_snapshot.revision == second.revision
	assert dialog.cursor.validated_history().moves == ("e2e4", "e7e5")


def test_reconciliation_does_nothing_when_the_dialog_already_has_the_latest(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", type("Config", (), {"conf": {}})())
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	session = _round_session()
	dialog = _dialog(session)
	game = session.apply_confirmed_game(_game("1. e4", revision=1))
	assert game is not None
	spectator_dialogs.WatchGameDialog.apply_broadcast_game(dialog, game)
	dialog.spoken.clear()

	renders: list[object] = []
	dialog._render_position = lambda **_kwargs: renders.append(True)
	spectator_dialogs.WatchGameDialog._reconcile_broadcast_snapshot(dialog)

	assert dialog._last_snapshot.revision == game.revision
	assert renders == []
	assert dialog.spoken == []


@pytest.mark.parametrize("reviewing_history", [False, True])
def test_recovered_broadcast_moves_and_server_clock_reach_the_viewer(monkeypatch, reviewing_history):
	monkeypatch.setitem(sys.modules, "config", type("Config", (), {"conf": {}})())
	first = _game("1. e4 {[%clk 0:05:00]} e5 {[%clk 0:04:30]}", revision=1)
	latest = _game("1. e4 {[%clk 0:05:00]} e5 {[%clk 0:04:30]} 2. Nf3 {[%clk 0:04:55]}", revision=2)
	details = parse_broadcast_round_details({
		"round": {"id": "round001", "name": "Round", "url": URL},
		"games": [{
			"id": "game0001", "status": "*", "fen": latest.fen, "lastMove": "g1f3",
			"players": [{"clock": 29_500}, {"clock": 25_000}], "thinkTime": 22,
		}],
	})
	now = [10.0]
	executor, scheduler = FakeExecutor(), FakeScheduler()
	session = BroadcastRoundSession(
		lambda *_: _Service(), details_loader=lambda *_: details, pgn_loader=lambda *_: (latest,),
		executor=executor, scheduler=scheduler, clock=lambda: now[0],
	)
	session.open_round(object(), "round001")
	dialog = _dialog(session)
	dialog._is_displaying_live_source = lambda: dialog.cursor.view.following_live
	dialog.apply_broadcast_game(session.apply_confirmed_game(first))
	if reviewing_history:
		assert dialog.cursor.previous_move()
	dialog.spoken.clear()

	# No stream event or pushed dialog callback arrives. The same timer path used
	# by the viewer must pick up the recovered session snapshot and its clock.
	scheduler.fire()
	executor.run_next()
	dialog._poll_stream(None)

	assert dialog.cursor.validated_history().moves == ("e2e4", "e7e5", "g1f3")
	assert dialog.cursor.view.ply == (1 if reviewing_history else 3)
	assert dialog.cursor.view.following_live is not reviewing_history
	assert dialog.spoken == ([] if reviewing_history else ["White knight f3."])
	if reviewing_history:
		assert "Historical clocks at move 1: White 5:00" in dialog._clock_text(dialog._last_snapshot)
		assert dialog.cursor.return_to_live()
	assert "White 4:55, Black 3:48" in dialog._clock_text(dialog._last_snapshot)

	announcements = tuple(dialog.spoken)
	now[0] += 5
	dialog._poll_stream(None)
	assert dialog.cursor.view.ply == 3
	assert "White 4:55, Black 3:43" in dialog._clock_text(dialog._last_snapshot)
	assert tuple(dialog.spoken) == announcements


@pytest.mark.parametrize("reviewing_history", [False, True])
def test_leaving_engine_preview_restores_the_source_cursor_after_live_moves(monkeypatch, reviewing_history):
	from types import SimpleNamespace

	from globalPlugins.accessibleLichess.accessible_lichess.application.engine_line_viewer import (
		EngineLineViewer,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.application.sound_coordinator import (
		SoundCoordinator,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.application.sound_events import (
		SoundCue,
		SoundPreferences,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
	from globalPlugins.accessibleLichess.accessible_lichess.engine.models import Variation
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.sound_feedback_service import (
		SoundFeedbackService,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
		SpectatorAnalysisPositionSource,
	)

	from tests.support.headless_workspace import RecordingSoundSink

	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	session = _round_session()
	dialog = _dialog(session)
	dialog.position_source = None
	dialog.analysis_source = SpectatorAnalysisPositionSource(dialog.cursor, ChessController())
	dialog._focused_square = "e4"
	dialog._white_at_bottom = True
	dialog._view_snapshot_override = None
	dialog._variation_navigator = None
	dialog._can_analyze_mode = lambda: True
	dialog._focus_square = lambda _square: None
	dialog.engine_results = SimpleNamespace(Clear=lambda: None)
	dialog.engine_controller = SimpleNamespace(auto_analysis_enabled=False)
	dialog.analysis_status = sys.modules["wx"].StaticText()
	dialog.analysis_modes = SimpleNamespace(engine_line_origin_branch=None, clear_exploration_lines=lambda: None)
	sounds = RecordingSoundSink()
	dialog._sound_feedback = SoundFeedbackService(SoundCoordinator(sounds), SimpleNamespace(current=SoundPreferences))
	dialog.apply_broadcast_game(session.apply_confirmed_game(_game("1. e4 e5", revision=1)))
	if reviewing_history:
		assert dialog.cursor.previous_move()
	root = dialog.cursor.view
	uci = "b8c6" if reviewing_history else "f1c4"
	preview = EngineLineViewer(root.fen, (Variation(1, 0, None, (uci,), (), 12),), root.position_id)
	dialog._show_engine_line(preview)
	assert preview.move_forward()
	dialog._show_engine_line(preview)
	dialog._is_displaying_live_source = lambda: False
	dialog.spoken.clear()
	dialog.apply_broadcast_game(session.apply_confirmed_game(_game("1. e4 e5 2. Nf3", revision=2)))
	assert dialog._derive_display_position().position.fen == preview.board.fen()
	assert dialog.spoken == ["Live game. White knight f3."]
	assert [event.cue for event, _ in sounds.events] == [SoundCue.MOVE]
	dialog.apply_broadcast_game(session.apply_confirmed_game(_game("1. e4 e5 2. Nf3", revision=3)))
	assert dialog.spoken == ["Live game. White knight f3."]
	dialog.apply_broadcast_game(session.apply_confirmed_game(_game("1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 4. Bxc6", revision=4)))
	assert [event.cue for event, _ in sounds.events] == [SoundCue.MOVE, SoundCue.CAPTURE]
	assert dialog.spoken[-1] == "Live game. Black knight c6. White bishop b5. Black pawn a6. White bishop captures the black knight on c6."

	assert dialog._return_from_line_preview()
	assert dialog._derive_display_position().position.fen == dialog.cursor.view.fen
	assert dialog.analysis_source.position_id == dialog.cursor.position_id
	assert dialog.cursor.view.ply == (1 if reviewing_history else 7)


@pytest.mark.parametrize("reviewing_history", [False, True])
def test_returning_to_view_restores_the_live_or_reviewed_position(monkeypatch, reviewing_history) -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
		SpectatorAnalysisPositionSource,
	)

	monkeypatch.setitem(sys.modules, "config", type("Config", (), {"conf": {}})())
	session = _round_session()
	dialog = _dialog(session)
	dialog.position_source = None
	dialog.analysis_source = SpectatorAnalysisPositionSource(dialog.cursor, ChessController())
	dialog._variation_navigator = None
	dialog._view_snapshot_override = None
	dialog._focused_square = "e4"
	dialog._white_at_bottom = True
	dialog.apply_broadcast_game(session.apply_confirmed_game(_game("1. e4 e5", revision=1)))
	if reviewing_history:
		assert dialog.cursor.previous_move()
	saved = dialog._capture_view_snapshot()
	dialog.apply_broadcast_game(session.apply_confirmed_game(_game("1. e4 e5 2. Nf3", revision=2)))
	dialog._restore_view_snapshot(saved)
	dialog.apply_broadcast_game(session.apply_confirmed_game(_game("1. e4 e5 2. Nf3 Nc6", revision=3)))

	visible = dialog._derive_display_position().position
	assert visible.fen == (saved.fen if reviewing_history else dialog._last_snapshot.fen)
	assert dialog._focused_square == "e4"


def test_championship_clock_status_and_history_use_the_game_format(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", type("Config", (), {"conf": {}})())
	session = _round_session()
	dialog = _dialog(session)
	dialog.game_info = sys.modules["wx"].StaticText()
	game = _championship_game("40. Ng1 {[%clk 0:30:58]} Ng8 {[%clk 0:30:55]} 41. e4 {[%clk 0:31:12]}")
	dialog.apply_broadcast_game(session.apply_confirmed_game(game))
	assert dialog.cursor.previous_move()
	type(dialog)._update_game_info(dialog, dialog._last_snapshot)
	assert "120 minutes for 40 moves, then 30 minutes + 30 seconds per move" in dialog.game_info.GetLabel()
	assert "Historical clocks at move 40: White 30:58, Black 30:55" in dialog.game_info.GetLabel()

	dialog._announce_clock(historical=True)
	assert "Clocks after move 40, Black's move" in dialog.spoken[-1]
	dialog._announce_clock(detailed=True)
	assert "Time control. 120 minutes for 40 moves, then 30 minutes + 30 seconds per move." in dialog.spoken[-1]
