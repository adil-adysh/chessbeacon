from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.presentation.announcements import (
	ClockWarningTracker,
	Verbosity,
	format_clock_announcement,
	format_coordinate_move,
	format_game_status,
	format_history_move,
	format_move_announcement,
	format_online_result,
	format_pgn_boundary,
	format_position,
	format_square,
	position_announcement,
	square_accessible_name,
	summary_announcement,
)


def test_minimal_announcement_identifies_empty_square_without_extra_state() -> None:
	board = BoardState()
	assert format_position(position_announcement(board, "d5"), Verbosity.MINIMAL) == "D5, empty."


def test_square_announcement_identifies_square_and_piece_concisely() -> None:
	assert format_square(BoardState(), "e2") == "E2, white pawn."


def test_standard_announcement_reports_piece_turn_and_last_move() -> None:
	board = BoardState()
	board.push_uci("e2e4")
	assert format_position(position_announcement(board, "e4")) == (
		"E4, white pawn. Black to move. Last move: White pawn to e4."
	)


def test_detailed_announcement_reports_checkmate_and_end_of_game() -> None:
	board = BoardState("7k/6Q1/6K1/8/8/8/8/8 b - - 0 1")
	text = format_position(position_announcement(board, "h8"), Verbosity.DETAILED)
	assert "Black king in check" not in text
	assert "Black is checkmated. End of game." in text


def test_accessible_name_marks_only_actual_move_origin() -> None:
	board = BoardState()
	assert square_accessible_name(board, "e2") == "E2, white pawn"
	assert square_accessible_name(board, "e2", is_move_origin=True) == "E2, white pawn, move origin"
	assert square_accessible_name(board, "e4") == "E4, empty"


def test_move_announcement_names_the_moving_piece_for_played_and_undone_capture() -> None:
	board = BoardState()
	for uci in ("e2e4", "d7d5"):
		board.push_uci(uci)
	move = board.push_uci("e4d5")
	assert "White pawn from e4 captures the black pawn on d5" in format_move_announcement(move, board)
	assert format_move_announcement(move, board, action="undone") == (
		"Undid: White pawn from e4 captures the black pawn on d5."
	)


def test_history_move_announcement_names_move_number_color_and_origin() -> None:
	board = BoardState("7k/8/8/8/8/5n2/8/K7 b - - 0 18")
	move = board.push_uci("f3d4")
	assert format_history_move(move) == "Move 18: Black knight from f3 to d4."


def test_non_capture_announcement_names_the_moving_piece_and_san() -> None:
	board = BoardState()
	move = board.push_uci("e2e4")
	assert format_move_announcement(move, board).startswith("White pawn from e2 to e4:")


def test_pgn_boundary_announcement_is_directional_and_handles_no_loaded_game() -> None:
	assert format_pgn_boundary(forward=False, has_pgn=True) == "Beginning of game."
	assert format_pgn_boundary(forward=True, has_pgn=True) == "End of game."
	assert format_pgn_boundary(forward=False, has_pgn=False) == "No PGN move to review."


def test_move_announcement_includes_promotion_and_checkmate_once() -> None:
	board = BoardState("7k/P7/6K1/8/8/8/8/8 w - - 0 1")
	move = board.push_uci("a7a8q")
	text = format_move_announcement(move, board)
	assert "becomes a queen" in text
	assert text.lower().count("checkmate") == 1


def test_summary_describes_position_without_repeating_focus_square() -> None:
	board = BoardState()
	text = summary_announcement(board)
	assert "White to move" in text
	assert "e4" not in text


def test_game_announcement_reports_side_move_capture_check_and_terminal_result() -> None:
	board = BoardState()
	for uci in ("e2e4", "d7d5"):
		board.push_uci(uci)
	move = board.push_uci("e4d5")
	assert "White pawn from e4 captures the black pawn on d5" in format_move_announcement(move, board)
	assert "Black to move. Game status: active." == format_game_status(side_to_move="black", status="active")
	assert "White to move. Analysis board." == format_game_status(side_to_move="white", status="analysis board")
	assert "Game status: engine error." in format_game_status(side_to_move="white", status="engineError")

	mate = BoardState()
	for uci in ("f2f3", "e7e5", "g2g4"):
		mate.push_uci(uci)
	last_move = mate.push_uci("d8h4")
	assert "Checkmate" in format_move_announcement(last_move, mate)
	assert "Result: 0-1" in format_game_status(side_to_move="white", status="completed", result="0-1")


def test_clock_warning_reports_the_real_remaining_time_without_lagging() -> None:
	tracker = ClockWarningTracker()
	assert tracker.warning("white", 59.9) == "White has 59 seconds remaining."
	assert tracker.warning("white", 59.0) is None
	assert tracker.warning("white", 8.0) == "White has 8 seconds remaining."
	assert tracker.warning("black", 8.0) == "Black has 8 seconds remaining."
	assert tracker.warning("black", 4.0) is None
	assert format_clock_announcement("black", 75) == "Black has 1 minute and 15 seconds remaining."
	assert format_clock_announcement("white", 60) == "White has 1 minute remaining."
	tracker.reset()
	assert tracker.warning("white", 30.5) == "White has 30 seconds remaining."


def test_online_result_uses_human_wording_without_raw_status_codes() -> None:
	assert format_online_result("mate", "white") == "Checkmate. White wins."
	assert format_online_result("resign", "black") == "Black wins by resignation."
	assert format_online_result("outoftime", "white") == "White wins on time."
	assert format_online_result("draw", None) == "Game drawn."
	assert format_online_result("aborted", None) == "Game aborted."
	assert format_online_result("someFutureStatus", "black") == "Black wins. Game ended."


def test_coordinate_move_fallback_is_readable_and_handles_promotion() -> None:
	assert format_coordinate_move("e2e4") == "Last move: e2 to e4."
	assert format_coordinate_move("a7a8q") == "Last move: a7 to a8, promotes to queen."
	assert format_coordinate_move("invalid") == "Last move details are unavailable."
