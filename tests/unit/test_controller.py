import pytest
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import AppMode, ChessController
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import (
	Capability,
	GameContext,
	PolicyError,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.offline import OfflineGameSession


def test_controller_moves_selected_square_and_clamps_at_board_edges() -> None:
	controller = ChessController()
	controller.select_square("a1")
	assert controller.move_selection(-1, 0) == "a1"
	assert controller.move_selection(0, 1) == "a2"


def test_controller_command_help_topics_follow_fair_play_capabilities() -> None:
	controller = ChessController()
	assert {"analysis", "branches", "moves"} <= controller.command_help_topics(move_available=True)

	controller.begin_online_game("online001")
	active_topics = controller.command_help_topics(move_available=False)
	assert not {"analysis", "exploration", "results", "branches", "moves"} & active_topics

	controller.finish_online_game("online001", "mate")
	completed_topics = controller.command_help_topics(move_available=False)
	assert {"analysis", "branches", "moves"} <= completed_topics
	controller.set_orientation(white_at_bottom=False)
	controller.select_square("h8")
	assert controller.move_selection(1, 0) == "g8"


def test_controller_lists_legal_moves_for_selected_piece() -> None:
	controller = ChessController()
	controller.select_square("e2")
	assert [move.san for move in controller.legal_moves()] == ["e3", "e4"]
	controller.select_square("e4")
	assert controller.legal_moves() == []


def test_controller_reads_position_rank_in_file_order() -> None:
	controller = ChessController()
	assert controller.read_rank(1) == ["a1: white rook", "b1: white knight", "c1: white bishop", "d1: white queen", "e1: white king", "f1: white bishop", "g1: white knight", "h1: white rook"]


def test_controller_lists_rank_and_file_in_display_order() -> None:
	controller = ChessController()
	assert controller.squares_on_rank(1) == ["a1", "b1", "c1", "d1", "e1", "f1", "g1", "h1"]
	assert controller.squares_on_file("a") == ["a8", "a7", "a6", "a5", "a4", "a3", "a2", "a1"]
	controller.set_orientation(white_at_bottom=False)
	assert controller.squares_on_rank(1) == ["h1", "g1", "f1", "e1", "d1", "c1", "b1", "a1"]
	assert controller.squares_on_file("a") == ["a1", "a2", "a3", "a4", "a5", "a6", "a7", "a8"]


def test_controller_scans_diagonal_and_orthogonal_rays_from_selected_square() -> None:
	controller = ChessController()
	controller.select_square("e4")
	assert controller.scan_ray(diagonal=True) == [
		["f5", "g6", "h7"],
		["f3", "g2", "h1"],
		["d3", "c2", "b1"],
		["d5", "c6", "b7", "a8"],
	]
	assert controller.scan_ray(diagonal=True, reverse=True)[0] == ["d5", "c6", "b7", "a8"]
	assert controller.scan_ray(diagonal=False) == [
		["e5", "e6", "e7", "e8"],
		["f4", "g4", "h4"],
		["e3", "e2", "e1"],
		["d4", "c4", "b4", "a4"],
	]


def test_controller_cycles_piece_squares_in_both_directions() -> None:
	controller = ChessController()
	controller.select_square("b1")
	assert controller.cycle_piece("n") == "g1"
	assert controller.cycle_piece("n") == "b8"
	assert controller.cycle_piece("n") == "g8"
	assert controller.cycle_piece("n", reverse=True) == "b8"
	controller.load_pgn('[SetUp "1"]\n[FEN "4k3/8/8/8/8/8/8/4K3 w - - 0 1"]\n\n*')
	controller.select_square("e4")
	assert controller.cycle_piece("q") is None


def test_controller_plays_moves_offline_and_rejects_them_in_pgn_review() -> None:
	controller = ChessController()
	assert controller.play_move("e2", "e4").san == "e4"
	assert controller.mode is AppMode.ANALYSIS
	assert controller.play_move("e7", "e5").san == "e5"

	controller.load_pgn('[Event "Test"]\n\n1. e4 e5 *')
	fen = controller.fen
	with pytest.raises(ValueError, match="PGN review"):
		controller.play_move("g1", "f3")
	assert controller.fen == fen


def test_controller_plays_typed_san_and_uci_moves_offline() -> None:
	controller = ChessController()
	assert controller.play_notation("e4").uci == "e2e4"
	assert controller.play_notation("e7e5").san == "e5"
	assert controller.selected_square == "e5"
	assert controller.mode is AppMode.ANALYSIS


def test_view_mode_rejects_moves_without_changing_source_position_or_game_context() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.controller.interaction_mode import InteractionMode

	controller = ChessController()
	fen = controller.fen
	context = controller.context
	controller.set_interaction_mode(
		InteractionMode.VIEW,
		can_analyze=lambda: True,
		can_play=lambda: True,
	)
	with pytest.raises(ValueError, match="View"):
		controller.play_notation("e4")
	assert controller.fen == fen
	assert controller.context is context


def test_analyze_mode_transition_fails_closed_for_active_competitive_context() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.controller.interaction_mode import InteractionMode

	controller = ChessController(GameContext.ACTIVE_COMPETITIVE_GAME)
	with pytest.raises(PolicyError, match="Analyze"):
		controller.set_interaction_mode(
			InteractionMode.ANALYZE,
			can_analyze=lambda: False,
			can_play=lambda: True,
		)


def test_account_game_registration_leaves_analysis_mode_for_read_only_view() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.controller.interaction_mode import InteractionMode

	controller = ChessController()
	controller.register_active_competitive_game("game-1")
	assert controller.interaction_mode is InteractionMode.VIEW
	with pytest.raises(PolicyError):
		controller.set_interaction_mode(
			InteractionMode.ANALYZE,
			can_analyze=lambda: True,
			can_play=lambda: True,
		)


def test_authoritative_account_reconciliation_leaves_review_in_read_only_view() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.controller.interaction_mode import InteractionMode

	controller = ChessController()
	controller.reconcile_active_competitive_games({"game-1"})
	assert controller.interaction_mode is InteractionMode.VIEW


def test_controller_rejects_invalid_or_pgn_typed_moves_without_mutation() -> None:
	controller = ChessController()
	fen = controller.fen
	with pytest.raises(ValueError, match="Invalid or illegal"):
		controller.play_notation("Qh9")
	assert controller.fen == fen


def test_navigation_cursor_is_independent_from_move_origin() -> None:
	controller = ChessController()
	assert controller.focused_square == "a1"
	assert controller.move_origin is None
	controller.select_move_origin("e2")
	controller.move_selection(1, 0)
	assert controller.focused_square == "f2"
	assert controller.move_origin == "e2"
	assert controller.legal_destinations == ("e3", "e4")


def test_invalid_destination_keeps_board_and_move_origin() -> None:
	controller = ChessController()
	controller.select_move_origin("e2")
	fen = controller.fen
	with pytest.raises(ValueError, match="illegal"):
		controller.play_selected_destination("e5")
	assert controller.fen == fen
	assert controller.move_origin == "e2"


def test_move_origin_can_be_replaced_or_cancelled() -> None:
	controller = ChessController()
	controller.select_move_origin("e2")
	controller.select_move_origin("d2")
	assert controller.move_origin == "d2"
	controller.cancel_move_selection()
	assert controller.move_origin is None


def test_promotion_destinations_are_listed_once() -> None:
	controller = ChessController()
	controller.load_pgn('[SetUp "1"]\n[FEN "4k3/P7/8/8/8/8/8/4K3 w - - 0 1"]\n\n*')
	assert controller.select_move_origin("a7") == ("a8",)
	assert controller.legal_destinations == ("a8",)


def test_play_selected_destination_moves_focus_and_clears_origin() -> None:
	controller = ChessController()
	controller.select_move_origin("e2")
	move = controller.play_selected_destination("e4")
	assert move.uci == "e2e4"
	assert controller.focused_square == "e4"
	assert controller.move_origin is None



	controller.load_pgn('[Event "Test"]\n\n1. e4 *')
	fen = controller.fen
	with pytest.raises(ValueError, match="PGN review"):
		controller.play_notation("e5")
	assert controller.fen == fen


def test_controller_loads_pgn_without_losing_old_state_on_error() -> None:
	controller = ChessController()
	controller.load_pgn('[Event "Test"]\n\n1. e4 *')
	fen = controller.fen
	with pytest.raises(ValueError):
		controller.load_pgn("not a game")
	assert controller.fen == fen
	assert controller.mode is AppMode.PGN_REVIEW


def test_controller_exposes_history_and_can_seek_to_a_ply() -> None:
	controller = ChessController()
	controller.load_pgn('[Event "Test"]\n\n1. e4 e5 2. Nf3 *')
	assert [move.san for move in controller.get_move_history()] == ["e4", "e5", "Nf3"]
	controller.navigate_move_history(2)
	assert controller.board.last_move.san == "e5"
	assert controller.navigate_move_history(0) == "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


def test_pgn_navigation_tracks_move_square_and_completed_review_context() -> None:
	controller = ChessController()
	controller.load_pgn('[Event "Test"]\n\n1. e4 e5 *')
	assert controller.context is GameContext.COMPLETED_GAME_REVIEW
	controller.next_move()
	assert controller.selected_square == "e4"
	controller.previous_move()
	assert controller.selected_square == "e2"


def test_controller_normalizes_serialized_competitive_context() -> None:
	controller = ChessController(context="activeCompetitiveGame")
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False
	with pytest.raises(PolicyError):
		controller.require_capability(Capability.ENGINE_RECOMMENDATIONS)


def test_board_items_include_all_squares_in_current_orientation() -> None:
	controller = ChessController()
	assert len(controller.board_items()) == 64
	assert controller.board_items()[0] == "a8: black rook"
	controller.set_orientation(white_at_bottom=False)
	assert controller.board_items()[0] == "h1: white rook"


def test_engine_position_snapshot_reads_fen_and_revision_as_one_locked_value() -> None:
	controller = ChessController()
	snapshot = getattr(controller, "engine_position_snapshot", None)
	assert callable(snapshot)
	fen, position_id = snapshot()
	assert position_id.endswith(fen)
	controller.play_move("e2", "e4")
	new_fen, new_position_id = snapshot()
	assert new_position_id.endswith(new_fen)
	assert new_position_id != position_id


def test_controller_context_blocks_engine_and_ai_capabilities_during_competition() -> None:
	for context in (GameContext.ACTIVE_COMPETITIVE_GAME, GameContext.CORRESPONDENCE_GAME):
		controller = ChessController(context=context)
		for capability in (
			Capability.ENGINE_RECOMMENDATIONS,
			Capability.AI_MOVE_SUGGESTIONS,
			Capability.EXTERNAL_EVALUATIONS,
		):
			assert controller.capability_allowed(capability) is False
			with pytest.raises(PolicyError):
				controller.require_capability(capability)


def test_online_game_context_cannot_be_downgraded_before_server_completion() -> None:
	controller = ChessController()
	controller.begin_online_game("game-1")
	with pytest.raises(PolicyError, match="active online game"):
		controller.set_context(GameContext.OFFLINE_ANALYSIS)
	with pytest.raises(ValueError, match="active online game"):
		controller.load_pgn('[Event "Study"]\n\n1. e4 *')
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False
	controller.finish_online_game("game-1", "mate")
	assert controller.context is GameContext.COMPLETED_GAME_REVIEW
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is True
	assert controller.mode is AppMode.ONLINE_GAME


def test_account_reconciliation_preserves_owned_game_until_terminal_snapshot() -> None:
	controller = ChessController()
	controller.begin_online_game("game-1")
	removed = controller.reconcile_active_competitive_games(())
	assert removed == ()
	assert controller.mode is AppMode.ONLINE_GAME
	assert controller.active_competitive_game_ids == frozenset({"game-1"})
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False
	controller.finish_online_game("game-1", "mate")
	assert controller.mode is AppMode.ONLINE_GAME
	assert controller.active_competitive_game_ids == frozenset()
	controller.reconcile_active_competitive_games(())
	assert controller.active_competitive_game_ids == frozenset()
	assert controller.mode is AppMode.ONLINE_GAME


def test_active_account_game_blocks_direct_pgn_and_offline_snapshot_mutations() -> None:
	controller = ChessController()
	controller.begin_online_game("game-1")
	review = PGNReview.from_text('[Event "Study"]\n\n1. e4 *')
	offline_snapshot = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE)).snapshot

	with pytest.raises(PolicyError, match="active"):
		controller.load_review(review)
	with pytest.raises(PolicyError, match="active"):
		controller.set_position_snapshot(offline_snapshot, context=GameContext.OFFLINE_ANALYSIS)

	assert controller.mode is AppMode.ONLINE_GAME
	assert controller.context is GameContext.ACTIVE_COMPETITIVE_GAME
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False


