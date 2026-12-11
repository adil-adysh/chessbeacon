"""Speak and format command and contextual help from the shared references."""

from __future__ import annotations

from collections.abc import Sequence
from difflib import get_close_matches

from ..application.command_reference import CommandHelpEntry, help_entry, help_topics
from ..application.spatial_dsl import SPATIAL_HELP, spatial_help_examples
from ..application.text_document import ReadOnlyTextDocument
from ..chess_core.regions import FILE_REGION_NAMES, RANK_REGION_NAMES

__all__ = [
	"build_context_help_report",
	"format_command_help",
	"practical_command_examples",
	"resolve_command_help",
]


_PRACTICAL_EXAMPLES: dict[str, tuple[tuple[str, ...], ...]] = {
	"moves": (
		("Play a pawn move", "e4", "e2e4"), ("Capture on d5", "exd5", "e4d5"),
		("Disambiguate two knights that can reach d2", "Nbd2"),
		("Castle when allowed", "O-O", "O-O-O"),
		("Promote to a knight", "e8=N", "e7e8n"),
		("Enter a move that gives check or mate", "Qh5+", "Qxf7#"),
	),
	"board": (
		("Return to the board", "b", "board"), ("Focus e4", "b e4", "board e4"),
		("Survey both sides' piece activity", "pieces"),
		("List all White pieces or all Black pieces on a workspace board", "p A", "p a"),
		("List White knights or Black knights on a workspace board", "p N", "p n"),
		("List pieces by type. Use uppercase for White and lowercase for Black.", "p K", "p q", "p R", "p b", "p P"),
		("Scan a file on a workspace board", "s e", "scan e"),
		("Scan a rank on a workspace board", "s 4", "scan 4"),
	),
	"navigation": (
		("Review the previous move", "prev", "previous"), ("Review the next move", "next"),
		("Return to the latest position in Watch Live or Official Broadcasts", "live", "return live"),
		("Read confirmed moves in Watch Live or Official Broadcasts", "readmoves"),
		("Stop an active search", "stop"),
	),
	"modes": (("Read without editing", "view"), ("Explore a hypothetical line", "analyze"), ("Play a real move", "play")),
	"analysis": (
		("Read evaluation", "eval"), ("Read the best move", "best"), ("Read a chosen rank", "best 2"),
		("Step engine previews", "prev line", "previous line", "next line"),
		("Cancel an active search", "stop"),
	),
	"exploration": (
		("Search a ranked continuation", "line 2(4)"),
		("Choose different ranks at each step", "line 2>1(2)"),
		("Request several candidate lines", "lines 4(4)"),
		("Count the length in plies", "nextline 1(2p)", "lines 2(3p)"),
		("Give an explicit length in moves", "line 1(2m)"),
		("Extend the selected line using ranked choices", "nextline 2>1(2)"),
	),
	"results": (
		("Select a returned rank", "selectline 2"), ("Read the selected line", "readline"),
		("Open its detailed move report", "readline details"), ("Return from preview", "returnline"),
		("Insert the line into the branch", "insertline"),
	),
	"branches": (
		("List alternatives", "branch"), ("Choose alternative two", "branch 2"),
		("Move to parent or root", "parent", "root"), ("Undo or redo branch edits", "undo", "redo"),
		("Leave the hypothetical branch and switch to View", "back"),
		("Redo into a specific branch", "redo 2"),
	),
	"inspection": (
		("Find where the piece on f3 can legally move", "mobility f3", "mobility f3 details"),
		("Check attackers and defenders on d5", "threats d5"),
		("Assess the activity of the piece on e4", "value e4"),
		("Compare two pieces", "compare e4 d5"),
		("Find potentially vulnerable pieces", "weakpieces"),
		("Find squares neither side controls", "uncontrolled", "uncontrol"),
		("Find squares White does not control", "uncontrolled white", "uncontrol white"),
		("Read squares Black does not control in a report", "uncontrolled black details", "uncontrol black full"),
		("Find open and half-open files", "files", "files details"),
		("Inspect a file, rank, or both diagonals through a square", "file e", "rank 4", "diagonal d4"),
		("Preview the effects of a legal move", "whatif Nf3", "whatif g1f3", "whatif Nf3 details"),
	),
	"game": (
		("Read the displayed clock", "clock", "c"), ("Read the live clock while reviewing", "clock live"),
		("Read the clock at the reviewed move", "clock history"), ("Check clock source/status", "clock status"),
		("Read the last move", "last", "l"), ("Read opponent information in an online game", "o"),
		("Check live-follow status on an online or spectator board", "sync", "status"),
	),
	"help": (
		("List help topics", "help"), ("Open help for a topic or command", "help analysis", "help best"),
		("Find named regions and spatial workflows", "help spatial"),
		("Read the full reference", "help all"),
	),
}


