import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.command_reference import (
	COMMAND_HELP,
	available_command_topics,
	command_help_topic,
	help_entry,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.commands import (
	CommandKind,
	parse_board_command,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.spatial_dsl import spatial_help_examples
from globalPlugins.accessibleLichess.accessible_lichess.presentation.command_help import (
	format_command_help,
	practical_command_examples,
	resolve_command_help,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.inspection import inspect_position


@pytest.mark.parametrize("entry", COMMAND_HELP, ids=lambda entry: entry.topic)
def test_every_documented_command_example_parses(entry) -> None:
	for example in entry.examples:
		parse_board_command(example)


@pytest.mark.parametrize("entry", COMMAND_HELP, ids=lambda entry: entry.topic)
def test_every_topic_and_alias_resolves(entry) -> None:
	assert help_entry(entry.topic) is entry
	for alias in entry.aliases:
		assert help_entry(alias) is entry


def test_every_command_kind_maps_to_a_published_help_topic() -> None:
	for kind in CommandKind:
		topic = command_help_topic(kind)
		assert topic is not None, kind
		assert help_entry(topic) is not None, (kind, topic)


def test_command_discovery_tracks_move_and_policy_availability() -> None:
	read_only_online = available_command_topics(
		move_available=False,
		engine_allowed=False,
		hypothetical_allowed=False,
	)
	assert {"board", "navigation", "game", "help"} <= read_only_online
	assert not {"moves", "analysis", "exploration", "results", "branches"} & read_only_online
	report, _hint = resolve_command_help(None, available_topics=read_only_online)
	assert report is not None
	assert "- analysis:" not in report.contents
	assert "- moves:" not in report.contents
	assert resolve_command_help("analysis", available_topics=read_only_online)[0] is None

	completed_review = available_command_topics(
		move_available=False,
		engine_allowed=True,
		hypothetical_allowed=True,
	)
	assert {"analysis", "exploration", "results", "branches"} <= completed_review
	assert "moves" in completed_review


def test_help_accepts_common_command_names_as_topic_aliases() -> None:
	assert help_entry("pieces") is help_entry("board")
	assert help_entry("scan") is help_entry("board")
	assert help_entry("stop") is help_entry("navigation")
	assert help_entry("best") is help_entry("analysis")
	assert help_entry("compare") is help_entry("inspection")
	assert help_entry("control") is help_entry("inspection")
	assert help_entry("access") is help_entry("inspection")
	assert help_entry("uncontrolled") is help_entry("inspection")
	assert help_entry("files") is help_entry("inspection")
	assert help_entry("file") is help_entry("inspection")
	assert help_entry("diagonal") is help_entry("inspection")
	assert help_entry("rank") is help_entry("inspection")
	assert help_entry("whatif") is help_entry("inspection")
	assert help_entry("clock") is help_entry("game")


def test_help_without_a_topic_lists_topics() -> None:
	text = format_command_help(None)

	assert "Command help topics:" in text
	assert "exploration" in text
	assert "help all" in text


def test_help_for_a_topic_includes_summary_and_examples() -> None:
	text = format_command_help("line")

	assert "Ranked exploration." in text
	assert "line 2>1(2)" in text


def test_help_for_a_topic_includes_its_board_shortcuts() -> None:
	analysis = format_command_help("analysis")
	results = format_command_help("results")

	assert "Shortcuts: V, G, Shift+G." in analysis
	assert "Alt+1 through Alt+8" in results


def test_practical_examples_for_every_topic_parse() -> None:
	for entry in COMMAND_HELP:
		for item in practical_command_examples(entry.topic):
			for example in item[1:]:
				parse_board_command(example)


def test_native_help_shows_task_sections_and_discoverable_aliases() -> None:
	board, hint = resolve_command_help("board")
	assert hint is None and board is not None
	assert "Common tasks:" in board.contents
	assert "List all White pieces or all Black pieces on a workspace board\n  Example: p A\n  Example: p a" in board.contents
	assert "Aliases: b, board, p, pieces, s, scan" in board.contents

	all_help, hint = resolve_command_help("all")
	assert hint is None and all_help is not None
	assert "Common tasks:" in all_help.contents
	assert "Aliases:" in all_help.contents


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


def test_misspelled_help_topic_suggests_the_closest_topic() -> None:
	text = format_command_help("navigaton")

	assert "Did you mean navigation?" in text
	assert "Available topics:" in text


def test_context_filter_removes_topics_that_do_not_apply() -> None:
	available = frozenset({"board", "analysis", "help"})

	topics = format_command_help(None, available_topics=available)
	moves = format_command_help("moves", available_topics=available)
	everything = format_command_help("all", available_topics=available)

	assert "moves" not in topics
	assert "board" in topics
	assert moves == "No help topic named moves. Available topics: board, analysis, help."
	assert "Moves:" not in everything
	assert "Board inspection:" in everything


def test_resolve_command_help_returns_multiline_reports_for_viewer_and_speech_for_errors() -> None:
	topics_report, topics_hint = resolve_command_help(None)
	assert topics_hint is None
	assert topics_report is not None
	assert topics_report.title == "Command help"
	assert "\nTopics:\n- moves:" in topics_report.contents
	assert topics_report.copy_text == topics_report.contents

	topic_report, topic_hint = resolve_command_help("line")
	assert topic_hint is None
	assert topic_report is not None
	assert "line 1(2)" in topic_report.contents
	assert "line 2>1(2)" in topic_report.contents

	all_report, all_hint = resolve_command_help("all")
	assert all_hint is None
	assert all_report is not None
	assert "Moves (moves)" in all_report.contents
	assert "Position inspection (inspection)" in all_report.contents
	assert "\n" in all_report.contents

	filtered_report, filtered_hint = resolve_command_help(
		"moves", available_topics=frozenset({"board", "help"}), title_prefix="Watch Game command help"
	)
	assert filtered_report is None
	assert filtered_hint == "No help topic named moves. Available topics: board, help."

	unknown_report, unknown_hint = resolve_command_help("navigaton")
	assert unknown_report is None
	assert unknown_hint is not None and "Did you mean navigation?" in unknown_hint


def test_command_help_advertises_invoking_command_input_with_i() -> None:
	topics_report, _hint = resolve_command_help(None)
	assert topics_report is not None
	assert "Press I from any board square to focus Command input" in topics_report.contents
	assert "Press Escape in Command input to return to the board." in topics_report.contents

	for topic in ("board", "inspection", "help"):
		text = format_command_help(topic)
		assert "I (from board to focus Command input)" in text



@pytest.mark.parametrize("command", ("control", "square", "access", "region", "space", "zones"))
def test_spatial_examples_are_discoverable_and_executable(command) -> None:
	report, hint = resolve_command_help(command, available_topics=frozenset({"inspection"}))
	assert hint is None and report is not None
	examples = [example for example in spatial_help_examples() if example.split()[0] == command]
	assert len(examples) >= 8
	for example in examples:
		assert example in report.contents
		parsed = parse_board_command(example)
		assert parsed.spatial_query is not None
		result = inspect_position(chess.STARTING_FEN, parsed.spatial_query)
		assert result.summary
		assert result.open_viewer == parsed.spatial_query.details

	excluded, hint = resolve_command_help(command, available_topics=frozenset({"board"}))
	assert excluded is None and hint


def test_spatial_help_catalog_links_to_each_command_and_names_regions() -> None:
	report, hint = resolve_command_help("spatial", available_topics=frozenset({"inspection"}))
	assert hint is None and report is not None
	for command in ("control", "square", "access", "region", "space", "zones"):
		assert f"help {command}" in report.contents
	for name in ("extended-center", "black-kingside", "white-light", "black-king-zone", "file-a", "rank-8"):
		assert name in report.contents
