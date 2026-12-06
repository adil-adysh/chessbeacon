"""Where an engine exploration starts: the current line position or the source root."""

from __future__ import annotations

import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.engine_line_viewer import (
	EngineLineViewer,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.exploration_origin import (
	ExplorationOrigin,
	resolve_exploration_origin,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.branch import AnalysisBranch
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import Variation

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
LINE = ("e2e4", "e7e5", "g1f3", "b8c6", "f1c4", "g8f6", "e1g1", "f8c5")


def _viewer(fen: str = START, *, line: tuple[str, ...] = LINE) -> EngineLineViewer:
	return EngineLineViewer(fen, (Variation(1, 20, None, line, (), 12),), "source-position")


def _advance(viewer: EngineLineViewer, plies: int) -> None:
	for _ in range(plies):
		assert viewer.move_forward() is not None


def _board_after(uci_moves: tuple[str, ...]) -> chess.Board:
	board = chess.Board()
	for uci in uci_moves:
		board.push_uci(uci)
	return board


def test_navigation_inside_a_line_makes_that_position_the_search_root() -> None:
	viewer = _viewer()
	_advance(viewer, 6)
	origin = resolve_exploration_origin(
		viewer=viewer,
		branch=None,
		source_board=chess.Board(),
		source_position_id="source-position",
	)

	assert origin.continued_from_ply == 6
	assert origin.board.fen() == _board_after(LINE[:6]).fen()
	assert origin.root_fen == START
	assert origin.position_id == "source-position"
	assert origin.base_node_id is None
	assert origin.preview is not None


def test_at_the_line_root_the_search_still_starts_at_the_source() -> None:
	viewer = _viewer()
	origin = resolve_exploration_origin(
		viewer=viewer,
		branch=None,
		source_board=chess.Board(),
		source_position_id="source-position",
	)

	assert origin.preview is None
	assert origin.continued_from_ply is None
	assert origin.board.fen() == START
	assert origin.position_id == "source-position"


def test_without_an_open_line_the_source_board_is_used_with_its_history() -> None:
	board = chess.Board()
	board.push_uci("e2e4")
	board.push_uci("e7e5")
	origin = resolve_exploration_origin(
		viewer=None,
		branch=None,
		source_board=board,
		source_position_id="source-position",
	)

	assert origin.preview is None
	assert origin.board.fen() == board.fen()
	assert origin.board.move_stack == board.move_stack
	origin.board.push_uci("g1f3")
	assert board.fen() == _board_after(("e2e4", "e7e5")).fen()


def test_an_open_line_from_another_root_is_never_used_as_the_search_origin() -> None:
	viewer = _viewer()
	_advance(viewer, 2)
	branch = AnalysisBranch("session", "branch-position", START)
	branch.push_notation("d2d4")

	origin = resolve_exploration_origin(
		viewer=viewer,
		branch=branch,
		source_board=chess.Board(),
		source_position_id="source-position",
	)

	assert origin.preview is None
	assert origin.position_id == branch.position_id
	assert origin.root_fen == branch.current_fen
	assert origin.base_node_id == branch.current_node_id
	assert origin.board.fen() == branch.current_fen


def test_branch_analysis_stays_rooted_at_the_branch_node_while_continuing_a_line() -> None:
	branch = AnalysisBranch("session", "branch-position", START)
	viewer = EngineLineViewer(branch.current_fen, (Variation(1, 20, None, LINE, (), 12),), "branch-position")
	_advance(viewer, 4)

	origin = resolve_exploration_origin(
		viewer=viewer,
		branch=branch,
		source_board=chess.Board(),
		source_position_id="ignored-source",
	)

	assert origin.continued_from_ply == 4
	assert origin.board.fen() == _board_after(LINE[:4]).fen()
	assert origin.root_fen == START
	assert origin.position_id == branch.position_id
	assert origin.base_node_id == branch.current_node_id
	assert branch.board.fen() == START


def test_exploration_origin_does_not_alias_the_viewer_or_branch_board() -> None:
	viewer = _viewer()
	_advance(viewer, 3)
	origin = resolve_exploration_origin(
		viewer=viewer,
		branch=None,
		source_board=chess.Board(),
		source_position_id="source-position",
	)

	origin.board.push_uci("d7d5")

	assert viewer.board.fen() == _board_after(LINE[:3]).fen()


def test_exploration_origin_requires_identity_and_a_real_board() -> None:
	with pytest.raises(ValueError, match="identity"):
		ExplorationOrigin(chess.Board(), "", "source-position", None)
	with pytest.raises(TypeError, match="chess.Board"):
		ExplorationOrigin("fen", START, "source-position", None)
	with pytest.raises(TypeError, match="chess.Board"):
		resolve_exploration_origin(
			viewer=None,
			branch=None,
			source_board=START,
			source_position_id="source-position",
		)
