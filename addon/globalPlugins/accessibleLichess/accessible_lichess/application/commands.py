import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from ..chess_core.board import MoveRecord, parse_square
from .exploration_dsl import EXPLORATION_ACTIONS, ExplorationRequest, parse_exploration
from .inspection_spec import (
	INSPECTION_SPEC_BY_NAME,
	SQUARE_ARITY_BY_ACTION,
	InspectionQuery,
	parse_inspection_query,
)
from .line_document import MoveDocument
from .sound_events import FeedbackOrigin
from .spatial_dsl import SPATIAL_HELP, SpatialQuery, parse_spatial_query
from .text_document import ReadOnlyTextDocument

_UCI_MOVE = re.compile(r"^[a-h][1-8][a-h][1-8][qrbn]?$", re.IGNORECASE)
_SAN_MOVE = re.compile(
	r"^(?:(?:O-O(?:-O)?|0-0(?:-0)?)[+#]?|(?:[KQRBN](?:[a-h][1-8]|[a-h]|[1-8])?x?|[a-h]?x?)[a-h][1-8](?:=[QRBN])?[+#]?)$",
	re.IGNORECASE,
)


INSPECTION_ARITY = SQUARE_ARITY_BY_ACTION


class CommandCategory(StrEnum):
	MOVE = "move"
	NAVIGATION = "navigation"
	ANALYSIS = "analysis"
	INSPECTION = "inspection"
	GAME_INFORMATION = "game_information"
	WORKSPACE = "workspace"


class CommandKind(StrEnum):
	category: CommandCategory

	def __new__(cls, value: str, category: CommandCategory):
		kind = str.__new__(cls, value)
		kind._value_ = value
		kind.category = category
		return kind

	MOVE = "move", CommandCategory.MOVE
	BOARD = "board", CommandCategory.NAVIGATION
	PREVIOUS_BOARD_MOVE = "previous_board_move", CommandCategory.NAVIGATION
	NEXT_BOARD_MOVE = "next_board_move", CommandCategory.NAVIGATION
	PREVIOUS_MOVE = "previous_move", CommandCategory.NAVIGATION
	NEXT_MOVE = "next_move", CommandCategory.NAVIGATION
	FIRST_POSITION = "first_position", CommandCategory.NAVIGATION
	LATEST_POSITION = "latest_position", CommandCategory.NAVIGATION
	READ_MOVES = "read_moves", CommandCategory.GAME_INFORMATION
	RETURN_LIVE = "return_live", CommandCategory.NAVIGATION
	ANALYSIS_READ_LINE = "analysis_read_line", CommandCategory.ANALYSIS
	ANALYSIS_BRANCH = "analysis_branch", CommandCategory.ANALYSIS
	ANALYSIS_SELECT_LINE = "analysis_select_line", CommandCategory.ANALYSIS
	ANALYSIS_RETURN_LINE = "analysis_return_line", CommandCategory.ANALYSIS
	ANALYSIS_INSERT_LINE = "analysis_insert_line", CommandCategory.ANALYSIS
	ANALYSIS_PARENT = "analysis_parent", CommandCategory.ANALYSIS
	ANALYSIS_ROOT = "analysis_root", CommandCategory.ANALYSIS
	ANALYSIS_BACK = "analysis_back", CommandCategory.ANALYSIS
	ANALYSIS_UNDO = "analysis_undo", CommandCategory.ANALYSIS
	ANALYSIS_REDO = "analysis_redo", CommandCategory.ANALYSIS
	ANALYSIS_LINE = "analysis_line", CommandCategory.ANALYSIS
	ANALYSIS_LINES = "analysis_lines", CommandCategory.ANALYSIS
	ANALYSIS_NEXTLINE = "analysis_nextline", CommandCategory.ANALYSIS
	ANALYSIS_BEST = "analysis_best", CommandCategory.ANALYSIS
	ANALYSIS_EVAL = "analysis_eval", CommandCategory.ANALYSIS
	ANALYSIS_STOP = "analysis_stop", CommandCategory.ANALYSIS
	ANALYSIS_PREV_LINE = "analysis_prev_line", CommandCategory.ANALYSIS
	ANALYSIS_NEXT_LINE = "analysis_next_line", CommandCategory.ANALYSIS
	ANALYSIS_PLAY_BEST = "analysis_play_best", CommandCategory.ANALYSIS
	ANALYSIS_ENGINE_MOVE = "analysis_engine_move", CommandCategory.ANALYSIS
	TOGGLE_ENGINE_ANALYSIS = "toggle_engine_analysis", CommandCategory.ANALYSIS
	PIECES = "pieces", CommandCategory.INSPECTION
	SCAN = "scan", CommandCategory.INSPECTION
	INSPECT = "inspect", CommandCategory.INSPECTION
	INSPECT_VALUE = "inspect_value", CommandCategory.INSPECTION
	INSPECT_THREATS = "inspect_threats", CommandCategory.INSPECTION
	INSPECT_MOBILITY = "inspect_mobility", CommandCategory.INSPECTION
	INSPECT_COMPARE = "inspect_compare", CommandCategory.INSPECTION
	INSPECT_PIECES = "inspect_pieces", CommandCategory.INSPECTION
	INSPECT_WEAKPIECES = "inspect_weakpieces", CommandCategory.INSPECTION
	ANNOUNCE_CLOCK = "announce_clock", CommandCategory.GAME_INFORMATION
	ANNOUNCE_LIVE_CLOCK = "announce_live_clock", CommandCategory.GAME_INFORMATION
	ANNOUNCE_HISTORICAL_CLOCK = "announce_historical_clock", CommandCategory.GAME_INFORMATION
	ANNOUNCE_CLOCK_STATUS = "announce_clock_status", CommandCategory.GAME_INFORMATION
	ANNOUNCE_LAST_MOVE = "announce_last_move", CommandCategory.GAME_INFORMATION
	ANNOUNCE_OPPONENT = "announce_opponent", CommandCategory.GAME_INFORMATION
	ANNOUNCE_POSITION_STATUS = "announce_position_status", CommandCategory.GAME_INFORMATION
	ANNOUNCE_CONTEXT = "announce_context", CommandCategory.GAME_INFORMATION
	MODE_VIEW = "mode_view", CommandCategory.WORKSPACE
	MODE_ANALYZE = "mode_analyze", CommandCategory.WORKSPACE
	MODE_PLAY = "mode_play", CommandCategory.WORKSPACE
	HELP = "help", CommandCategory.WORKSPACE


