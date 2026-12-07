"""Speak command help from the shared command reference."""

from __future__ import annotations

from ..application.command_reference import help_entry, help_topics

__all__ = ["format_command_help"]


def format_command_help(topic: str | None) -> str:
	if topic is None:
		names = ", ".join(entry.topic for entry in help_topics())
		return f"Command help topics: {names}. Type help followed by a topic, or help all."
	normalized = topic.strip().lower()
	if normalized == "all":
		return " ".join(
			f"{entry.label}: {', '.join(entry.examples)}." for entry in help_topics()
		)
	entry = help_entry(normalized)
	if entry is None:
		names = ", ".join(item.topic for item in help_topics())
		return f"No help topic named {topic}. Available topics: {names}."
	return f"{entry.label}. {entry.summary} Examples: {', '.join(entry.examples)}."
