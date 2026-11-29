from dataclasses import dataclass

from ..chess_core.board import parse_square


@dataclass(frozen=True)
class BoardCommand:
	name: str
	argument: str | None = None


def parse_board_command(text: str) -> BoardCommand:
	if not isinstance(text, str):
		raise ValueError("Enter a board command")
	parts = text.strip().split()
	if not parts:
		raise ValueError("Enter a board command")
	name = parts[0].lower()
	if name in ("b", "board") and len(parts) == 2:
		coordinate = parts[1].lower()
		parse_square(coordinate)
		return BoardCommand("board", coordinate)
	if name == "p" and len(parts) == 2 and len(parts[1]) == 1 and parts[1].lower() in "kqrbnpa":
		return BoardCommand("pieces", parts[1])
	if name == "s" and len(parts) == 2:
		value = parts[1].lower()
		if value in "12345678abcdefgh" and len(value) == 1:
			return BoardCommand("scan", value)
	if name == "help" and len(parts) == 1:
		return BoardCommand("help")
	raise ValueError("Use b <square>, p <piece>, s <rank or file>, or help")
