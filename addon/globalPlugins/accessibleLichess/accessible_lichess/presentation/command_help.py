"""Speak and format command and contextual help from the shared references."""

from __future__ import annotations

from collections.abc import Sequence
from difflib import get_close_matches

from ..application.command_reference import CommandHelpEntry, help_entry, help_topics
from ..application.spatial_dsl import SPATIAL_HELP
from ..application.text_document import ReadOnlyTextDocument
from ..chess_core.regions import NAMED_REGION_NAMES

__all__ = [
	"build_context_help_report",
	"format_command_help",
	"resolve_command_help",
]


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
	lines = [
		f"{entry.label} ({entry.topic})",
		entry.summary,
		"Examples:",
		*(f"- {example}" for example in entry.examples),
	]
	if entry.shortcuts:
		lines.append("Shortcuts:")
		lines.extend(f"- {shortcut}" for shortcut in entry.shortcuts)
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
		lines = [title, "", "Commands:"]
		lines.extend(f"{name}: {entry[0]}" for name, entry in SPATIAL_HELP.items())
		lines.extend((
			"", "Predefined regions:", *NAMED_REGION_NAMES,
			"file-a through file-h", "rank-1 through rank-8",
			"", "Combine region names to select their intersection.",
			"Type help followed by a command for its filters and examples.",
		))
		contents = "\n".join(lines)
		return ReadOnlyTextDocument(title=title, contents=contents, copy_text=contents), None
	if normalized in SPATIAL_HELP and (available_topics is None or "inspection" in available_topics):
		description, examples, filters = SPATIAL_HELP[normalized]
		title = f"{title_prefix}: {normalized}"
		contents = "\n".join((
			title, description, filters,
			"Combine predefined regions by intersection. Use brief for speech or full for a detailed report.",
			"", "Examples:", *examples,
		))
		return ReadOnlyTextDocument(title=title, contents=contents, copy_text=contents), None
	if normalized == "all":
		blocks = [title_prefix, ""]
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
