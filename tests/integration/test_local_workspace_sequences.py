from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.commands import (
	BoardCommand,
	CommandKind,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
	InteractionMode,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.position_sources import (
	HistoryNavigator,
	OfflineGamePositionSource,
	PGNReviewPositionSource,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import (
	WorkspaceOperation,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview
from globalPlugins.accessibleLichess.accessible_lichess.controller.keyboard import KeyGesture
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.announcements import (
	format_move_announcement,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.offline import OfflineGameSession

from tests.support.headless_workspace import HeadlessWorkspaceHarness

PGN = '[Event "Review"]\n[White "Alice"]\n[Black "Bob"]\n\n1. e4 e5 2. Nf3 *\n'


@pytest.mark.parametrize("source_kind", ("offline", "pgn"))
def test_local_source_navigation_analysis_and_feedback_parity(source_kind: str) -> None:
	session: OfflineGameSession | None = None
	if source_kind == "offline":
		session = OfflineGameSession(
			GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, analysis_only=True),
			session_id="analysis-only-local",
		)
		source = OfflineGamePositionSource(session)
		branch_moves = ("e4", "e5")
		history_supported = False
	else:
		review = PGNReview.from_text(PGN)
		review.seek(review.move_count)
		source = PGNReviewPositionSource(review)
		branch_moves = ("Nf6",)
		history_supported = True

	harness = HeadlessWorkspaceHarness(
		source,
		history_navigator=source if isinstance(source, HistoryNavigator) else None,
		workspace_id=f"{source_kind}-workspace",
		can_analyze=lambda: True,
		can_use_engine=lambda: True,
	)
	try:
		initial = harness.workspace.snapshot()
		assert initial.source_position.fen == source.current_position.fen
		assert initial.display_position.position.fen == initial.source_position.fen
		assert harness.dispatch_text("analyze").accepted
		branch = harness.analysis_modes.active_branch
		assert branch is not None
		root_fen = branch.root_fen
		for notation in branch_moves:
			assert harness.dispatch_text(notation).accepted
			branch = harness.analysis_modes.active_branch
			assert branch is not None

		branch_position = harness.workspace.snapshot()
		assert branch_position.mode is InteractionMode.ANALYZE
		assert branch_position.source_position.fen == initial.source_position.fen
		assert branch_position.display_position.position.fen == branch.current_fen
		assert branch_position.display_position.kind.value == "analysis_branch"

		# Typed branch undo/redo and board PageUp/PageDown reach the same branch nodes.
		assert harness.dispatch_text("undo").accepted
		parent_fen = harness.workspace.snapshot().display_position.position.fen
		assert parent_fen != branch_position.display_position.position.fen
		assert harness.dispatch_text("redo").accepted
		assert harness.workspace.snapshot().display_position.position.fen == branch.current_fen
		page_up = harness.dispatch_gesture(KeyGesture("PAGEUP"))
		assert page_up is not None and page_up.accepted
		assert harness.workspace.snapshot().display_position.position.fen == parent_fen
		page_down = harness.dispatch_gesture(KeyGesture("PAGEDOWN"))
		assert page_down is not None and page_down.accepted
		assert harness.workspace.snapshot().display_position.position.fen == branch.current_fen

		assert harness.workspace.availability().is_enabled(WorkspaceOperation.ENGINE_ANALYSIS)
		inspection = harness.dispatch_text("value e4")
		assert inspection.accepted and inspection.message
		assert harness.workspace.snapshot().display_position.position.fen == branch.current_fen

		branch_board = BoardState(root_fen)
		records = []
		for move in branch.board.move_stack:
			records.append(branch_board.push_uci(move.uci()))
		assert records
		spoken_move = format_move_announcement(records[-1], BoardState(branch.current_fen))
		harness.announce(spoken_move)
		assert harness.speech_events[-1] == spoken_move
		assert f": {records[-1].san}." in spoken_move

		if history_supported:
			latest_fen = source.current_position.fen
			assert harness.workspace.history_state is not None
			assert harness.workspace.dispatch(BoardCommand(CommandKind.FIRST_POSITION)).accepted
			assert harness.workspace.snapshot().source_position.fen != latest_fen
			latest = harness.dispatch_gesture(KeyGesture("END"), spectator_mode=True)
			assert latest is not None and latest.accepted
			assert harness.workspace.snapshot().source_position.fen == latest_fen
			assert harness.workspace.history_state is not None
			assert harness.workspace.history_state.current_index == harness.workspace.history_state.last_index
			assert not isinstance(source, OfflineGamePositionSource)
		else:
			before = harness.workspace.snapshot()
			assert not harness.workspace.dispatch(BoardCommand(CommandKind.FIRST_POSITION)).accepted
			assert harness.workspace.snapshot().source_position == before.source_position
			assert not harness.workspace.availability().is_enabled(WorkspaceOperation.HISTORY_NAVIGATION)
			assert isinstance(source, OfflineGamePositionSource)
			assert source.move_writable is False
			assert session is not None and session.snapshot.move_uci == ()

		assert len(harness.workspace_events) >= 8
		closed_events = len(harness.workspace_events)
		harness.close()
		assert len(harness.workspace_events) == closed_events + 1
		assert harness.workspace_events[-1].kind.value == "closed"
		assert not harness.dispatch_text("next").accepted
	finally:
		harness.close()
		source.close()
		if session is not None:
			session.close()
