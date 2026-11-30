import importlib

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisResult,
	AnalysisStatus,
	Variation,
)


def _analysis_branch_type():
	try:
		return importlib.import_module(
			"globalPlugins.accessibleLichess.accessible_lichess.engine.branch"
		).AnalysisBranch
	except (ImportError, AttributeError):
		pytest.fail("AnalysisBranch must provide isolated chess-tree navigation", pytrace=False)


def test_branch_moves_and_sibling_navigation_never_change_source_board() -> None:
	AnalysisBranch = _analysis_branch_type()
	source = BoardState().board
	branch = AnalysisBranch("pgn:test", "pgn:test:0", source.fen())

	e4 = branch.push_notation("e4")
	e5 = branch.push_notation("e5")
	assert branch.parent().node_id == e4.node_id
	c5 = branch.push_notation("c5")

	assert source.fen() == BoardState().fen
	assert branch.current_fen == "rnbqkbnr/pp1ppppp/8/2p5/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
	assert branch.root().node_id != c5.node_id
	assert branch.select_node(e4.node_id).child_ids == (e5.node_id, c5.node_id)
	assert branch.redo(e5.node_id).uci == "e7e5"
	assert branch.current_fen == "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
	assert branch.history[-1].node_id == e5.node_id


def test_destination_square_stays_valid_when_line_navigation_returns_to_root() -> None:
	AnalysisBranch = _analysis_branch_type()
	branch = AnalysisBranch("pgn:test", "pgn:test:0", BoardState().fen)

	assert branch.current_node.destination_square is None
	first = branch.push_notation("e4")
	assert first.destination_square == "e4"
	second = branch.push_notation("e5")
	assert second.destination_square == "e5"

	assert branch.parent().destination_square == "e4"
	assert branch.parent().destination_square is None


def test_branch_rejects_illegal_move_without_changing_cursor_or_revision() -> None:
	AnalysisBranch = _analysis_branch_type()
	branch = AnalysisBranch("pgn:test", "pgn:test:0", BoardState().fen)
	branch.push_notation("e4")
	fen = branch.current_fen
	revision = branch.revision

	with pytest.raises(ValueError):
		branch.push_notation("e2e4")

	assert branch.current_fen == fen
	assert branch.revision == revision
	assert len(branch.history) == 2


def test_branch_associates_engine_result_with_the_exact_node_position() -> None:
	AnalysisBranch = _analysis_branch_type()
	branch = AnalysisBranch("pgn:test", "pgn:test:0", BoardState().fen)
	branch.push_notation("e4", source="engine")
	result = AnalysisResult(
		fen=branch.current_fen,
		search_id="search-1",
		position_id=branch.position_id,
		depth=12,
		elapsed_ms=500,
		nodes=1000,
		variations=(Variation(1, 24, None, ("e7e5",), ("e5",), 12),),
		status=AnalysisStatus.COMPLETE,
	)

	branch.associate_engine_result(result)
	assert branch.current_node.evaluation is result
	assert branch.current_node.source == "engine"


def test_branch_rejects_result_from_another_position() -> None:
	AnalysisBranch = _analysis_branch_type()
	branch = AnalysisBranch("pgn:test", "pgn:test:0", BoardState().fen)
	result = AnalysisResult(
		fen=BoardState().fen,
		search_id="search-1",
		position_id="stale-position",
		depth=12,
		elapsed_ms=500,
		nodes=1000,
		variations=(Variation(1, 24, None, ("e2e4",), ("e4",), 12),),
		status=AnalysisStatus.COMPLETE,
	)
	with pytest.raises(ValueError, match="position"):
		branch.associate_engine_result(result)
