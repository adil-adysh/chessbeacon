import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.command_reference import help_entry
from globalPlugins.accessibleLichess.accessible_lichess.application.commands import (
	CommandCategory,
	CommandKind,
	parse_board_command,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.inspection_spec import (
	InspectionQuery,
	build_inspection_query,
	inspection_help_aliases,
	inspection_help_examples,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.position_sources import (
	OfflineGamePositionSource,
)
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.command_help import (
	format_command_help,
	resolve_command_help,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.inspection import inspect_position
from globalPlugins.accessibleLichess.accessible_lichess.sessions.offline import OfflineGameSession

from tests.support.headless_workspace import HeadlessWorkspaceHarness


def _harness(*, fen: str = chess.STARTING_FEN, can_use_engine: bool = True) -> HeadlessWorkspaceHarness:
	session = OfflineGameSession(
		GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE),
		initial_fen=fen,
	)
	source = OfflineGamePositionSource(session)
	return HeadlessWorkspaceHarness(
		source,
		can_analyze=lambda: can_use_engine,
		can_use_engine=lambda: can_use_engine,
		can_play=lambda: True,
	)


@pytest.mark.parametrize(
	("suffix", "expected"),
	[
		("", InspectionQuery("uncontrolled")),
		("white", InspectionQuery("uncontrolled", color=True)),
		("WHITE", InspectionQuery("uncontrolled", color=True)),
		("black", InspectionQuery("uncontrolled", color=False)),
		("details", InspectionQuery("uncontrolled", details=True)),
		("white details", InspectionQuery("uncontrolled", color=True, details=True)),
		("black DETAILS", InspectionQuery("uncontrolled", color=False, details=True)),
	],
)
def test_uncontrol_parses_identically_to_uncontrolled(suffix: str, expected: InspectionQuery) -> None:
	alias_text = f"uncontrol {suffix}".strip()
	canonical_text = f"uncontrolled {suffix}".strip()

	alias_cmd = parse_board_command(alias_text)
	canonical_cmd = parse_board_command(canonical_text)

	assert alias_cmd == canonical_cmd
	assert alias_cmd.kind is CommandKind.INSPECT
	assert alias_cmd.category is CommandCategory.INSPECTION
	assert alias_cmd.inspection == expected
	assert alias_cmd.details is expected.details


def test_uncontrol_is_case_insensitive() -> None:
	assert parse_board_command("UNCONTROL") == parse_board_command("uncontrolled")
	assert parse_board_command("UnControl Black Details") == parse_board_command(
		"uncontrolled black details"
	)


@pytest.mark.parametrize("text", ["uncontrol green", "uncontrol white black", "uncontrol e4"])
def test_uncontrol_rejects_invalid_arguments(text: str) -> None:
	with pytest.raises(ValueError, match="uncontrolled"):
		parse_board_command(text)


def test_build_and_inspect_position_accept_uncontrol_alias() -> None:
	assert build_inspection_query("uncontrol", ("black",), details=True) == build_inspection_query(
		"uncontrolled", ("black",), details=True
	)
	assert inspect_position(chess.STARTING_FEN, "uncontrol", ("white",)) == inspect_position(
		chess.STARTING_FEN, "uncontrolled", ("white",)
	)


def test_uncontrol_workspace_dispatch_is_engine_independent_and_matches_uncontrolled() -> None:
	harness = _harness()
	try:
		for alias_text, canonical_text in (
			("uncontrol", "uncontrolled"),
			("uncontrol white", "uncontrolled white"),
			("uncontrol black", "uncontrolled black"),
			("uncontrol white details", "uncontrolled white details"),
		):
			alias_result = harness.dispatch_text(alias_text)
			canonical_result = harness.dispatch_text(canonical_text)
			assert alias_result == canonical_result
			assert alias_result.accepted is True
			assert alias_result.clear_input is True
			if "details" in canonical_text:
				assert alias_result.report is not None
			else:
				assert alias_result.report is None
	finally:
		harness.close()

	small_fen = "7k/8/2Q5/8/4Q3/3Q4/R5R1/4K3 w - - 0 1"
	small_harness = _harness(fen=small_fen)
	try:
		inline_alias = small_harness.dispatch_text("uncontrol")
		inline_canonical = small_harness.dispatch_text("uncontrolled")
		assert inline_alias == inline_canonical
		assert inline_alias.accepted is True
		assert inline_alias.report is None

		detailed_alias = small_harness.dispatch_text("uncontrol details")
		detailed_canonical = small_harness.dispatch_text("uncontrolled details")
		assert detailed_alias == detailed_canonical
		assert detailed_alias.accepted is True
		assert detailed_alias.report is not None
	finally:
		small_harness.close()

	denied_harness = _harness(can_use_engine=False)
	try:
		for text in ("uncontrol", "uncontrol white", "uncontrol black details"):
			denied_result = denied_harness.dispatch_text(text)
			assert denied_result.accepted is True
			assert (denied_result.report is not None) == text.endswith("details")
		with pytest.raises(PermissionError):
			denied_harness.analysis_modes.require_engine_access()
	finally:
		denied_harness.close()


def test_uncontrol_is_discoverable_in_command_help() -> None:
	help_cmd = parse_board_command("help uncontrol")
	assert help_cmd.kind is CommandKind.HELP
	assert help_cmd.argument == "uncontrol"
	assert "uncontrol" in inspection_help_aliases()
	examples = inspection_help_examples()
	assert "uncontrol" in examples
	assert examples.count("uncontrolled") == 1
	assert examples.count("uncontrol") == 1

	assert help_entry("uncontrol") is help_entry("inspection")
	assert format_command_help("uncontrol") == format_command_help("inspection")
	assert "uncontrol" in format_command_help("inspection")
	assert "uncontrol" in format_command_help("all")

	report, hint = resolve_command_help("uncontrol")
	assert hint is None
	assert report is not None
	assert "- uncontrol" in report.contents

	inspection_report, inspection_hint = resolve_command_help("inspection")
	assert inspection_hint is None
	assert inspection_report is not None
	assert "- uncontrol" in inspection_report.contents

	all_report, all_hint = resolve_command_help("all")
	assert all_hint is None
	assert all_report is not None
	assert "- uncontrol" in all_report.contents
