"""Speak command help from the shared command reference."""

from __future__ import annotations

from difflib import get_close_matches

from ..application.command_reference import help_entry, help_topics

__all__ = ["format_command_help"]


def format_command_help(
	topic: str | None,
	*,
	available_topics: frozenset[str] | None = None,
) -> str:
	entries = tuple(
		entry
		for entry in help_topics()
		if available_topics is None or entry.topic in available_topics
	)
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
