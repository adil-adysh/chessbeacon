from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_workspace import (
	AnalysisWorkspace,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.engine_line_viewer import EngineLineViewer
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisResult,
	AnalysisStatus,
	EngineOptions,
	ExplorationLineResult,
	Variation,
)

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


def _line(*moves: str, score_cp: int = 37) -> ExplorationLineResult:
	board = BoardState(START).board
	uci_moves = []
	san_moves = []
	for move_text in moves:
		move = board.parse_san(move_text)
		san_moves.append(board.san(move))
		uci_moves.append(move.uci())
		board.push(move)
	return ExplorationLineResult(
		(1,), tuple(uci_moves), tuple(san_moves), board.fen(), score_cp, None, 12,
		(12,) * len(uci_moves), 150, EngineOptions(), True,
	)


def test_analysis_workspace_resumes_and_owns_branches_by_source_position() -> None:
	workspace = AnalysisWorkspace("session-1")
	first = workspace.branch_for("position-1", START)
	assert workspace.branch_for("position-1", START) is first
	assert workspace.branch_for("position-2", START) is not first

	move = workspace.apply_move(first, "e4")
	assert move.san == "e4"
	assert workspace.undo(first).san is None
	assert workspace.redo(first).san == "e4"
	assert workspace.parent(first).san is None
	assert workspace.root(first).san is None


def test_explicit_line_insertion_reuses_moves_and_preserves_siblings() -> None:
	workspace = AnalysisWorkspace("session-1")
	branch = workspace.branch_for("position-1", START)
	root_id = branch.current_node_id

	first_line = _line("e4", "e5")
	first_final = workspace.insert_engine_line(branch, first_line, base_node_id=root_id)
	first_path = tuple(node.node_id for node in branch.history)
	root = branch.node(root_id)
	assert len(root.child_ids) == 1
	assert first_final.evaluation is not None
	assert first_final.evaluation.fen == first_line.final_fen

	duplicate_final = workspace.insert_engine_line(branch, first_line, base_node_id=root_id)
	assert duplicate_final.node_id == first_final.node_id
	assert tuple(node.node_id for node in branch.history) == first_path
	assert len(branch.node(root_id).child_ids) == 1

	second_final = workspace.insert_engine_line(branch, _line("d4", "d5"), base_node_id=root_id)
	assert second_final.node_id != first_final.node_id
	assert len(branch.node(root_id).child_ids) == 2
	assert {node.san for node in (branch.node(node_id) for node_id in branch.node(root_id).child_ids)} == {"e4", "d4"}
	assert branch.node(first_final.parent_node_id).child_ids == (first_final.node_id,)


def test_preview_continuation_materializes_only_the_followed_prefix_and_reuses_siblings() -> None:
	workspace = AnalysisWorkspace("session-1")
	branch = workspace.branch_for("position-1", START)
	root_id = branch.current_node_id
	workspace.apply_move(branch, "d4")
	branch.select_node(root_id)

	line = _line("e4", "e5", "Nf3")
	viewer = EngineLineViewer(START, (line,), "position-1")
	viewer.select_line(1)
	viewer.move_forward()
	viewer.move_forward()

	continued = workspace.continue_preview(branch, viewer, base_node_id=root_id)
	assert tuple(node.san for node in branch.history) == (None, "e4", "e5")
	assert continued.fen == viewer.board.fen()
	assert len(branch.node(root_id).child_ids) == 2
	assert {branch.node(node_id).san for node_id in branch.node(root_id).child_ids} == {"d4", "e4"}


def test_preview_continuation_rejects_an_unmatched_display_before_branch_mutation() -> None:
	workspace = AnalysisWorkspace("session-1")
	branch = workspace.branch_for("position-1", START)
	viewer = EngineLineViewer(_line("e4").final_fen, (Variation(1, 0, None, (), (), 1),), "position-1")

	with pytest.raises(ValueError, match="no longer matches its analysis branch"):
		workspace.continue_preview(branch, viewer)
	assert branch.current_node_id == branch.root_node.node_id
	assert branch.current_node.child_ids == ()


def test_invalid_engine_line_is_rejected_before_branch_mutation() -> None:
	workspace = AnalysisWorkspace("session-1")
	branch = workspace.branch_for("position-1", START)
	root_id = branch.current_node_id
	line = _line("e4", "e5")
	invalid = ExplorationLineResult(
		line.rank_path,
		("e2e4", "e7e5", "e4e5"),
		("e4", "e5", "???"),
		line.final_fen,
		line.score_cp,
		line.mate,
		line.depth,
		line.stage_depths,
		line.elapsed_ms,
		line.settings,
		line.complete,
	)

	with pytest.raises(ValueError, match="illegal"):
		workspace.insert_engine_line(branch, invalid, base_node_id=root_id)
	assert branch.current_node_id == root_id
	assert branch.current_node.child_ids == ()
	assert branch.revision == 0


def test_engine_evaluation_attachment_requires_the_exact_branch_position() -> None:
	workspace = AnalysisWorkspace("session-1")
	branch = workspace.branch_for("position-1", START)
	result = AnalysisResult(
		START,
		"search-1",
		branch.position_id,
		12,
		100,
		1000,
		(Variation(1, 25, None, (), (), 12),),
		AnalysisStatus.COMPLETE,
	)

	workspace.attach_evaluation(branch, result)
	assert branch.current_node.evaluation is result

	branch.push_notation("e4")
	with pytest.raises(ValueError, match="does not match"):
		workspace.attach_evaluation(branch, result)


def test_policy_invalidation_clears_engine_results_from_every_branch_node() -> None:
	workspace = AnalysisWorkspace("session-1")
	first = workspace.branch_for("position-1", START)
	result = AnalysisResult(
		START,
		"search-root",
		first.position_id,
		12,
		100,
		1000,
		(Variation(1, 25, None, (), (), 12),),
		AnalysisStatus.COMPLETE,
	)
	workspace.attach_evaluation(first, result)
	child = workspace.apply_move(first, "e4")
	child_result = AnalysisResult(
		child.fen,
		"search-child",
		child.position_id,
		12,
		100,
		1000,
		(Variation(1, 10, None, (), (), 12),),
		AnalysisStatus.COMPLETE,
	)
	workspace.attach_evaluation(first, child_result)
	second = workspace.branch_for("position-2", START)
	second_result = AnalysisResult(
		START,
		"search-second",
		second.position_id,
		12,
		100,
		1000,
		(Variation(1, 5, None, (), (), 12),),
		AnalysisStatus.COMPLETE,
	)
	workspace.attach_evaluation(second, second_result)

	workspace.clear_engine_results()

	assert first.root_node.evaluation is None
	assert first.node(child.node_id).evaluation is None
	assert second.root_node.evaluation is None