@dataclass(frozen=True)
class BoardCommand:
	name: str
	argument: str | None = None
	exploration: ExplorationRequest | None = None
	inspection_squares: tuple[str, ...] = ()
	inspection: InspectionQuery | None = None
	spatial_query: SpatialQuery | None = None
	details: bool = False

	@property
	def kind(self) -> CommandKind | None:
		try:
			return CommandKind(self.name)
		except ValueError:
			return None

	@property
	def category(self) -> CommandCategory | None:
		kind = self.kind
		return kind.category if kind is not None else None


class NavigationEffect(StrEnum):
	CHANGED = "changed"
	UNCHANGED = "unchanged"
	REJECTED = "rejected"


@dataclass(frozen=True)
class CommandResult:
	accepted: bool
	clear_input: bool
	message: str | None = None
	focus_target: str | None = None
	navigation_effect: NavigationEffect | None = None
	document: MoveDocument | None = None
	move: MoveRecord | None = None
	report: ReadOnlyTextDocument | None = None
	navigation_origin: FeedbackOrigin | None = None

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
	if name in SPATIAL_HELP:
		try:
			query = parse_spatial_query(name, parts[1:])
		except ValueError as error:
			example = SPATIAL_HELP[name].use_cases[0][2]
			raise ValueError(f"{error} Try {example}, or help {name}.") from error
		legacy_inspection = None
		if name in {"control", "access"} and query.square is not None and not query.regions:
			legacy_inspection = InspectionQuery(name, (query.square,), details=query.details)
		return BoardCommand(
			CommandKind.INSPECT,
			argument=name,
			inspection=legacy_inspection,
			spatial_query=query,
			details=query.details,
		)
	if name == "readmoves" and len(parts) == 1:
		return BoardCommand(CommandKind.READ_MOVES)
	if name == "readline" and len(parts) == 2 and parts[1].lower() == "details":
		return BoardCommand(CommandKind.ANALYSIS_READ_LINE, "details")
	if name in INSPECTION_SPEC_BY_NAME:
		spec = INSPECTION_SPEC_BY_NAME[name]
		want_details = len(parts) >= 2 and parts[-1].lower() in {"details", "full"}
		raw_args = parts[1:-1] if want_details else parts[1:]
		query = parse_inspection_query(
			spec,
			raw_args,
			details=want_details,
			is_valid_move=lambda token: bool(_UCI_MOVE.fullmatch(token) or _SAN_MOVE.fullmatch(token)),
		)
		squares = tuple(part.lower() for part in raw_args) if spec.command_name != "inspect" else ()
		argument = spec.name if spec.command_name == "inspect" else None
		return BoardCommand(
			spec.command_name,
			argument=argument,
			inspection_squares=squares,
			inspection=query,
			details=want_details,
		)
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
			return BoardCommand(CommandKind.ANALYSIS_BRANCH if name == "branch" else "analysis_redo")
		if len(parts) == 2 and re.fullmatch(r"\d+", parts[1]) and int(parts[1]) >= 1:
			return BoardCommand(CommandKind.ANALYSIS_BRANCH if name == "branch" else "analysis_redo", parts[1])
		if len(parts) == 2:
			raise ValueError(f"{name.capitalize()} branch choice must be a positive number")
	if name in EXPLORATION_ACTIONS:
		request = parse_exploration(text.strip(), multiple=name == "lines")
		return BoardCommand(EXPLORATION_ACTIONS[name], exploration=request)
	if name == "selectline" and len(parts) == 2 and re.fullmatch(r"\d+", parts[1]):
		rank = int(parts[1])
		if rank >= 1:
			return BoardCommand(CommandKind.ANALYSIS_SELECT_LINE, str(rank))
		raise ValueError("Line rank must be a positive number")
	if name in ("b", "board"):
		if len(parts) == 1:
			return BoardCommand(CommandKind.BOARD)
		if len(parts) == 2:
			coordinate = parts[1].lower()
			parse_square(coordinate)
			return BoardCommand(CommandKind.BOARD, coordinate)
	if name == "p" and len(parts) == 2 and len(parts[1]) == 1 and parts[1].lower() in "kqrbnpa":
		return BoardCommand(CommandKind.PIECES, parts[1])
	if name in ("s", "scan") and len(parts) == 2:
		value = parts[1].lower()
		if value in "12345678abcdefgh" and len(value) == 1:
			return BoardCommand(CommandKind.SCAN, value)
	if name == "help" and len(parts) <= 2:
		return BoardCommand(CommandKind.HELP, parts[1].lower() if len(parts) == 2 else None)
	if name == "clock" and len(parts) == 2:
		sub = parts[1].lower()
		if sub == "live":
			return BoardCommand(CommandKind.ANNOUNCE_LIVE_CLOCK)
		if sub == "history":
			return BoardCommand(CommandKind.ANNOUNCE_HISTORICAL_CLOCK)
		if sub == "status":
			return BoardCommand(CommandKind.ANNOUNCE_CLOCK_STATUS)
	if (name in {"c", "clock"} and (len(parts) == 1 or len(parts) == 2 and parts[1].lower() == "clock")):
		return BoardCommand(CommandKind.ANNOUNCE_CLOCK)
	if (name in {"l", "last"} and (len(parts) == 1 or len(parts) == 2 and parts[1].lower() == "last")):
		return BoardCommand(CommandKind.ANNOUNCE_LAST_MOVE)
	if name == "o" and len(parts) == 1:
		return BoardCommand(CommandKind.ANNOUNCE_OPPONENT)
	if name in {"context", "where"} and len(parts) == 1:
		return BoardCommand(CommandKind.ANNOUNCE_CONTEXT)
	if name == "return" and len(parts) == 2 and parts[1].lower() == "live":
		return BoardCommand(CommandKind.RETURN_LIVE)
	if name == "best":
		if len(parts) == 1:
			return BoardCommand(CommandKind.ANALYSIS_BEST)
		if len(parts) == 2 and re.fullmatch(r"\d+", parts[1]):
			rank = int(parts[1])
			if 1 <= rank <= 128:
				return BoardCommand(CommandKind.ANALYSIS_BEST, str(rank))
	if len(parts) == 1:
		analysis_actions = {
			"eval": "analysis_eval",
			"prev": "previous_move",
			"previous": "previous_move",
			"next": "next_move",
			"live": "return_live",
			"status": "announce_position_status",
			"sync": "announce_position_status",
			"stop": "analysis_stop",
		}
		if name in analysis_actions:
			return BoardCommand(analysis_actions[name])
	if len(parts) == 2 and name in ("prev", "previous", "next") and parts[1].lower() == "line":
		return BoardCommand(CommandKind.ANALYSIS_PREV_LINE if name in ("prev", "previous") else "analysis_next_line")
	if len(parts) == 1 and (_UCI_MOVE.fullmatch(parts[0]) or _SAN_MOVE.fullmatch(parts[0])):
		return BoardCommand(CommandKind.MOVE, parts[0])
	raise ValueError(
		"Use b <square>, p <piece>, s <rank or file>, a SAN/UCI move, "
		"c/clock, clock live, clock history, clock status, l/last, o, status/sync, eval, best [1-128], prev, next, live/return live, stop, "
		"view, analyze, play, line <ranks>(<plies>), lines <count>(<plies>), "
		"nextline <ranks>(<plies>), selectline [rank], readline, returnline, insertline, branch, parent, root, back, undo, redo, context, or help"
	)
