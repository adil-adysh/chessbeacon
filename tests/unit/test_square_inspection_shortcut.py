import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.commands import parse_board_command
from globalPlugins.accessibleLichess.accessible_lichess.application.square_inspection import (
	SquareInspectionRepeat,
	square_inspection_command,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.inspection import inspect_position


def test_occupied_square_uses_existing_threat_inspection_without_engine() -> None:
	fen = chess.STARTING_FEN
	command = square_inspection_command(fen, "e2")
	assert command.inspection is not None
	assert command.inspection.action == "threats"
	assert "white pawn on e2" in inspect_position(fen, command.inspection).summary.lower()


def test_empty_square_uses_geometric_control_inspection() -> None:
	command = square_inspection_command(chess.STARTING_FEN, "e4")
	assert command.spatial_query is not None
	assert command.spatial_query.square == chess.parse_square("e4")


def test_selected_destination_inspects_a_legal_hypothetical_move_on_a_copy() -> None:
	fen = chess.STARTING_FEN
	command = square_inspection_command(fen, "e4", selected_origin="e2")
	assert command.inspection is not None
	assert command.inspection.action == "whatif"
	assert command.inspection.move == "e2e4"
	assert "white plays e4" in inspect_position(fen, command.inspection).summary.lower()
	assert chess.Board(fen).fen() == chess.STARTING_FEN


def test_selected_illegal_destination_and_promotion_are_reported_without_mutation() -> None:
	fen = chess.STARTING_FEN
	with pytest.raises(ValueError, match="Illegal move"):
		square_inspection_command(fen, "e5", selected_origin="e2")

	promotion = "7k/P7/8/8/8/8/8/7K w - - 0 1"
	with pytest.raises(ValueError, match="Promotion required"):
		square_inspection_command(promotion, "a8", selected_origin="a7")
	assert chess.Board(promotion).fen() == promotion


def test_quick_repeat_is_detailed_once_and_resets_for_context_changes() -> None:
	repeat = SquareInspectionRepeat(interval_seconds=0.8)
	assert not repeat.next_is_detailed(chess.STARTING_FEN, "e2", None, now=10.0)
	assert repeat.next_is_detailed(chess.STARTING_FEN, "e2", None, now=10.3)
	assert not repeat.next_is_detailed(chess.STARTING_FEN, "e2", None, now=10.4)
	assert not repeat.next_is_detailed(chess.STARTING_FEN, "e3", None, now=10.5)
	assert not repeat.next_is_detailed(chess.STARTING_FEN, "e2", "e2", now=10.6)
	assert not repeat.next_is_detailed(chess.STARTING_FEN, "e2", None, now=11.5)
	repeat.reset()
	assert not repeat.next_is_detailed(chess.STARTING_FEN, "e2", None, now=11.6)


def test_detail_repeat_keeps_existing_command_parsing_contract() -> None:
	command = parse_board_command("threats e2 details")
	assert command.inspection is not None
	assert command.inspection.details


@pytest.mark.parametrize(
	("fen", "square", "expected"),
	[
		("7k/6Q1/6K1/8/8/8/8/8 b - - 0 1", "h8", "Checkmate."),
		("4k3/8/8/8/1b6/8/4r3/4K3 w - - 0 1", "e1", "Double check"),
		("k3r3/8/8/8/8/8/8/4K3 w - - 0 1", "e1", "In check by"),
		("7k/8/8/8/8/8/8/K7 w - - 0 1", "a1", "3 legal king moves"),
		("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1", "h8", "Stalemate."),
	],
)
def test_king_square_inspection_reports_verified_terminal_and_mobility_facts(fen, square, expected) -> None:
	command = square_inspection_command(fen, square)
	assert command.inspection is not None
	spoken = inspect_position(fen, command.inspection).summary
	assert expected in spoken


def test_king_mobility_is_not_reported_as_legal_when_the_king_is_not_to_move() -> None:
	fen = "7k/8/8/8/8/8/8/K7 b - - 0 1"
	command = square_inspection_command(fen, "a1")
	assert command.inspection is not None
	spoken = inspect_position(fen, command.inspection).summary
	assert "King is not on move" in spoken
	assert "legal king move" not in spoken
