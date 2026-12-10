"""Comprehensive regression tests for CB-54 through CB-63 and unified clock behavior."""

from __future__ import annotations

from types import SimpleNamespace

import chess
from globalPlugins.accessibleLichess.accessible_lichess.application.clock_models import (
	ClockAuthority,
	ClockFreshness,
	ClockMeasurement,
	ClockReading,
	ClockSource,
	ClockState,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.commands import (
	CommandKind,
	parse_board_command,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.synchronized_clock import (
	SynchronizedClock,
)
from globalPlugins.accessibleLichess.accessible_lichess.controller.keyboard import (
	KeyGesture,
	map_board_gesture,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import BroadcastGame
from globalPlugins.accessibleLichess.accessible_lichess.lichess.online_session import (
	OnlineGameSession,
)
from globalPlugins.accessibleLichess.accessible_lichess.offline.clock import GameClock
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.game_clock import (
	project_clock_reading,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.broadcast_round import (
	BroadcastRoundSession,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.models import (
	PlayerKind,
	SessionStatus,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.offline import OfflineGameSession


class _FakeMonotonic:
	def __init__(self, start: float = 100.0) -> None:
		self.now = start

	def __call__(self) -> float:
		return self.now

	def advance(self, seconds: float) -> float:
		self.now += seconds
		return self.now


def test_cb54_completed_broadcast_initializes_frozen_clocks():
	mono = _FakeMonotonic()
	session = BroadcastRoundSession(service_factory=lambda *a, **k: None, clock=mono)
	g1 = BroadcastGame(
		game_id="g1",
		white="White1",
		black="Black1",
		fen=chess.STARTING_FEN,
		fens=(chess.STARTING_FEN,),
		uci_moves=("e2e4", "e7e5"),
		last_move_san="e5",
		result="1-0",
		pgn="",
		white_clock_centiseconds=24000,
		black_clock_centiseconds=12000,
	)
	g2 = BroadcastGame(
		game_id="g2",
		white="White2",
		black="Black2",
		fen=chess.STARTING_FEN,
		fens=(chess.STARTING_FEN,),
		uci_moves=("d2d4",),
		last_move_san="d4",
		result="0-1",
		pgn="",
		white_clock_centiseconds=30000,
		black_clock_centiseconds=None,
	)
	session.install_completed_games("r1", (g1, g2))

	r1 = session.clock_reading("g1")
	assert r1 is not None
	assert r1.state is ClockState.COMPLETED
	assert r1.white_ms == 240_000
	assert r1.black_ms == 120_000

	mono.advance(60.0)
	r1_later = session.clock_reading("g1")
	assert r1_later is not None
	assert r1_later.white_ms == 240_000
	assert r1_later.black_ms == 120_000

	proj1 = project_clock_reading(r1_later)
	assert proj1.spoken_text == "Final recorded clocks. White, 4 minutes. Black, 2 minutes."

	r2 = session.clock_reading("g2")
	assert r2 is not None
	proj2 = project_clock_reading(r2)
	assert "White, 5 minutes." in proj2.spoken_text
	assert "Black, clock unavailable." in proj2.spoken_text
	session.close()


def test_cb55_initial_live_broadcast_ticks_for_the_side_to_move():
	mono = _FakeMonotonic()
	session = BroadcastRoundSession(service_factory=lambda *a, **k: None, clock=mono)
	g1 = BroadcastGame(
		game_id="g1",
		white="Carlsen",
		black="Nepomniachtchi",
		fen=chess.STARTING_FEN,
		fens=(chess.STARTING_FEN,),
		uci_moves=(),
		last_move_san=None,
		result="*",
		pgn="",
		white_clock_centiseconds=271200,
		black_clock_centiseconds=193800,
	)
	session.apply_stream_events((SimpleNamespace(kind="game", game=g1, received_at=mono.now),), generation=0)
	reading = session.clock_reading("g1")
	assert reading is not None
	assert reading.white_ms == 2_712_000
	assert reading.black_ms == 1_938_000
	# Starting position: White is to move, so White's clock counts down locally.
	assert reading.active_color == "white"
	mono.advance(15.0)
	reading2 = session.clock_reading("g1")
	assert reading2 is not None
	assert reading2.white_ms == 2_697_000
	assert reading2.black_ms == 1_938_000
	proj = project_clock_reading(reading2)
	assert proj.spoken_text.startswith("Estimated clocks.")
	assert "White, 44 minutes 57 seconds." in proj.spoken_text
	assert "Black, 32 minutes 18 seconds." in proj.spoken_text
	session.close()


def test_cb59_disconnected_clock_stops_decrementing_and_keeps_confirmed_baseline():
	mono = _FakeMonotonic()
	clock = SynchronizedClock(monotonic=mono)
	clock.synchronize(
		ClockMeasurement(
			game_id="online-1",
			white_ms=600_000,
			black_ms=480_000,
			active_color="white",
			revision=1,
			measurement_id="m1",
			received_at=mono.now,
			running=True,
			source=ClockSource.ONLINE_BOARD,
		)
	)
	mono.advance(10.0)
	clock.mark_disconnected()
	mono.advance(120.0)
	reading = clock.reading()
	assert reading is not None
	assert reading.state is ClockState.STALE
	assert reading.white_ms == 590_000
	assert reading.confirmed_white_ms == 600_000
	assert reading.confirmed_black_ms == 480_000
	proj = project_clock_reading(reading)
	assert "Connection lost. Last confirmed clocks." in proj.spoken_text
	assert "is running" not in proj.spoken_text

	# Reconnecting with fresh observation recovers even if numbers match
	assert clock.synchronize(
		ClockMeasurement(
			game_id="online-1",
			white_ms=590_000,
			black_ms=480_000,
			active_color="white",
			revision=1,
			measurement_id="m2",
			received_at=mono.now,
			running=True,
			source=ClockSource.ONLINE_BOARD,
			freshness=ClockFreshness.FRESH,
		)
	)
	mono.advance(5.0)
	recovered = clock.reading()
	assert recovered is not None
	assert recovered.state is ClockState.RUNNING
	assert recovered.white_ms == 585_000


def test_cb60_and_cb61_online_missing_clocks_and_terminal_completion():
	mono = _FakeMonotonic()
	session = OnlineGameSession(api=SimpleNamespace(), account_id="me", monotonic=mono)
	session.apply_event({
		"type": "gameFull",
		"id": "g-online",
		"variant": {"key": "standard"},
		"white": {"id": "me", "name": "Me"},
		"black": {"id": "opp", "name": "Opp"},
		"clock": {"initial": 300_000, "increment": 0},
		"state": {
			"type": "gameState",
			"moves": "",
			"wtime": 300_000,
			"btime": 300_000,
			"status": "started",
		},
	})
	mono.advance(5.0)
	# CB-60: White moves, but clock fields are absent in gameState
	session.apply_event({
		"type": "gameState",
		"moves": "e2e4",
		"status": "started",
	})
	r = session.clock.current_reading()
	assert r is not None
	assert r.state is ClockState.STALE
	mono.advance(20.0)
	r_later = session.clock.current_reading()
	assert r_later is not None
	# Must NOT continue decrementing White's clock after White already moved
	assert r_later.white_ms == r.white_ms

	# CB-61: Terminal event with final clock values marks clock COMPLETED (not PAUSED)
	session.apply_event({
		"type": "gameState",
		"moves": "e2e4 e7e5",
		"wtime": 295_000,
		"btime": 290_000,
		"status": "resign",
		"winner": "white",
	})
	final_r = session.clock.current_reading()
	assert final_r is not None
	assert final_r.state is ClockState.COMPLETED
	assert final_r.white_ms == 295_000
	assert final_r.black_ms == 290_000
	proj = project_clock_reading(final_r)
	assert proj.spoken_text.startswith("Final recorded clocks.")


def test_cb62_explicit_both_sides_untimed_and_historical_formatting():
	partial = ClockReading(
		game_id="g",
		white_ms=480_000,
		black_ms=None,
		active_color=None,
		state=ClockState.PAUSED,
		freshness=ClockFreshness.RETAINED,
		source=ClockSource.OFFICIAL_BROADCAST,
		measurement_id="m",
		received_at=0.0,
		precision_ms=10,
	)
	proj = project_clock_reading(partial)
	assert "White, 8 minutes." in proj.spoken_text
	assert "Black, clock unavailable." in proj.spoken_text

	untimed = ClockReading(
		game_id="g",
		white_ms=None,
		black_ms=None,
		active_color=None,
		state=ClockState.UNAVAILABLE,
		freshness=ClockFreshness.UNAVAILABLE,
		source=ClockSource.OFFLINE_LOCAL,
		measurement_id="u",
		received_at=0.0,
		precision_ms=1,
		authority=ClockAuthority.NONE,
		untimed=True,
	)
	assert project_clock_reading(untimed).spoken_text == "This game has no clock."
	assert project_clock_reading(None).spoken_text == "Clock information is not available yet."

	hist = ClockReading(
		game_id="g",
		white_ms=1_500_000,
		black_ms=1_200_000,
		active_color=None,
		state=ClockState.PAUSED,
		freshness=ClockFreshness.HISTORICAL,
		source=ClockSource.PGN_HISTORICAL,
		measurement_id="h",
		received_at=0.0,
		precision_ms=1000,
		history_ply=29,
	)
	assert project_clock_reading(hist, historical_move=29).spoken_text == (
		"Clocks after move 15, White's move. White, 25 minutes. Black, 20 minutes."
	)


def test_cb63_commands_and_keyboard_focus_dispatch():
	assert parse_board_command("c").kind is CommandKind.ANNOUNCE_CLOCK
	assert parse_board_command("clock").kind is CommandKind.ANNOUNCE_CLOCK
	assert parse_board_command("clock live").kind is CommandKind.ANNOUNCE_LIVE_CLOCK
	assert parse_board_command("clock history").kind is CommandKind.ANNOUNCE_HISTORICAL_CLOCK
	assert parse_board_command("clock status").kind is CommandKind.ANNOUNCE_CLOCK_STATUS

	# T works on board focus and engine controls focus, never when command input is focused
	assert map_board_gesture(KeyGesture("T"), board_focused=True, command_focused=False).name == "announce_clock"
	assert (
		map_board_gesture(
			KeyGesture("T"),
			board_focused=False,
			command_focused=False,
			engine_controls_focused=True,
		).name
		== "announce_clock"
	)
	assert map_board_gesture(KeyGesture("T"), board_focused=False, command_focused=True) is None


def test_offline_move_at_flagfall_awards_no_increment_and_rejects_move():
	mono = _FakeMonotonic()
	clock = GameClock(initial_seconds=10.0, increment_seconds=2.0, monotonic=mono)
	clock.start("white")
	mono.advance(10.0)
	assert clock.switch_turn("black") is False
	assert clock.remaining("white") == 0.0
	assert clock.flag_fallen() == "white"

	session = OfflineGameSession(
		GameSettings(
			opponent=OpponentKind.HUMAN,
			player_color=PlayerColor.WHITE,
			initial_seconds=10.0,
			increment_seconds=2.0,
		),
		monotonic=mono,
	)
	mono.advance(10.0)
	session.request_move("e2e4", session.snapshot.position_revision, actor=PlayerKind.HUMAN)
	assert session.snapshot.status is SessionStatus.COMPLETED
	assert len(session.snapshot.move_history) == 0
	reading = session.clock_reading()
	assert reading.state is ClockState.COMPLETED
	assert reading.white_ms == 0


def test_the_live_clock_label_ticks_even_when_the_view_is_pinned_at_the_latest_position(monkeypatch):
	"""The label at the current position is the live countdown, not a frozen value."""
	import sys

	from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import SpectatorSnapshot
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
		SpectatorCursor,
		SpectatorHistory,
	)

	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	if "config" not in sys.modules:
		monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	start = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
	after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
	mono = _FakeMonotonic()
	clock = SynchronizedClock(monotonic=mono)
	clock.synchronize(
		ClockMeasurement(
			game_id="b-1",
			white_ms=600_000,
			black_ms=480_000,
			active_color="black",
			revision=1,
			measurement_id="m-live",
			received_at=mono.now,
			running=True,
			source=ClockSource.OFFICIAL_BROADCAST,
			freshness=ClockFreshness.ESTIMATED,
			precision_ms=10,
		)
	)
	snapshot = SpectatorSnapshot(
		"b-1", after_e4, start, 1, "started", "e2e4", None, None, "standard", None, False,
		None, None, None, 1,
	)
	cursor = SpectatorCursor("b-1")
	cursor.install_snapshot_with_history(
		snapshot, SpectatorHistory((start, after_e4), ("e2e4",), None)
	)
	# End pins the view on the latest confirmed position; the board is still the
	# current position, so the label must keep counting down.
	assert cursor.latest_position() is True
	assert cursor.view.following_live is False
	assert cursor.view.ply == snapshot.turns

	dialog = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dialog._broadcast_mode = True
	dialog._variation_navigator = None
	dialog._analysis_branch = None
	dialog._view_snapshot_override = None
	dialog._last_snapshot = snapshot
	dialog.cursor = cursor
	dialog._broadcast_session = SimpleNamespace(
		clock_reading=lambda game_id: clock.reading() if game_id == "b-1" else None
	)

	now_text = spectator_dialogs.WatchGameDialog._clock_text(dialog, snapshot)
	mono.advance(10.0)
	later_text = spectator_dialogs.WatchGameDialog._clock_text(dialog, snapshot)

	assert "Estimated clocks" in now_text
	assert "Historical clocks" not in now_text
	assert "Black 8:00" in now_text
	assert "Black 7:50" in later_text, "the running side must count down locally"

	# An engine line preview must not steal or hide the game clock.
	dialog._variation_navigator = object()
	mono.advance(10.0)
	with_preview = spectator_dialogs.WatchGameDialog._clock_text(dialog, snapshot)
	assert "Estimated clocks" in with_preview
	assert "Black 7:40" in with_preview


def test_an_older_reviewed_ply_still_shows_its_confirmed_historical_clock(monkeypatch):
	import sys

	from globalPlugins.accessibleLichess.accessible_lichess.application.clock_models import ClockHistoryEntry
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import SpectatorSnapshot
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
		SpectatorCursor,
		SpectatorHistory,
	)

	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	if "config" not in sys.modules:
		monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	start = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
	after_e4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
	snapshot = SpectatorSnapshot(
		"b-1", after_e4, start, 1, "started", "e2e4", None, None, "standard", None, False,
		None, None, None, 1,
	)
	cursor = SpectatorCursor("b-1")
	cursor.install_snapshot_with_history(
		snapshot,
		SpectatorHistory(
			(start, after_e4),
			("e2e4",),
			None,
			(ClockHistoryEntry(0, 600_000, 480_000), ClockHistoryEntry(1, 600_000, 470_000)),
		),
	)
	assert cursor.previous_move() is True
	assert cursor.view.ply == 0

	dialog = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dialog._broadcast_mode = True
	dialog._variation_navigator = None
	dialog._analysis_branch = None
	dialog._view_snapshot_override = None
	dialog._last_snapshot = snapshot
	dialog.cursor = cursor
	dialog._broadcast_session = SimpleNamespace(clock_reading=lambda game_id: None)

	text = spectator_dialogs.WatchGameDialog._clock_text(dialog, snapshot)

	assert "Historical clocks at move 0" in text


def test_cb57_and_cb58_dialog_clock_queries_decoupled_from_history_cursor(monkeypatch):
	import sys

	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda
	before_ui = {k for k in sys.modules if ".ui." in k}
	_ensure_fake_wx_and_nvda()
	if "config" not in sys.modules:
		monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import AppMode
	from globalPlugins.accessibleLichess.accessible_lichess.ui import (
		spectator_dialogs,
		workspace_dialog,
	)

	# CB-57: Online game in workspace_dialog while reviewing history
	wdlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	wdlg._offline_only = False
	wdlg._review_only = False
	wdlg.controller = SimpleNamespace(mode=AppMode.ONLINE_GAME, online_history_ply=3)
	mono = _FakeMonotonic()
	online_clock = SynchronizedClock(monotonic=mono)
	online_clock.synchronize(
		ClockMeasurement(
			game_id="online-cb57",
			white_ms=260_000,
			black_ms=195_000,
			active_color="white",
			revision=4,
			measurement_id="m-cb57",
			received_at=mono.now,
			running=True,
			source=ClockSource.ONLINE_BOARD,
		)
	)
	wdlg._game_session = SimpleNamespace(clock=SimpleNamespace(current_reading=online_clock.reading))
	spoken: list[str] = []
	wdlg._announce = lambda msg, **_kw: spoken.append(msg)
	wdlg._announce_clock()
	assert len(spoken) == 1
	assert "White, 4 minutes 20 seconds." in spoken[0]
	assert "Black, 3 minutes 15 seconds." in spoken[0]
	assert "White's clock is running." in spoken[0]
	assert wdlg.controller.online_history_ply == 3  # cursor untouched

	# CB-58: Spectator dialog with uninitialized cursor (cursor.view raises RuntimeError)
	sdlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	sdlg._broadcast_mode = True
	sdlg._last_snapshot = SimpleNamespace(game_id="b-1")
	b_clock = SynchronizedClock(monotonic=mono)
	b_clock.synchronize(
		ClockMeasurement(
			game_id="b-1",
			white_ms=2_712_000,
			black_ms=1_938_000,
			active_color=None,
			revision=1,
			measurement_id="m-b1",
			received_at=mono.now,
			running=None,
			source=ClockSource.OFFICIAL_BROADCAST,
			freshness=ClockFreshness.RETAINED,
		)
	)
	sdlg._broadcast_session = SimpleNamespace(clock_reading=lambda gid: b_clock.reading() if gid == "b-1" else None)
	sdlg.session = SimpleNamespace(clock_reading=None)

	class _UninitializedCursor:
		@property
		def view(self):
			raise RuntimeError("No confirmed position available yet")

	sdlg.cursor = _UninitializedCursor()
	spec_spoken: list[str] = []
	sdlg._announce = lambda msg, **_kw: spec_spoken.append(msg)
	sdlg._announce_clock()
	assert "Last reported clocks." in spec_spoken[0]
	assert "White, 45 minutes 12 seconds." in spec_spoken[0]

	# Explicit historical query with uninitialized cursor does not raise RuntimeError
	sdlg._announce_clock(historical=True)
	assert spec_spoken[1] == "No clock was recorded at this position."
	for k in list(sys.modules):
		if ".ui." in k and k not in before_ui:
			sys.modules.pop(k, None)
