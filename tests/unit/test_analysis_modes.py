from dataclasses import dataclass

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_modes import (
	AnalysisModeCoordinator,
	ViewSnapshot,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.engine_line_viewer import EngineLineViewer
from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
	InteractionMode,
	InteractionModeState,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisResult,
	AnalysisStatus,
	Variation,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import PolicyError
from globalPlugins.accessibleLichess.accessible_lichess.ui import analysis_modes as legacy_analysis_modes

_START_FEN = BoardState().fen
_AFTER_E4_FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"


@pytest.mark.parametrize(
	("intent", "play_ready", "can_analyze", "expected"),
	[
		(InteractionMode.PLAY, True, False, InteractionMode.PLAY),
		(InteractionMode.PLAY, False, True, InteractionMode.VIEW),
		(InteractionMode.ANALYZE, False, True, InteractionMode.ANALYZE),
		(InteractionMode.ANALYZE, False, False, InteractionMode.VIEW),
		(InteractionMode.VIEW, True, True, InteractionMode.VIEW),
	],
)
def test_source_mode_resolution_uses_intent_readiness_and_fresh_branch_permission(
	intent, play_ready, can_analyze, expected
):
	resolver = getattr(AnalysisModeCoordinator, "resolve_source_mode", None)
	assert callable(resolver)
	assert resolver(
		intent,
		play_ready=play_ready,
		can_analyze=can_analyze,
	) is expected


@dataclass
class FakeSource:
	fen: str
	position_id: str
	selected_square: str = "e4"
	white_at_bottom: bool = True


def _coordinator(
	source, can_analyze=lambda: True, can_use_engine=None, can_play=lambda: True, announce=None,
	analyze_denial=None, engine_denial=None,
):
	mode = InteractionModeState(InteractionMode.VIEW)
	views = []
	branches = []
	coordinator = AnalysisModeCoordinator(
		"session-1", mode,
		get_source_position=lambda: (source.fen, source.position_id),
		get_view_snapshot=lambda: ViewSnapshot(
			"session-1", source.position_id, source.fen, source.selected_square, source.white_at_bottom
		),
		restore_view=views.append,
		show_branch=branches.append,
		can_analyze=can_analyze,
		can_use_engine=can_use_engine,
		analyze_denial=analyze_denial,
		engine_denial=engine_denial,
		can_play=can_play,
		announce_mode=announce or (lambda _mode: None),
	)
	return coordinator, mode, views, branches


def test_pgn_view_analyze_view_restores_source_and_resumes_branch_cursor():
	source = FakeSource(_START_FEN, "pgn:0")
	coordinator, mode, views, displayed = _coordinator(source)
	branch = coordinator.branch_for("session-1", "pgn:0", source.fen)
	branch.push_notation("e4")
	coordinator.set_mode(InteractionMode.ANALYZE)
	assert mode.mode is InteractionMode.ANALYZE
	assert displayed[-1].current_fen == branch.current_fen
	coordinator.set_mode(InteractionMode.VIEW)
	assert views[-1].position_id == "pgn:0"
	coordinator.set_mode(InteractionMode.ANALYZE)
	assert coordinator.branch_for("session-1", "pgn:0", source.fen) is branch
	assert branch.current_node.san == "e4"


def test_continuing_preview_materializes_moves_into_the_owning_analysis_branch():
	source = FakeSource(_START_FEN, "pgn:preview")
	coordinator, mode, _views, displayed = _coordinator(source)
	coordinator.set_mode(InteractionMode.ANALYZE)
	branch = coordinator.active_branch
	assert branch is not None
	base_id = branch.current_node_id
	line = Variation(1, 25, None, ("e2e4", "e7e5"), ("e4", "e5"), 10)
	viewer = EngineLineViewer(_START_FEN, (line,), source.position_id)
	coordinator.set_engine_line_viewer(viewer, origin_branch=branch, base_node_id=base_id)
	coordinator.select_line(1)
	coordinator.next_line_move()

	continued = coordinator.continue_preview(viewer)

	assert mode.mode is InteractionMode.ANALYZE
	assert continued is branch
	assert branch.current_node.san == "e4"
	assert branch.current_fen == _AFTER_E4_FEN
	assert coordinator.engine_line_viewer is None
	assert displayed[-1] is branch


@pytest.mark.parametrize("position_id", ["pgn:12", "spectator:ply-12"])
def test_view_restoration_retains_captured_cursor_focus_and_orientation(position_id: str) -> None:
	source = FakeSource(_START_FEN, position_id, selected_square="b2", white_at_bottom=False)
	coordinator, _mode, views, _displayed = _coordinator(source)

	coordinator.set_mode(InteractionMode.ANALYZE)
	source.fen = _AFTER_E4_FEN
	source.position_id = "changed-cursor"
	source.selected_square = "g7"
	source.white_at_bottom = True
	coordinator.set_mode(InteractionMode.VIEW)

	assert views[-1] == ViewSnapshot(
		"session-1", position_id, _START_FEN, "b2", False
	)


def test_entering_analysis_from_pv_starts_at_underlying_source_fen():
	source = FakeSource(_START_FEN, "spectator:ply-12")
	coordinator, _mode, _views, displayed = _coordinator(source)
	coordinator.set_mode(InteractionMode.ANALYZE)
	assert displayed[-1].root_fen == _START_FEN


def test_disallowed_analyze_does_not_leave_view_mode():
	coordinator, mode, _views, _displayed = _coordinator(FakeSource(_START_FEN, "online:live"), can_analyze=lambda: False)
	with pytest.raises(PolicyError):
		coordinator.set_mode(InteractionMode.ANALYZE)
	assert mode.mode is InteractionMode.VIEW


def test_analyze_denial_preserves_the_policy_reason() -> None:
	coordinator, _mode, _views, _displayed = _coordinator(
		FakeSource(_START_FEN, "spectator:live"),
		can_analyze=lambda: False,
		analyze_denial=lambda: PolicyError("Engine assistance is disabled while your account has an active competitive game."),
	)

	with pytest.raises(PolicyError, match="active competitive game"):
		coordinator.validate_mode(InteractionMode.ANALYZE)


def test_engine_denial_preserves_the_policy_reason() -> None:
	coordinator, _mode, _views, _displayed = _coordinator(
		FakeSource(_START_FEN, "spectator:live"),
		can_use_engine=lambda: False,
		engine_denial=lambda: PolicyError("Account activity is unknown."),
	)

	with pytest.raises(PolicyError, match="activity is unknown"):
		coordinator.require_engine_access()


def test_engine_result_invalidation_preserves_branches_but_clears_their_evaluations() -> None:
	source = FakeSource(_START_FEN, "spectator:live")
	coordinator, _mode, _views, _displayed = _coordinator(source)
	coordinator.set_mode(InteractionMode.ANALYZE)
	branch = coordinator.active_branch
	assert branch is not None
	coordinator.analysis_workspace.apply_move(branch, "e4")
	branch.push_notation("e5")
	line = type("Line", (), {
		"rank_path": (1,), "san_moves": ("Nf3",), "uci_moves": ("g1f3",)
	})()
	coordinator.set_exploration_lines((line,))
	coordinator.select_line(1)

	coordinator.clear_engine_results()

	assert coordinator.active_branch is branch
	assert tuple(node.san for node in branch.history) == (None, "e4", "e5")
	assert branch.current_node.evaluation is None
	assert coordinator.selected_line is None


def test_authorization_reconciliation_revokes_modes_and_results_but_preserves_branch_moves() -> None:
	authorization = {"analyze": True, "engine": True}
	source = FakeSource(_START_FEN, "practice:position")
	coordinator, mode, views, _displayed = _coordinator(
		source,
		can_analyze=lambda: authorization["analyze"],
		can_use_engine=lambda: authorization["engine"],
	)
	coordinator.set_mode(InteractionMode.ANALYZE)
	branch = coordinator.active_branch
	assert branch is not None
	root_result = AnalysisResult(
		branch.current_fen,
		"root-search",
		branch.position_id,
		10,
		100,
		1000,
		(Variation(1, 20, None, (), (), 10),),
		AnalysisStatus.COMPLETE,
	)
	coordinator.analysis_workspace.attach_evaluation(branch, root_result)
	coordinator.analysis_workspace.apply_move(branch, "e4")
	child_result = AnalysisResult(
		branch.current_fen,
		"child-search",
		branch.position_id,
		10,
		100,
		1000,
		(Variation(1, 12, None, (), (), 10),),
		AnalysisStatus.COMPLETE,
	)
	coordinator.analysis_workspace.attach_evaluation(branch, child_result)
	authorization.update(analyze=False, engine=False)

	state = coordinator.reconcile_authorizations()

	assert state.hypothetical_editing_allowed is False
	assert state.engine_recommendations_allowed is False
	assert state.mode is InteractionMode.VIEW
	assert mode.mode is InteractionMode.VIEW
	assert views
	assert tuple(node.san for node in branch.history) == (None, "e4")
	assert branch.root_node.evaluation is None
	assert branch.current_node.evaluation is None


def test_engine_revocation_keeps_hypothetical_editing_available() -> None:
	authorization = {"analyze": True, "engine": True}
	source = FakeSource(_START_FEN, "practice:position")
	coordinator, mode, _views, _displayed = _coordinator(
		source,
		can_analyze=lambda: authorization["analyze"],
		can_use_engine=lambda: authorization["engine"],
	)
	coordinator.set_mode(InteractionMode.ANALYZE)
	branch = coordinator.active_branch
	assert branch is not None
	coordinator.analysis_workspace.apply_move(branch, "e4")
	authorization["engine"] = False

	state = coordinator.reconcile_authorizations()

	assert state.hypothetical_editing_allowed is True
	assert state.engine_recommendations_allowed is False
	assert state.mode is InteractionMode.ANALYZE
	assert mode.mode is InteractionMode.ANALYZE
	assert coordinator.active_branch is branch
	assert branch.current_node.san == "e4"


def test_hypothetical_branch_can_be_edited_without_engine_access():
	coordinator, mode, _views, displayed = _coordinator(
		FakeSource(_START_FEN, "pgn:0"),
		can_analyze=lambda: True,
		can_use_engine=lambda: False,
	)

	coordinator.set_mode(InteractionMode.ANALYZE)
	branch = coordinator.active_branch
	assert branch is not None
	result = coordinator.analysis_workspace.apply_move(branch, "e4")

	assert result.san == "e4"
	assert displayed[-1] is branch
	assert mode.mode is InteractionMode.ANALYZE
	with pytest.raises(PolicyError):
		coordinator.require_engine_access()
	assert mode.mode is InteractionMode.ANALYZE
	assert coordinator.active_branch is branch


def test_reselecting_current_mode_announces_the_current_mode():
	spoken = []
	coordinator, _mode, _views, _displayed = _coordinator(
		FakeSource(_START_FEN, "pgn:0"), announce=spoken.append
	)

	coordinator.set_mode(InteractionMode.VIEW)

	assert spoken == [InteractionMode.VIEW]


def test_ui_analysis_mode_imports_are_compatibility_exports() -> None:
	assert legacy_analysis_modes.AnalysisModeCoordinator is AnalysisModeCoordinator
	assert legacy_analysis_modes.ViewSnapshot is ViewSnapshot


def test_reselecting_analyze_preserves_the_existing_branch_cursor() -> None:
	source = FakeSource(_START_FEN, "pgn:stable")
	coordinator, _mode, _views, _displayed = _coordinator(source)
	coordinator.set_mode(InteractionMode.ANALYZE)
	branch = coordinator.active_branch
	branch.push_notation("e4")

	coordinator.set_mode(InteractionMode.ANALYZE)

	assert coordinator.active_branch is branch
	assert branch.current_node.san == "e4"


def test_denied_play_leaves_view_mode_and_source_unchanged() -> None:
	source = FakeSource(_START_FEN, "pgn:readonly")
	coordinator, mode, views, displayed = _coordinator(source, can_play=lambda: False)

	with pytest.raises(PolicyError, match="Play"):
		coordinator.set_mode(InteractionMode.PLAY)

	assert mode.mode is InteractionMode.VIEW
	assert source.fen == _START_FEN
	assert source.position_id == "pgn:readonly"
	assert views == []
	assert displayed == []


def test_reselecting_analyze_rechecks_policy_after_it_is_revoked():
	allowed = True
	coordinator, mode, _views, _displayed = _coordinator(
		FakeSource(_START_FEN, "spectator:live"), can_analyze=lambda: allowed
	)
	coordinator.set_mode(InteractionMode.ANALYZE)
	allowed = False

	with pytest.raises(PolicyError):
		coordinator.set_mode(InteractionMode.ANALYZE)

	assert mode.mode is InteractionMode.VIEW


def test_play_is_policy_gated_and_restores_view_before_transition():
	source = FakeSource(_START_FEN, "online:latest")
	coordinator, mode, views, _displayed = _coordinator(source)
	coordinator.set_mode(InteractionMode.ANALYZE)
	coordinator.set_mode(InteractionMode.PLAY)
	assert mode.mode is InteractionMode.PLAY
	assert views[-1].fen == _START_FEN


def test_branch_isolated_by_source_position_and_live_updates_keep_old_branch():
	source = FakeSource(_START_FEN, "spectator:12")
	coordinator, _mode, _views, _displayed = _coordinator(source)
	first = coordinator.branch_for("session-1", source.position_id, source.fen)
	source.fen = _AFTER_E4_FEN
	source.position_id = "spectator:13"
	second = coordinator.branch_for("session-1", source.position_id, source.fen)
	assert first is not second
	assert first.root_fen == _START_FEN


def test_live_spectator_update_does_not_replace_an_open_analysis_branch():
	source = FakeSource(_START_FEN, "spectator:12")
	coordinator, _mode, _views, _displayed = _coordinator(source)
	coordinator.set_mode(InteractionMode.ANALYZE)
	branch = coordinator.active_branch
	branch.push_notation("e4")
	source.fen = _AFTER_E4_FEN
	source.position_id = "spectator:13"
	assert coordinator.active_branch is branch
	assert branch.current_node.san == "e4"
	assert branch.root_fen == _START_FEN


def test_engine_line_viewer_steps_without_mutating_branch_and_survives_mode_switch():
	source = FakeSource("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "pgn:root")
	coordinator, _mode, _views, _displayed = _coordinator(source)
	branch = coordinator.branch_for("session-1", source.position_id, source.fen)
	coordinator.set_mode(InteractionMode.ANALYZE)
	line = type("Line", (), {"rank_path": (2,), "san_moves": ("d4", "d5"), "uci_moves": ("d2d4", "d7d5")})()
	coordinator.set_exploration_lines((line,))
	coordinator.select_line(2)
	assert coordinator.next_line_move().san == "d4"
	assert branch.current_node.san is None
	coordinator.set_mode(InteractionMode.VIEW)
	coordinator.set_mode(InteractionMode.ANALYZE)
	assert coordinator.active_branch is branch
	assert coordinator.line_cursor == 1
	assert coordinator.next_line_move().san == "d5"
	assert coordinator.previous_line_move().san == "d5"
	assert branch.current_node.san is None


def test_selected_line_cannot_mutate_branch_after_policy_revocation():
	allowed = True
	coordinator, mode, views, _displayed = _coordinator(
		FakeSource(_START_FEN, "spectator:live"), can_analyze=lambda: allowed
	)
	coordinator.set_mode(InteractionMode.ANALYZE)
	branch = coordinator.active_branch
	line = type("Line", (), {"rank_path": (1,), "san_moves": ("e4",), "uci_moves": ("e2e4",)})()
	coordinator.set_exploration_lines((line,))
	coordinator.select_line(1)
	allowed = False

	with pytest.raises(PolicyError):
		coordinator.next_line_move()

	assert mode.mode is InteractionMode.VIEW
	assert branch.current_node.san is None
	assert views


def test_branch_change_can_clear_selected_engine_line_without_rewinding_cursor():
	source = FakeSource(_START_FEN, "pgn:root")
	coordinator, _mode, _views, _displayed = _coordinator(source)
	branch = coordinator.branch_for("session-1", source.position_id, source.fen)
	coordinator.set_mode(InteractionMode.ANALYZE)
	line = type("Line", (), {"rank_path": (1,), "san_moves": ("e4",), "uci_moves": ("e2e4",)})()
	coordinator.set_exploration_lines((line,))
	coordinator.select_line(1)
	assert coordinator.next_line_move().san == "e4"

	coordinator.clear_exploration_lines()

	assert coordinator.selected_line is None
	assert coordinator.next_line_move() is None
	assert branch.current_node.san is None


def test_source_navigation_to_new_position_clears_line_but_preserves_old_branch():
	source = FakeSource(_START_FEN, "pgn:0")
	coordinator, _mode, _views, _displayed = _coordinator(source)
	coordinator.set_mode(InteractionMode.ANALYZE)
	old_branch = coordinator.active_branch
	line = type("Line", (), {"rank_path": (1,), "san_moves": ("e4", "e5"), "uci_moves": ("e2e4", "e7e5")})()
	coordinator.set_exploration_lines((line,))
	coordinator.select_line(1)
	assert coordinator.next_line_move().san == "e4"

	coordinator.set_mode(InteractionMode.VIEW)
	source.fen = _AFTER_E4_FEN
	source.position_id = "pgn:1"
	coordinator.set_mode(InteractionMode.ANALYZE)

	assert coordinator.active_branch is not old_branch
	assert coordinator.active_branch.root_fen == _AFTER_E4_FEN
	assert coordinator.active_branch.current_node.san is None
	assert coordinator.selected_line is None
	assert coordinator.next_line_move() is None
	assert old_branch.current_node.san is None


def test_engine_line_preview_is_available_in_view_without_entering_analyze():
	source = FakeSource(_START_FEN, "pgn:root")
	coordinator, mode, _views, _displayed = _coordinator(source)
	line = type("Line", (), {"rank_path": (1,), "san_moves": ("e4",), "uci_moves": ("e2e4",)})()
	coordinator.set_exploration_lines((line,))

	assert coordinator.select_line(1) is line
	assert coordinator.next_line_move().san == "e4"
	assert coordinator.line_cursor == 1
	assert mode.mode is InteractionMode.VIEW
	assert coordinator.active_branch is None
	assert source.fen == _START_FEN
