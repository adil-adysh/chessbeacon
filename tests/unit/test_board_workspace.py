import os
from dataclasses import dataclass
from queue import Queue

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_modes import (
	AnalysisModeCoordinator,
	ViewSnapshot,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.board_workspace import (
	BoardWorkspaceSession,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.commands import (
	BoardCommand,
	CommandResult,
	execute_board_command,
	parse_board_command,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.diagnostics import DiagnosticKind
from globalPlugins.accessibleLichess.accessible_lichess.application.exploration_dsl import ExplorationRequest
from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
	InteractionMode,
	InteractionModeState,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.line_document import LineHistory
from globalPlugins.accessibleLichess.accessible_lichess.application.position_sources import (
	HistoryState,
	OfficialBroadcastPositionSource,
	OfflineGamePositionSource,
	PGNReviewPositionSource,
	SpectatorPositionSource,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import (
	DisplayKind,
	DisplayPosition,
	PositionRef,
	SourceIdentity,
	WorkspaceEventKind,
	WorkspaceOperation,
	WorkspaceSnapshot,
	WorkspaceSourceBinding,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview
from globalPlugins.accessibleLichess.accessible_lichess.controller.keyboard import (
	KeyGesture,
	map_board_gesture,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.exploration import EngineExplorationService
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	EngineOptions,
	OpponentMoveResult,
	Variation,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.opponent import EngineOpponentController
from globalPlugins.accessibleLichess.accessible_lichess.engine.service import EngineService
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator import SpectatorPlayer
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import SpectatorSnapshot
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import (
	Capability,
	GameContext,
	PolicyError,
	PolicyReasonCode,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.command_feedback import (
	describe_branch_choices,
	format_command_result,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.inspection import inspect_position
from globalPlugins.accessibleLichess.accessible_lichess.presentation.speech import format_line_details
from globalPlugins.accessibleLichess.accessible_lichess.sessions.offline import OfflineGameSession
from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorCursor

_START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
_PROMOTION_FEN = "7k/P7/8/8/8/8/8/7K w - - 0 1"


@dataclass
class FakeSource:
	fen: str = _START_FEN
	cursor_id: str = "pgn:0"
	session_id: str = "session-1"
	focused_square: str = "e4"
	white_at_bottom: bool = True
	revision: int = 0


def _workspace(
	*, can_analyze=lambda: True, can_play=lambda: True, start_exploration=None, fallback=None,
	source_fen: str = _START_FEN, diagnostic_sink=None, position_reader=None, history_navigator=None,
	on_source_position_changed=None, move_submitter=None, can_use_engine=None,
	engine_denial=None, analyze_denial=None, policy_revision=None, leave_line_preview=None,
	line_history=None,
	engine_position_id_provider=None,
	before_mode_change=None,
	position_readiness=None,
):
	source = FakeSource(fen=source_fen)
	mode = InteractionModeState()
	views = []
	shown = []
	branch_updates = []
	stop_calls = []
	exploration_calls = []
	analysis_calls = []
	mode_messages = []
	workspace_holder = []

	def current_source_position():
		reader = workspace_holder[0]._position_reader if workspace_holder else position_reader
		return reader.current_position if reader is not None else None

	coordinator = AnalysisModeCoordinator(
		"session-1",
		mode,
		get_source_position=lambda: (
			(current_source_position().fen, current_source_position().cursor_id)
			if current_source_position() is not None
			else (source.fen, source.cursor_id)
		),
		get_view_snapshot=lambda: ViewSnapshot(
			"session-1", source.cursor_id, source.fen, source.focused_square, source.white_at_bottom
		),
		restore_view=views.append,
		show_branch=shown.append,
		can_analyze=can_analyze,
		can_use_engine=can_use_engine,
		engine_denial=engine_denial,
		analyze_denial=analyze_denial,
		can_play=can_play,
		get_source_session_id=lambda: (
			current_source_position().source_id.source_id
			if current_source_position() is not None
			else source.session_id
		),
		announce_mode=mode_messages.append,
	)

	def get_snapshot(revision: int) -> WorkspaceSnapshot:
		branch = coordinator.active_branch
		viewer = coordinator.engine_line_viewer
		reader_position = current_source_position()
		source_position = (
			PositionRef(SourceIdentity(source.session_id), source.cursor_id, source.fen, source.revision)
			if reader_position is None
			else reader_position
		)
		if viewer is not None:
			position = PositionRef(
				source_position.source_id,
				f"{viewer.source_position_id}:pv:{viewer.selected_rank}:{viewer.current_ply}",
				BoardState(viewer.board).fen,
			)
			kind = DisplayKind.ENGINE_PREVIEW
		elif mode.mode is InteractionMode.ANALYZE and branch is not None:
			position = PositionRef(source_position.source_id, branch.current_node.position_id, branch.current_fen)
			kind = DisplayKind.ANALYSIS_BRANCH
		else:
			position = source_position
			kind = DisplayKind.SOURCE
		return WorkspaceSnapshot(
			"workspace-1", revision,
			source_position,
			DisplayPosition(position, source.focused_square, source.white_at_bottom, kind),
			mode.mode,
		)

	workspace = BoardWorkspaceSession(
		"workspace-1",
		coordinator,
		snapshot_provider=get_snapshot,
		before_mode_change=(
			before_mode_change
			if before_mode_change is not None
			else lambda target: stop_calls.append(f"mode:{target.value}")
		),
		before_branch_change=lambda: stop_calls.append("before"),
		on_branch_position_changed=branch_updates.append,
		start_exploration=start_exploration or (
			lambda name, argument: exploration_calls.append((name, argument)) or True
		),
		request_branch_analysis=lambda action, rank: analysis_calls.append((action, rank)) or True,
		cycle_engine_variation=lambda _forward: True,
		stop_analysis=lambda: stop_calls.append("stop") or True,
		format_line_summary=lambda line: f"line {line.rank_path[0]}: {line.san_moves[0]}",
		format_inspection=inspect_position,
		format_line_details=format_line_details,
		format_branch_choices=describe_branch_choices,
		fallback=fallback or (lambda _command: CommandResult(True, False)),
		position_reader=position_reader,
		history_navigator=history_navigator,
		on_source_position_changed=on_source_position_changed,
		move_submitter=move_submitter,
		policy_revision=policy_revision,
		diagnostic_sink=diagnostic_sink,
		leave_line_preview=leave_line_preview,
		line_history=line_history,
		engine_position_id_provider=engine_position_id_provider,
		position_readiness=position_readiness,
	)
	workspace_holder.append(workspace)
	return workspace, source, mode, views, shown, branch_updates, stop_calls, exploration_calls, analysis_calls


def test_command_and_source_change_diagnostics_share_a_correlation_id_without_position_data() -> None:
	class RecordingSink:
		def __init__(self):
			self.events = []

		def record(self, event):
			self.events.append(event)

	sink = RecordingSink()
	source_holder = {}

	def navigate(_command):
		source_holder["source"].cursor_id = "pgn:private-position"
		source_holder["source"].revision += 1
		return CommandResult(True, True)

	workspace, source, *_ = _workspace(fallback=navigate, diagnostic_sink=sink)
	source_holder["source"] = source

	assert workspace.dispatch(BoardCommand("next_move")).accepted

	assert [event.kind for event in sink.events] == [DiagnosticKind.SOURCE_CHANGED, DiagnosticKind.COMMAND_COMPLETED]
	assert sink.events[0].correlation_id == sink.events[1].correlation_id
	assert sink.events[1].operation == "board_command"
	assert all("private-position" not in repr(event) for event in sink.events)
	workspace.close()
	assert sink.events[-1].kind is DiagnosticKind.WORKSPACE_CLOSED


@pytest.mark.parametrize("notation", ["Nf3", "g1f3"])
def test_explicit_san_or_uci_move_in_view_enters_hypothetical_analysis(notation):
	workspace, source, mode, _views, _shown, branch_updates, _stops, *_ = _workspace()
	result = execute_board_command(notation, workspace.dispatch)
	assert result.accepted
	assert mode.mode is InteractionMode.ANALYZE
	branch = workspace.analysis_modes.active_branch
	assert branch is not None
	assert branch.current_node.san == "Nf3"
	assert branch_updates[-1] is branch.current_node
	assert source.fen == _START_FEN
	assert workspace.snapshot().display_position.position.fen == branch.current_fen
	workspace.close()


def test_invalid_view_move_preserves_mode_source_and_branch_state():
	workspace, source, mode, _views, _shown, _branches, _stops, *_ = _workspace()
	result = execute_board_command("e5", workspace.dispatch)
	assert not result.accepted
	assert mode.mode is InteractionMode.VIEW
	assert workspace.analysis_modes.active_branch is None
	assert source.fen == _START_FEN
	assert workspace.snapshot().display_position.position.fen == _START_FEN
	workspace.close()


def test_typed_move_from_preview_materializes_only_the_inspected_prefix():
	workspace, source, mode, _views, _shown, _branches, _stops, *_ = _workspace()
	workspace.analysis_modes.set_exploration_lines(
		(Variation(1, 0, None, ("e2e4", "e7e5", "b1c3", "b8c6"), ("e4", "e5", "Nc3", "Nc6"), 12),),
		root_fen=source.fen,
		position_id=source.cursor_id,
	)
	viewer = workspace.analysis_modes.engine_line_viewer
	assert viewer is not None
	viewer.move_forward()
	viewer.move_forward()
	assert workspace.snapshot().display_position.kind is DisplayKind.ENGINE_PREVIEW

	result = execute_board_command("Nf3", workspace.dispatch)
	assert result.accepted
	assert mode.mode is InteractionMode.ANALYZE
	branch = workspace.analysis_modes.active_branch
	assert branch is not None
	assert tuple(node.san for node in branch.history) == (None, "e4", "e5", "Nf3")
	assert source.fen == _START_FEN
	workspace.close()


@pytest.mark.parametrize("command", ["analysis_eval", "analysis_best", "analysis_play_best"])
def test_engine_requests_from_preview_use_the_displayed_position_fallback(command):
	fallback_calls = []
	workspace, source, *_ = _workspace(
		fallback=lambda cmd: fallback_calls.append(cmd) or CommandResult(True, False),
	)
	workspace.analysis_modes.set_exploration_lines(
		(Variation(1, 0, None, ("e2e4", "e7e5"), ("e4", "e5"), 12),),
		root_fen=source.fen,
		position_id=source.cursor_id,
	)
	viewer = workspace.analysis_modes.engine_line_viewer
	assert viewer is not None
	viewer.move_forward()
	assert workspace.snapshot().display_position.kind is DisplayKind.ENGINE_PREVIEW

	result = workspace.dispatch(BoardCommand(command))

	assert result.accepted
	assert len(fallback_calls) == 1
	assert fallback_calls[0].name == command
	assert workspace.snapshot().display_position.position.fen == viewer.board.fen()
	assert source.fen == _START_FEN
	workspace.close()


def test_selecting_a_line_without_any_engine_line_explains_the_next_step() -> None:
	workspace, *_ = _workspace()

	result = workspace.dispatch(BoardCommand("analysis_select_line", "4"))

	assert result.accepted is False
	assert "Explore a line first" in (result.message or "")
	assert "lines 4(4)" in (result.message or "")


def test_engine_line_uses_engine_position_identity_not_source_history_cursor() -> None:
	engine_position_id = ["engine:position:0"]
	workspace, source, *_ = _workspace(
		engine_position_id_provider=lambda: engine_position_id[0],
	)
	workspace.analysis_modes.set_exploration_lines(
		(type("Line", (), {"rank_path": (1,), "san_moves": ("e4",), "uci_moves": ("e2e4",)})(),),
		root_fen=source.fen,
		position_id=engine_position_id[0],
	)

	selected = workspace.dispatch(BoardCommand("analysis_select_line", "1"))
	assert selected.accepted
	assert selected.message == "line 1: e4"

	engine_position_id[0] = "engine:position:1"
	stale = workspace.dispatch(BoardCommand("analysis_read_line"))
	assert not stale.accepted
	assert "engine line" in (stale.message or "").lower()
	workspace.close()


def test_analysis_move_without_notation_is_rejected_without_changing_branch() -> None:
	workspace, *_ = _workspace()
	assert workspace.dispatch(BoardCommand("mode_analyze")).accepted
	branch = workspace.analysis_modes.active_branch
	assert branch is not None
	position_id = branch.position_id

	result = workspace.dispatch(BoardCommand("move"))

	assert not result.accepted
	assert not result.clear_input
	assert workspace.analysis_modes.active_branch is branch
	assert branch.position_id == position_id

	workspace.close()


def test_illegal_analysis_move_does_not_cancel_current_branch_work() -> None:
	workspace, _source, mode, _views, _shown, _updates, stop_calls, *_ = _workspace()
	workspace.dispatch(BoardCommand("mode_analyze"))
	branch = workspace.analysis_modes.active_branch
	assert branch is not None
	branch_node_id = branch.current_node_id
	stop_calls_before = tuple(stop_calls)

	result = workspace.dispatch(BoardCommand("move", "e2e5"))

	assert not result.accepted
	assert mode.mode is InteractionMode.ANALYZE
	assert workspace.analysis_modes.active_branch is branch
	assert branch.current_node_id == branch_node_id
	assert tuple(stop_calls) == stop_calls_before


def test_failing_diagnostic_sink_does_not_change_command_outcome() -> None:
	class FailingSink:
		def record(self, _event):
			raise RuntimeError("private details must not escape")

	workspace, *_ = _workspace(diagnostic_sink=FailingSink())

	assert workspace.dispatch(BoardCommand("mode_analyze")).accepted


def test_workspace_dispatches_common_mode_changes_and_publishes_versioned_events() -> None:
	workspace, _source, mode, views, shown, _updates, _stop, _explore, _analyze = _workspace()
	events = []
	workspace.subscribe(events.append)

	assert workspace.dispatch(BoardCommand("mode_analyze")).accepted
	branch = workspace.analysis_modes.active_branch
	assert branch is not None
	branch.push_notation("e4")
	assert workspace.dispatch(BoardCommand("mode_view")).accepted
	assert workspace.dispatch(BoardCommand("mode_analyze")).accepted
	assert workspace.analysis_modes.active_branch is branch
	assert branch.current_node.san == "e4"

	assert mode.mode is InteractionMode.ANALYZE
	assert views[0].position_id == "pgn:0"
	assert shown
	assert [event.revision for event in events] == [1, 2, 3]
	assert all(event.kind is WorkspaceEventKind.COMMAND_COMPLETED for event in events)
	assert events[-1].snapshot.display_position.kind is DisplayKind.ANALYSIS_BRANCH


@pytest.mark.parametrize("denied_mode", ["mode_analyze", "mode_play"])
def test_denied_mode_transition_preserves_view_and_branch_state(denied_mode: str) -> None:
	workspace, _source, mode, _views, _shown, _updates, _stop, _explore, _analyze = _workspace(
		can_analyze=lambda: False,
		can_play=lambda: False,
	)
	result = workspace.dispatch(BoardCommand(denied_mode))

	assert result.accepted is False
	assert result.clear_input is False
	assert isinstance(result.message, str)
	assert mode.mode is InteractionMode.VIEW
	assert workspace.analysis_modes.active_branch is None


def test_branch_navigation_and_staged_line_steps_use_the_shared_coordinator() -> None:
	workspace, _source, _mode, _views, _shown, updates, stops, _explore, _analyze = _workspace()
	workspace.dispatch(BoardCommand("mode_analyze"))
	branch = workspace.analysis_modes.active_branch
	branch.push_notation("e4")
	branch.push_notation("e5")

	assert workspace.dispatch(BoardCommand("analysis_root")).accepted
	assert branch.current_node.san is None
	assert workspace.dispatch(BoardCommand("analysis_branch")).message == (
		"One alternative. Choice 1: White pawn e4."
	)
	selected = workspace.dispatch(BoardCommand("analysis_branch", "1"))
	assert selected.accepted
	assert selected.move is not None
	assert (selected.move.color, selected.move.san) == ("white", "e4")
	assert branch.current_node.san == "e4"
	stepped_up = workspace.dispatch(BoardCommand("analysis_parent"))
	assert stepped_up.accepted
	assert stepped_up.move is not None
	assert (stepped_up.move.color, stepped_up.move.san) == ("white", "e4")
	assert branch.current_node.san is None
	assert len(updates) == 3
	assert stops.count("before") == 3

	line = type("Line", (), {"rank_path": (2,), "san_moves": ("d4",), "uci_moves": ("d2d4",)})()
	workspace.analysis_modes.set_exploration_lines((line,))
	assert workspace.dispatch(BoardCommand("analysis_select_line", "2")).message == "line 2: d4"
	stepped = workspace.dispatch(BoardCommand("analysis_next_line"))
	assert stepped.message == "Position 1 of 1 in this engine line."
	assert stepped.move is not None and stepped.move.san == "d4"
	assert branch.current_node.san is None
	undone = workspace.dispatch(BoardCommand("analysis_prev_line"))
	assert undone.message == "Starting position of this engine line."
	assert "Undid" not in (undone.message or "")
	assert undone.move is not None and undone.move.san == "d4"
	assert branch.current_node.san is None
	assert workspace.dispatch(BoardCommand("analysis_insert_line")).accepted
	assert branch.current_node.san == "d4"
	first_inserted_node_id = branch.current_node_id
	assert workspace.dispatch(BoardCommand("analysis_insert_line")).accepted
	assert branch.current_node_id == first_inserted_node_id
	assert len(branch.root_node.child_ids) == 2


def test_analysis_move_is_created_by_the_workspace_and_invalid_move_is_atomic() -> None:
	workspace, _source, _mode, _views, _shown, updates, _stops, _explore, _analyze = _workspace()
	workspace.dispatch(BoardCommand("mode_analyze"))
	branch = workspace.analysis_modes.active_branch
	assert branch is not None

	accepted = workspace.dispatch(BoardCommand("move", "e2e4"))
	assert accepted.accepted is True
	assert accepted.clear_input is True
	assert accepted.message is None
	assert accepted.move is not None
	assert (accepted.move.color, accepted.move.san) == ("white", "e4")
	assert branch.current_node.san == "e4"
	assert updates[-1] is branch.current_node

	position_id = branch.current_node_id
	rejected = workspace.dispatch(BoardCommand("move", "e7e4"))
	assert rejected.accepted is False
	assert rejected.clear_input is False
	assert branch.current_node_id == position_id


def test_engine_applied_branch_move_uses_shared_dispatch_and_keeps_its_origin() -> None:
	workspace, _source, _mode, _views, _shown, updates, _stops, _explore, _analyze = _workspace()
	workspace.dispatch(BoardCommand("mode_analyze"))

	result = workspace.dispatch(BoardCommand("analysis_engine_move", "e2e4"))
	branch = workspace.analysis_modes.active_branch

	assert result.accepted is True
	assert result.message is None
	assert result.move is not None and result.move.san == "e4"
	assert format_command_result(result) == "White pawn e4."
	assert branch.current_node.source == "engine"
	assert updates[-1] is branch.current_node


def test_analysis_back_restores_the_captured_source_position_and_mode() -> None:
	workspace, source, mode, views, _shown, _updates, _stops, _explore, _analyze = _workspace()
	original_fen = source.fen
	workspace.dispatch(BoardCommand("mode_analyze"))
	workspace.dispatch(BoardCommand("move", "e2e4"))
	assert mode.mode is InteractionMode.ANALYZE
	assert workspace.analysis_modes.active_branch.current_fen != original_fen

	result = workspace.dispatch(BoardCommand("analysis_back"))

	assert result.accepted
	assert mode.mode is InteractionMode.VIEW
	assert source.fen == original_fen
	assert views[-1].fen == original_fen


@pytest.mark.parametrize(
	("uci", "piece_symbol"),
	[("a7a8q", "Q"), ("a7a8r", "R"), ("a7a8b", "B"), ("a7a8n", "N")],
)
def test_workspace_move_dispatch_accepts_each_promotion_choice(uci: str, piece_symbol: str) -> None:
	workspace, _source, _mode, _views, _shown, _updates, _stops, _explore, _analyze = _workspace(
		source_fen=_PROMOTION_FEN
	)
	workspace.dispatch(BoardCommand("mode_analyze"))
	result = workspace.dispatch(BoardCommand("move", uci))

	assert result.accepted is True
	assert workspace.analysis_modes.active_branch.board.piece_at(56).symbol() == piece_symbol


@pytest.mark.parametrize(
	"command",
	[
		"analysis_branch", "analysis_parent", "analysis_root", "analysis_undo", "analysis_redo",
	],
)
def test_stale_coordinator_branch_is_unavailable_outside_analyze_mode(command: str) -> None:
	workspace, _source, mode, _views, _shown, _updates, _stops, _explore, analysis = _workspace()
	workspace.dispatch(BoardCommand("mode_analyze"))
	branch = workspace.analysis_modes.active_branch
	assert branch is not None
	branch.push_notation("e4")
	mode.set_mode(InteractionMode.VIEW, can_analyze=lambda: True, can_play=lambda: True)

	result = workspace.dispatch(BoardCommand(command))

	assert result.accepted is False
	assert result.clear_input is False
	assert "Analyze mode" in result.message
	assert branch.current_node.san == "e4"
	assert analysis == []


def test_every_hypothetical_branch_is_numbered_and_selectable_beyond_four() -> None:
	workspace, _source, _mode, _views, _shown, _updates, _stops, _explore, _analyze = _workspace()
	workspace.dispatch(BoardCommand("mode_analyze"))
	branch = workspace.analysis_modes.active_branch
	for san in ("e4", "d4", "Nf3", "c4", "g3"):
		branch.push_notation(san)
		branch.parent()

	choices = workspace.dispatch(BoardCommand("analysis_branch"))
	assert choices.accepted
	assert choices.message.startswith("Five alternatives.")
	assert choices.message.count("Choice ") == 5
	assert "Choice 5:" in choices.message

	selected = workspace.dispatch(BoardCommand("analysis_branch", "5"))
	assert selected.accepted
	assert branch.current_node.san == "g3"


def test_branch_choice_beyond_the_available_children_is_rejected_with_a_count() -> None:
	workspace, _source, _mode, _views, _shown, _updates, _stops, _explore, _analyze = _workspace()
	workspace.dispatch(BoardCommand("mode_analyze"))
	branch = workspace.analysis_modes.active_branch
	branch.push_notation("e4")
	branch.parent()

	result = workspace.dispatch(BoardCommand("analysis_branch", "5"))

	assert not result.accepted
	assert result.message == "Branch choice 5 is unavailable. 1 branch choice available."


def test_state_sequence_keeps_mode_branch_and_availability_consistent() -> None:
	workspace, _source, mode, _views, _shown, _updates, _stops, _explore, _analyze = _workspace()

	assert workspace.dispatch(BoardCommand("mode_analyze")).accepted
	assert mode.mode is InteractionMode.ANALYZE
	branch = workspace.analysis_modes.active_branch
	assert branch is not None

	assert workspace.dispatch(BoardCommand("move", "e4")).accepted
	assert branch.current_node.san == "e4"
	assert workspace.dispatch(BoardCommand("move", "e5")).accepted
	assert branch.current_node.san == "e5"

	assert workspace.dispatch(BoardCommand("analysis_undo")).accepted
	assert branch.current_node.san == "e4"
	assert workspace.dispatch(BoardCommand("analysis_redo")).accepted
	assert branch.current_node.san == "e5"

	assert workspace.dispatch(BoardCommand("analysis_parent")).accepted
	assert branch.current_node.san == "e4"
	assert workspace.dispatch(BoardCommand("analysis_parent")).accepted
	assert branch.current_node.san is None
	assert workspace.availability().is_enabled(WorkspaceOperation.HYPOTHETICAL_EDITING)

	assert workspace.dispatch(BoardCommand("analysis_branch", "1")).accepted
	assert branch.current_node.san == "e4"

	assert workspace.dispatch(BoardCommand("mode_view")).accepted
	assert mode.mode is InteractionMode.VIEW
	assert workspace.dispatch(BoardCommand("mode_analyze")).accepted
	assert mode.mode is InteractionMode.ANALYZE
	assert workspace.analysis_modes.active_branch is branch


def test_line_preview_runs_in_view_and_requires_explicit_analyze_insertion() -> None:
	workspace, source, mode, _views, _shown, _updates, _stops, exploration, _analysis = _workspace()
	line = type("Line", (), {"rank_path": (1,), "san_moves": ("e4",), "uci_moves": ("e2e4",)})()
	result = workspace.dispatch(BoardCommand("analysis_line", exploration=ExplorationRequest(4, (1,))))
	assert result.accepted is True
	assert mode.mode is InteractionMode.VIEW
	assert exploration == [("analysis_line", ExplorationRequest(4, (1,)))]

	workspace.analysis_modes.set_exploration_lines(
		(line,), root_fen=source.fen, position_id=source.cursor_id
	)
	assert workspace.dispatch(BoardCommand("analysis_select_line", "1")).accepted
	assert workspace.dispatch(BoardCommand("analysis_select_line", "")).accepted
	assert workspace.dispatch(BoardCommand("analysis_next_line")).message == "Position 1 of 1 in this engine line."
	assert workspace.dispatch(BoardCommand("analysis_read_line")).message == "e4"
	assert workspace.dispatch(BoardCommand("analysis_insert_line")).accepted is False
	assert workspace.analysis_modes.active_branch is None

	assert workspace.dispatch(BoardCommand("mode_analyze")).accepted
	assert workspace.dispatch(BoardCommand("analysis_insert_line")).accepted
	branch = workspace.analysis_modes.active_branch
	assert branch.current_node.san == "e4"


def test_preview_move_validates_controller_position_identity_not_source_cursor() -> None:
	workspace, source, mode, *_ = _workspace(engine_position_id_provider=lambda: "engine-position-1")
	line = _line(1, san=("e4",), uci=("e2e4",))
	workspace.analysis_modes.set_exploration_lines(
		(line,), root_fen=source.fen, position_id="engine-position-1"
	)
	assert workspace.dispatch(BoardCommand("analysis_select_line", "1")).accepted
	assert mode.mode is InteractionMode.VIEW

	result = workspace.dispatch(BoardCommand("move", "e2e4"))

	assert result.accepted
	assert result.move is not None and result.move.uci == "e2e4"
	assert mode.mode is InteractionMode.ANALYZE
	assert workspace.analysis_modes.active_branch.current_node.san == "e4"
	assert source.cursor_id == "pgn:0"


def _line(rank: int = 1, san=("e4",), uci=("e2e4",)):
	return type(
		"Line",
		(),
		{
			"rank_path": (rank,),
			"san_moves": san,
			"uci_moves": uci,
			"decisions": (),
			"complete": True,
			"explanation": None,
			"final_fen": "",
			"score_cp": None,
			"mate": None,
			"depth": None,
			"stage_depths": (),
			"elapsed_ms": 0,
			"settings": None,
			"terminal_result": None,
			"rank": rank,
		},
	)()


def test_read_line_returns_a_move_document_with_previous_moves_and_the_line() -> None:
	workspace, source, *_ = _workspace(line_history=lambda: LineHistory(("e4", "e5"), 1, "white"))
	workspace.analysis_modes.set_exploration_lines(
		(_line(san=("Nf3", "Nc6"), uci=("g1f3", "b8c6")),),
		root_fen=source.fen,
		position_id=source.cursor_id,
	)
	assert workspace.dispatch(BoardCommand("analysis_select_line", "1")).accepted

	result = workspace.dispatch(BoardCommand("analysis_read_line"))

	assert result.message == "Nf3 Nc6"
	assert result.document is not None
	assert [section.heading for section in result.document.sections] == ["Previous moves", "Current line"]
	assert tuple((entry.fullmove, entry.color, entry.san) for entry in result.document.sections[0].entries) == (
		(1, "white", "e4"),
		(1, "black", "e5"),
	)
	assert tuple((entry.fullmove, entry.color, entry.san) for entry in result.document.sections[1].entries) == (
		(2, "white", "Nf3"),
		(2, "black", "Nc6"),
	)


def test_read_line_without_known_history_is_one_heading() -> None:
	workspace, source, *_ = _workspace()
	workspace.analysis_modes.set_exploration_lines(
		(_line(),), root_fen=source.fen, position_id=source.cursor_id
	)
	assert workspace.dispatch(BoardCommand("analysis_select_line", "1")).accepted

	result = workspace.dispatch(BoardCommand("analysis_read_line"))

	assert result.document is not None
	assert len(result.document.sections) == 1
	assert result.document.sections[0].heading == "Current line"
	assert tuple((entry.fullmove, entry.color, entry.san) for entry in result.document.sections[0].entries) == (
		(1, "white", "e4"),
	)


def test_read_line_details_keeps_its_spoken_report() -> None:
	workspace, source, *_ = _workspace()
	workspace.analysis_modes.set_exploration_lines(
		(_line(),), root_fen=source.fen, position_id=source.cursor_id
	)
	assert workspace.dispatch(BoardCommand("analysis_select_line", "1")).accepted

	result = workspace.dispatch(BoardCommand("analysis_read_line", "details"))

	assert result.document is None
	assert result.message


def test_analysis_eval_in_view_uses_source_fallback_instead_of_stale_branch() -> None:
	workspace, _source, mode, _views, _shown, _updates, _stops, _explore, analysis = _workspace()
	workspace.dispatch(BoardCommand("mode_analyze"))
	branch = workspace.analysis_modes.active_branch
	assert branch is not None
	branch.push_notation("e4")
	mode.set_mode(InteractionMode.VIEW, can_analyze=lambda: True, can_play=lambda: True)

	result = workspace.dispatch(BoardCommand("analysis_eval"))

	assert result.accepted is True
	assert analysis == []
	assert branch.current_node.san == "e4"


def test_async_exploration_result_and_source_specific_fallback_keep_clear_policy() -> None:
	accepted_pending = CommandResult(True, False)
	exploration = []
	workspace, _source, _mode, _views, _shown, _updates, _stop, _calls, analysis = _workspace(
		start_exploration=lambda name, argument: exploration.append((name, argument)) or accepted_pending
	)

	result = workspace.dispatch(BoardCommand("analysis_line", exploration=ExplorationRequest(4, (2,))))
	assert result is accepted_pending
	assert exploration == [("analysis_line", ExplorationRequest(4, (2,)))]

	assert workspace.dispatch(BoardCommand("mode_analyze")).accepted
	branch_result = workspace.dispatch(BoardCommand("analysis_eval"))
	assert branch_result.accepted is True
	assert analysis == [("evaluation", 1)]

	workspace.dispatch(BoardCommand("mode_view"))
	move_result = workspace.dispatch(BoardCommand("move", "e2e4"))
	assert move_result.accepted is True
	assert move_result.clear_input is True
	assert _mode.mode is InteractionMode.ANALYZE
	assert workspace.analysis_modes.active_branch.current_node.san == "e4"


def test_unadapted_source_command_does_not_switch_analyze_mode() -> None:
	order = []
	workspace, _source, mode, views, _shown, _updates, _stops, _explore, _analyze = _workspace(
		fallback=lambda command: order.append((command.name, mode.mode)) or True
	)
	workspace.dispatch(BoardCommand("mode_analyze"))

	result = workspace.dispatch(BoardCommand("previous_move"))

	assert result.accepted is True
	assert mode.mode is InteractionMode.ANALYZE
	assert not views
	assert order == [("previous_move", InteractionMode.ANALYZE)]


def test_workspace_navigates_pgn_through_source_adapter_and_publishes_its_position() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview

	review = PGNReview.from_text('[Event "Test"]\n\n1. e4 e5 *\n')
	source = PGNReviewPositionSource(review, source_id="pgn:actual-source")
	initial = source.current_position
	changed = []
	workspace, _controller_source, mode, _views, _shown, _updates, _stop_calls, *_ = _workspace(
		fallback=lambda _command: pytest.fail("source navigation bypassed the adapter"),
		position_reader=source,
		history_navigator=source,
		on_source_position_changed=lambda _command, position, _following_live: changed.append(position),
	)
	workspace.dispatch(BoardCommand("mode_analyze"))

	result = workspace.dispatch(BoardCommand("next_move"))

	assert result.accepted is True
	assert mode.mode is InteractionMode.ANALYZE
	assert source.current_position.source_id == initial.source_id
	assert source.current_position.cursor_id != initial.cursor_id
	assert changed == [source.current_position]
	assert workspace.snapshot().source_position == source.current_position
	assert workspace.snapshot().display_position.kind is DisplayKind.ANALYSIS_BRANCH
	assert workspace.snapshot().display_position.position.fen == source.current_position.fen
	assert workspace.analysis_modes.active_branch is not None
	assert workspace.analysis_modes.active_branch.source_position_id == source.current_position.cursor_id
	assert workspace.analysis_modes.active_branch.source_session_id == "pgn:actual-source"
	assert workspace.dispatch(BoardCommand("move", "e7e5")).accepted
	assert review.index == 0
	source.close()


@pytest.mark.parametrize(
	("operation", "typed", "gesture"),
	(
		("previous_move", "prev", KeyGesture("A", shift=True)),
		("next_move", "next", KeyGesture("D", shift=True)),
	),
)
def test_pgn_history_semantics_match_typed_shortcut_and_native_control(
	operation: str,
	typed: str,
	gesture: KeyGesture,
) -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.application.commands import NavigationEffect

	def invoke(adapter: str):
		source = PGNReviewPositionSource(
			PGNReview.from_text('[Event "Adapter parity"]\n\n1. e4 e5 *\n'),
			source_id=f"pgn:{adapter}",
		)
		assert source.next_position()
		changed = []
		workspace, *_ = _workspace(
			position_reader=source,
			history_navigator=source,
			on_source_position_changed=lambda command, position, following: changed.append(
				(command.name, position.fen, following)
			),
		)
		if adapter == "typed":
			result = execute_board_command(typed, workspace.dispatch)
		elif adapter == "keyboard":
			key_action = map_board_gesture(gesture, board_focused=True, command_focused=False)
			assert key_action is not None and key_action.workspace_command is not None
			result = workspace.dispatch(key_action.workspace_command)
		else:
			# Native history buttons call the same semantic action with this command identity.
			result = workspace.dispatch(BoardCommand(operation))
		projection = (
			result.accepted,
			result.navigation_effect,
			source.history_state.current_index,
			source.current_position.fen,
			changed,
		)
		source.close()
		workspace.close()
		return projection

	typed_result = invoke("typed")
	keyboard_result = invoke("keyboard")
	button_result = invoke("native")

	assert typed_result == keyboard_result == button_result
	assert typed_result[0] is True
	assert typed_result[1] is NavigationEffect.CHANGED
	assert typed_result[2] == (0 if operation == "previous_move" else 2)
	assert typed_result[4][0][0] == operation


def test_source_navigation_restores_the_existing_branch_for_each_pgn_position() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview

	source = PGNReviewPositionSource(PGNReview.from_text('[Event "Branches"]\n\n1. e4 e5 *\n'), source_id="session-1")
	workspace, _controller_source, mode, *_ = _workspace(
		position_reader=source,
		history_navigator=source,
	)
	workspace.dispatch(BoardCommand("mode_analyze"))
	initial_branch = workspace.analysis_modes.active_branch
	assert initial_branch is not None
	workspace.dispatch(BoardCommand("move", "e2e4"))
	initial_node_id = initial_branch.current_node_id

	assert workspace.dispatch(BoardCommand("next_move")).accepted
	first_move_branch = workspace.analysis_modes.active_branch
	assert first_move_branch is not None and first_move_branch is not initial_branch
	workspace.dispatch(BoardCommand("move", "e7e5"))
	first_move_node_id = first_move_branch.current_node_id
	assert workspace.dispatch(BoardCommand("next_move")).accepted
	assert workspace.dispatch(BoardCommand("previous_move")).accepted

	assert mode.mode is InteractionMode.ANALYZE
	assert workspace.analysis_modes.active_branch is first_move_branch
	assert first_move_branch.current_node_id == first_move_node_id
	assert initial_branch.current_node_id == initial_node_id
	source.close()


def test_online_history_is_view_only_and_return_live_restores_play() -> None:
	class OnlineHistory:
		policy_context = GameContext.ACTIVE_COMPETITIVE_GAME
		capabilities = frozenset({Capability.BOARD_INSPECTION, Capability.SOURCE_HISTORY_NAVIGATION, Capability.MOVE_SUBMISSION})

		def __init__(self):
			self.index = 2
			self.following_live = True
			self.synchronized = True
			self.identity = SourceIdentity("lichess:online:game")

		@property
		def source_identity(self):
			return self.identity

		@property
		def default_mode_intent(self):
			return InteractionMode.PLAY if self.play_ready else InteractionMode.VIEW

		@property
		def play_ready(self):
			return self.following_live and self.synchronized

		@property
		def current_position(self):
			return PositionRef(self.identity, "live" if self.following_live else f"ply:{self.index}", _START_FEN)

		@property
		def history_state(self):
			return HistoryState(self.index, 2, following_live=self.following_live, live_available=True)

		def previous_position(self):
			if self.index == 0:
				return False
			self.index -= 1
			self.following_live = False
			return True

		def submit_move(self, _uci, _expected_position):
			return "request-1"

		def return_to_live(self):
			self.index = 2
			self.following_live = True
			return True

		def next_position(self):
			if self.index >= 2:
				return False
			self.index += 1
			return True

		def first_position(self):
			self.index = 0
			self.following_live = False
			return True

		def latest_position(self):
			self.index = 2
			self.following_live = False
			return True

	source = OnlineHistory()
	workspace, _controller_source, mode, *_ = _workspace(
		can_play=lambda: source.play_ready,
		position_reader=source,
		history_navigator=source,
	)
	workspace.set_position_source(
		WorkspaceSourceBinding(
			source, source, source,
			default_mode_intent=source.default_mode_intent,
			play_ready=source.play_ready,
		),
		on_position_changed=None,
	)
	assert mode.mode is InteractionMode.PLAY

	result = workspace.dispatch(BoardCommand("return_live"))
	assert result.accepted is True
	assert result.message == "Following the latest live position."
	assert mode.mode is InteractionMode.PLAY

	assert workspace.dispatch(BoardCommand("previous_move")).accepted
	assert mode.mode is InteractionMode.VIEW
	source.synchronized = False
	assert workspace.dispatch(BoardCommand("return_live")).accepted
	assert mode.mode is InteractionMode.VIEW
	assert not workspace.dispatch(BoardCommand("mode_play")).accepted


def test_workspace_source_replacement_leaves_analyze_and_uses_new_adapter_snapshot() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview

	first = PGNReviewPositionSource(PGNReview.from_text('[Event "First"]\n\n1. e4 *\n'), source_id="session-1")
	second = PGNReviewPositionSource(PGNReview.from_text('[Event "Second"]\n\n1. d4 *\n'), source_id="session-1")
	workspace, _controller_source, mode, *_ = _workspace(position_reader=first, history_navigator=first)
	workspace.set_position_source(
		WorkspaceSourceBinding(first, first, default_mode_intent=first.default_mode_intent),
		on_position_changed=lambda _command, _position, _following: None,
	)
	workspace.set_position_source(
		WorkspaceSourceBinding(second, second, default_mode_intent=second.default_mode_intent),
		on_position_changed=lambda _command, _position, _following: None,
	)

	assert mode.mode is InteractionMode.ANALYZE
	assert workspace.snapshot().source_position == second.current_position
	assert workspace.snapshot().source_position.cursor_id == second.current_position.cursor_id
	first.close()
	second.close()


def test_rejected_source_replacement_preserves_current_source_mode_branch_and_work() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview

	allowed = True
	first = PGNReviewPositionSource(PGNReview.from_text('[Event "First"]\n\n1. e4 *\n'), source_id="session-1")
	second = PGNReviewPositionSource(PGNReview.from_text('[Event "Second"]\n\n1. d4 *\n'), source_id="session-1")
	workspace, _controller_source, mode, _views, _shown, _updates, stop_calls, *_ = _workspace(
		can_analyze=lambda: allowed,
		position_reader=first,
		history_navigator=first,
	)
	workspace.set_position_source(
		WorkspaceSourceBinding(first, first, default_mode_intent=first.default_mode_intent),
		on_position_changed=lambda _command, _position, _following: None,
	)
	workspace.set_position_source(
		WorkspaceSourceBinding(first, first, default_mode_intent=first.default_mode_intent),
		on_position_changed=lambda _command, _position, _following: None,
	)
	branch = workspace.analysis_modes.active_branch
	assert branch is not None
	workspace.dispatch(BoardCommand("move", "e2e4"))
	branch_node_id = branch.current_node_id
	source_position = workspace.snapshot().source_position
	stop_count = len(stop_calls)
	allowed = False

	with pytest.raises(ValueError, match="readiness changed"):
		workspace.set_position_source(
			WorkspaceSourceBinding(
				second,
				second,
				object(),
				default_mode_intent=second.default_mode_intent,
				play_ready=True,
			),
			on_position_changed=lambda _command, _position, _following: None,
		)

	assert mode.mode is InteractionMode.ANALYZE
	assert workspace.analysis_modes.active_branch is branch
	assert branch.current_node_id == branch_node_id
	assert workspace.snapshot().source_position == source_position
	assert workspace._position_reader is first
	assert len(stop_calls) == stop_count
	first.close()
	second.close()


def test_policy_revoked_during_source_preflight_finishes_consistently_in_view() -> None:
	game = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	mode_holder = {}
	policy = {"can_play": True}
	reader = OfflineGamePositionSource(game, interaction_mode=lambda: mode_holder["mode"].mode)
	workspace, _source, mode, *_ = _workspace(
		can_play=lambda: policy["can_play"],
		position_reader=reader,
		move_submitter=reader,
	)
	mode_holder["mode"] = mode
	workspace._before_branch_change = lambda: policy.update(can_play=False)
	workspace.set_position_source(
		WorkspaceSourceBinding(
			reader,
			move_submitter=reader,
			default_mode_intent=InteractionMode.PLAY,
			play_ready=True,
		)
	)

	assert workspace.snapshot().source_position.source_id == reader.source_identity
	assert mode.mode is InteractionMode.VIEW
	assert workspace.analysis_modes.active_branch is None
	reader.close()
	game.close()


def test_workspace_real_move_uses_the_source_move_owner_only_in_play_mode() -> None:
	session = OfflineGameSession(
		GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE), session_id="workspace-move"
	)
	source = OfflineGamePositionSource(
		session,
		source_id="session-1",
		interaction_mode=lambda: InteractionMode.PLAY,
	)
	workspace, _controller_source, mode, *_ = _workspace(
		position_reader=source,
		move_submitter=source,
	)

	with pytest.raises(ValueError, match="Play"):
		workspace.submit_real_move("e2e4")
	workspace.dispatch(BoardCommand("mode_play"))
	request_id = workspace.submit_real_move("e2e4")

	assert mode.mode is InteractionMode.PLAY
	assert request_id
	assert session.snapshot.move_uci == ("e2e4",)
	source.close()
	session.close()


@pytest.mark.parametrize("command_name", ["previous_move", "next_move"])
def test_source_history_boundary_failure_preserves_analyze_branch_and_pending_work(command_name: str) -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview

	review = PGNReview.from_text('[Event "Boundary"]\n\n1. e4 *\n')
	if command_name == "next_move":
		review.seek(1)
	reader = PGNReviewPositionSource(review, source_id="session-1")
	workspace, _controller_source, mode, _views, _shown, _updates, stop_calls, *_ = _workspace(
		position_reader=reader,
		history_navigator=reader,
	)
	workspace.dispatch(BoardCommand("mode_analyze"))
	branch = workspace.analysis_modes.active_branch
	assert branch is not None
	workspace.dispatch(BoardCommand("move", "e2e4" if command_name == "previous_move" else "e7e5"))
	branch_id = branch.current_node_id
	stop_calls_before = tuple(stop_calls)

	result = workspace.dispatch(BoardCommand(command_name))

	assert result.accepted is False
	assert mode.mode is InteractionMode.ANALYZE
	assert workspace.analysis_modes.active_branch is branch
	assert branch.current_node_id == branch_id
	assert tuple(stop_calls) == stop_calls_before
	reader.close()


@pytest.mark.parametrize(
	"source_type", [PGNReviewPositionSource, SpectatorPositionSource, OfficialBroadcastPositionSource],
)
def test_board_history_keys_step_hypothetical_moves_without_moving_the_source_cursor(source_type) -> None:
	pgn = '[Event "Board navigation"]\n\n1. d4 *\n'
	spectator = source_type is not PGNReviewPositionSource
	if spectator:
		cursor = SpectatorCursor("abcd1234")
		cursor.update_live(SpectatorSnapshot(
			"abcd1234", _START_FEN, _START_FEN, 0, "started", None, SpectatorPlayer(), SpectatorPlayer(),
			"standard", None, False, None, None, None, 1,
		))
		assert cursor.load_pgn(pgn, expected_fen=_START_FEN)
		reader = source_type(cursor, source_id="session-1")
	else:
		reader = source_type(PGNReview.from_text(pgn), source_id="session-1")
	workspace, *_ = _workspace(position_reader=reader, history_navigator=reader)

	def press_page(key):
		action = map_board_gesture(
			KeyGesture(key), board_focused=True, command_focused=False, spectator_mode=spectator,
		)
		assert action is not None and action.workspace_command is not None
		assert workspace.dispatch(action.workspace_command).accepted

	def piece_on_e4():
		return BoardState(workspace.snapshot().display_position.position.fen).describe_square("e4").piece

	try:
		original = reader.current_position
		workspace.dispatch(BoardCommand("mode_analyze"))
		assert workspace.dispatch(BoardCommand("move", "e2e4")).accepted
		assert piece_on_e4() == "white pawn"
		press_page("PAGEUP")
		assert piece_on_e4() is None
		press_page("PAGEDOWN")
		assert piece_on_e4() == "white pawn"
		assert reader.current_position == original
		if not spectator:
			workspace.dispatch(BoardCommand("mode_view"))
			press_page("PAGEDOWN")
			assert reader.history_state.current_index == 1
	finally:
		reader.close()


@pytest.mark.parametrize("source_type", [SpectatorPositionSource, OfficialBroadcastPositionSource])
def test_return_live_leaves_analysis_even_when_cursor_already_follows(source_type) -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.update_live(SpectatorSnapshot(
		"abcd1234", _START_FEN, _START_FEN, 0, "started", None, None, SpectatorPlayer(), SpectatorPlayer(),
		"standard", None, False, None, None, 1,
	))
	source = source_type(cursor, source_id="session-1")
	changes = []
	workspace, *_ = _workspace(
		position_reader=source, history_navigator=source,
		on_source_position_changed=lambda *args: changes.append(args),
	)
	try:
		assert workspace.dispatch(BoardCommand("mode_analyze")).accepted
		assert workspace.dispatch(BoardCommand("move", "e2e4")).accepted
		branch = workspace.analysis_modes.active_branch
		assert source.history_state.following_live
		assert workspace.dispatch(BoardCommand("return_live")).accepted
		assert workspace.snapshot().display_position.kind is DisplayKind.SOURCE
		assert len(changes) == 1
		assert workspace.dispatch(BoardCommand("mode_analyze")).accepted
		assert workspace.analysis_modes.active_branch is branch
	finally:
		source.close()


def test_rejected_branch_navigation_does_not_cancel_current_analysis() -> None:
	workspace, _source, _mode, _views, _shown, _updates, stops, *_ = _workspace()
	assert workspace.dispatch(BoardCommand("mode_analyze")).accepted
	assert workspace.dispatch(BoardCommand("move", "e2e4")).accepted
	stops.clear()
	assert not workspace.dispatch(BoardCommand("next_board_move")).accepted
	assert not workspace.dispatch(BoardCommand("analysis_branch", "4")).accepted
	assert stops == []


def test_source_identity_change_rejects_old_analysis_branch_before_engine_request() -> None:
	workspace, source, mode, _views, _shown, _updates, _stop, _explore, analysis = _workspace()
	workspace.dispatch(BoardCommand("mode_analyze"))
	branch = workspace.analysis_modes.active_branch
	assert branch is not None
	position_id = branch.current_node_id
	source.session_id = "session-2"

	result = workspace.dispatch(BoardCommand("analysis_eval"))

	assert result.accepted is False
	assert "source session" in result.message.lower()
	assert analysis == []
	assert branch.current_node_id == position_id
	assert mode.mode is InteractionMode.ANALYZE


def test_live_source_advance_does_not_replace_frozen_analysis_branch() -> None:
	workspace, source, _mode, _views, _shown, _updates, _stop, _explore, analysis = _workspace()
	workspace.dispatch(BoardCommand("mode_analyze"))
	branch = workspace.analysis_modes.active_branch
	assert branch is not None
	branch.push_notation("e4")
	source.cursor_id = "spectator:live-13"
	source.fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"

	result = workspace.dispatch(BoardCommand("analysis_eval"))

	assert result.accepted is True
	assert analysis == [("evaluation", 1)]
	assert workspace.analysis_modes.active_branch is branch
	assert branch.current_node.san == "e4"


def test_workspace_subscription_unsubscribe_is_idempotent() -> None:
	workspace, *_rest = _workspace()
	events = []
	unsubscribe = workspace.subscribe(events.append)

	unsubscribe()
	unsubscribe()
	workspace.dispatch(BoardCommand("analysis_read_line"))

	assert events == []


def test_close_stops_analysis_detaches_listeners_and_rejects_later_commands() -> None:
	workspace, _source, _mode, _views, _shown, _updates, stops, _explore, _analyze = _workspace()
	events = []
	workspace.subscribe(events.append)
	workspace.close()

	result = workspace.dispatch(BoardCommand("mode_analyze"))

	assert stops[-1] == "mode:view"
	assert result.accepted is False
	assert result.message == "Workspace is closed"
	assert len(events) == 1
	assert events[0].kind is WorkspaceEventKind.CLOSED
	assert workspace.dispatch(BoardCommand("mode_view")).accepted is False
	assert len(events) == 1

def test_availability_keeps_navigation_and_history_separate_from_engine_and_branch_access() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import WorkspaceOperation

	class Reader:
		current_position = PositionRef(SourceIdentity("session-1"), "source:0", _START_FEN)
		source_identity = current_position.source_id
		policy_context = GameContext.ACTIVE_COMPETITIVE_GAME
		capabilities = frozenset({Capability.BOARD_INSPECTION, Capability.SOURCE_HISTORY_NAVIGATION})
		play_ready = False
		move_writable = False
		default_mode_intent = InteractionMode.VIEW

		def subscribe_position_changes(self, _listener):
			return lambda: None

	class History:
		history_state = HistoryState(0, 1)

	the_workspace, _source, _mode, *_ = _workspace(
		can_analyze=lambda: False,
		can_play=lambda: False,
		position_reader=Reader(),
		history_navigator=History(),
	)
	the_workspace.set_position_source(
		WorkspaceSourceBinding(Reader(), History(), default_mode_intent=InteractionMode.VIEW)
	)

	availability = the_workspace.availability()

	assert availability.is_enabled(WorkspaceOperation.BOARD_NAVIGATION)
	assert availability.is_enabled(WorkspaceOperation.HISTORY_NAVIGATION)
	assert not availability.is_enabled(WorkspaceOperation.ENGINE_ANALYSIS)
	assert not availability.is_enabled(WorkspaceOperation.HYPOTHETICAL_EDITING)
	assert availability.denial_reason(WorkspaceOperation.ENGINE_ANALYSIS)


def test_history_state_is_a_property_projection_of_the_navigator() -> None:
	state = HistoryState(0, 1)

	class History:
		history_state = state

	the_workspace, _source, _mode, *_ = _workspace(
		position_reader=FakeSource(fen=_START_FEN), history_navigator=History(),
	)

	assert the_workspace.history_state is state
	assert the_workspace.history_state.can_next is True


def test_availability_requires_history_owner_and_analyze_mode_for_branch_edits() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import WorkspaceOperation

	reader = PGNReviewPositionSource(PGNReview.from_text('[Event "Availability"]\n\n1. e4 *\n'))
	workspace, *_ = _workspace(position_reader=reader)
	workspace.set_position_source(
		WorkspaceSourceBinding(reader, default_mode_intent=reader.default_mode_intent)
	)
	availability = workspace.availability()
	assert not availability.is_enabled(WorkspaceOperation.HISTORY_NAVIGATION)
	assert availability.denial_reason(WorkspaceOperation.HISTORY_NAVIGATION) == "sourceCapabilityUnavailable"
	assert availability.is_enabled(WorkspaceOperation.HYPOTHETICAL_EDITING)

	workspace.dispatch(BoardCommand("mode_view"))
	availability = workspace.availability()
	assert not availability.is_enabled(WorkspaceOperation.HYPOTHETICAL_EDITING)
	assert availability.denial_reason(WorkspaceOperation.HYPOTHETICAL_EDITING) == "interactionModeRestricted"
	assert availability.is_enabled(WorkspaceOperation.ENGINE_ANALYSIS)
	reader.close()


def test_availability_requires_play_mode_and_writable_source_for_real_moves() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import WorkspaceOperation

	game = OfflineGameSession(GameSettings(player_color=PlayerColor.WHITE, opponent=OpponentKind.HUMAN))
	reader = OfflineGamePositionSource(game, interaction_mode=lambda: InteractionMode.VIEW)
	workspace, *_ = _workspace(position_reader=reader, move_submitter=reader)
	workspace.set_position_source(
		WorkspaceSourceBinding(reader, move_submitter=reader, default_mode_intent=InteractionMode.PLAY, play_ready=True)
	)
	workspace.dispatch(BoardCommand("mode_view"))

	availability = workspace.availability()
	assert not availability.is_enabled(WorkspaceOperation.REAL_MOVE)
	assert availability.denial_reason(WorkspaceOperation.REAL_MOVE) == "interactionModeRestricted"


def test_paused_engine_game_is_play_ready_but_does_not_project_real_move_writability() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import WorkspaceOperation
	from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineOptions
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.models import SessionAction

	game = OfflineGameSession(
		GameSettings(OpponentKind.ENGINE, PlayerColor.WHITE, engine_options=EngineOptions(path="engine.exe"))
	)
	game.perform_action(SessionAction.PAUSE)
	reader = OfflineGamePositionSource(game)
	workspace, *_ = _workspace(position_reader=reader, move_submitter=reader)
	workspace.set_position_source(
		WorkspaceSourceBinding(
			reader,
			move_submitter=reader,
			default_mode_intent=InteractionMode.PLAY,
			play_ready=True,
		)
	)

	availability = workspace.availability()

	assert reader.play_ready is True
	assert reader.move_writable is False
	assert not availability.is_enabled(WorkspaceOperation.REAL_MOVE)
	assert availability.denial_reason(WorkspaceOperation.REAL_MOVE) == "positionNotWritable"


@pytest.mark.parametrize("notation", ["e4", "e2e4"])
def test_play_offline_engine_game_accepts_user_move_and_starts_engine_reply_without_mode_command(
	notation: str,
) -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import WorkspaceOperation

	settings = GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.WHITE,
		engine_options=EngineOptions(path="engine.exe"),
	)
	game = OfflineGameSession(settings)
	mode_holder = {}
	reader = OfflineGamePositionSource(game, interaction_mode=lambda: mode_holder["mode"].mode)

	class FakeOpponentService:
		def __init__(self):
			self.requests = []

		def start_opponent_move(self, fen, options, difficulty, *, session_id, position_revision, callback):
			request_id = "engine-reply-1"
			self.requests.append((session_id, position_revision, callback, request_id))
			return request_id

		def stop_analysis(self):
			return True

	service = FakeOpponentService()
	opponent = EngineOpponentController(game, service)
	workspace, _source, mode, *_ = _workspace(position_reader=reader, move_submitter=reader)
	mode_holder["mode"] = mode
	workspace.set_position_source(
		WorkspaceSourceBinding(
			reader,
			move_submitter=reader,
			default_mode_intent=InteractionMode.PLAY,
			play_ready=True,
		)
	)

	result = workspace.dispatch(BoardCommand("move", notation))
	assert result.accepted is True
	assert result.clear_input is True
	assert result.message is None
	assert mode.mode is InteractionMode.PLAY
	assert game.snapshot.move_uci == ("e2e4",)
	assert reader.move_writable is False
	assert not workspace.availability().is_enabled(WorkspaceOperation.REAL_MOVE)
	assert len(service.requests) == 1
	session_id, position_revision, callback, request_id = service.requests[0]
	callback(
		OpponentMoveResult(
			session_id=session_id,
			request_id=request_id,
			position_revision=position_revision,
			uci="e7e5",
			effective_strength="test",
		)
	)
	assert game.snapshot.move_uci == ("e2e4", "e7e5")
	assert reader.move_writable is True
	assert workspace.availability().is_enabled(WorkspaceOperation.REAL_MOVE)

	opponent.close()
	reader.close()
	game.close()


def test_rejected_move_stays_rejected_when_engine_position_changes_during_submission() -> None:
	game = OfflineGameSession(
		GameSettings(OpponentKind.ENGINE, PlayerColor.BLACK, engine_options=EngineOptions(path="engine.exe"))
	)
	mode_holder = {}
	reader = OfflineGamePositionSource(game, interaction_mode=lambda: mode_holder["mode"].mode)
	workspace, _source, mode, *_ = _workspace(position_reader=reader, move_submitter=reader)
	mode_holder["mode"] = mode
	workspace.set_position_source(
		WorkspaceSourceBinding(
			reader,
			move_submitter=reader,
			default_mode_intent=InteractionMode.PLAY,
			play_ready=True,
		)
	)
	original_request_move = game.request_move

	def engine_moves_before_human_request(uci, expected_revision, actor):
		if actor.value == "human":
			original_request_move("e2e4", expected_revision, actor=type(actor).ENGINE)
		return original_request_move(uci, expected_revision, actor=actor)

	game.request_move = engine_moves_before_human_request

	result = workspace.dispatch(BoardCommand("move", "d4"))

	assert result.accepted is False
	assert result.clear_input is False
	assert game.snapshot.move_uci == ("e2e4",)
	reader.close()
	game.close()


@pytest.mark.parametrize("notation", ["e4", "e2e4"])
def test_typed_san_and_square_activation_uci_share_the_play_move_owner(notation: str) -> None:
	game = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	mode_holder = {}
	reader = OfflineGamePositionSource(game, interaction_mode=lambda: mode_holder["mode"].mode)
	workspace, _source, mode, *_ = _workspace(position_reader=reader, move_submitter=reader)
	mode_holder["mode"] = mode
	workspace.set_position_source(
		WorkspaceSourceBinding(
			reader,
			move_submitter=reader,
			default_mode_intent=InteractionMode.PLAY,
			play_ready=True,
		)
	)
	result = execute_board_command(notation, workspace.dispatch)

	assert result.accepted is True
	assert game.snapshot.move_uci == ("e2e4",)
	assert reader.move_writable is True
	assert mode.mode is InteractionMode.PLAY

	reader.close()
	game.close()


def test_engine_turn_rejection_keeps_typed_move_and_does_not_report_success() -> None:
	game = OfflineGameSession(
		GameSettings(OpponentKind.ENGINE, PlayerColor.BLACK, engine_options=EngineOptions(path="engine.exe"))
	)
	mode_holder = {}
	reader = OfflineGamePositionSource(game, interaction_mode=lambda: mode_holder["mode"].mode)
	workspace, _source, mode, *_ = _workspace(position_reader=reader, move_submitter=reader)
	mode_holder["mode"] = mode
	workspace.set_position_source(
		WorkspaceSourceBinding(
			reader,
			move_submitter=reader,
			default_mode_intent=InteractionMode.PLAY,
			play_ready=True,
		)
	)

	result = execute_board_command("e4", workspace.dispatch)

	assert result.accepted is False
	assert result.clear_input is False
	assert result.message is None
	assert game.snapshot.move_uci == ()
	assert mode.mode is InteractionMode.PLAY
	reader.close()
	game.close()


def test_real_move_owner_rejects_view_mode_and_stale_source_revision() -> None:
	game = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE))
	mode_holder = {}
	reader = OfflineGamePositionSource(game, interaction_mode=lambda: mode_holder["mode"].mode)
	workspace, _source, mode, *_ = _workspace(position_reader=reader, move_submitter=reader)
	mode_holder["mode"] = mode
	workspace.set_position_source(
		WorkspaceSourceBinding(
			reader,
			move_submitter=reader,
			default_mode_intent=InteractionMode.PLAY,
			play_ready=True,
		)
	)
	old_position = reader.current_position
	workspace.dispatch(BoardCommand("mode_view"))
	with pytest.raises(ValueError, match="Play mode"):
		workspace.submit_real_move("e2e4")
	workspace.dispatch(BoardCommand("mode_play"))
	game.request_move("e2e4", game.snapshot.position_revision, actor="human")
	with pytest.raises(ValueError, match="Position changed"):
		workspace.submit_real_move("d7d5", expected_position=old_position)

	assert game.snapshot.move_uci == ("e2e4",)
	reader.close()
	game.close()


@pytest.mark.parametrize(
	("reason", "expected"),
	[
		(PolicyReasonCode.ACCOUNT_ACTIVE_COMPETITIVE_GAME, "accountActiveCompetitiveGame"),
		(PolicyReasonCode.ACCOUNT_ACTIVITY_UNKNOWN, "accountActivityUnknown"),
	],
)
def test_availability_refreshes_account_policy_and_revision_without_mutating_workspace(reason, expected) -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import WorkspaceOperation

	state = {"revision": 3, "allowed": True, "reason": reason}
	reader = PGNReviewPositionSource(PGNReview.from_text('[Event "Policy"]\n\n1. e4 e5 *\n'))
	workspace, *_ = _workspace(
		can_analyze=lambda: state["allowed"],
		can_use_engine=lambda: state["allowed"],
		analyze_denial=lambda: PolicyError("restricted", state["reason"]),
		engine_denial=lambda: PolicyError("restricted", state["reason"]),
		position_reader=reader,
		policy_revision=lambda: state["revision"],
	)
	workspace.set_position_source(
		WorkspaceSourceBinding(reader, default_mode_intent=reader.default_mode_intent)
	)
	initial_revision = workspace.snapshot().revision
	state.update(revision=4, allowed=False)

	availability = workspace.availability()

	assert availability.policy_revision == 4
	assert availability.denial_reason(WorkspaceOperation.ENGINE_ANALYSIS) == expected
	assert availability.denial_reason(WorkspaceOperation.HYPOTHETICAL_EDITING) == expected
	assert workspace.snapshot().revision == initial_revision


def test_positional_dsl_describes_displayed_board_without_engine_access():
	workspace, *_ = _workspace()
	result = workspace.dispatch(parse_board_command("VALUE E2"))
	assert result.accepted
	assert "White pawn on e2" in result.message
	assert "2 legal moves" in result.message
	denied, *_ = _workspace(can_use_engine=lambda: False)
	for cmd in (
		"threats e2",
		"control e4",
		"access e4",
		"uncontrolled",
		"uncontrolled white",
		"uncontrolled black",
		"files",
		"file e",
		"diagonal d4",
		"rank 4",
		"whatif Nf3",
		"files details",
	):
		result = denied.dispatch(parse_board_command(cmd))
		assert result.accepted, cmd
	with pytest.raises(PermissionError):
		denied.analysis_modes.require_engine_access()


def test_workspace_inspection_viewer_requires_explicit_details():
	workspace, *_ = _workspace()
	large = workspace.dispatch(parse_board_command("uncontrolled white"))
	assert large.accepted
	assert large.report is None
	assert "42 squares" in (large.message or "")
	assert "Rank 8" in (large.message or "")

	detailed = workspace.dispatch(parse_board_command("uncontrolled white details"))
	assert detailed.report is not None
	assert "42 squares" in detailed.report.contents
	assert "Rank 8" in detailed.report.contents
	assert workspace.dispatch(parse_board_command("uncontrolled white full")).report == detailed.report

	small_fen = "4k3/8/2Q5/8/4Q3/3Q4/R6R/4K3 w - - 0 1"
	small_ws, *_ = _workspace(source_fen=small_fen)
	small = small_ws.dispatch(parse_board_command("uncontrolled"))
	assert small.accepted
	assert small.report is None

	summary_only = workspace.dispatch(parse_board_command("files"))
	assert summary_only.accepted
	assert summary_only.report is None
	assert "Closed:" in (summary_only.message or "")

	direct_details = workspace.dispatch(parse_board_command("rank 4 details"))
	assert direct_details.accepted
	assert direct_details.report is not None
	assert direct_details.report.title == "Rank 4"
	assert "- e4: empty" in direct_details.report.contents


def test_inspection_registry_allows_extension_without_new_command_kind():
	from globalPlugins.accessibleLichess.accessible_lichess.application.command_reference import (
		help_entry,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.application.commands import CommandKind
	from globalPlugins.accessibleLichess.accessible_lichess.application.inspection_spec import (
		INSPECTION_SPECS,
		InspectionArgKind,
		InspectionResult,
		InspectionSpec,
		register_inspection_spec,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.command_help import (
		format_command_help,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.inspection import (
		INSPECTION_FORMATTERS,
		register_inspection_formatter,
	)

	spec = InspectionSpec("centercheck", InspectionArgKind.NONE, ("centercheck",), "Use centercheck.")
	try:
		register_inspection_spec(spec)
		register_inspection_formatter(
			"centercheck",
			lambda facts, _q: InspectionResult(summary=f"Turn: {'white' if facts.turn else 'black'}."),
		)

		command = parse_board_command("centercheck")
		assert command.kind is CommandKind.INSPECT
		assert help_entry("centercheck") is not None
		assert "centercheck" in format_command_help("inspection")

		workspace, *_ = _workspace()
		result = workspace.dispatch(command)
		assert result.accepted
		assert result.message == "Turn: white."

		denied, *_ = _workspace(can_use_engine=lambda: False)
		assert denied.dispatch(command).accepted
	finally:
		INSPECTION_SPECS.pop("centercheck", None)
		INSPECTION_FORMATTERS.pop("centercheck", None)


def test_inspection_uses_viewed_history_or_branch_rather_than_live_source():
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorHistory

	after_e4_fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
	after_e5_fen = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 1"
	cursor = SpectatorCursor("abcd1234")
	cursor.update_live(
		SpectatorSnapshot(
			"abcd1234", after_e5_fen, _START_FEN, 2, "started", "e7e5", False,
			SpectatorPlayer(), SpectatorPlayer(), "standard", None, False, None, None, 2,
		)
	)
	assert cursor.load_history(
		SpectatorHistory((_START_FEN, after_e4_fen, after_e5_fen), ("e2e4", "e7e5"), None),
		expected_fen=after_e5_fen,
	)
	source = SpectatorPositionSource(cursor, source_id="session-1")
	workspace, *_ = _workspace(position_reader=source, history_navigator=source)
	try:
		assert workspace.dispatch(BoardCommand("previous_move")).accepted
		viewed = workspace.dispatch(parse_board_command("value e4"))
		assert viewed.accepted
		assert "White pawn on e4" in (viewed.message or "")
		live_only = workspace.dispatch(parse_board_command("value e5"))
		assert not live_only.accepted
		assert "No piece on e5" in (live_only.message or "")

		assert workspace.dispatch(BoardCommand("mode_analyze")).accepted
		assert workspace.dispatch(BoardCommand("move", "d5")).accepted
		branch_view = workspace.dispatch(parse_board_command("value d5"))
		assert branch_view.accepted
		assert "Black pawn on d5" in (branch_view.message or "")
	finally:
		source.close()


@pytest.mark.parametrize("spectator_mode", [False, True])
def test_default_line_selection_and_return_leave_the_source_unchanged(spectator_mode):
	returns = []
	workspace, source, *_ = _workspace(leave_line_preview=lambda: returns.append(True) or True)
	line = type("Line", (), {"rank_path": (2,), "san_moves": ("d4",), "uci_moves": ("d2d4",)})()
	workspace.analysis_modes.set_exploration_lines((line,), root_fen=source.fen, position_id=source.cursor_id)
	first_position = workspace.snapshot().source_position
	assert workspace.dispatch(parse_board_command("selectline")).message == "line 2: d4"
	for gesture in (KeyGesture("PAGEDOWN", control=True), KeyGesture("ESCAPE")):
		action = map_board_gesture(
			gesture, board_focused=True, command_focused=False,
			spectator_mode=spectator_mode, line_preview_open=True,
		)
		assert action is not None and action.workspace_command is not None
		assert workspace.dispatch(action.workspace_command).accepted
	assert returns == [True]
	assert workspace.snapshot().source_position == first_position
	assert workspace.dispatch(parse_board_command("selectline")).accepted
	assert workspace.analysis_modes.line_cursor == 0



def test_documented_rank_commands_through_workspace_with_real_uci():
	path = os.environ.get("CHESSBEACON_UCI_ENGINE")
	if not path:
		pytest.skip("Set CHESSBEACON_UCI_ENGINE to a Stockfish executable")
	options = EngineOptions(path=path, node_limit=100_000, threads=1, hash_mb=32)
	engine = EngineService(authorize=lambda: None)
	exploration = EngineExplorationService(engine)
	results = Queue()

	def start_exploration(name, request):
		kwargs = {
			"authorize": lambda: True, "is_current": lambda identity: identity == source.cursor_id,
			"callback": results.put,
		}
		if name == "analysis_lines":
			exploration.explore_lines(source.fen, source.cursor_id, request.line_count, request.plies, options, **kwargs)
		else:
			exploration.explore_line(source.fen, source.cursor_id, request.rank_path, request.plies, options, **kwargs)
		return True

	workspace, source, *_ = _workspace(start_exploration=start_exploration)
	original = workspace.snapshot().source_position
	try:
		for command, ranks, plies in (
			("line 1(4)", ((1,),), 8),
			("line 2(4)", ((2,),), 8),
			("line 2>1(4)", ((2, 1),), 8),
			("line 2>1>2(6)", ((2, 1, 2),), 12),
			("lines 4(8)", ((1,), (2,), (3,), (4,)), 16),
			("line 1(4m)", ((1,),), 8),
			("nextline 2>1(4)", ((2, 1),), 8),
		):
			assert execute_board_command(command, workspace.dispatch).accepted
			result = results.get(timeout=20)
			assert result.complete and result.error is None, result
			assert result.requested_plies == plies
			assert tuple(line.rank_path for line in result.lines) == ranks
			for line in result.lines:
				board = BoardState(source.fen).board
				for move in line.uci_moves:
					board.push_uci(move)
				assert board.fen() == line.final_fen
				assert len(line.uci_moves) == plies or board.is_game_over()
				assert tuple(step.variation.rank for step in line.decisions[:len(line.rank_path)]) == line.rank_path
			workspace.analysis_modes.set_exploration_lines(result, root_fen=source.fen)
			assert execute_board_command(f"selectline {ranks[0][0]}", workspace.dispatch).accepted
			assert execute_board_command("next line", workspace.dispatch).accepted
			assert workspace.snapshot().source_position == original
	finally:
		exploration.close()
		engine.shutdown()


def test_analysis_root_at_root_is_noop_without_cancelling_engine() -> None:
	workspace, _source, _mode, _views, _shown, _updates, stops, *_ = _workspace()
	assert workspace.dispatch(BoardCommand("mode_analyze")).accepted
	stops.clear()
	result = workspace.dispatch(BoardCommand("analysis_root"))
	assert result.accepted
	assert stops == []


def test_return_live_when_already_following_and_displaying_live_is_noop() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.update_live(SpectatorSnapshot(
		"abcd1234", _START_FEN, _START_FEN, 0, "started", None, None, SpectatorPlayer(), SpectatorPlayer(),
		"standard", None, False, None, None, 1,
	))
	source = SpectatorPositionSource(cursor, source_id="session-1")
	changes = []
	workspace, *_ = _workspace(
		position_reader=source, history_navigator=source,
		on_source_position_changed=lambda *args: changes.append(args),
	)
	try:
		result = workspace.dispatch(BoardCommand("return_live"))
		assert result.accepted
		assert changes == []
	finally:
		source.close()


def test_return_live_while_following_clears_engine_line_overlay() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.update_live(SpectatorSnapshot(
		"abcd1234", _START_FEN, _START_FEN, 0, "started", None, None, SpectatorPlayer(), SpectatorPlayer(),
		"standard", None, False, None, None, 1,
	))
	source = SpectatorPositionSource(cursor, source_id="session-1")
	changes = []
	workspace, *_ = _workspace(
		position_reader=source, history_navigator=source,
		on_source_position_changed=lambda *args: changes.append(args),
	)
	try:
		from types import SimpleNamespace

		workspace.analysis_modes.set_exploration_lines(
			(SimpleNamespace(rank_path=(1,), uci_moves=("e2e4", "e7e5"), san_moves=("e4", "e5"), final_fen=_START_FEN),),
			root_fen=_START_FEN,
			position_id=source.current_position.cursor_id,
		)
		assert execute_board_command("selectline", workspace.dispatch).accepted
		result = workspace.dispatch(BoardCommand("return_live"))
		assert result.accepted
		assert result.clear_input is True
		assert result.navigation_effect is not None
		assert result.navigation_effect.value == "changed"
		assert workspace.analysis_modes.engine_line_viewer is None
		assert len(changes) == 1
	finally:
		source.close()


def test_return_live_while_following_detects_pinned_source_vs_unchanged_noop() -> None:
	from dataclasses import replace

	from globalPlugins.accessibleLichess.accessible_lichess.application.commands import NavigationEffect

	cursor = SpectatorCursor("abcd1234")
	cursor.update_live(SpectatorSnapshot(
		"abcd1234", _START_FEN, _START_FEN, 0, "started", None, None, SpectatorPlayer(), SpectatorPlayer(),
		"standard", None, False, None, None, 1,
	))
	source = SpectatorPositionSource(cursor, source_id="session-1")
	changes = []
	pinned_display = [True]
	after_e4_fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
	try:
		cursor.update_live(SpectatorSnapshot(
			"abcd1234", after_e4_fen, _START_FEN, 1, "started", "e2e4", False, SpectatorPlayer(), SpectatorPlayer(),
			"standard", None, False, None, None, 2,
		))
		workspace, *_ = _workspace(
			position_reader=source,
			history_navigator=source,
			on_source_position_changed=lambda *args: changes.append(args),
		)
		original_provider = workspace._snapshot_provider

		pinned_calls = [0]

		def _provider(revision: int):
			snap = original_provider(revision)
			if pinned_display[0]:
				pinned_calls[0] += 1
				if pinned_calls[0] <= 3:
					return replace(
						snap,
						display_position=replace(
							snap.display_position,
							kind=DisplayKind.SOURCE,
							position=PositionRef(snap.source_position.source_id, "pinned", _START_FEN),
						),
					)
			return snap

		workspace._snapshot_provider = _provider

		pinned_result = workspace.dispatch(BoardCommand("return_live"))
		assert pinned_result.accepted is True
		assert pinned_result.clear_input is True
		assert pinned_result.navigation_effect is NavigationEffect.CHANGED
		assert len(changes) == 1

		pinned_display[0] = False
		noop_result = workspace.dispatch(BoardCommand("return_live"))
		assert noop_result.accepted is True
		assert noop_result.clear_input is True
		assert noop_result.navigation_effect is NavigationEffect.UNCHANGED
		assert noop_result.message == "Following the latest live position."
		assert len(changes) == 1

		rejected_result = workspace.dispatch(BoardCommand("next_move"))
		assert rejected_result.accepted is False
		assert rejected_result.clear_input is False
		assert rejected_result.navigation_effect is NavigationEffect.REJECTED

		non_nav_result = workspace.dispatch(BoardCommand("help"))
		assert non_nav_result.navigation_effect is None
	finally:
		source.close()


def test_completed_pgn_analysis_prefetch_orders_next_before_previous():
	review = PGNReview.from_text('[Event "Prefetch"]\n\n1. e4 e5 2. Nf3 Nc6 *\n')
	source = PGNReviewPositionSource(review, source_id="pgn-prefetch")
	assert source.next_position()
	positions = source.analysis_prefetch_positions()
	assert [position_id for _board, position_id in positions] == [
		"pgn-prefetch:prefetch:2", "pgn-prefetch:prefetch:0",
	]
	assert [len(board.move_stack) for board, _position_id in positions] == [2, 0]

def test_source_preparation_failure_leaves_binding_mode_and_work_untouched() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview

	first = PGNReviewPositionSource(PGNReview.from_text('[Event "First"]\n\n1. e4 e5 *\n'), source_id="session-1")
	workspace, _source, mode, _views, _shown, _updates, stop_calls, *_ = _workspace(
		can_analyze=lambda: True,
		position_reader=first,
		history_navigator=first,
	)
	binding = WorkspaceSourceBinding(first, first, default_mode_intent=first.default_mode_intent)
	workspace.set_position_source(binding, on_position_changed=None)
	assert workspace.dispatch(BoardCommand("move", "e2e4")).accepted
	branch = workspace.analysis_modes.active_branch
	assert branch is not None
	stop_count = len(stop_calls)

	class _UnavailableReader:
		source_identity = SourceIdentity("session-1")
		default_mode_intent = InteractionMode.VIEW
		play_ready = False

		@property
		def current_position(self):
			raise ValueError("source unavailable")

	with pytest.raises(ValueError, match="source unavailable"):
		workspace.prepare_source(WorkspaceSourceBinding(_UnavailableReader()))

	assert workspace._position_reader is first
	assert workspace.current_source_binding() == binding
	assert workspace.analysis_modes.active_branch is branch
	assert mode.mode is InteractionMode.ANALYZE
	assert len(stop_calls) == stop_count
	first.close()


def test_prepare_source_is_side_effect_free_until_commit() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview

	source = PGNReviewPositionSource(PGNReview.from_text('[Event "Review"]\n\n1. e4 *\n'), source_id="session-1")
	workspace, _source, mode, *_ = _workspace(can_analyze=lambda: True)
	prepared = workspace.prepare_source(
		WorkspaceSourceBinding(source, source, default_mode_intent=source.default_mode_intent)
	)

	assert prepared.binding.reader is source
	assert workspace._position_reader is None
	assert workspace.history_state is None
	assert mode.mode is InteractionMode.VIEW

	workspace.commit_source(prepared)

	assert workspace._position_reader is source
	assert workspace.history_state is not None
	assert mode.mode is InteractionMode.ANALYZE
	assert workspace.snapshot().source_position == source.current_position
	source.close()


def test_source_commit_failure_preserves_the_previous_binding() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview

	calls = []

	def before_mode_change(mode) -> None:
		calls.append(mode)
		if len(calls) == 2:
			raise RuntimeError("mode hook failed")

	first = PGNReviewPositionSource(PGNReview.from_text('[Event "First"]\n\n1. e4 *\n'), source_id="session-1")
	second = PGNReviewPositionSource(PGNReview.from_text('[Event "Second"]\n\n1. d4 *\n'), source_id="session-1")
	workspace, _source, mode, _views, _shown, _updates, _stop_calls, *_ = _workspace(
		can_analyze=lambda: True,
		position_reader=first,
		history_navigator=first,
		before_mode_change=before_mode_change,
	)
	workspace.set_position_source(
		WorkspaceSourceBinding(first, first, default_mode_intent=first.default_mode_intent)
	)
	branch = workspace.analysis_modes.active_branch
	assert branch is not None

	with pytest.raises(RuntimeError, match="mode hook failed"):
		workspace.set_position_source(
			WorkspaceSourceBinding(second, second, default_mode_intent=second.default_mode_intent),
			on_position_changed=lambda *_args: None,
		)

	assert workspace._position_reader is first
	assert workspace.current_source_binding().reader is first
	assert workspace.analysis_modes.active_branch is branch
	assert mode.mode is InteractionMode.ANALYZE
	assert workspace.snapshot().source_position == first.current_position
	first.close()
	second.close()


def test_source_replacement_returns_the_previous_binding_and_retires_stale_callback() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview

	first = PGNReviewPositionSource(PGNReview.from_text('[Event "First"]\n\n1. e4 e5 *\n'), source_id="session-1")
	second = PGNReviewPositionSource(PGNReview.from_text('[Event "Second"]\n\n1. d4 d5 *\n'), source_id="session-1")
	workspace, _source, _mode, *_ = _workspace(
		can_analyze=lambda: True,
		position_reader=first,
		history_navigator=first,
	)
	first_callback = []
	second_callback = []

	previous = workspace.set_position_source(
		WorkspaceSourceBinding(first, first, default_mode_intent=first.default_mode_intent),
		on_position_changed=lambda command, position, following: first_callback.append(position),
	)
	assert previous is not None and previous.reader is first

	previous = workspace.set_position_source(
		WorkspaceSourceBinding(second, second, default_mode_intent=second.default_mode_intent),
		on_position_changed=lambda command, position, following: second_callback.append(position),
	)
	assert previous is not None and previous.reader is first
	assert workspace.current_source_binding().reader is second

	assert workspace.dispatch(BoardCommand("next_move")).accepted
	assert first_callback == []
	assert len(second_callback) == 1
	first.close()
	second.close()
