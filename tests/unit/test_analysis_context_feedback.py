import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import InteractionMode
from globalPlugins.accessibleLichess.accessible_lichess.presentation.analysis_context import (
	format_analysis_context,
)


def _board(move_number: int, *, white_to_move: bool = True) -> chess.Board:
	board = chess.Board()
	board.set_board_fen(board.board_fen())
	board.fullmove_number = move_number
	board.turn = chess.WHITE if white_to_move else chess.BLACK
	return board


def test_original_position_context_reports_activity_mode_turn_and_auto_state():
	text = format_analysis_context(
		activity="Review & Analyze",
		mode=InteractionMode.VIEW,
		board=_board(18),
		automatic_analysis=True,
	)
	assert text == "Review & Analyze. View mode. Original game. Move 18. White to move. Automatic analysis on."


def test_branch_context_reports_root_and_exact_exploration_distance():
	text = format_analysis_context(
		activity="Watch Live",
		mode=InteractionMode.ANALYZE,
		board=_board(20, white_to_move=False),
		automatic_analysis=False,
		branch_ply=4,
		branch_origin_move=18,
	)
	assert text == "Watch Live. Analyze mode. Variation from move 18. 4 plies explored. Move 20. Black to move. Automatic analysis off."


def test_candidate_context_reports_rank_cursor_length_and_candidate_origin():
	text = format_analysis_context(
		activity="PGN review",
		mode=InteractionMode.VIEW,
		board=_board(19, white_to_move=False),
		automatic_analysis=True,
		candidate_rank=2,
		preview_ply=3,
		preview_length=10,
		candidate_origin_move=18,
	)
	assert text == "PGN review. View mode. Second engine line. Ply 3 of 10. Move 19. Black to move. Started from move 18. Automatic analysis on."


@pytest.mark.parametrize(
	("behind", "expected"),
	[
		(1, "Official broadcast. View mode. Reviewing move 24. 1 ply behind live. Black to move. Automatic analysis off."),
		(3, "Official broadcast. View mode. Reviewing move 24. 3 plies behind live. Black to move. Automatic analysis off."),
	],
)
def test_spectator_review_context_uses_exact_ply_distance(behind, expected):
	text = format_analysis_context(
		activity="Official broadcast",
		mode=InteractionMode.VIEW,
		board=_board(24, white_to_move=False),
		automatic_analysis=False,
		spectator_plies_behind=behind,
		following_live=False,
		live_move_number=26,
	)
	assert text == expected


def test_following_context_says_latest_received_not_live_server_state():
	text = format_analysis_context(
		activity="Watch Live",
		mode=InteractionMode.VIEW,
		board=_board(33, white_to_move=False),
		automatic_analysis=False,
		spectator_plies_behind=0,
		following_live=True,
		live_move_number=33,
	)
	assert text == "Watch Live. View mode. Latest received position. Move 33. Black to move. Automatic analysis off."


@pytest.mark.parametrize(
	"kwargs",
	[
		{"candidate_rank": 0, "preview_ply": 0, "preview_length": 1, "candidate_origin_move": 1},
		{"branch_ply": -1, "branch_origin_move": 1},
		{"spectator_plies_behind": -1},
	],
)
def test_invalid_context_facts_are_rejected(kwargs):
	with pytest.raises(ValueError):
		format_analysis_context(
			activity="Test",
			mode=InteractionMode.VIEW,
			board=chess.Board(),
			automatic_analysis=False,
			**kwargs,
		)
