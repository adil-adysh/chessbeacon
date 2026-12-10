"""A watched broadcast board must never freeze while the round keeps moving."""

from __future__ import annotations

import sys

from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import parse_broadcast_pgn
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import SpectatorSession
from globalPlugins.accessibleLichess.accessible_lichess.sessions.broadcast_round import BroadcastRoundSession
from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorCursor

from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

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


def test_stepping_onto_the_newest_move_says_that_the_board_follows_live_again(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", type("Config", (), {"conf": {}})())
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	session = _round_session()
	dialog = _dialog(session)
	dialog._view_snapshot_override = None
	dialog._suppress_auto_engine_speech = False
	dialog._leave_variation = lambda: None
	dialog._play_history_navigation_sound = lambda: None
	dialog._render_position = lambda *_args, **_kwargs: None
	dialog._announce_view = lambda **_kwargs: None
	game = session.apply_confirmed_game(_game("1. e4 e5", revision=1))
	assert game is not None
	spectator_dialogs.WatchGameDialog.apply_broadcast_game(dialog, game)
	assert dialog.cursor.previous_move() is True
	dialog.spoken.clear()

	spectator_dialogs.WatchGameDialog._next_move(dialog)

	assert dialog.cursor.view.following_live is True
	assert "Following the latest position." in dialog.spoken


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
