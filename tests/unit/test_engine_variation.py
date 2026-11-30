import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.engine.branch import AnalysisBranch
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import Variation
from globalPlugins.accessibleLichess.accessible_lichess.engine.variation import (
	StaleVariationError,
	VariationNavigator,
	cycle_variation_piece,
	legal_variation_moves,
	move_variation_selection,
	scan_variation_ray,
)


def _variation(rank: int, moves: tuple[str, ...]) -> Variation:
	return Variation(rank, 10, None, moves, (), 12)


def test_variation_navigator_steps_forwards_and_back_without_mutating_game_board() -> None:
	fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
	original_board = chess.Board(fen)
	navigator = VariationNavigator(fen, (_variation(1, ("g1f3", "b8c6", "b1c3")),), "position-1")
	assert navigator.current_ply == 0
	assert navigator.current_move_san is None
	assert navigator.move_forward() == "Nf3"
	assert navigator.square_description("f3") == "f3: white knight"
	assert navigator.move_forward() == "Nc6"
	assert navigator.move_backward() == "Nc6"
	assert navigator.current_ply == 1
	assert navigator.board.piece_at(chess.parse_square("f3")).symbol() == "N"
	assert original_board.fen() == fen


def test_variation_navigator_selects_a_line_and_rejects_stale_position() -> None:
	navigator = VariationNavigator(
		"rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		(_variation(1, ("e2e4",)), _variation(2, ("d2d4",))),
		"position-1",
	)
	navigator.select_variation(2)
	assert navigator.move_forward() == "d4"
	with pytest.raises(StaleVariationError):
		navigator.assert_current("position-2")


def test_variation_navigator_rejects_illegal_pv_and_invalid_square() -> None:
	navigator = VariationNavigator(
		"rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		(_variation(1, ("e2e5",)),),
		"position-1",
	)
	with pytest.raises(ValueError, match="illegal"):
		navigator.move_forward()
	with pytest.raises(ValueError):
		navigator.square_description("i9")


def test_temporary_selection_navigation_does_not_mutate_controller_selection() -> None:
	controller = ChessController()
	original = controller.selected_square
	cursor = move_variation_selection("e4", 1, 0, white_at_bottom=True)
	assert cursor == "f4"
	cursor = move_variation_selection(cursor, 0, 1, white_at_bottom=False)
	assert cursor == "f3"
	assert controller.selected_square == original


def test_engine_preview_navigation_does_not_change_analysis_branch() -> None:
	fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
	branch = AnalysisBranch("source-1", "position-1", fen)
	root_node_id = branch.current_node_id
	navigator = VariationNavigator(fen, (_variation(1, ("e2e4", "e7e5")),), "position-1")

	assert navigator.move_forward() == "e4"
	assert navigator.move_forward() == "e5"
	assert navigator.move_backward() == "e5"

	assert branch.current_node_id == root_node_id
	assert branch.current_fen == fen
	assert branch.history == (branch.current_node,)


def test_temporary_piece_cycling_uses_the_pv_board_and_orientation() -> None:
	navigator = VariationNavigator(
		"rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		(_variation(1, ("e2e4",)),),
		"position-1",
	)
	assert cycle_variation_piece(
		navigator.board,
		"e4",
		"n",
		reverse=False,
		white_at_bottom=True,
	) == "b1"
	assert cycle_variation_piece(
		navigator.board,
		"e4",
		"n",
		reverse=False,
		white_at_bottom=False,
	) == "g8"


def test_pv_queries_use_the_variation_board_for_moves_rays_and_fen() -> None:
	navigator = VariationNavigator(
		"rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		(_variation(1, ("e2e4",)),),
		"position-1",
	)
	assert navigator.move_forward() == "e4"
	assert navigator.board.fen().startswith("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/")
	assert "e5" in legal_variation_moves(navigator.board, "e7")
	assert legal_variation_moves(navigator.board, "e7", captures_only=True) == ()
	rays = scan_variation_ray("e4", diagonal=False, reverse=False, white_at_bottom=True)
	assert rays[0][0] == "e5"
