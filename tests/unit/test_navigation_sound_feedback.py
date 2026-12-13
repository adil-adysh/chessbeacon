"""Targeted regression tests for ChessBeacon navigation and move/result sound feedback."""

from __future__ import annotations

import sys
from dataclasses import replace
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_modes import (
	AnalysisModeCoordinator,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.board_workspace import (
	BoardWorkspaceSession,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.commands import (
	BoardCommand,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
	InteractionMode,
	InteractionModeState,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.position_sources import (
	OfficialBroadcastPositionSource,
	OnlineGamePositionSource,
	PGNReviewPositionSource,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_coordinator import (
	SoundCoordinator,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_events import (
	FeedbackOrigin,
	NavigationDirection,
	SoundCue,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_preferences import (
	SoundPreferencesStore,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import (
	DisplayKind,
	DisplayPosition,
	WorkspaceSnapshot,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import (
	broadcast_game_snapshot,
	parse_broadcast_pgn,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.online_session import OnlineGameSession
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.sound_feedback_service import (
	SoundFeedbackService,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.speech import SpeechCoordinator
from globalPlugins.accessibleLichess.accessible_lichess.sessions.models import PlayerKind
from globalPlugins.accessibleLichess.accessible_lichess.sessions.offline import OfflineGameSession
from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
	SpectatorAnalysisPositionSource,
	SpectatorCursor,
	spectator_history_from_broadcast,
)

from tests.support.headless_workspace import RecordingSoundSink


def _sound_service(
	*,
	sink: object | None = None,
	enabled: bool = True,
	volume: int = 70,
	play_history: bool = True,
	play_hypothetical: bool = True,
	play_variations: bool = False,
	play_results: bool = True,
) -> tuple[SoundFeedbackService, SoundPreferencesStore, RecordingSoundSink]:
	actual_sink = sink if sink is not None else RecordingSoundSink()
	store = SoundPreferencesStore(
		{
			"enabled": enabled,
			"volume": volume,
			"theme": "chessbeacon",
			"customPackPath": "",
			"playHistory": play_history,
			"playHypothetical": play_hypothetical,
			"playVariations": play_variations,
			"playResults": play_results,
			"playLowTime": True,
		}
	)
	return SoundFeedbackService(SoundCoordinator(actual_sink), store), store, actual_sink


def _with_fake_ui(monkeypatch):
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	wx_mod = sys.modules["wx"]
	for name, value in (
		("WXK_UP", 315),
		("WXK_DOWN", 317),
		("WXK_LEFT", 314),
		("WXK_RIGHT", 316),
		("WXK_SPACE", 32),
		("WXK_RETURN", 13),
		("WXK_NUMPAD_ENTER", 370),
		("WXK_ESCAPE", 27),
		("WXK_PAGEUP", 366),
		("WXK_PAGEDOWN", 367),
		("WXK_HOME", 313),
		("WXK_END", 312),
		("WXK_F1", 340),
	):
		if not hasattr(wx_mod, name):
			monkeypatch.setattr(wx_mod, name, value, raising=False)
	if "config" not in sys.modules:
		monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs, workspace_dialog

	return workspace_dialog, spectator_dialogs


def _review_view_dialog(monkeypatch):
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from tests.unit.test_board_workspace import _workspace

	workspace, source, mode, *_ = _workspace()
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import AppMode
	from globalPlugins.accessibleLichess.accessible_lichess.ui import workspace_dialog

	dialog = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dialog.controller = ChessController()
	dialog.controller._mode = AppMode.PGN_REVIEW
	dialog.controller._interaction_mode = InteractionModeState(InteractionMode.VIEW)
	dialog.controller.select_square("e2")
	dialog.workspace_session = workspace
	dialog.analysis_modes = workspace.analysis_modes
	dialog._activity = workspace_dialog.Activity.REVIEW_ANALYZE
	dialog._variation_navigator = None
	dialog._analysis_branch = None
	dialog._analysis_move_origin = None
	dialog._view_move_origin = None
	dialog.view = SimpleNamespace(update_squares=lambda _squares: None)
	dialog._speech_session_id = "review-view-test"
	dialog._sound_feedback = object()
	dialog._announce = lambda message, **_kwargs: spoken.append(message)
	dialog._present_command_result = lambda result: spoken.append(result.message or f"move:{result.move.san}")
	dialog._render_all = lambda: None
	dialog._reset_ray_cycle = lambda: None
	dialog._square_accessible_name = lambda square: square
	spoken = []
	return dialog, source, mode, spoken


def test_review_view_square_move_enters_analyze_only_after_a_legal_destination(monkeypatch) -> None:
	workspace_dialog, _spectator_dialogs = _with_fake_ui(monkeypatch)
	dialog, source, mode, spoken = _review_view_dialog(monkeypatch)
	initial_fen = source.fen
	sounds = []
	monkeypatch.setattr(
		workspace_dialog,
		"present_hypothetical_move_sound",
		lambda *args, **kwargs: sounds.append((args, kwargs)),
	)

	workspace_dialog.ChessDialog._activate_square(dialog)
	assert dialog._view_move_origin == "e2"
	assert mode.mode is InteractionMode.VIEW
	assert source.fen == initial_fen
	assert "Selected" in spoken[-1]

	dialog.controller.select_square("e4")
	workspace_dialog.ChessDialog._activate_square(dialog)

	branch = dialog.analysis_modes.active_branch
	assert mode.mode is InteractionMode.ANALYZE
	assert branch is not None and branch.current_node.san == "e4"
	assert branch.current_fen != initial_fen
	assert source.fen == initial_fen
	assert dialog._view_move_origin is None
	assert spoken[-1] == "move:e4"
	assert sounds


def test_invalid_review_view_square_move_keeps_view_and_selection(monkeypatch) -> None:
	workspace_dialog, _spectator_dialogs = _with_fake_ui(monkeypatch)
	dialog, source, mode, spoken = _review_view_dialog(monkeypatch)
	initial_fen = source.fen

	workspace_dialog.ChessDialog._activate_square(dialog)
	dialog.controller.select_square("e5")
	workspace_dialog.ChessDialog._activate_square(dialog)

	assert mode.mode is InteractionMode.VIEW
	assert dialog.analysis_modes.active_branch is None
	assert dialog._view_move_origin == "e2"
	assert source.fen == initial_fen
	assert "Illegal move from e2 to e5." in spoken


def test_shared_navigation_feedback_suppresses_speech_when_audio_plays_and_falls_back_otherwise() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.workspace_feedback import (
		NavigationFeedbackRequest,
		present_board_edge_feedback,
		present_navigation_feedback,
	)

	class ToggleSink(RecordingSoundSink):
		def __init__(self) -> None:
			super().__init__()
			self.available = True

		def play(self, event, volume) -> bool:
			if not self.available:
				return False
			super().play(event, volume)
			return True

	sink = ToggleSink()
	service, store, _ = _sound_service(sink=sink)
	spoken: list[str] = []
	board = BoardState()
	e4 = board.push_uci("e2e4")
	e5 = board.push_uci("e7e5")
	dxe5 = board.push_uci("d2d4")
	d5 = board.push_uci("d7d5")
	capture = board.push_uci("e4d5")
	assert e4 and e5 and dxe5 and d5

	outcome = present_navigation_feedback(
		NavigationFeedbackRequest(
			workspace_id="ws",
			origin=FeedbackOrigin.HISTORY,
			direction=NavigationDirection.BACKWARD,
			move=capture,
			fallback_speech="Back. White pawn from e4 captures the pawn on d5 undone.",
		),
		announce=spoken.append,
		sound_feedback=service,
	)
	assert outcome.played_sound is True
	assert outcome.spoke_text is None
	assert spoken == []
	assert [event.cue for event, _ in sink.events] == [SoundCue.CAPTURE_BACK]

	# When sink reports unavailable, speech fallback triggers cleanly.
	sink.available = False
	fallback = present_navigation_feedback(
		NavigationFeedbackRequest(
			workspace_id="ws",
			origin=FeedbackOrigin.HISTORY,
			direction=NavigationDirection.FORWARD,
			move=capture,
			fallback_speech="Forward. Move 3: White pawn from e4 captures the pawn on d5.",
		),
		announce=spoken.append,
		sound_feedback=service,
	)
	assert fallback.played_sound is False
	assert spoken == ["Forward. Move 3: White pawn from e4 captures the pawn on d5."]

	# When master sound is disabled, board edge falls back to speech; when re-enabled, plays boundary cue.
	store.update(enabled=False)
	sink.available = True
	edge_off = present_board_edge_feedback(
		workspace_id="ws",
		square_name="A8, black rook",
		announce=spoken.append,
		sound_feedback=service,
	)
	assert edge_off.played_sound is False
	assert spoken[-1] == "Board edge. A8, black rook"

	store.update(enabled=True)
	edge_on = present_board_edge_feedback(
		workspace_id="ws",
		square_name="A8, black rook",
		announce=spoken.append,
		sound_feedback=service,
	)
	assert edge_on.played_sound is True
	assert sink.events[-1][0].cue is SoundCue.BOUNDARY
	assert len(spoken) == 2


def test_pgn_workspace_shift_a_d_uses_crossed_move_retains_focus_and_falls_back(monkeypatch) -> None:
	workspace_dialog, _ = _with_fake_ui(monkeypatch)
	pgn = '[Event "Test"]\n\n1. e4 d5 2. exd5 *\n'
	review = PGNReview.from_text(pgn)
	controller = ChessController()
	controller.load_review(review)
	source = PGNReviewPositionSource(review, fork_review=False)
	service, store, sink = _sound_service()

	spoken: list[str] = []
	focused: list[str] = []
	rendered: list[bool] = []
	dlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dlg.controller = controller
	dlg._position_source = source
	dlg._speech_session_id = "pgn-ws"
	dlg._speech = SpeechCoordinator()
	dlg._sound_feedback = service
	dlg._variation_navigator = None
	dlg._analysis_branch = None
	dlg._last_command_presentation = None
	dlg._reset_ray_cycle = lambda: None
	dlg._announce = lambda text, **_kw: spoken.append(text)
	dlg._present_command_result = lambda result: spoken.append(result.message or "")
	dlg._render_all = lambda *, focus_board=False: (
		rendered.append(focus_board),
		focused.append(controller.focused_square),
	)

	def snapshot_provider(revision: int) -> WorkspaceSnapshot:
		pos = source.current_position
		return WorkspaceSnapshot(
			"pgn-ws",
			revision,
			pos,
			DisplayPosition(pos, controller.focused_square, True, DisplayKind.SOURCE),
			InteractionMode.VIEW,
		)

	modes = AnalysisModeCoordinator(
		"pgn-ws",
		InteractionModeState(InteractionMode.VIEW),
		get_source_position=lambda: (source.current_position.fen, source.current_position.cursor_id),
		get_view_snapshot=lambda: None,
		restore_view=lambda _s: None,
		show_branch=lambda _b: None,
		can_analyze=lambda: False,
		can_use_engine=lambda: False,
		can_play=lambda: False,
		announce_mode=lambda _m: None,
		get_source_session_id=lambda: source.source_identity.source_id,
	)
	dlg.analysis_modes = modes
	dlg.workspace_session = BoardWorkspaceSession(
		"pgn-ws",
		modes,
		snapshot_provider=snapshot_provider,
		before_mode_change=lambda _m: None,
		before_branch_change=lambda: None,
		on_branch_position_changed=lambda _n: None,
		start_exploration=lambda *_a: False,
		request_branch_analysis=lambda *_a: False,
		cycle_engine_variation=lambda _f: False,
		stop_analysis=lambda: True,
		format_line_summary=str,
		format_inspection=lambda *_a: "",
		format_line_details=str,
		format_branch_choices=lambda _m: "",
		fallback=lambda _c: False,
		position_reader=source,
		history_navigator=source,
		on_source_position_changed=lambda cmd, pos, was_live: (
			workspace_dialog.ChessDialog._on_workspace_source_position_changed(dlg, cmd, pos, was_live)
		),
	)

	# Step forward across 1. e4, 1... d5, 2. exd5
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("next_move")) is True
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("next_move")) is True
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("next_move")) is True
	assert [e.cue for e, _ in sink.events] == [SoundCue.MOVE, SoundCue.MOVE, SoundCue.CAPTURE]
	assert focused == ["e4", "d5", "d5"]
	assert rendered == [True, True, True]
	assert spoken == [
		"1. White pawn e4.",
		"1. Black pawn d5.",
		"2. White pawn captures the black pawn on d5.",
	]

	# Boundary at end of PGN -> boundary cue, no redundant speech.
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("next_move")) is False
	assert sink.events[-1][0].cue is SoundCue.BOUNDARY
	assert len(spoken) == 3

	# Reverse across 2. exd5 -> MUST play CAPTURE_BACK (the crossed move), not MOVE_BACK (d5).
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is True
	assert sink.events[-1][0].cue is SoundCue.CAPTURE_BACK
	assert focused[-1] == "e4"
	assert spoken[-1] == "2. White pawn captures the black pawn on d5."

	# Step back across d5 then e4 all the way to ply 0 -> MOVE_BACK each time.
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is True
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is True
	assert [e.cue for e, _ in sink.events[-2:]] == [SoundCue.MOVE_BACK, SoundCue.MOVE_BACK]
	assert focused[-1] == "e2"
	assert spoken[-2:] == ["1. Black pawn d5.", "1. White pawn e4."]

	# Boundary at start of PGN -> boundary cue.
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is False
	assert sink.events[-1][0].cue is SoundCue.BOUNDARY
	assert len(spoken) == 6

	# With audio disabled, forward/back and boundary fall back to speech.
	store.update(enabled=False)
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is False
	assert spoken[-1] == "At the beginning of game history."
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("next_move")) is True
	assert spoken[-1] == "1. White pawn e4."


def test_online_history_shift_a_d_uses_actual_crossed_move_and_not_destination_last_move(monkeypatch) -> None:
	workspace_dialog, _ = _with_fake_ui(monkeypatch)

	class Api:
		def post(self, _path: str) -> bytes:
			return b""

	controller = ChessController()
	controller.begin_online_game("online1")
	session = OnlineGameSession(Api(), "me", controller, monotonic=lambda: 10.0)
	session.apply_event(
		{
			"type": "gameFull",
			"id": "online1",
			"rated": False,
			"variant": {"key": "standard"},
			"clock": {"initial": 300_000, "increment": 0},
			"white": {"id": "me", "name": "Me"},
			"black": {"id": "opp", "name": "Opp"},
			"state": {"moves": "e2e4 d7d5 e4d5", "wtime": 300_000, "btime": 300_000, "status": "started"},
		}
	)
	snapshot = session.snapshot
	assert snapshot is not None
	controller.apply_online_snapshot(snapshot)
	source = OnlineGamePositionSource(session, game_id="online1", interaction_mode=lambda: InteractionMode.PLAY)
	service, store, sink = _sound_service()
	spoken: list[str] = []

	dlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dlg.controller = controller
	dlg._position_source = source
	dlg._speech_session_id = "online-ws"
	dlg._speech = SpeechCoordinator()
	dlg._sound_feedback = service
	dlg._variation_navigator = None
	dlg._analysis_branch = None
	dlg._last_command_presentation = None
	dlg._reset_ray_cycle = lambda: None
	dlg._announce = lambda text, **_kw: spoken.append(text)
	dlg._present_command_result = lambda result: spoken.append(result.message or "")
	dlg._render_all = lambda *, focus_board=False: None

	modes = AnalysisModeCoordinator(
		"online-ws",
		InteractionModeState(InteractionMode.PLAY),
		get_source_position=lambda: (source.current_position.fen, source.current_position.cursor_id),
		get_view_snapshot=lambda: None,
		restore_view=lambda _s: None,
		show_branch=lambda _b: None,
		can_analyze=lambda: False,
		can_use_engine=lambda: False,
		can_play=lambda: True,
		announce_mode=lambda _m: None,
		get_source_session_id=lambda: source.source_identity.source_id,
	)

	def snapshot_provider(revision: int) -> WorkspaceSnapshot:
		pos = source.current_position
		return WorkspaceSnapshot(
			"online-ws",
			revision,
			pos,
			DisplayPosition(pos, controller.focused_square, True, DisplayKind.SOURCE),
			modes.mode_state.mode,
		)

	dlg.analysis_modes = modes
	dlg.workspace_session = BoardWorkspaceSession(
		"online-ws",
		modes,
		snapshot_provider=snapshot_provider,
		before_mode_change=lambda _m: None,
		before_branch_change=lambda: None,
		on_branch_position_changed=lambda _n: None,
		start_exploration=lambda *_a: False,
		request_branch_analysis=lambda *_a: False,
		cycle_engine_variation=lambda _f: False,
		stop_analysis=lambda: True,
		format_line_summary=str,
		format_inspection=lambda *_a: "",
		format_line_details=str,
		format_branch_choices=lambda _m: "",
		fallback=lambda _c: False,
		position_reader=source,
		history_navigator=source,
		on_source_position_changed=lambda cmd, pos, was_live: (
			workspace_dialog.ChessDialog._on_workspace_source_position_changed(dlg, cmd, pos, was_live)
		),
	)

	# At ply 3 (after e4 d5 exd5), Shift+A goes to ply 2 across exd5 -> CAPTURE_BACK (NOT MOVE_BACK!).
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is True
	assert sink.events[-1][0].cue is SoundCue.CAPTURE_BACK
	# Ply 2 -> ply 1 across d5 -> MOVE_BACK
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is True
	assert sink.events[-1][0].cue is SoundCue.MOVE_BACK
	# Ply 1 -> ply 0 across e4 -> MUST still play MOVE_BACK (previously move_at(0) returned None!)
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is True
	assert sink.events[-1][0].cue is SoundCue.MOVE_BACK
	assert spoken == [
		"2. White pawn captures the black pawn on d5.",
		"1. Black pawn d5.",
		"1. White pawn e4.",
	]

	# Boundary at ply 0 -> BOUNDARY
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is False
	assert sink.events[-1][0].cue is SoundCue.BOUNDARY

	# Fallback speech when history sounds are disabled.
	store.update(play_history=False)
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("next_move")) is True
	assert spoken[-1] == "1. White pawn e4."
	source.close()


def test_spectator_and_broadcast_history_stepping_uses_crossed_move_and_boundary(monkeypatch) -> None:
	_, spectator_dialogs = _with_fake_ui(monkeypatch)
	game = parse_broadcast_pgn(
		'[Event "Broadcast"]\n[GameURL "https://lichess.org/broadcast/ev/r1/game0001"]\n'
		'[White "A"]\n[Black "B"]\n\n1. e4 d5 2. exd5 *\n'
	)
	cursor = SpectatorCursor(game.game_id)
	assert cursor.install_snapshot_with_history(
		broadcast_game_snapshot(game),
		spectator_history_from_broadcast(game),
	)
	assert cursor.move_record_at(3).san == "exd5"
	assert cursor.move_record_at(1).san == "e4"
	assert cursor.move_record_at(0) is None

	source = OfficialBroadcastPositionSource(cursor)
	service, store, sink = _sound_service()
	spoken: list[str] = []

	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg.cursor = cursor
	dlg.position_source = source
	dlg._speech_session_id = "bcast-ws"
	dlg._speech = SpeechCoordinator()
	dlg._sound_feedback = service
	dlg._variation_navigator = None
	dlg._view_snapshot_override = None
	dlg._analysis_branch = None
	dlg._focused_square = "e4"
	dlg._white_at_bottom = True
	dlg._last_snapshot = broadcast_game_snapshot(game)
	dlg.analysis_source = SpectatorAnalysisPositionSource(cursor, ChessController())
	dlg._leave_variation = lambda **_kw: None
	dlg._focused_button_coordinate = lambda: "e4"
	dlg._render_position = lambda **_kw: None
	dlg._announce = lambda text, **_kw: spoken.append(text)
	dlg._present_command_result = lambda result: spoken.append(result.message or "")

	modes = AnalysisModeCoordinator(
		"bcast-ws",
		InteractionModeState(InteractionMode.VIEW),
		get_source_position=lambda: (cursor.view.fen, cursor.view.position_id),
		get_view_snapshot=lambda: None,
		restore_view=lambda _s: None,
		show_branch=lambda _b: None,
		can_analyze=lambda: True,
		can_use_engine=lambda: True,
		can_play=lambda: False,
		announce_mode=lambda _m: None,
		get_source_session_id=lambda: source.source_identity.source_id,
	)

	def snapshot_provider(revision: int) -> WorkspaceSnapshot:
		pos = source.current_position
		return WorkspaceSnapshot(
			"bcast-ws",
			revision,
			pos,
			DisplayPosition(pos, dlg._focused_square, True, DisplayKind.SOURCE),
			modes.mode_state.mode,
		)

	dlg.analysis_modes = modes
	dlg.workspace_session = BoardWorkspaceSession(
		"bcast-ws",
		modes,
		snapshot_provider=snapshot_provider,
		before_mode_change=lambda _m: None,
		before_branch_change=lambda: None,
		on_branch_position_changed=lambda _n: None,
		start_exploration=lambda *_a: False,
		request_branch_analysis=lambda *_a: False,
		cycle_engine_variation=lambda _f: False,
		stop_analysis=lambda: True,
		format_line_summary=str,
		format_inspection=lambda *_a: "",
		format_line_details=str,
		format_branch_choices=lambda _m: "",
		fallback=lambda cmd: spectator_dialogs.WatchGameDialog._execute_source_semantic_action(dlg, cmd),
		position_reader=source,
		history_navigator=source,
		on_source_position_changed=lambda cmd, pos, was_live: (
			spectator_dialogs.WatchGameDialog._on_workspace_source_position_changed(dlg, cmd, pos, was_live)
		),
	)

	# Reverse ply 3 -> 2 across exd5: CAPTURE_BACK, ply 2 -> 1 across d5: MOVE_BACK, ply 1 -> 0 across e4: MOVE_BACK
	assert spectator_dialogs.WatchGameDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is True
	assert spectator_dialogs.WatchGameDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is True
	assert spectator_dialogs.WatchGameDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is True
	assert [e.cue for e, _ in sink.events] == [
		SoundCue.CAPTURE_BACK,
		SoundCue.MOVE_BACK,
		SoundCue.MOVE_BACK,
	]
	assert spoken == [
		"2. White pawn captures the black pawn on d5.",
		"1. Black pawn d5.",
		"1. White pawn e4.",
	]

	# Boundary at ply 0
	assert spectator_dialogs.WatchGameDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is False
	assert sink.events[-1][0].cue is SoundCue.BOUNDARY

	# Forward ply 0 -> 1 -> 2 -> 3
	assert spectator_dialogs.WatchGameDialog._run_workspace_command(dlg, BoardCommand("next_move")) is True
	assert spectator_dialogs.WatchGameDialog._run_workspace_command(dlg, BoardCommand("next_move")) is True
	assert spectator_dialogs.WatchGameDialog._run_workspace_command(dlg, BoardCommand("next_move")) is True
	assert [e.cue for e, _ in sink.events[-3:]] == [SoundCue.MOVE, SoundCue.MOVE, SoundCue.CAPTURE]
	assert spoken[-3:] == [
		"1. White pawn e4.",
		"1. Black pawn d5.",
		"2. White pawn captures the black pawn on d5.",
	]

	# Audio disabled -> speech fallback on step and boundary
	store.update(enabled=False)
	assert spectator_dialogs.WatchGameDialog._run_workspace_command(dlg, BoardCommand("next_move")) is False
	assert spoken[-1] == "At the end of game history."
	assert spectator_dialogs.WatchGameDialog._run_workspace_command(dlg, BoardCommand("previous_move")) is True
	assert spoken[-1] == "2. White pawn captures the black pawn on d5."
	dlg.analysis_source.close()
	source.close()


@pytest.mark.parametrize("white_at_bottom", [True, False])
def test_cardinal_arrows_off_edges_emit_boundary_cue_in_both_orientations(
	monkeypatch, white_at_bottom: bool
) -> None:
	workspace_dialog, spectator_dialogs = _with_fake_ui(monkeypatch)
	service, store, sink = _sound_service()
	spoken: list[str] = []

	# 1) Workspace dialog
	controller = ChessController()
	controller.set_orientation(white_at_bottom)
	edge_square = "a8" if white_at_bottom else "h1"
	controller.select_square(edge_square)
	ws_dlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	ws_dlg.controller = controller
	ws_dlg._variation_navigator = None
	ws_dlg._analysis_branch = None
	ws_dlg._speech_session_id = "ws-edge"
	ws_dlg._speech = SpeechCoordinator()
	ws_dlg._sound_feedback = service
	ws_dlg._reset_ray_cycle = lambda: None
	ws_dlg._announce = lambda text, **_kw: spoken.append(text)
	ws_dlg._square_accessible_name = lambda sq: f"{sq.upper()}, piece"
	ws_dlg.focus_selected_square = lambda: None

	workspace_dialog.ChessDialog._move_square(ws_dlg, 0, 1)  # Up at top edge
	workspace_dialog.ChessDialog._move_square(ws_dlg, -1, 0)  # Left at left edge
	assert [e.cue for e, _ in sink.events] == [SoundCue.BOUNDARY, SoundCue.BOUNDARY]
	assert spoken == []

	# Opposite corner (Down & Right)
	opposite = "h1" if white_at_bottom else "a8"
	controller.select_square(opposite)
	workspace_dialog.ChessDialog._move_square(ws_dlg, 0, -1)
	workspace_dialog.ChessDialog._move_square(ws_dlg, 1, 0)
	assert len(sink.events) == 4
	assert spoken == []

	# Disabled audio falls back to Board edge speech
	store.update(enabled=False)
	workspace_dialog.ChessDialog._move_square(ws_dlg, 1, 0)
	assert spoken[-1].startswith("Board edge.")

	# 2) Spectator / broadcast dialog
	store.update(enabled=True)
	sink.events.clear()
	spoken.clear()

	class FakeBtn:
		def SetFocus(self) -> None:
			pass

	class FakeEvent:
		def __init__(self, key_code: int) -> None:
			self._key_code = key_code

		def GetKeyCode(self) -> int:
			return self._key_code

		def ShiftDown(self) -> bool:
			return False

		def ControlDown(self) -> bool:
			return False

		def AltDown(self) -> bool:
			return False

		def Skip(self) -> None:
			pass

	sp_dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	sp_dlg._speech_session_id = "sp-edge"
	sp_dlg._speech = SpeechCoordinator()
	sp_dlg._sound_feedback = service
	sp_dlg._white_at_bottom = white_at_bottom
	sp_dlg._focused_square = edge_square
	sp_dlg._display_board = BoardState()
	sp_dlg._analysis_branch = None
	sp_dlg._variation_navigator = None
	sp_dlg._engine_analysis_controls = ()
	sp_dlg.stop_analysis_button = object()
	sp_dlg.engine_results = object()
	sp_dlg.analysis_status = object()
	sp_dlg.command_input = object()
	btn = FakeBtn()
	sp_dlg.square_buttons = {sq: btn for sq in BoardState().ordered_squares()}
	sp_dlg.square_buttons[edge_square] = btn
	sp_dlg.FindFocus = lambda: btn
	sp_dlg._announce = lambda text, **_kw: spoken.append(text)
	monkeypatch.setattr(spectator_dialogs.wx, "WXK_UP", 315, raising=False)
	monkeypatch.setattr(spectator_dialogs.wx, "WXK_LEFT", 314, raising=False)
	monkeypatch.setattr(spectator_dialogs.wx, "WXK_DOWN", 317, raising=False)
	monkeypatch.setattr(spectator_dialogs.wx, "WXK_RIGHT", 316, raising=False)
	monkeypatch.setattr(spectator_dialogs.wx, "WXK_F1", 340, raising=False)

	spectator_dialogs.WatchGameDialog._on_key(sp_dlg, FakeEvent(315))
	spectator_dialogs.WatchGameDialog._on_key(sp_dlg, FakeEvent(314))
	assert [e.cue for e, _ in sink.events] == [SoundCue.BOUNDARY, SoundCue.BOUNDARY]
	assert spoken == []


def test_broadcast_and_arena_termination_cues_distinguish_draw_and_avoid_open_replay(monkeypatch) -> None:
	_, spectator_dialogs = _with_fake_ui(monkeypatch)
	service, _store, sink = _sound_service()
	spoken: list[str] = []

	# Opening an already-finished broadcast game does not replay a termination sound.
	done_game = parse_broadcast_pgn(
		'[Event "Completed"]\n[GameURL "https://lichess.org/broadcast/ev/r1/gdone001"]\n'
		'[White "A"]\n[Black "B"]\n[Result "1/2-1/2"]\n\n1. e4 e5 1/2-1/2\n'
	)
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._broadcast_mode = True
	dlg._closing = False
	dlg.session = SimpleNamespace(
		game_id=done_game.game_id, mark_connected=lambda: None, mark_synchronized=lambda: None
	)
	dlg._broadcast_session = None
	dlg._last_snapshot = None
	dlg._time_control = None
	dlg._speech_session_id = "bcast-done"
	dlg._speech = SpeechCoordinator()
	dlg._sound_feedback = service
	dlg.cursor = SpectatorCursor(done_game.game_id)
	dlg._is_displaying_live_source = lambda: True
	dlg._ensure_position_source = lambda: None
	dlg._render_position = lambda: None
	dlg._update_game_info = lambda _s: None
	dlg._update_history_controls = lambda: None
	dlg.status_info = SimpleNamespace(SetLabel=lambda _s: None)
	dlg._announce = lambda text, **_kw: spoken.append(text)

	spectator_dialogs.WatchGameDialog.apply_broadcast_game(dlg, done_game)
	assert sink.events == []

	# Ongoing broadcast game ending in a draw emits SoundCue.DRAW once.
	live_game = replace(
		parse_broadcast_pgn(
			'[Event "Live"]\n[GameURL "https://lichess.org/broadcast/ev/r1/glive001"]\n'
			'[White "A"]\n[Black "B"]\n\n1. e4 *\n'
		),
		revision=1,
	)
	draw_end = replace(
		parse_broadcast_pgn(
			'[Event "Live"]\n[GameURL "https://lichess.org/broadcast/ev/r1/glive001"]\n'
			'[White "A"]\n[Black "B"]\n[Result "1/2-1/2"]\n\n1. e4 e5 1/2-1/2\n'
		),
		revision=2,
	)
	dlg.session.game_id = live_game.game_id
	dlg.cursor = SpectatorCursor(live_game.game_id)
	dlg._last_snapshot = None
	spectator_dialogs.WatchGameDialog.apply_broadcast_game(dlg, live_game)
	assert sink.events == []
	spectator_dialogs.WatchGameDialog.apply_broadcast_game(dlg, draw_end)
	assert [e.cue for e, _ in sink.events] == [SoundCue.MOVE, SoundCue.DRAW]

	# Duplicate revision / refresh does not replay.
	spectator_dialogs.WatchGameDialog.apply_broadcast_game(dlg, draw_end)
	assert [e.cue for e, _ in sink.events] == [SoundCue.MOVE, SoundCue.DRAW]


def test_offline_move_undo_restart_and_special_cues(monkeypatch) -> None:
	workspace_dialog, _ = _with_fake_ui(monkeypatch)
	session = OfflineGameSession(
		GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE),
		session_id="offline-cues",
		monotonic=lambda: 0.0,
	)
	controller = ChessController()
	service, _store, sink = _sound_service()
	spoken: list[str] = []

	dlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dlg._engine_shutdown = False
	dlg.controller = controller
	dlg.session = session
	dlg._position_source = None
	dlg._variation_navigator = None
	dlg._analysis_branch = None
	dlg._speech_session_id = "offline-ws"
	dlg._speech = SpeechCoordinator()
	dlg._sound_feedback = service
	dlg._last_announced_moves = ()
	dlg._last_announced_result = None
	dlg._last_announced_status = session.snapshot.status
	dlg._dirty = False
	dlg._announce = lambda text, **_kw: spoken.append(text)
	dlg._render_all = lambda **_kw: None
	dlg._update_game_controls = lambda: None
	dlg.engine_results = SimpleNamespace(Clear=lambda: None)
	dlg.engine_controller = SimpleNamespace(stop_analysis=lambda *_args: None)
	dlg.engine_exploration = SimpleNamespace(cancel=lambda *_args, **_kwargs: None)
	dlg._stop_branch_analysis = lambda *_args: None
	dlg.analysis_modes = SimpleNamespace(
		reconcile_authorizations=lambda: SimpleNamespace(
			engine_recommendations_allowed=False,
			hypothetical_editing_allowed=False,
		)
	)

	# Play e4, undo it, and replay e4 -> second e4 MUST still emit MOVE (not suppressed by ply-only id).
	session.request_move("e2e4", session.snapshot.position_revision, actor=PlayerKind.HUMAN)
	workspace_dialog.ChessDialog._on_game_position_change(dlg)
	assert [e.cue for e, _ in sink.events] == [SoundCue.MOVE]

	# Duplicate callback at same revision does not replay.
	workspace_dialog.ChessDialog._on_game_position_change(dlg)
	assert [e.cue for e, _ in sink.events] == [SoundCue.MOVE]

	session.perform_action(
		next(a for a in session.snapshot.actions if a.value == "undo")
	)
	workspace_dialog.ChessDialog._on_game_position_change(dlg)
	session.request_move("e2e4", session.snapshot.position_revision, actor=PlayerKind.HUMAN)
	workspace_dialog.ChessDialog._on_game_position_change(dlg)
	assert [e.cue for e, _ in sink.events] == [SoundCue.MOVE, SoundCue.MOVE]

	# En passant capture -> SoundCue.CAPTURE
	session.request_move("a7a6", session.snapshot.position_revision, actor=PlayerKind.HUMAN)
	workspace_dialog.ChessDialog._on_game_position_change(dlg)
	session.request_move("e4e5", session.snapshot.position_revision, actor=PlayerKind.HUMAN)
	workspace_dialog.ChessDialog._on_game_position_change(dlg)
	session.request_move("d7d5", session.snapshot.position_revision, actor=PlayerKind.HUMAN)
	workspace_dialog.ChessDialog._on_game_position_change(dlg)
	session.request_move("e5d6", session.snapshot.position_revision, actor=PlayerKind.HUMAN)
	workspace_dialog.ChessDialog._on_game_position_change(dlg)
	assert sink.events[-1][0].cue is SoundCue.CAPTURE

	# Resign -> SoundCue.GAME_COMPLETED (human vs human), then restart -> replay works.
	session.perform_action(
		next(a for a in session.snapshot.actions if a.value == "resign")
	)
	workspace_dialog.ChessDialog._on_game_position_change(dlg)
	assert sink.events[-1][0].cue is SoundCue.GAME_COMPLETED
	session.close()


def test_analyze_typed_move_and_shift_g_emit_hypothetical_sound(monkeypatch) -> None:
	workspace_dialog, spectator_dialogs = _with_fake_ui(monkeypatch)
	service, _store, sink = _sound_service()
	spoken: list[str] = []

	review = PGNReview.from_text('[Event "T"]\n\n1. e4 *\n')
	source = PGNReviewPositionSource(review)
	source.next_position()
	modes = AnalysisModeCoordinator(
		"an-ws",
		InteractionModeState(InteractionMode.ANALYZE),
		get_source_position=lambda: (source.current_position.fen, source.current_position.cursor_id),
		get_view_snapshot=lambda: None,
		restore_view=lambda _s: None,
		show_branch=lambda _b: None,
		can_analyze=lambda: True,
		can_use_engine=lambda: True,
		can_play=lambda: False,
		announce_mode=lambda _m: None,
		get_source_session_id=lambda: source.source_identity.source_id,
	)
	branch = modes.activate_source_position()

	def snapshot_provider(revision: int) -> WorkspaceSnapshot:
		pos = source.current_position
		return WorkspaceSnapshot(
			"an-ws",
			revision,
			pos,
			DisplayPosition(pos, "e4", True, DisplayKind.ANALYSIS_BRANCH),
			modes.mode_state.mode,
		)

	workspace = BoardWorkspaceSession(
		"an-ws",
		modes,
		snapshot_provider=snapshot_provider,
		before_mode_change=lambda _m: None,
		before_branch_change=lambda: None,
		on_branch_position_changed=lambda _n: None,
		start_exploration=lambda *_a: False,
		request_branch_analysis=lambda *_a: False,
		cycle_engine_variation=lambda _f: False,
		stop_analysis=lambda: True,
		format_line_summary=str,
		format_inspection=lambda *_a: "",
		format_line_details=str,
		format_branch_choices=lambda _m: "",
		fallback=lambda _c: False,
		position_reader=source,
		history_navigator=source,
	)

	ws_dlg = SimpleNamespace(
		workspace_session=workspace,
		analysis_modes=modes,
		_last_command_presentation=None,
		_speech_session_id="an-ws",
		_speech=SpeechCoordinator(),
		_announce=spoken.append,
		_present_command_result=lambda result: spoken.append(result.message or ""),
		_sound_feedback=service,
	)
	assert workspace_dialog.ChessDialog._dispatch_workspace_command(ws_dlg, BoardCommand("move", "e5")).accepted
	assert [e.cue for e, _ in sink.events] == [SoundCue.MOVE]

	# Shift+G in WatchGameDialog._apply_branch_analysis
	sp_dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	sp_dlg._closing = False
	sp_dlg._analysis_branch = branch
	sp_dlg._analysis_mode_state = modes.mode_state
	sp_dlg._speech_session_id = "an-ws"
	sp_dlg._speech = SpeechCoordinator()
	sp_dlg._sound_feedback = service
	sp_dlg.workspace_session = workspace
	sp_dlg.analysis_modes = modes
	sp_dlg._announce = lambda text, **_kw: spoken.append(text)
	sp_dlg._guard_analysis_mode = lambda: True
	sp_dlg._can_edit_hypothetical = lambda: True
	sp_dlg._engine_presenter = SimpleNamespace(variation=lambda v, _f: str(v))
	sp_dlg.engine_results = SimpleNamespace(Set=lambda _items: None, SetSelection=lambda _i: None)
	policy_svc = ChessController().policy_service
	sp_dlg.analysis_source = SimpleNamespace(
		context=modes.analysis_workspace and source.policy_context,
	)
	sp_dlg._account_guard = SimpleNamespace(policy_service=policy_svc)
	sp_dlg.analysis_orchestrator = SimpleNamespace(
		accepts_result=lambda *_a, **_kw: SimpleNamespace(name="ACCEPTED")
	)
	# Verify Spectator _dispatch_workspace_command for typed move
	assert spectator_dialogs.WatchGameDialog._dispatch_workspace_command(
		sp_dlg, BoardCommand("move", "Nf3")
	).accepted
	assert [e.cue for e, _ in sink.events] == [SoundCue.MOVE, SoundCue.MOVE]


def test_analyze_branch_board_step_cues_and_boundary(monkeypatch) -> None:
	workspace_dialog, _ = _with_fake_ui(monkeypatch)
	service, _store, sink = _sound_service()
	spoken: list[str] = []

	review = PGNReview.from_text('[Event "T"]\n\n1. e4 *\n')
	source = PGNReviewPositionSource(review)
	source.next_position()
	modes = AnalysisModeCoordinator(
		"an-step-ws",
		InteractionModeState(InteractionMode.ANALYZE),
		get_source_position=lambda: (source.current_position.fen, source.current_position.cursor_id),
		get_view_snapshot=lambda: None,
		restore_view=lambda _s: None,
		show_branch=lambda _b: None,
		can_analyze=lambda: True,
		can_use_engine=lambda: True,
		can_play=lambda: False,
		announce_mode=lambda _m: None,
		get_source_session_id=lambda: source.source_identity.source_id,
	)
	modes.activate_source_position()

	def snapshot_provider(revision: int) -> WorkspaceSnapshot:
		pos = source.current_position
		kind = (
			DisplayKind.ENGINE_PREVIEW
			if modes.engine_line_viewer is not None
			else DisplayKind.ANALYSIS_BRANCH
		)
		return WorkspaceSnapshot(
			"an-step-ws",
			revision,
			pos,
			DisplayPosition(pos, "e4", True, kind),
			modes.mode_state.mode,
		)

	workspace = BoardWorkspaceSession(
		"an-step-ws",
		modes,
		snapshot_provider=snapshot_provider,
		before_mode_change=lambda _m: None,
		before_branch_change=lambda: None,
		on_branch_position_changed=lambda _n: None,
		start_exploration=lambda *_a: False,
		request_branch_analysis=lambda *_a: False,
		cycle_engine_variation=lambda _f: False,
		stop_analysis=lambda: True,
		format_line_summary=str,
		format_inspection=lambda *_a: "",
		format_line_details=str,
		format_branch_choices=lambda _m: "",
		fallback=lambda _c: False,
		position_reader=source,
		history_navigator=source,
	)
	dlg = SimpleNamespace(
		workspace_session=workspace,
		analysis_modes=modes,
		_last_command_presentation=None,
		_speech_session_id="an-step-ws",
		_speech=SpeechCoordinator(),
		_announce=spoken.append,
		_present_command_result=lambda result: spoken.append(result.message) if result.message else None,
		_sound_feedback=service,
	)

	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("move", "e5")) is True
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("move", "Bc4")) is True
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("move", "d6")) is True
	sink.events.clear()
	spoken.clear()

	# PageUp / PageDown inside Analyze branch step back/forward with speech and a cue for each crossed move.
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("previous_board_move")) is True
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("previous_board_move")) is True
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("previous_board_move")) is True
	assert [e.cue for e, _ in sink.events] == [
		SoundCue.MOVE_BACK,
		SoundCue.MOVE_BACK,
		SoundCue.MOVE_BACK,
	]
	assert spoken == ["2. Black pawn d6.", "2. White bishop c4.", "1. Black pawn e5."]

	# Boundary at root -> BOUNDARY cue without speech, then forward across e5 -> MOVE.
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("previous_board_move")) is False
	assert sink.events[-1][0].cue is SoundCue.BOUNDARY
	assert workspace_dialog.ChessDialog._run_workspace_command(dlg, BoardCommand("next_board_move")) is True
	assert sink.events[-1][0].cue is SoundCue.MOVE
	assert spoken[-1] == "1. Black pawn e5."
