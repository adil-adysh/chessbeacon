import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.command_reference import (
	COMMAND_HELP,
	help_entry,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.commands import parse_board_command
from globalPlugins.accessibleLichess.accessible_lichess.presentation.command_help import format_command_help


@pytest.mark.parametrize("entry", COMMAND_HELP, ids=lambda entry: entry.topic)
def test_every_documented_command_example_parses(entry) -> None:
	for example in entry.examples:
		parse_board_command(example)


@pytest.mark.parametrize("entry", COMMAND_HELP, ids=lambda entry: entry.topic)
def test_every_topic_and_alias_resolves(entry) -> None:
	assert help_entry(entry.topic) is entry
	for alias in entry.aliases:
		assert help_entry(alias) is entry


def test_help_without_a_topic_lists_topics() -> None:
	text = format_command_help(None)

	assert "Command help topics:" in text
	assert "exploration" in text
	assert "help all" in text


def test_help_for_a_topic_includes_summary_and_examples() -> None:
	text = format_command_help("line")

	assert "Ranked exploration." in text
	assert "line 2>1(4)" in text


def test_help_all_lists_examples_without_repeating_full_summaries() -> None:
	text = format_command_help("all")

	assert "Moves:" in text
	assert "Hypothetical branches:" in text
	assert "e2e4" in text
	assert "branch 2" in text


def test_unknown_help_topic_names_available_topics() -> None:
	text = format_command_help("teleport")

	assert "No help topic named teleport." in text
	assert "Available topics:" in text
