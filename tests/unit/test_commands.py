import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.commands import (
	BoardCommand,
	CommandCategory,
	CommandExecution,
	CommandKind,
	CommandResult,
	execute_board_command,
	parse_board_command,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.exploration_dsl import ExplorationRequest
from globalPlugins.accessibleLichess.accessible_lichess.application.inspection_spec import InspectionQuery
from globalPlugins.accessibleLichess.accessible_lichess.application.spatial_dsl import (
	SpatialQuery,
	parse_spatial_query,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import (
	BoardState,
	resolve_move_notation,
)
from globalPlugins.accessibleLichess.accessible_lichess.controller import commands as legacy_commands


@pytest.mark.parametrize(
	"text, kind, category",
	[
		("e2e4", CommandKind.MOVE, CommandCategory.MOVE),
		("previous", CommandKind.PREVIOUS_MOVE, CommandCategory.NAVIGATION),
		("next line", CommandKind.ANALYSIS_NEXT_LINE, CommandCategory.ANALYSIS),
		("value e4", CommandKind.INSPECT_VALUE, CommandCategory.INSPECTION),
		("control e4", CommandKind.INSPECT, CommandCategory.INSPECTION),
		("access d5", CommandKind.INSPECT, CommandCategory.INSPECTION),
		("square d5", CommandKind.INSPECT, CommandCategory.INSPECTION),
		("zones white exclusive center", CommandKind.INSPECT, CommandCategory.INSPECTION),
		("uncontrolled white", CommandKind.INSPECT, CommandCategory.INSPECTION),
		("files", CommandKind.INSPECT, CommandCategory.INSPECTION),
		("file e", CommandKind.INSPECT, CommandCategory.INSPECTION),
		("diagonal d4", CommandKind.INSPECT, CommandCategory.INSPECTION),
		("rank 4", CommandKind.INSPECT, CommandCategory.INSPECTION),
		("whatif Nf3", CommandKind.INSPECT, CommandCategory.INSPECTION),
		("clock", CommandKind.ANNOUNCE_CLOCK, CommandCategory.GAME_INFORMATION),
		("clock live", CommandKind.ANNOUNCE_LIVE_CLOCK, CommandCategory.GAME_INFORMATION),
		("sync", CommandKind.ANNOUNCE_POSITION_STATUS, CommandCategory.GAME_INFORMATION),
		("context", CommandKind.ANNOUNCE_CONTEXT, CommandCategory.GAME_INFORMATION),
		("where", CommandKind.ANNOUNCE_CONTEXT, CommandCategory.GAME_INFORMATION),
		("analyze", CommandKind.MODE_ANALYZE, CommandCategory.WORKSPACE),
	],
)
def test_parsed_commands_have_canonical_kinds_and_categories(text, kind, category):
	command = parse_board_command(text)
	assert command.kind is kind
	assert command.category is category
	assert command.name == kind.value


@pytest.mark.parametrize(
	("text", "expected"),
	[
		("b e4", BoardCommand("board", "e4")),
		("b", BoardCommand("board", None)),
		("board", BoardCommand("board", None)),
		("BOARD E4", BoardCommand("board", "e4")),
		("p N", BoardCommand("pieces", "N")),
		("p a", BoardCommand("pieces", "a")),
		("s 1", BoardCommand("scan", "1")),
		("s H", BoardCommand("scan", "h")),
		("scan e", BoardCommand("scan", "e")),
		("scan 4", BoardCommand("scan", "4")),
		("help", BoardCommand("help", None)),
		("e4", BoardCommand("move", "e4")),
		("Nf3", BoardCommand("move", "Nf3")),
		("e2e4", BoardCommand("move", "e2e4")),
		("a7a8n", BoardCommand("move", "a7a8n")),
		("O-O", BoardCommand("move", "O-O")),
		("O-O+", BoardCommand("move", "O-O+")),
		("O-O-O#", BoardCommand("move", "O-O-O#")),
		("0-0+", BoardCommand("move", "0-0+")),
		("o-o", BoardCommand("move", "o-o")),
		(" eval ", BoardCommand("analysis_eval", None)),
		("BEST", BoardCommand("analysis_best", None)),
		("best 1", BoardCommand("analysis_best", "1")),
		("BEST 3", BoardCommand("analysis_best", "3")),
		("prev", BoardCommand("previous_move", None)),
		("  NEXT ", BoardCommand("next_move", None)),
		("prev line", BoardCommand("analysis_prev_line", None)),
		("next line", BoardCommand("analysis_next_line", None)),
		("c", BoardCommand("announce_clock", None)),
		("clock", BoardCommand("announce_clock", None)),
		("l last", BoardCommand("announce_last_move", None)),
		("last", BoardCommand("announce_last_move", None)),
		("o", BoardCommand("announce_opponent", None)),
		("live", BoardCommand("return_live", None)),
		("readmoves", BoardCommand("read_moves", None)),
		("return live", BoardCommand("return_live", None)),
		("status", BoardCommand("announce_position_status", None)),
		("sync", BoardCommand("announce_position_status", None)),
		("stop", BoardCommand("analysis_stop", None)),
	],
)
def test_parse_board_command(text: str, expected: BoardCommand) -> None:
	assert parse_board_command(text) == expected


@pytest.mark.parametrize(
	"text",
	[
		"", "b i4", "p x", "s 9", "s z", "prev extra", "next extra", "c nope", "best 0", "best 129", "best two",
		"control z9", "access e9", "uncontrolled green", "uncontrolled white black",
		"files e", "file", "file i", "file 4", "rank", "rank 0", "rank 9", "rank e",
		"diagonal", "diagonal i1", "whatif", "whatif notamove", "whatif e4 e5", "details", "details extra",
	],
)
def test_parse_board_command_rejects_unknown_or_malformed_input(text: str) -> None:
	with pytest.raises(ValueError):
		parse_board_command(text)


@pytest.mark.parametrize(
	("text", "expected"),
	[
		("control E4", InspectionQuery("control", squares=(28,))),
		("access d5", InspectionQuery("access", squares=(35,))),
		("uncontrolled", InspectionQuery("uncontrolled")),
		("uncontrolled WHITE", InspectionQuery("uncontrolled", color=True)),
		("uncontrolled black", InspectionQuery("uncontrolled", color=False)),
		("files", InspectionQuery("files")),
		("file E", InspectionQuery("file", file_index=4)),
		("diagonal D4", InspectionQuery("diagonal", squares=(27,))),
		("rank 4", InspectionQuery("rank", rank_index=3)),
		("whatif Nf3", InspectionQuery("whatif", move="Nf3")),
		("whatif a7a8n", InspectionQuery("whatif", move="a7a8n")),
		("files details", InspectionQuery("files", details=True)),
		("uncontrolled details", InspectionQuery("uncontrolled", details=True)),
		("uncontrolled black details", InspectionQuery("uncontrolled", color=False, details=True)),
		("whatif Nf3 details", InspectionQuery("whatif", move="Nf3", details=True)),
		("compare d5 f3 details", InspectionQuery("compare", squares=(35, 21), details=True)),
	],
)
def test_parse_inspection_commands_produces_typed_query(text: str, expected: InspectionQuery) -> None:
	command = parse_board_command(text)
	assert command.inspection == expected
	assert command.details is expected.details


@pytest.mark.parametrize(
	("text", "expected"),
	[
		("control", SpatialQuery("control")),
		("control center white exclusive", SpatialQuery("control", color="white", control="exclusive", regions=("center",))),
		("control d5 black", SpatialQuery("control", square=35, color="black")),
		("square D5 full", SpatialQuery("square", square=35, details=True)),
		("square d5 brief", SpatialQuery("square", square=35, brief=True)),
		("access bishops black-light captures", SpatialQuery("access", piece_type="bishops", movement="captures", regions=("black-light",))),
		("region black-kingside dark", SpatialQuery("region", regions=("black-kingside", "dark"))),
		("region quadrants", SpatialQuery("region", regions=("quadrants",))),
		("space white black-territory", SpatialQuery("space", color="white", regions=("black-territory",))),
		("zones white exclusive empty diagonal", SpatialQuery("zones", color="white", control="exclusive", occupancy="empty", connectivity="diagonal")),
	],
)
def test_spatial_commands_parse_to_common_typed_query(text, expected):
	command = parse_board_command(text)
	assert command.spatial_query == expected
	assert command.name == "inspect"
	assert command.category is CommandCategory.INSPECTION


@pytest.mark.parametrize("text", [
	"square", "square z9", "control white black", "control d5 center", "control captures",
	"access white black", "access empty occupied", "access captures quiet", "region center center",
	"space knights", "zones orthogonal diagonal", "zones full extra", "region custom-a1-b2",
])
def test_spatial_parser_rejects_invalid_or_conflicting_arguments(text):
	with pytest.raises(ValueError):
		parse_board_command(text)


def test_spatial_query_parser_is_case_insensitive_and_rejects_non_spatial_command():
	assert parse_spatial_query("SQUARE", ("D5",)) == SpatialQuery("square", square=35)
	with pytest.raises(ValueError, match="Unknown spatial command"):
		parse_spatial_query("whatif", ("Nf3",))


def test_parse_board_command_rejects_non_text_input() -> None:
	with pytest.raises(TypeError, match="must be text"):
		parse_board_command(None)


@pytest.mark.parametrize(
	("text", "expected"),
	[
		("view", BoardCommand("mode_view")),
		("ANALYZE", BoardCommand("mode_analyze")),
		("play", BoardCommand("mode_play")),
		("line 1(4)", BoardCommand("analysis_line", exploration=ExplorationRequest(8, (1,)))),
		("line 2 > 1 > 2 ( 6 )", BoardCommand("analysis_line", exploration=ExplorationRequest(12, (2, 1, 2)))),
		("line 1(4m)", BoardCommand("analysis_line", exploration=ExplorationRequest(8, (1,)))),
		("lines 4(8)", BoardCommand("analysis_lines", exploration=ExplorationRequest(16, line_count=4))),
		("line 1(2p)", BoardCommand("analysis_line", exploration=ExplorationRequest(2, (1,)))),
		("nextline 2>1(4)", BoardCommand("analysis_nextline", exploration=ExplorationRequest(8, (2, 1)))),
		("selectline 3", BoardCommand("analysis_select_line", "3")),
		("readline", BoardCommand("analysis_read_line")),
		("Readline DETAILS", BoardCommand("analysis_read_line", "details")),
		("insertline", BoardCommand("analysis_insert_line")),
		("branch", BoardCommand("analysis_branch")),
		("branch 2", BoardCommand("analysis_branch", "2")),
		("branch 5", BoardCommand("analysis_branch", "5")),
		("selectline 128", BoardCommand("analysis_select_line", "128")),
		("parent", BoardCommand("analysis_parent")),
		("root", BoardCommand("analysis_root")),
		("back", BoardCommand("analysis_back")),
		("undo", BoardCommand("analysis_undo")),
		("redo", BoardCommand("analysis_redo")),
		("redo 3", BoardCommand("analysis_redo", "3")),
		("help", BoardCommand("help")),
		("help line", BoardCommand("help", "line")),
		("help all", BoardCommand("help", "all")),
	],
)
def test_parse_analysis_mode_and_exploration_commands(text, expected):
	assert parse_board_command(text) == expected


@pytest.mark.parametrize(
	"text",
	[
		"line 0(4)", "line 5(4)", "line 2>1>1(1)", "line 1>2>3>1>2>3>1>2>1(9)",
		"line 1(11m)", "line 1(11)", "line 1(0)", "line 1(x)", "lines 0(4)", "lines 5(4)",
		"lines 2(11m)", "line 1 4", "line 1((4))", "nextline 1(21)", "selectline 0",
		"branch 0", "branch x", "redo 0", "help too many words",
	]
)
def test_parse_analysis_mode_commands_rejects_invalid_bounds(text):
	with pytest.raises(ValueError):
		parse_board_command(text)


def test_exploration_lengths_count_complete_moves_unless_suffixed_with_p() -> None:
	"""A length is a move count, the way a player says it; p asks for plies.

	``(4)`` is four moves for both colours, eight plies. ``p`` keeps the precise
	half-move length available and ``m`` stays accepted from earlier commands.
	"""
	assert parse_board_command("lines 4(4)").exploration == ExplorationRequest(8, line_count=4)
	assert parse_board_command("line 1(2)").exploration == ExplorationRequest(4, (1,))
	assert parse_board_command("line 1(4p)").exploration == ExplorationRequest(4, (1,))
	assert parse_board_command("line 1(4m)").exploration == ExplorationRequest(8, (1,))


def test_exploration_errors_name_the_requested_value_and_a_recovery_example() -> None:
	with pytest.raises(ValueError, match=r"Requested 80 plies.*Try line 2>1\(2\)"):
		parse_board_command("line 2>1(40)")
	with pytest.raises(ValueError, match=r"Requested 5 candidates.*Try lines 4\(4\)"):
		parse_board_command("lines 5(8)")
	with pytest.raises(ValueError, match=r"each from 1 to 4.*line 2>1\(2\)"):
		parse_board_command("line 5(4)")


def test_command_execution_calls_executor_once_and_allows_successful_input_to_clear() -> None:
	calls = []

	result = execute_board_command("nf3", lambda command: calls.append(command) or True)

	assert result.succeeded is True
	assert result.error is None
	assert calls == [BoardCommand("move", "nf3")]


def test_controller_command_imports_are_compatibility_exports() -> None:
	assert legacy_commands.BoardCommand is BoardCommand
	assert legacy_commands.CommandResult is CommandResult
	assert legacy_commands.CommandExecution is CommandExecution
	assert legacy_commands.execute_board_command is execute_board_command
	assert legacy_commands.parse_board_command is parse_board_command
	legacy_result = CommandExecution(False, False, "denied")
	assert legacy_result.succeeded is False
	assert legacy_result.error == "denied"


@pytest.mark.parametrize(
	("outcome", "accepted", "clear_input", "message"),
	[
		(CommandResult(False, False, message="Engine analysis is denied."), False, False, "Engine analysis is denied."),
		(CommandResult(True, False), True, False, None),
		(CommandResult(True, True), True, True, None),
	],
)
def test_command_execution_preserves_semantic_acceptance_and_clear_policy(
	outcome: CommandResult,
	accepted: bool,
	clear_input: bool,
	message: str | None,
) -> None:
	calls = []

	result = execute_board_command("e2e4", lambda command: calls.append(command) or outcome)

	assert result.accepted is accepted
	assert result.clear_input is clear_input
	assert result.message == message
	assert result.succeeded is accepted
	assert calls == [BoardCommand("move", "e2e4")]


@pytest.mark.parametrize(
	("text", "accepted", "error"),
	[
		("nf9", True, "Use b <square>"),
		("nf3", False, None),
	],
)
def test_command_execution_preserves_input_after_parse_or_state_rejection(text, accepted, error) -> None:
	calls = []

	result = execute_board_command(text, lambda command: calls.append(command) or accepted)

	assert result.succeeded is False
	assert result.error is None if error is None else result.error.startswith(error)
	assert len(calls) == (0 if error else 1)


def test_command_execution_announces_ambiguous_move_error_without_retrying_executor() -> None:
	calls = []

	def execute(command):
		calls.append(command)
		raise ValueError("Ambiguous move 'bxa3'.")

	result = execute_board_command("bxa3", execute)

	assert result.succeeded is False
	assert result.error == "Ambiguous move 'bxa3'."
	assert calls == [BoardCommand("move", "bxa3")]


@pytest.mark.parametrize(
	("fen", "notation", "uci"),
	[
		(None, "nf3", "g1f3"),
		(None, "Nf3", "g1f3"),
		("4k3/8/8/8/8/8/8/K4B2 w - - 0 1", "bc4", "f1c4"),
		("4k3/8/8/8/8/8/8/K2Q4 w - - 0 1", "qe2", "d1e2"),
		("4k3/8/8/8/8/8/8/4K3 w - - 0 1", "kd2", "e1d2"),
		("4k3/8/8/8/8/8/8/R3K3 w - - 0 1", "ra3", "a1a3"),
		(None, "e4", "e2e4"),
		(None, "b3", "b2b3"),
		(None, "b4", "b2b4"),
		("4k3/8/8/8/8/r7/1P6/4K3 w - - 0 1", "bxa3", "b2a3"),
		("4k3/8/8/3p4/4P3/8/8/4K3 w - - 0 1", "exd5", "e4d5"),
		("4k3/5p2/8/4N3/8/8/8/4K3 w - - 0 1", "nxf7+", "e5f7"),
		("4k3/8/8/8/8/8/8/4K2R w K - 0 1", "o-o", "e1g1"),
		("4k3/8/8/8/8/8/8/R3K3 w Q - 0 1", "o-o-o", "e1c1"),
		("4k3/8/8/8/8/8/8/R3K3 w Q - 0 1", "O-O-O", "e1c1"),
		("4k3/8/8/8/8/8/8/4K2R w K - 0 1", "O-O+", "e1g1"),
		("4k3/8/8/8/8/8/8/R3K3 w Q - 0 1", "o-o-o#", "e1c1"),
		("4k3/8/8/8/8/8/8/R3K3 w Q - 0 1", "0-0-0+", "e1c1"),
		(None, "  e4  ", "e2e4"),
		("k7/4P3/8/8/8/8/8/4K3 w - - 0 1", "e8=q", "e7e8q"),
		(None, "e2e4", "e2e4"),
		("4k3/P7/8/8/8/8/8/4K3 w - - 0 1", "a7a8q", "a7a8q"),
		("4k3/8/8/8/8/8/8/1N2KN2 w - - 0 1", "nbd2", "b1d2"),
		("7k/6pp/8/8/8/8/6PP/5QK1 w - - 0 1", "qf8#", "f1f8"),
	],
)
def test_resolve_move_notation_accepts_san_and_uci(fen: str | None, notation: str, uci: str) -> None:
	board = BoardState(fen).board
	before = board.fen()

	move = resolve_move_notation(board, notation)

	assert move.uci() == uci
	assert board.fen() == before


def test_resolve_move_notation_reports_ambiguous_bishop_or_b_pawn_capture() -> None:
	board = BoardState("4k3/8/3B4/8/8/r7/1P6/4K3 w - - 0 1").board

	with pytest.raises(ValueError, match="Ambiguous move.*bxa3"):
		resolve_move_notation(board, "bxa3")


@pytest.mark.parametrize("notation", ["nf9", "e2e5", "Qh9"])
def test_resolve_move_notation_rejects_illegal_input_without_mutation(notation: str) -> None:
	board = BoardState().board
	before = board.fen()

	with pytest.raises(ValueError, match=notation):
		resolve_move_notation(board, notation)

	assert board.fen() == before


def test_exploration_rejects_oversized_input_with_actionable_error():
	with pytest.raises(ValueError, match="too long"):
		parse_board_command("line " + "1" * 5000 + "(4)")


@pytest.mark.parametrize(
	("request_data", "multiple"),
	[
		(ExplorationRequest(0, (1,)), False),
		(ExplorationRequest(4, (5,)), False),
		(ExplorationRequest(4, (1,), line_count=1), True),
		(ExplorationRequest(4), False),
	],
)
def test_exploration_request_rejects_invalid_direct_construction(request_data, multiple):
	with pytest.raises(ValueError):
		request_data.validate(multiple=multiple)
