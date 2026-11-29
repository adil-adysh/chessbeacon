import re
from collections.abc import Callable
from dataclasses import dataclass

from ..chess_core.board import parse_square

_UCI_MOVE = re.compile(r"^[a-h][1-8][a-h][1-8][qrbn]?$", re.IGNORECASE)
_SAN_MOVE = re.compile(
	r"^(?:O-O(?:-O)?|0-0(?:-0)?|(?:[KQRBN](?:[a-h][1-8]|[a-h]|[1-8])?x?|[a-h]?x?)[a-h][1-8](?:=[QRBN])?[+#]?)$",
	re.IGNORECASE,
)


@dataclass(frozen=True)
class BoardCommand:
	name: str
	argument: str | None = None


@dataclass(frozen=True)
class CommandExecution:
	succeeded: bool
	error: str | None = None


def execute_board_command(text: str, execute: Callable[[BoardCommand], bool]) -> CommandExecution:
	"""Parse and execute one command, returning whether the input may be cleared."""
	try:
		command = parse_board_command(text)
	except ValueError as error:
		return CommandExecution(False, str(error))
	try:
		return CommandExecution(bool(execute(command)))
	except ValueError as error:
		return CommandExecution(False, str(error))


def parse_board_command(text: str) -> BoardCommand:
	if not isinstance(text, str):
		raise TypeError("Board command must be text")
	parts = text.strip().split()
	if not parts:
		raise ValueError("Enter a board command")
	name = parts[0].lower()
	if name in ("b", "board"):
		if len(parts) == 1:
			return BoardCommand("board")
		if len(parts) == 2:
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
	if (name in {"c", "clock"} and (len(parts) == 1 or len(parts) == 2 and parts[1].lower() == "clock")):
		return BoardCommand("announce_clock")
	if (name in {"l", "last"} and (len(parts) == 1 or len(parts) == 2 and parts[1].lower() == "last")):
		return BoardCommand("announce_last_move")
	if name == "o" and len(parts) == 1:
		return BoardCommand("announce_opponent")
	if name == "best":
		if len(parts) == 1:
			return BoardCommand("analysis_best")
		if len(parts) == 2 and re.fullmatch(r"\d+", parts[1]):
			rank = int(parts[1])
			if 1 <= rank <= 128:
				return BoardCommand("analysis_best", str(rank))
	if len(parts) == 1:
		analysis_actions = {
			"eval": "analysis_eval",
			"prev": "previous_move",
			"previous": "previous_move",
			"next": "next_move",
			"live": "return_live",
			"stop": "analysis_stop",
		}
		if name in analysis_actions:
			return BoardCommand(analysis_actions[name])
	if len(parts) == 2 and name in ("prev", "previous", "next") and parts[1].lower() == "line":
		return BoardCommand("analysis_prev_line" if name in ("prev", "previous") else "analysis_next_line")
	if len(parts) == 1 and (_UCI_MOVE.fullmatch(parts[0]) or _SAN_MOVE.fullmatch(parts[0])):
		return BoardCommand("move", parts[0])
	raise ValueError(
		"Use b <square>, p <piece>, s <rank or file>, a SAN/UCI move, "
		"c/clock, l/last, o, eval, best [1-128], prev, next, live, stop, prev line, next line, or help"
	)
