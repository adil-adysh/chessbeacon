from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.presentation.announcements import (
	Verbosity,
	format_position,
	format_square,
	position_announcement,
)


def test_minimal_announcement_identifies_empty_square_without_extra_state() -> None:
	board = BoardState()
	assert format_position(position_announcement(board, "d5"), Verbosity.MINIMAL) == "No piece on d5."


def test_square_announcement_identifies_square_and_piece_concisely() -> None:
	assert format_square(BoardState(), "e2") == "e2, white pawn."


def test_standard_announcement_reports_piece_turn_and_last_move() -> None:
	board = BoardState()
	board.push_uci("e2e4")
	assert format_position(position_announcement(board, "e4")) == "e4, white pawn. Black to move. Last move: e4."


def test_detailed_announcement_reports_checkmate_and_end_of_game() -> None:
	board = BoardState("7k/6Q1/6K1/8/8/8/8/8 b - - 0 1")
	text = format_position(position_announcement(board, "h8"), Verbosity.DETAILED)
	assert "Black king in check" not in text
	assert "Black is checkmated. End of game." in text
