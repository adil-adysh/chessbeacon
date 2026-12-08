from dataclasses import FrozenInstanceError

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application import workspace as workspace_contracts
from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import InteractionMode
from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import (
	DisplayKind,
	DisplayPosition,
	PositionRef,
	SourceIdentity,
	WorkspaceEvent,
	WorkspaceEventKind,
	WorkspaceSnapshot,
	display_kind_for,
)

_START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
_AFTER_E4_FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"


def test_display_kind_prefers_preview_then_branch_then_source() -> None:
	assert display_kind_for(engine_preview=True, analysis_branch=True) is DisplayKind.ENGINE_PREVIEW
	assert display_kind_for(engine_preview=False, analysis_branch=True) is DisplayKind.ANALYSIS_BRANCH
	assert display_kind_for(engine_preview=False, analysis_branch=False) is DisplayKind.SOURCE


def _source_position() -> PositionRef:
	return PositionRef(SourceIdentity("pgn-session-1"), "pgn:0", _START_FEN, revision=3)


def test_workspace_snapshot_keeps_source_and_one_display_position_separate() -> None:
	source = _source_position()
	branch_position = PositionRef(source.source_id, "branch:node-1", _AFTER_E4_FEN, revision=3)
	display = DisplayPosition(branch_position, "e4", False, DisplayKind.ANALYSIS_BRANCH)

	snapshot = WorkspaceSnapshot("workspace-1", 7, source, display, InteractionMode.ANALYZE)

	assert snapshot.source_position == source
	assert snapshot.display_position == display
	assert snapshot.display_position.position.fen != snapshot.source_position.fen
	assert snapshot.mode is InteractionMode.ANALYZE
	with pytest.raises(FrozenInstanceError):
		snapshot.revision = 8


def test_source_display_and_engine_preview_positions_keep_source_identity() -> None:
	source = _source_position()
	preview = PositionRef(source.source_id, "pv:rank-2:ply-1", _AFTER_E4_FEN, revision=3)
	snapshot = WorkspaceSnapshot(
		"workspace-1", 4, source,
		DisplayPosition(preview, "f3", True, DisplayKind.ENGINE_PREVIEW),
		InteractionMode.VIEW,
	)

	assert snapshot.source_position.cursor_id == "pgn:0"
	assert snapshot.display_position.position.cursor_id == "pv:rank-2:ply-1"
	assert snapshot.display_position.kind is DisplayKind.ENGINE_PREVIEW


def test_workspace_event_exposes_the_snapshot_revision_and_optional_command_outcome() -> None:
	snapshot = WorkspaceSnapshot(
		"workspace-1", 8, _source_position(),
		DisplayPosition(_source_position(), "e4", True),
		InteractionMode.VIEW,
	)
	event = WorkspaceEvent(snapshot, WorkspaceEventKind.STATE_CHANGED)

	assert event.workspace_id == snapshot.workspace_id
	assert event.revision == snapshot.revision
	assert event.snapshot is snapshot
	assert event.command_result is None


@pytest.mark.parametrize(
	"factory",
	[
		lambda: SourceIdentity(" "),
		lambda: PositionRef(SourceIdentity("pgn"), "", _START_FEN),
		lambda: PositionRef(SourceIdentity("pgn"), "cursor", _START_FEN, revision=-1),
		lambda: DisplayPosition(_source_position(), "i9", True),
		lambda: WorkspaceSnapshot("workspace", -1, _source_position(), DisplayPosition(_source_position(), "e4", True), InteractionMode.VIEW),
	],
)
def test_workspace_contracts_reject_invalid_identity_revision_or_focus(factory) -> None:
	with pytest.raises(ValueError):
		factory()


def test_workspace_snapshot_rejects_a_display_from_another_source() -> None:
	other_source = PositionRef(SourceIdentity("spectator-session"), "live:4", _START_FEN)

	with pytest.raises(ValueError, match="same source"):
		WorkspaceSnapshot(
			"workspace-1", 1, _source_position(),
			DisplayPosition(other_source, "e4", True),
			InteractionMode.VIEW,
		)


def test_snapshot_revision_does_not_change_analysis_target_identity() -> None:
	first = PositionRef(SourceIdentity("online:game-1"), "online:game-1:live:2:path-a", _AFTER_E4_FEN, 3)
	newer = PositionRef(first.source_id, first.cursor_id, first.fen, 4)

	assert first != newer
	assert first.same_analysis_target(newer)


def test_analysis_target_identity_includes_source_and_history_location() -> None:
	position = PositionRef(SourceIdentity("online:game-1"), "online:game-1:ply:2:path-a", _AFTER_E4_FEN, 3)
	same_fen_other_game = PositionRef(SourceIdentity("online:game-2"), position.cursor_id, position.fen, 3)
	same_fen_other_history = PositionRef(position.source_id, "online:game-1:ply:4:path-b", position.fen, 3)

	assert not position.same_analysis_target(same_fen_other_game)
	assert not position.same_analysis_target(same_fen_other_history)


def test_workspace_source_binding_keeps_source_ports_and_intent_immutable() -> None:
	class Reader:
		pass

	class Navigator:
		pass

	class Submitter:
		pass

	reader = Reader()
	navigator = Navigator()
	submitter = Submitter()
	binding_type = getattr(workspace_contracts, "WorkspaceSourceBinding", None)
	assert binding_type is not None
	binding = binding_type(
		reader,
		navigator,
		submitter,
		default_mode_intent=InteractionMode.PLAY,
		play_ready=True,
	)

	assert binding.reader is reader
	assert binding.history_navigator is navigator
	assert binding.move_submitter is submitter
	assert binding.default_mode_intent is InteractionMode.PLAY
	assert binding.play_ready is True
	with pytest.raises(FrozenInstanceError):
		binding.play_ready = False


def test_workspace_source_binding_rejects_play_readiness_without_a_move_owner() -> None:
	with pytest.raises(ValueError, match="move submitter"):
		workspace_contracts.WorkspaceSourceBinding(
			object(), default_mode_intent=InteractionMode.PLAY, play_ready=True
		)

def test_workspace_availability_contract_is_immutable_and_records_stable_denials() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import (
		WorkspaceAvailability,
		WorkspaceOperation,
	)

	source = _source_position()
	availability = WorkspaceAvailability(
		workspace_id="workspace-1",
		source_position=source,
		policy_revision=4,
		mode=InteractionMode.VIEW,
		enabled_operations=frozenset({WorkspaceOperation.BOARD_NAVIGATION}),
		denial_reasons=((WorkspaceOperation.ENGINE_ANALYSIS, "accountActivityUnknown"),),
	)

	assert availability.source_identity == source.source_id
	assert availability.source_position_id == source.cursor_id
	assert availability.source_revision == source.revision
	assert availability.is_enabled(WorkspaceOperation.BOARD_NAVIGATION)
	assert availability.denial_reason(WorkspaceOperation.ENGINE_ANALYSIS) == "accountActivityUnknown"
	with pytest.raises(FrozenInstanceError):
		availability.policy_revision = 5
