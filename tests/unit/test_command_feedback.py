from globalPlugins.accessibleLichess.accessible_lichess.application.commands import CommandResult
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.presentation.command_feedback import (
	describe_branch_choices,
	format_command_result,
)


def test_branch_choices_are_numbered_and_spoken_as_natural_moves() -> None:
	board = BoardState()
	first = board.push_uci("e2e4")
	board = BoardState()
	second = board.push_uci("d2d4")
	board = BoardState()
	third = board.push_uci("g1f3")

	text = describe_branch_choices((first, second, third))

	assert text == (
		"Three alternatives. "
		"Choice 1: White pawn from e2 to e4. "
		"Choice 2: White pawn from d2 to d4. "
		"Choice 3: White knight from g1 to f3."
	)


def test_single_branch_choice_uses_singular_wording() -> None:
	record = BoardState().push_uci("e2e4")

	assert describe_branch_choices((record,)).startswith("One alternative. Choice 1:")


def test_no_branch_choices_is_explicit() -> None:
	assert describe_branch_choices(()) == "No saved branches are available at this position."


def test_command_result_combines_its_message_and_move_description() -> None:
	record = BoardState().push_uci("e2e4")

	assert format_command_result(CommandResult(True, True, "Inserted the line:", move=record)) == (
		"Inserted the line: White pawn from e2 to e4."
	)
	assert format_command_result(CommandResult(True, True, move=record)) == (
		"White pawn from e2 to e4."
	)
	assert format_command_result(CommandResult(True, True)) is None