def practical_command_examples(topic: str) -> tuple[tuple[str, ...], ...]:
	"""Return task-oriented examples supplementing the parser's shared command catalog."""
	return _PRACTICAL_EXAMPLES.get(topic, ())


def _filtered_entries(available_topics: frozenset[str] | None) -> tuple[CommandHelpEntry, ...]:
	return tuple(
		entry
		for entry in help_topics()
		if available_topics is None or entry.topic in available_topics
	)


def format_command_help(
	topic: str | None,
	*,
	available_topics: frozenset[str] | None = None,
) -> str:
	entries = _filtered_entries(available_topics)
	if topic is None:
		names = ", ".join(entry.topic for entry in entries)
		return f"Command help topics: {names}. Type help followed by a topic, or help all."
	normalized = topic.strip().lower()
	if available_topics is None or "inspection" in available_topics:
		if normalized in SPATIAL_HELP:
			spatial = SPATIAL_HELP[normalized]
			return f"{spatial.goal} Try {spatial.use_cases[0][2]}. Type help {normalized} for the example guide."
		if normalized == "spatial":
			return "Spatial Analysis: control, square, access, region, space, and zones. Type help followed by the command."
	if normalized == "all":
		return " ".join(
			f"{entry.label}: {', '.join(entry.examples)}." for entry in entries
		)
	entry = help_entry(normalized)
	if entry is None or entry not in entries:
		names = ", ".join(item.topic for item in entries)
		suggestions = get_close_matches(normalized, [item.topic for item in entries], n=1)
		if suggestions:
			return (
				f"No help topic named {topic}. Did you mean {suggestions[0]}? "
				f"Available topics: {names}."
			)
		return f"No help topic named {topic}. Available topics: {names}."
	text = f"{entry.label}. {entry.summary} Examples: {', '.join(entry.examples)}."
	if entry.shortcuts:
		text += f" Shortcuts: {', '.join(entry.shortcuts)}."
	return text


def _topic_lines(entry: CommandHelpEntry) -> list[str]:
	spatial_examples = frozenset(spatial_help_examples()) if entry.topic == "inspection" else frozenset()
	practical = practical_command_examples(entry.topic)
	categorized = {example for _, *examples in practical for example in examples}
	remaining = [example for example in entry.examples if example not in spatial_examples | categorized]
	lines = [
		f"{entry.label} ({entry.topic})",
		entry.summary,
	]
	if practical:
		lines.extend(("", "Common tasks:"))
		for task, *examples in practical:
			lines.append(f"- {task}")
			lines.extend(f"  Example: {example}" for example in examples)
	if remaining:
		lines.extend(("", "More examples:", *(f"- {example}" for example in remaining)))
	if entry.shortcuts:
		lines.extend(("", "Shortcuts:"))
		lines.extend(f"- {shortcut}" for shortcut in entry.shortcuts)
	if entry.aliases:
		lines.append(f"Aliases: {', '.join(entry.aliases)}")
	if entry.topic == "inspection":
		lines.extend(("", "Spatial Analysis examples by use case:", "Type help spatial for the named regions and workflows."))
		for name in SPATIAL_HELP:
			lines.extend(("", *_spatial_topic_lines(name)))
	return lines


def _region_catalog_lines() -> list[str]:
	return [
		"Named board areas:", "- Whole board: board.", "- Center: center; extended center: extended-center.",
		"- Sides of the board: queenside, kingside.",
		"- Territories: white-territory, black-territory.",
		"- Quadrants: white-queenside, white-kingside, black-queenside, black-kingside.",
		"- Square colors: light, dark, white-light, white-dark, black-light, black-dark.",
		"- King zones: white-king-zone, black-king-zone, white-extended-king-zone, black-extended-king-zone.",
		f"- Files: {', '.join(FILE_REGION_NAMES)}.",
		f"- Ranks: {', '.join(RANK_REGION_NAMES)}.",
		"King zones are centered on the current king and exclude its square. Combine region names for their intersection.",
	]


