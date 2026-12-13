from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.engine_line_viewer import (
	EngineLineViewer,
	PreviewCursor,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.engine.branch import AnalysisBranch
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	EngineOptions,
	ExplorationDecision,
	ExplorationLineResult,
	ExplorationResult,
	Variation,
)
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.offline import OfflineGameSession

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


def _variation(rank: int, moves: tuple[str, ...]) -> Variation:
	return Variation(rank, 20 - rank, None, moves, (), 12)


def test_viewer_selects_and_steps_a_temporary_line_without_mutating_branch() -> None:
	branch = AnalysisBranch("session-1", "source-position-1", START)
	root_node_id = branch.current_node_id
	viewer = EngineLineViewer(START, (_variation(1, ("e2e4", "e7e5")), _variation(2, ("d2d4",))), "source-position-1")

	assert viewer.select_line(2).rank == 2
	assert viewer.move_forward() == "d4"
	assert viewer.move_forward() is None
	assert viewer.move_backward() == "d4"
	assert viewer.move_forward() == "d4"
	assert viewer.return_to_root() is True
	assert viewer.board.fen() == START
	assert viewer.current_ply == 0
	assert branch.current_node_id == root_node_id
	assert branch.history == (branch.current_node,)


def test_viewer_preserves_selection_for_same_source_and_rejects_stale_source() -> None:
	viewer = EngineLineViewer(START, (_variation(1, ("e2e4", "e7e5")), _variation(2, ("d2d4",))), "position-1")
	viewer.select_line(1)
	viewer.move_forward()
	viewer.replace_lines(START, (_variation(1, ("e2e4",)), _variation(2, ("d2d4", "d7d5"))), "position-1")

	assert viewer.selected_line.rank == 1
	assert viewer.current_ply == 1
	assert viewer.move_backward() == "e4"
	viewer.replace_lines(START, (_variation(2, ("d2d4",)),), "position-2")
	assert viewer.selected_line.rank == 2
	assert viewer.current_ply == 0
	with pytest.raises(ValueError, match="position changed"):
		viewer.assert_current("position-3")


def test_viewer_tracks_selected_move_sequence_when_candidate_rank_changes() -> None:
	selected_moves = ("e2e4", "e7e5")
	viewer = EngineLineViewer(
		START, (_variation(1, ("d2d4", "d7d5")), _variation(2, selected_moves)), "position-1",
	)
	viewer.select_line(2)
	assert viewer.move_forward() == "e4"
	fen_after_first_move = viewer.board.fen()

	viewer.replace_lines(
		START,
		(_variation(1, selected_moves), _variation(2, ("d2d4", "d7d5"))),
		"position-1",
	)

	assert viewer.selected_rank == 1
	assert viewer.selected_line.uci_moves == selected_moves
	assert viewer.current_ply == 1
	assert viewer.board.fen() == fen_after_first_move
	assert viewer.move_forward() == "e5"


def test_viewer_pins_open_line_when_new_ranking_drops_that_sequence() -> None:
	selected_moves = ("e2e4", "e7e5")
	viewer = EngineLineViewer(
		START, (_variation(1, selected_moves), _variation(2, ("d2d4",))), "position-1",
	)
	viewer.select_line(1)
	assert viewer.move_forward() == "e4"
	fen_after_first_move = viewer.board.fen()

	viewer.replace_lines(
		START,
		(_variation(1, ("d2d4", "d7d5")), _variation(2, ("g1f3", "d7d5"))),
		"position-1",
	)

	assert tuple(line.uci_moves for line in viewer.lines) == (
		("d2d4", "d7d5"), ("g1f3", "d7d5"),
	)
	assert viewer.selected_line.uci_moves == selected_moves
	assert viewer.current_ply == 1
	assert viewer.board.fen() == fen_after_first_move
	assert viewer.move_forward() == "e5"
	assert viewer.select_line(2).uci_moves == ("g1f3", "d7d5")
	assert viewer.current_ply == 0


def test_viewer_replays_only_legal_moves_on_its_private_board() -> None:
	viewer = EngineLineViewer(START, (_variation(1, ("e2e5",)),), "position-1")
	with pytest.raises(ValueError, match="illegal"):
		viewer.move_forward()
	assert viewer.current_ply == 0
	assert BoardState(START).fen == START


def test_viewer_does_not_change_the_offline_game_session() -> None:
	session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	before = session.snapshot
	viewer = EngineLineViewer(before.fen, (_variation(1, ("e2e4", "e7e5")),), "offline:revision:0")

	viewer.select_line(1)
	assert viewer.move_forward() == "e4"
	assert viewer.move_forward() == "e5"
	viewer.return_to_root()

	assert session.snapshot == before


def test_continuation_keeps_preview_prefix_and_rebases_decisions():
	viewer = EngineLineViewer(START, (_variation(1, ("e2e4", "e7e5")),), "source")
	viewer.move_forward()
	cursor = PreviewCursor.capture(viewer)
	board = viewer.board
	fen = board.fen()
	board.push_uci("c7c5")
	line = ExplorationLineResult(
		(1,), ("c7c5",), ("c5",), board.fen(), 5, None, 10, (10,), 15, EngineOptions(), True,
		decisions=(ExplorationDecision(1, fen, _variation(1, ("c7c5",)), False),),
	)
	result = cursor.attach_continuation(ExplorationResult("job", "source", (line,), 1, True))
	assert result.source_position_id == "source"
	assert result.requested_plies == 2
	assert result.lines[0].uci_moves == ("e2e4", "c7c5")
	assert result.lines[0].decisions[0].ply == 2
	assert viewer.board.fen() == fen and cursor.is_current(viewer)
	viewer.move_backward()
	viewer.move_forward()
	assert viewer.board.fen() == fen and not cursor.is_current(viewer)
