import pytest
from globalPlugins.accessibleLichess.accessible_lichess.controller.commands import (
	BoardCommand,
	parse_board_command,
)


@pytest.mark.parametrize(
	("text", "expected"),
	[
		("b e4", BoardCommand("board", "e4")),
		("BOARD E4", BoardCommand("board", "e4")),
		("p N", BoardCommand("pieces", "N")),
		("p a", BoardCommand("pieces", "a")),
		("s 1", BoardCommand("scan", "1")),
		("s H", BoardCommand("scan", "h")),
		("help", BoardCommand("help", None)),
		("e4", BoardCommand("move", "e4")),
		("Nf3", BoardCommand("move", "Nf3")),
		("e2e4", BoardCommand("move", "e2e4")),
		("a7a8n", BoardCommand("move", "a7a8n")),
	],
)
def test_parse_board_command(text: str, expected: BoardCommand) -> None:
	assert parse_board_command(text) == expected


@pytest.mark.parametrize("text", ["", "b", "b i4", "p x", "s 9", "s z", "eval", "next extra"])
def test_parse_board_command_rejects_unknown_or_malformed_input(text: str) -> None:
	with pytest.raises(ValueError):
		parse_board_command(text)


def test_parse_board_command_rejects_non_text_input() -> None:
	with pytest.raises(TypeError, match="must be text"):
		parse_board_command(None)
