from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.application.commands import (
	BoardCommand,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.position_sources import (
	OfflineGamePositionSource,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_events import SoundCue
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	EngineOptions,
	ExplorationLineResult,
)
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.move_speech import (
	format_navigation_move,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.workspace_feedback import (
	present_navigation_result,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.offline import OfflineGameSession

from tests.support.headless_workspace import HeadlessWorkspaceHarness

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


def _harness() -> tuple[HeadlessWorkspaceHarness, OfflineGameSession]:
	session = OfflineGameSession(
		GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, analysis_only=True),
		session_id="navigation-feedback",
		monotonic=lambda: 0.0,
	)
	source = OfflineGamePositionSource(session)
	return HeadlessWorkspaceHarness(
		source,
		can_analyze=lambda: True,
		can_use_engine=lambda: True,
	), session


def _line_d4() -> ExplorationLineResult:
	board = BoardState(START).board
	move = board.parse_san("d4")
	san = board.san(move)
	board.push(move)
	return ExplorationLineResult(
		(1,), (move.uci(),), (san,), board.fen(), 35, None, 12, (12,), 100,
		EngineOptions(), True,
	)


def test_real_branch_undo_outcome_uses_hypothetical_sound_preference() -> None:
	harness, session = _harness()
	spoken: list[str] = []
	try:
		harness.sound_preferences.update(play_hypothetical=True, play_variations=False)
		assert harness.dispatch_text("analyze").accepted
		assert harness.dispatch_text("e4").accepted
		assert harness.dispatch_text("e5").accepted
		result = harness.workspace.dispatch(BoardCommand("analysis_undo"))

		assert present_navigation_result(
			BoardCommand("analysis_undo"), result,
			workspace_id=harness.workspace_id,
			announce=spoken.append,
			sound_feedback=harness.sound_feedback,
		)

		assert result.move is not None
		assert spoken == ["1. Black pawn e5."]
		spoken.clear()
		assert len(harness.sound_sink.events) == 1
		assert harness.sound_sink.events[0][0].cue is SoundCue.MOVE_BACK

		# When hypothetical audio is disabled, undo falls back to spoken navigation feedback.
		harness.sound_preferences.update(play_hypothetical=False)
		undo_e4 = harness.workspace.dispatch(BoardCommand("analysis_undo"))
		assert present_navigation_result(
			BoardCommand("analysis_undo"), undo_e4,
			workspace_id=harness.workspace_id,
			announce=spoken.append,
			sound_feedback=harness.sound_feedback,
		)
		assert undo_e4.move is not None
		assert spoken == [format_navigation_move(undo_e4.move, backward=True)]
		assert len(harness.sound_sink.events) == 1

		# At root, failed undo emits a boundary cue (or speech when disabled).
		at_root = harness.workspace.dispatch(BoardCommand("analysis_undo"))
		assert present_navigation_result(
			BoardCommand("analysis_undo"), at_root,
			workspace_id=harness.workspace_id,
			announce=spoken.append,
			sound_feedback=harness.sound_feedback,
		)
		assert spoken == [format_navigation_move(undo_e4.move, backward=True), at_root.message]
		harness.sound_preferences.update(play_hypothetical=True)
		assert present_navigation_result(
			BoardCommand("analysis_undo"), at_root,
			workspace_id=harness.workspace_id,
			announce=spoken.append,
			sound_feedback=harness.sound_feedback,
		)
		assert harness.sound_sink.events[-1][0].cue is SoundCue.BOUNDARY
		assert len(spoken) == 2
	finally:
		harness.close()
		session.close()


def test_real_engine_line_outcome_uses_variation_sound_preference() -> None:
	harness, session = _harness()
	spoken: list[str] = []
	try:
		harness.sound_preferences.update(play_hypothetical=False, play_variations=True)
		assert harness.dispatch_text("analyze").accepted
		branch = harness.analysis_modes.active_branch
		assert branch is not None
		line = _line_d4()
		harness.analysis_modes.set_exploration_lines(
			(line,), root_fen=branch.current_fen, position_id=branch.position_id,
			base_node_id=branch.current_node_id,
		)
		assert harness.dispatch_text("selectline 1").accepted
		command = BoardCommand("analysis_next_line")
		result = harness.workspace.dispatch(command)

		assert present_navigation_result(
			command, result,
			workspace_id=harness.workspace_id,
			announce=spoken.append,
			sound_feedback=harness.sound_feedback,
		)

		assert result.move is not None
		assert spoken == [f"{format_navigation_move(result.move, backward=False)} {result.message}"]
		assert len(harness.sound_sink.events) == 1
		assert harness.sound_sink.events[0][0].cue is SoundCue.MOVE
	finally:
		harness.close()
		session.close()
