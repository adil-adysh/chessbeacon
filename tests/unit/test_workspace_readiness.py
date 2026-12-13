"""Position readiness is independent of workspace lifecycle.

A workspace may be active before its first position exists. These regression
tests pin the contract that availability, commands and closure never require a
position that has not arrived, while a ready workspace still exposes a complete
snapshot.
"""

from __future__ import annotations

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
)
from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
	InteractionModeState,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import (
	DisplayPosition,
	PositionFailure,
	PositionReadiness,
	PositionRef,
	PositionUnavailable,
	ReadyPosition,
	SourceIdentity,
	WaitingForPosition,
	WorkspaceClosed,
	WorkspaceEventKind,
	WorkspaceOperation,
	WorkspaceSnapshot,
)

_START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


class _Readiness:
	def __init__(self, value: PositionReadiness) -> None:
		self.value = value

	def __call__(self) -> PositionReadiness:
		return self.value


def _make_workspace(readiness: _Readiness, snapshot_calls: list[int] | None = None):
	snapshot_calls = snapshot_calls if snapshot_calls is not None else []
	mode = InteractionModeState()
	position = PositionRef(SourceIdentity("session-1"), "cursor:0", _START_FEN)

	def snapshot_provider(revision: int) -> WorkspaceSnapshot:
		snapshot_calls.append(revision)
		return WorkspaceSnapshot(
			"workspace-1",
			revision,
			position,
			DisplayPosition(position, "e4", True),
			mode.mode,
		)

	coordinator = AnalysisModeCoordinator(
		"session-1",
		mode,
		get_source_position=lambda: (position.fen, position.cursor_id),
		get_view_snapshot=lambda: ViewSnapshot(
			"session-1", position.cursor_id, position.fen, "e4", True
		),
		restore_view=lambda _snapshot: None,
		show_branch=lambda _branch: None,
		can_analyze=lambda: False,
		can_use_engine=lambda: False,
		can_play=lambda: False,
		announce_mode=lambda _mode: None,
		get_source_session_id=lambda: "session-1",
	)
	workspace = BoardWorkspaceSession(
		"workspace-1",
		coordinator,
		snapshot_provider=snapshot_provider,
		before_mode_change=lambda _mode: None,
		before_branch_change=lambda: None,
		on_branch_position_changed=lambda _node: None,
		start_exploration=lambda _action, _request: True,
		request_branch_analysis=lambda _action, _rank: True,
		cycle_engine_variation=lambda _forward: True,
		stop_analysis=lambda: True,
		format_line_summary=str,
		format_inspection=lambda _fen, _query: "inspection",
		format_line_details=str,
		format_branch_choices=lambda _moves: "choices",
		fallback=lambda _command: CommandResult(False, False, "unsupported"),
		position_readiness=readiness,
	)
	return workspace, mode, snapshot_calls


def test_waiting_workspace_projects_availability_without_reading_a_position() -> None:
	workspace, _mode, snapshot_calls = _make_workspace(_Readiness(PositionReadiness.WAITING))

	availability = workspace.availability()

	assert availability.readiness is PositionReadiness.WAITING
	assert availability.position_available is False
	assert availability.source_position is None
	assert availability.enabled_operations == frozenset()
	for operation in WorkspaceOperation:
		assert availability.denial_reason(operation) == "waitingForPosition"
	assert snapshot_calls == []
	with pytest.raises(PositionUnavailable, match="waiting"):
		_ = availability.source_identity


def test_snapshot_and_state_are_explicit_while_waiting() -> None:
	workspace, _mode, snapshot_calls = _make_workspace(_Readiness(PositionReadiness.WAITING))

	with pytest.raises(PositionUnavailable) as raised:
		workspace.snapshot()
	assert raised.value.readiness is PositionReadiness.WAITING
	assert raised.value.workspace_id == "workspace-1"

	state = workspace.position_state()
	assert isinstance(state, WaitingForPosition)
	assert state.workspace_id == "workspace-1"
	assert state.readiness is PositionReadiness.WAITING
	assert snapshot_calls == []


def test_command_dispatch_while_waiting_is_rejected_safely() -> None:
	workspace, _mode, snapshot_calls = _make_workspace(_Readiness(PositionReadiness.WAITING))
	events = []
	workspace.subscribe(events.append)

	result = workspace.dispatch(BoardCommand("next_move"))

	assert result.accepted is False
	assert result.message == "Waiting for this activity's position."
	assert events == []
	assert snapshot_calls == []


def test_failed_position_projects_a_retryable_failure_and_no_chess_operations() -> None:
	workspace, _mode, snapshot_calls = _make_workspace(_Readiness(PositionReadiness.FAILED))

	availability = workspace.availability()
	state = workspace.position_state()

	assert availability.readiness is PositionReadiness.FAILED
	assert availability.denial_reason(WorkspaceOperation.ENGINE_ANALYSIS) == "positionUnavailable"
	assert isinstance(state, PositionFailure)
	assert state.retryable is True
	assert snapshot_calls == []


def test_workspace_becomes_ready_and_exposes_a_complete_snapshot() -> None:
	readiness = _Readiness(PositionReadiness.WAITING)
	workspace, mode, snapshot_calls = _make_workspace(readiness)

	assert workspace.availability().position_available is False

	readiness.value = PositionReadiness.READY

	snapshot = workspace.snapshot()
	state = workspace.position_state()
	availability = workspace.availability()

	assert isinstance(state, ReadyPosition)
	assert state.snapshot == snapshot
	assert snapshot.mode is mode.mode
	assert availability.readiness is PositionReadiness.READY
	assert availability.source_position == snapshot.source_position
	assert snapshot_calls


def test_closing_before_the_first_position_is_safe_and_idempotent() -> None:
	workspace, _mode, snapshot_calls = _make_workspace(_Readiness(PositionReadiness.WAITING))
	events = []
	workspace.subscribe(events.append)

	workspace.close()
	workspace.close()

	assert len(events) == 1
	closed = events[0]
	assert isinstance(closed, WorkspaceClosed)
	assert closed.kind is WorkspaceEventKind.CLOSED
	assert closed.workspace_id == "workspace-1"
	assert snapshot_calls == []


def test_a_failing_pre_close_hook_cannot_prevent_the_close_event() -> None:
	readiness = _Readiness(PositionReadiness.WAITING)
	workspace, _mode, _snapshot_calls = _make_workspace(readiness)
	events = []
	workspace.subscribe(events.append)

	def explode(_mode) -> None:
		raise RuntimeError("analysis shutdown failed")

	workspace._before_mode_change = explode

	workspace.close()

	assert [event.kind for event in events] == [WorkspaceEventKind.CLOSED]
	assert workspace.availability().readiness is PositionReadiness.WAITING


def test_ready_workspace_keeps_its_strong_snapshot_guarantee() -> None:
	workspace, mode, _snapshot_calls = _make_workspace(_Readiness(PositionReadiness.READY))

	snapshot = workspace.snapshot()

	assert snapshot.workspace_id == "workspace-1"
	assert snapshot.revision == 0
	assert snapshot.mode is mode.mode
	assert snapshot.source_position.fen == _START_FEN
	assert snapshot.display_position.position == snapshot.source_position
