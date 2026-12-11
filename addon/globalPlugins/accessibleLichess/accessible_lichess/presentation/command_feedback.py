"""Format command results and branch choices for speech.

The workspace session returns structured command results. This module is the one
presentation authority that turns them into natural chess wording, so the two board
dialogs cannot drift in how they describe a move or a numbered branch choice.
"""

from __future__ import annotations

from collections.abc import Sequence

from ..application.commands import CommandResult
from ..chess_core.board import MoveRecord
from .move_speech import Verbosity, describe_move

__all__ = ["describe_branch_choices", "format_command_result"]

_NUMBER_WORDS = {
	1: "One",
	2: "Two",
	3: "Three",
	4: "Four",
	5: "Five",
	6: "Six",
	7: "Seven",
	8: "Eight",
	9: "Nine",
	10: "Ten",
}


def describe_branch_choices(moves: Sequence[MoveRecord], verbosity: Verbosity = Verbosity.STANDARD) -> str:
	"""Name numbered hypothetical alternatives from their validated move records."""
	records = tuple(moves)
	if not records:
		return "No saved branches are available at this position."
	count = _NUMBER_WORDS.get(len(records), str(len(records)))
	parts = [f"{count} alternative{'s' if len(records) != 1 else ''}."]
	for index, record in enumerate(records, start=1):
		parts.append(f"Choice {index}: {describe_move(record, verbosity)}.")
	return " ".join(parts)


def format_command_result(result: CommandResult, verbosity: Verbosity = Verbosity.STANDARD) -> str | None:
	"""Combine a command's own message with its validated move description."""
	message = result.message
	if result.move is None:
		return message
	description = describe_move(result.move, verbosity)
	return f"{message} {description}." if message else f"{description}."