def test_engine_stays_disabled_until_every_account_game_is_server_terminal() -> None:
	controller = ChessController()
	controller.begin_online_game("game-1")
	controller.register_active_competitive_game("game-2")
	controller.finish_online_game("game-1", "mate")
	assert controller.context is GameContext.ACTIVE_COMPETITIVE_GAME
	assert controller.active_competitive_game_ids == frozenset({"game-2"})
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False
	with pytest.raises(PolicyError):
		controller.set_context(GameContext.OFFLINE_ANALYSIS)
	with pytest.raises(ValueError, match="active online game"):
		controller.load_pgn('[Event "Study"]\\n\\n1. e4 *')
	controller.finish_online_game("game-2", "mate")
	assert controller.context is GameContext.COMPLETED_GAME_REVIEW
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is True


@pytest.mark.parametrize(
	"context",
	[
		GameContext.OFFLINE_ANALYSIS,
		GameContext.ENGINE_ANALYSIS,
		GameContext.LOCAL_ENGINE_GAME,
		GameContext.COMPLETED_GAME_REVIEW,
		GameContext.TRAINING,
	],
)
def test_analysis_capabilities_are_allowed_outside_active_competition(context: GameContext) -> None:
	controller = ChessController(context=context)
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is True


def test_engine_analysis_is_denied_for_correspondence_game() -> None:
	controller = ChessController(context=GameContext.CORRESPONDENCE_GAME)
	assert controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS) is False


def test_controller_requires_explicit_promotion_piece() -> None:
	controller = ChessController()
	controller._board = BoardState("4k3/P7/8/8/8/8/8/4K3 w - - 0 1")
	with pytest.raises(ValueError, match="Invalid or illegal UCI move"):
		controller.play_move("a7", "a8")
	assert controller.board.describe_square("a7").piece == "white pawn"
	with pytest.raises(ValueError, match="Promotion must"):
		controller.play_move("a7", "a8", promotion="x")
	move = controller.play_move("a7", "a8", promotion="n")
	assert move.uci == "a7a8n"
	assert controller.board.describe_square("a8").piece == "white knight"
