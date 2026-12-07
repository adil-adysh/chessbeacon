"""One declarative reference for supported board-command syntax.

Both board dialogs present help from this catalog, and tests parse every example so the
documented grammar cannot drift from the parser.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["COMMAND_HELP", "CommandHelpEntry", "help_entry", "help_topics"]


@dataclass(frozen=True)
class CommandHelpEntry:
	topic: str
	label: str
	summary: str
	examples: tuple[str, ...]
	aliases: tuple[str, ...] = ()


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
		examples=("b e4", "board e4", "p k", "s e"),
		aliases=("square",),
	),
	CommandHelpEntry(
		topic="navigation",
		label="Game navigation",
		summary="Move through source history, return to live, or stop engine work.",
		examples=("prev", "next", "live", "stop"),
	),
	CommandHelpEntry(
		topic="modes",
		label="Interaction modes",
		summary="Switch between read-only View, hypothetical Analyze, and game Play.",
		examples=("view", "analyze", "play"),
	),
	CommandHelpEntry(
		topic="analysis",
		label="Engine analysis",
		summary="Read the current evaluation or candidate moves, or step engine lines.",
		examples=("eval", "best", "best 2", "prev line", "next line"),
	),
	CommandHelpEntry(
		topic="exploration",
		label="Ranked exploration",
		summary="Request bounded staged searches. Lengths are plies unless suffixed with m for full moves.",
		examples=("line 1(4)", "line 2>1(4)", "lines 4(8)", "nextline 1(4m)"),
		aliases=("line", "lines", "nextline"),
	),
	CommandHelpEntry(
		topic="results",
		label="Engine line results",
		summary="Select, read, return from, or insert an engine line. Selection uses the ranks actually returned.",
		examples=("selectline", "selectline 2", "readline", "readline details", "returnline", "insertline"),
		aliases=("selectline", "readline", "returnline", "insertline"),
	),
	CommandHelpEntry(
		topic="branches",
		label="Hypothetical branches",
		summary="List or select saved child moves as numbered alternatives, or navigate the branch tree.",
		examples=("branch", "branch 2", "parent", "root", "back", "undo", "redo"),
		aliases=("branch", "parent", "root", "back", "undo", "redo"),
	),
	CommandHelpEntry(
		topic="inspection",
		label="Position inspection",
		summary="Describe piece value, threats, mobility, comparisons, or vulnerable pieces.",
		examples=("value e4", "threats d5", "mobility f3", "compare e4 d5", "pieces", "weakpieces"),
		aliases=("value", "threats", "mobility", "compare", "pieces", "weakpieces"),
	),
	CommandHelpEntry(
		topic="game",
		label="Game information",
		summary="Read clocks, the last move, or opponent information.",
		examples=("c", "clock", "l", "last", "o"),
		aliases=("clock", "last"),
	),
	CommandHelpEntry(
		topic="help",
		label="Command help",
		summary="Show concise topics, detailed syntax for one topic, or all syntax examples.",
		examples=("help", "help line", "help all"),
	),
)

_ALIAS_INDEX = {
	alias: entry
	for entry in COMMAND_HELP
	for alias in (entry.topic, *entry.aliases)
}


def help_entry(topic: str | None) -> CommandHelpEntry | None:
	if topic is None:
		return None
	return _ALIAS_INDEX.get(topic.strip().lower())


def help_topics() -> tuple[CommandHelpEntry, ...]:
	return COMMAND_HELP
