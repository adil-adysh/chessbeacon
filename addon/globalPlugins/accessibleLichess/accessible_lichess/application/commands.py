import re
from collections.abc import Callable
from dataclasses import dataclass

from ..chess_core.board import parse_square
from .exploration_dsl import EXPLORATION_ACTIONS, ExplorationRequest, parse_exploration

_UCI_MOVE = re.compile(r"^[a-h][1-8][a-h][1-8][qrbn]?$", re.IGNORECASE)
_SAN_MOVE = re.compile(
	r"^(?:O-O(?:-O)?|0-0(?:-0)?|(?:[KQRBN](?:[a-h][1-8]|[a-h]|[1-8])?x?|[a-h]?x?)[a-h][1-8](?:=[QRBN])?[+#]?)$",
	re.IGNORECASE,
)


INSPECTION_ARITY = {"value": 1, "threats": 1, "mobility": 1, "compare": 2, "pieces": 0, "weakpieces": 0}


@dataclass(frozen=True)
class BoardCommand:
	name: str
	argument: str | None = None
	exploration: ExplorationRequest | None = None
	inspection_squares: tuple[str, ...] = ()


@dataclass(frozen=True)
class CommandResult:
	accepted: bool
	clear_input: bool
	message: str | None = None
	focus_target: str | None = None

	@property
	def succeeded(self) -> bool:
		return self.accepted

	@property
	def error(self) -> str | None:
		return self.message


CommandExecution = CommandResult


def execute_board_command(
	text: str,
	execute: Callable[[BoardCommand], bool | CommandResult],
) -> CommandResult:
	"""Parse and dispatch one command, preserving acceptance and input-clear policy."""
	try:
		command = parse_board_command(text)
	except ValueError as error:
		return CommandResult(False, False, str(error))
	try:
		result = execute(command)
	except ValueError as error:
		return CommandResult(False, False, str(error))
	if isinstance(result, CommandResult):
		return result
	accepted = bool(result)
	return CommandResult(accepted, accepted)


def parse_board_command(text: str) -> BoardCommand:
	if not isinstance(text, str):
		raise TypeError("Board command must be text")
	parts = text.strip().split()
	if not parts:
		raise ValueError("Enter a board command")
	name = parts[0].lower()
	if name == "readline" and len(parts) == 2 and parts[1].lower() == "details":
		return BoardCommand("analysis_read_line", "details")
	if name in INSPECTION_ARITY:
		arity = INSPECTION_ARITY[name]
		if len(parts) != arity + 1:
			examples = ("", " d5", " d5 f3")
			raise ValueError(f"Use {name}{examples[arity]}.")
		squares = tuple(part.lower() for part in parts[1:])
		for square in squares:
			parse_square(square)
		return BoardCommand(f"inspect_{name}", inspection_squares=squares)
	if len(parts) == 1:
		mode_actions = {
			"view": "mode_view", "analyze": "mode_analyze", "play": "mode_play",
			"readline": "analysis_read_line", "branch": "analysis_branch",
			"selectline": "analysis_select_line", "returnline": "analysis_return_line",
			"insertline": "analysis_insert_line",
			"parent": "analysis_parent", "root": "analysis_root", "back": "analysis_back",
			"undo": "analysis_undo", "redo": "analysis_redo",
		}
		if name in mode_actions:
			return BoardCommand(mode_actions[name])
	if name in ("branch", "redo"):
		if len(parts) == 1:
			return BoardCommand("analysis_branch" if name == "branch" else "analysis_redo")
		if len(parts) == 2 and parts[1].isdigit() and 1 <= int(parts[1]) <= 4:
			return BoardCommand("analysis_branch" if name == "branch" else "analysis_redo", parts[1])
		if len(parts) == 2:
			raise ValueError(f"{name.capitalize()} branch choice must be between 1 and 4")
	if name in EXPLORATION_ACTIONS:
		request = parse_exploration(text.strip(), multiple=name == "lines")
		return BoardCommand(EXPLORATION_ACTIONS[name], exploration=request)
	if name == "selectline" and len(parts) == 2 and parts[1].isdigit():
		rank = int(parts[1])
		if 1 <= rank <= 4:
			return BoardCommand("analysis_select_line", str(rank))
		raise ValueError("Line rank must be between 1 and 4")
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
		"c/clock, l/last, o, eval, best [1-128], prev, next, live, stop, "
		"view, analyze, play, line <ranks>(<plies>), lines <count>(<plies>), "
		"nextline <ranks>(<plies>), selectline [rank], readline, returnline, insertline, branch, parent, root, back, undo, redo, or help"
	)
