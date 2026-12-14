import chess
from globalPlugins.accessibleLichess.accessible_lichess.presentation.puzzle_navigation import (
	adjacent_visual_square,
	cycle_puzzle_piece,
	puzzle_piece_locations,
	puzzle_position_status,
	puzzle_rank_or_file,
)


def test_piece_locations_follow_the_displayed_board_orientation() -> None:
	board = chess.Board()

	assert puzzle_piece_locations(board, "N") == "White N pieces: b1, g1"
	assert puzzle_piece_locations(board, "n", white_at_bottom=False) == "Black n pieces: g8, b8"
	all_pieces = puzzle_piece_locations(board, "A")
	assert all_pieces == "White all pieces: " + ", ".join(
		[f"{file}{rank}" for rank in ("2", "1") for file in "abcdefgh"]
	)
	assert puzzle_piece_locations(board, "a") == "Black all pieces: " + ", ".join(
		[f"{file}{rank}" for rank in ("8", "7") for file in "abcdefgh"]
	)


def test_rank_and_file_readings_name_piece_occupants() -> None:
	board = chess.Board()

	assert puzzle_rank_or_file(board, "1").startswith("Rank 1: a1, white rook; b1, white knight")
	assert puzzle_rank_or_file(board, "a", white_at_bottom=False).startswith("File a: a1, white rook; a2, white pawn")


def test_position_status_reports_check_and_terminal_positions() -> None:
	assert puzzle_position_status(chess.Board()) == "White to move."
	check = chess.Board("4k3/8/8/8/8/8/4r3/4K3 w - - 0 1")
	assert puzzle_position_status(check) == "White to move. Check."
	mate = chess.Board("7k/6Q1/6K1/8/8/8/8/8 b - - 0 1")
	assert puzzle_position_status(mate) == "Black is checkmated."


def test_piece_cycle_wraps_in_visual_order_without_mutating_position() -> None:
	board = chess.Board()
	fen = board.fen()

	assert cycle_puzzle_piece(board, "b1", "n") == "g1"
	assert cycle_puzzle_piece(board, "b1", "n", reverse=True) == "g8"
	assert cycle_puzzle_piece(board, "a2", "n") == "b8"
	assert cycle_puzzle_piece(chess.Board(None), "a1", "q") is None
	assert board.fen() == fen


def test_arrow_navigation_follows_display_orientation_and_stops_at_edges() -> None:
	assert adjacent_visual_square("e4", "up") == "e5"
	assert adjacent_visual_square("e4", "right") == "f4"
	assert adjacent_visual_square("e4", "up", white_at_bottom=False) == "e3"
	assert adjacent_visual_square("e4", "right", white_at_bottom=False) == "d4"
	assert adjacent_visual_square("h8", "up") is None
	assert adjacent_visual_square("a8", "right", white_at_bottom=False) is None
