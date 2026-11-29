import pytest

from globalPlugins.accessibleLichess.accessible_lichess.engine.models import Variation
from globalPlugins.accessibleLichess.accessible_lichess.engine.variation import StaleVariationError, VariationNavigator

import chess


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