def _spatial_topic_lines(name: str) -> list[str]:
	entry = SPATIAL_HELP[name]
	lines = [f"{name}: {entry.goal}", "Supported arguments and filters:", *(f"- {item}" for item in entry.filters), "Useful questions:"]
	for question, explanation, example in entry.use_cases:
		lines.extend((f"- {question}", f"  {explanation}", f"  Example: {example}"))
	lines.append("Report length: brief speaks one main finding; full or details opens the complete report in the viewer.")
	lines.append("Position analysis is subject to competitive game restrictions. Type help spatial for named regions.")
	return lines


def resolve_command_help(
	topic: str | None,
	*,
	available_topics: frozenset[str] | None = None,
	title_prefix: str = "Command help",
) -> tuple[ReadOnlyTextDocument | None, str | None]:
	"""Return a read-only viewer document for valid help requests, or a brief speech hint on errors."""
	entries = _filtered_entries(available_topics)
	if topic is None:
		lines = [
			title_prefix,
			"Press I from any board square to focus Command input, type a command, and press Enter. Press Escape in Command input to return to the board.",
			"Use Up and Down arrows to read lines, Tab to reach Copy all or Close, and Escape to return.",
			"Type help <topic> for one topic, or help all for every documented example.",
			"",
			"Topics:",
			*(f"- {entry.topic}: {entry.label} — {entry.summary}" for entry in entries),
		]
		contents = "\n".join(lines)
		return ReadOnlyTextDocument(title=title_prefix, contents=contents, copy_text=contents), None

	normalized = topic.strip().lower()
	if normalized == "spatial" and (available_topics is None or "inspection" in available_topics):
		title = f"{title_prefix}: Spatial Analysis"
		lines = [title, "", "Choose a command:"]
		for name, entry in SPATIAL_HELP.items():
			lines.extend((
				f"{name}: {entry.goal}",
				f"Try {entry.use_cases[0][2]}. For more examples, type help {name}.",
			))
		lines.extend((
			"", "Combine commands to answer a board question:",
			"Check a landing square: square d5, then access d5.",
			"Look for a central entry: control white exclusive empty center, then access center.",
			"Investigate a flank: space kingside, then region black-kingside or zones contested kingside.",
			"", *_region_catalog_lines(),
			"", "Examples use the position currently displayed. Substitute the square, side, or region you want.",
		))
		lines.extend(("", "Report length:", "- brief: speak one main finding.", "- full or details: open the detailed read-only report."))
		contents = "\n".join(lines)
		return ReadOnlyTextDocument(title=title, contents=contents, copy_text=contents), None
	if normalized in SPATIAL_HELP and (available_topics is None or "inspection" in available_topics):
		title = f"{title_prefix}: {normalized}"
		contents = "\n".join((title, *_spatial_topic_lines(normalized)))
		return ReadOnlyTextDocument(title=title, contents=contents, copy_text=contents), None
	if normalized == "all":
		blocks = [
			title_prefix,
			"Open a shorter guide with help followed by a topic.",
			*(f"- help {entry.topic}: {entry.label}" for entry in entries),
			"",
		]
		for entry in entries:
			blocks.extend(_topic_lines(entry))
			blocks.append("")
		contents = "\n".join(blocks).rstrip()
		title = f"All {title_prefix[0].lower()}{title_prefix[1:]}" if title_prefix else "All command help"
		return ReadOnlyTextDocument(title=title, contents=contents, copy_text=contents), None

	entry = help_entry(normalized)
	if entry is None or entry not in entries:
		return None, format_command_help(topic, available_topics=available_topics)

	contents = "\n".join(_topic_lines(entry))
	return ReadOnlyTextDocument(title=f"{title_prefix}: {entry.label}", contents=contents, copy_text=contents), None


def build_context_help_report(
	title: str,
	summary: str,
	*,
	keys: Sequence[str] = (),
	commands: Sequence[str] = (),
) -> ReadOnlyTextDocument:
	"""Format screen/activity contextual help into line-by-line readable text."""
	sentences = [
		part.strip()
		for part in summary.replace(". ", ".\n").splitlines()
		if part.strip()
	]
	lines = [title, "", *sentences]
	if keys:
		lines.extend(("", "Keys:", *(f"- {item}" for item in keys)))
	if commands:
		lines.extend(("", "Commands:", *(f"- {item}" for item in commands)))
	contents = "\n".join(lines)
	return ReadOnlyTextDocument(title=title, contents=contents, copy_text=contents)
