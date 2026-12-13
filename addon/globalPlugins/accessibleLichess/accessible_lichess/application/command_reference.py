"""One declarative reference for supported board-command syntax.

Both board dialogs present help from this catalog, and tests parse every example so the
documented grammar cannot drift from the parser.
"""

from __future__ import annotations

from dataclasses import dataclass

from .commands import CommandKind
from .inspection_spec import inspection_help_aliases, inspection_help_examples
from .spatial_dsl import spatial_help_aliases, spatial_help_examples

__all__ = [
	"COMMAND_HELP",
	"CommandHelpEntry",
	"available_command_topics",
	"command_help_topic",
	"help_entry",
	"help_topics",
]


@dataclass(frozen=True)
class CommandHelpEntry:
	topic: str
	label: str
	summary: str
	examples: tuple[str, ...]
	aliases: tuple[str, ...] = ()
	shortcuts: tuple[str, ...] = ()


def _inspection_entry() -> CommandHelpEntry:
	return CommandHelpEntry(
		topic="inspection",
		label="Position inspection",
		summary=(
			"Describe piece activity, square control, legal access, predefined regions, "
			"connected control zones, or hypothetical whatif changes. Shift+O inspects the focused "
			"square, with a quick repeat for details. Add details for a read-only report."
		),
		examples=(*inspection_help_examples(), *spatial_help_examples()),
		aliases=(*inspection_help_aliases(), *spatial_help_aliases()),
		shortcuts=("I (from board to focus Command input)", "Shift+O (focused-square tactical inspection)"),
	)


COMMAND_HELP: tuple[CommandHelpEntry, ...] = (
	CommandHelpEntry(
		topic="moves",
		label="Moves",
		summary="Enter a SAN or UCI move in Play mode. Analyze mode applies it to the hypothetical branch.",
		examples=("e4", "e2e4", "O-O"),
	),
	CommandHelpEntry(
		topic="board",
		label="Board inspection",
		summary="Focus squares, list pieces by type, or scan a rank or file.",
		examples=("b e4", "board e4", "p k", "pieces", "s e", "scan e"),
		aliases=("b", "board", "p", "pieces", "s", "scan"),
		shortcuts=("I (from board to focus Command input)",),
	),
	CommandHelpEntry(
		topic="navigation",
		label="Game navigation",
		summary="Move through source history, return to live, or open confirmed spectator moves with readmoves.",
		examples=("prev", "next", "live", "return live", "readmoves", "stop"),
		aliases=("prev", "previous", "next", "live", "return live", "readmoves", "stop"),
		shortcuts=("Shift+A / Shift+D", "Page Up / Page Down", "Home on spectator boards"),
	),
	CommandHelpEntry(
		topic="modes",
		label="Interaction modes",
		summary="Switch between read-only View, hypothetical Analyze, and game Play.",
		examples=("view", "analyze", "play"),
		aliases=("view", "analyze", "play"),
	),
	CommandHelpEntry(
		topic="analysis",
		label="Engine analysis",
		summary="Read the current evaluation or candidate moves, or step engine lines.",
		examples=("eval", "best", "best 2", "prev line", "next line"),
		aliases=("eval", "best", "prev line", "previous line", "next line"),
		shortcuts=("V", "G", "Shift+G"),
	),
	CommandHelpEntry(
		topic="exploration",
		label="Ranked exploration",
		summary="Request bounded staged searches. Lengths count complete moves; suffix a length with p to count plies.",
		examples=("line 1(2)", "line 2>1(2)", "lines 4(4)", "nextline 1(2p)"),
		aliases=("line", "lines", "nextline"),
	),
	CommandHelpEntry(
		topic="results",
		label="Engine line results",
		summary="Select, read, return from, or insert an engine line. Selection uses the ranks actually returned.",
		examples=("selectline", "selectline 2", "readline", "readline details", "returnline", "insertline"),
		aliases=("selectline", "readline", "returnline", "insertline"),
		shortcuts=("Alt+1 through Alt+8", "Alt+Shift+A / Alt+Shift+D"),
	),
	CommandHelpEntry(
		topic="branches",
		label="Hypothetical branches",
		summary="List or select saved child moves as numbered alternatives, or navigate the branch tree.",
		examples=("branch", "branch 2", "parent", "root", "back", "undo", "redo"),
		aliases=("branch", "parent", "root", "back", "undo", "redo"),
	),
	_inspection_entry(),
	CommandHelpEntry(
		topic="game",
		label="Game information",
		summary="Read current or live clocks, the last move, opponent information, or live position status.",
		examples=("c", "clock", "clock live", "clock history", "clock status", "l", "last", "o", "context", "status", "sync"),
		aliases=("c", "clock", "l", "last", "o", "context", "where", "status", "sync"),
	),
	CommandHelpEntry(
		topic="help",
		label="Command help",
		summary="Show concise topics, detailed syntax for one topic, or all syntax examples.",
		examples=("help", "help line", "help all"),
		shortcuts=("I (from board to focus Command input)", "F1 (context help)"),
	),
)

_ALIAS_INDEX = {
	alias: entry
	for entry in COMMAND_HELP
	for alias in (entry.topic, *entry.aliases)
}


_HELP_BASE_SPEC_COUNT = len(inspection_help_aliases())


def _resolved_help_entries() -> tuple[CommandHelpEntry, ...]:
	if len(inspection_help_aliases()) == _HELP_BASE_SPEC_COUNT:
		return COMMAND_HELP
	return tuple(_inspection_entry() if entry.topic == "inspection" else entry for entry in COMMAND_HELP)


def help_entry(topic: str | None) -> CommandHelpEntry | None:
	if topic is None:
		return None
	normalized = topic.strip().lower()
	entry = _ALIAS_INDEX.get(normalized)
	if entry is not None:
		return _inspection_entry() if entry.topic == "inspection" and len(inspection_help_aliases()) != _HELP_BASE_SPEC_COUNT else entry
	if normalized in inspection_help_aliases():
		return _inspection_entry()
	return None


def help_topics() -> tuple[CommandHelpEntry, ...]:
	return _resolved_help_entries()


def available_command_topics(
	*,
	move_available: bool,
	engine_allowed: bool,
	hypothetical_allowed: bool,
) -> frozenset[str]:
	"""Project useful help topics from the same move and policy gates as execution."""
	topics = {"board", "navigation", "modes", "game", "help"}
	if move_available or hypothetical_allowed:
		topics.add("moves")
	if engine_allowed:
		topics.update({"analysis", "exploration", "results"})
	if hypothetical_allowed:
		topics.add("branches")
	return frozenset(topics)


COMMAND_HELP_TOPIC: dict[CommandKind, str] = {
	CommandKind.MOVE: "moves",
	CommandKind.ANALYSIS_ENGINE_MOVE: "moves",
	CommandKind.BOARD: "board",
	CommandKind.PREVIOUS_BOARD_MOVE: "board",
	CommandKind.NEXT_BOARD_MOVE: "board",
	CommandKind.PREVIOUS_MOVE: "navigation",
	CommandKind.NEXT_MOVE: "navigation",
	CommandKind.FIRST_POSITION: "navigation",
	CommandKind.LATEST_POSITION: "navigation",
	CommandKind.RETURN_LIVE: "navigation",
	CommandKind.READ_MOVES: "navigation",
	CommandKind.ANALYSIS_STOP: "navigation",
	CommandKind.MODE_VIEW: "modes",
	CommandKind.MODE_ANALYZE: "modes",
	CommandKind.MODE_PLAY: "modes",
	CommandKind.ANALYSIS_EVAL: "analysis",
	CommandKind.ANALYSIS_BEST: "analysis",
	CommandKind.ANALYSIS_PLAY_BEST: "analysis",
	CommandKind.ANALYSIS_PREV_LINE: "analysis",
	CommandKind.ANALYSIS_NEXT_LINE: "analysis",
	CommandKind.TOGGLE_ENGINE_ANALYSIS: "analysis",
	CommandKind.ANALYSIS_LINE: "exploration",
	CommandKind.ANALYSIS_LINES: "exploration",
	CommandKind.ANALYSIS_NEXTLINE: "exploration",
	CommandKind.ANALYSIS_READ_LINE: "results",
	CommandKind.ANALYSIS_SELECT_LINE: "results",
	CommandKind.ANALYSIS_RETURN_LINE: "results",
	CommandKind.ANALYSIS_INSERT_LINE: "results",
	CommandKind.ANALYSIS_BRANCH: "branches",
	CommandKind.ANALYSIS_PARENT: "branches",
	CommandKind.ANALYSIS_ROOT: "branches",
	CommandKind.ANALYSIS_BACK: "branches",
	CommandKind.ANALYSIS_UNDO: "branches",
	CommandKind.ANALYSIS_REDO: "branches",
	CommandKind.PIECES: "board",
	CommandKind.SCAN: "board",
	CommandKind.INSPECT: "inspection",
	CommandKind.INSPECT_VALUE: "inspection",
	CommandKind.INSPECT_THREATS: "inspection",
	CommandKind.INSPECT_MOBILITY: "inspection",
	CommandKind.INSPECT_COMPARE: "inspection",
	CommandKind.INSPECT_PIECES: "inspection",
	CommandKind.INSPECT_WEAKPIECES: "inspection",
	CommandKind.ANNOUNCE_CLOCK: "game",
	CommandKind.ANNOUNCE_LIVE_CLOCK: "game",
	CommandKind.ANNOUNCE_HISTORICAL_CLOCK: "game",
	CommandKind.ANNOUNCE_CLOCK_STATUS: "game",
	CommandKind.ANNOUNCE_LIVE_CLOCK: "game",
	CommandKind.ANNOUNCE_LAST_MOVE: "game",
	CommandKind.ANNOUNCE_OPPONENT: "game",
	CommandKind.ANNOUNCE_POSITION_STATUS: "game",
	CommandKind.ANNOUNCE_CONTEXT: "game",
	CommandKind.HELP: "help",
}


def command_help_topic(kind: CommandKind) -> str | None:
	return COMMAND_HELP_TOPIC.get(kind)
