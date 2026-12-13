import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import InteractionMode
from globalPlugins.accessibleLichess.accessible_lichess.application.online_activity import (
	AccountActivityState,
	GameLifecycle,
	GameOrigin,
	MatchmakingState,
	OnlineActivitySnapshot,
	OnlineSurface,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.models import OnlineSessionState
from globalPlugins.accessibleLichess.accessible_lichess.presentation.online_activity import (
	project_online_activity,
)


def _state(**changes):
	values = {
		"account": AccountActivityState.READY,
		"authenticated": True,
		"current_activity": OnlineSurface.PLAY_ONLINE,
		"game": GameLifecycle.NONE,
		"selected_game_id": None,
		"current_game_id": None,
		"game_connection": None,
		"matchmaking": MatchmakingState.IDLE,
		"has_position_source": False,
		"historical_position": False,
		"interaction_mode": InteractionMode.PLAY,
		"player_color": "white",
		"turn": "white",
		"pending_move": None,
		"pending_action": None,
		"draw_offer_by": None,
		"challenge_repository_fresh": True,
		"active_games_fresh": True,
		"policy_allows_move": True,
	}
	values.update(changes)
	if values["has_position_source"] and "position_source_id" not in changes:
		values["position_source_id"] = "lichess:online:game-1"
	return OnlineActivitySnapshot(**values)


def test_signed_out_online_activity_exposes_only_account_entry():
	view = project_online_activity(_state(account=AccountActivityState.SIGNED_OUT, authenticated=False))
	assert view.phase == "idle"
	assert view.account_section_visible
	assert not view.lobby_section_visible
	assert not view.challenge_section_visible
	assert not view.board_visible
	assert view.fallback_focus == "connect_account"


def test_lobby_has_no_board_and_has_playing_opportunities():
	view = project_online_activity(_state(selected_game_id="selected-game"))
	assert view.title == "Play Online"
	assert view.lobby_section_visible and view.challenge_section_visible
	assert not view.board_visible
	assert not view.command_input_visible
	assert view.activity_visible
	assert view.selected_game_id == "selected-game"


def test_match_found_reports_automatic_board_connection_without_an_open_action():
	view = project_online_activity(_state(
		matchmaking=MatchmakingState.MATCH_FOUND,
	))
	assert view.status == "A game was found. Connecting to the game board."
	assert not hasattr(view, "open_found_game_visible")
	assert not view.board_visible


def test_connecting_game_keeps_synchronization_surface_visible_without_board():
	view = project_online_activity(_state(
		game=GameLifecycle.CONNECTING,
		current_game_id="game-1",
	))
	assert view.game_present
	assert view.games_panel_visible
	assert not view.board_visible
	assert not view.lobby_visible
	assert not view.account_panel_visible


def test_finalizing_before_first_position_exposes_retry_without_fabricating_a_board():
	view = project_online_activity(_state(
		game=GameLifecycle.FINALIZING,
		current_game_id="game-1",
		game_connection=OnlineSessionState.FINALIZING,
	))
	assert view.status.startswith("Final game synchronization is pending")
	assert view.retry_sync_visible
	assert not view.board_visible
	assert not view.result_actions_visible


def test_online_source_remains_available_while_review_activity_is_selected():
	view = project_online_activity(_state(
		current_activity=OnlineSurface.REVIEW_ANALYZE,
		game=GameLifecycle.COMPLETED,
		current_game_id="game-1",
		has_position_source=True,
		game_connection=OnlineSessionState.FINALIZING,
		game_result="Draw by agreement.",
	))
	assert not view.activity_visible
	assert view.board_visible
	assert not view.result_actions_visible
	assert view.position_source_id == "lichess:online:game-1"


def test_reconnecting_active_game_keeps_inspection_but_blocks_moves():
	view = project_online_activity(_state(
		game=GameLifecycle.ACTIVE,
		current_game_id="game-1",
		game_connection=OnlineSessionState.RECONNECTING,
		has_position_source=True,
		player_color="white",
		turn="white",
	))
	assert view.board_visible and view.board_inspection_enabled
	assert view.command_input_visible and view.history_navigation_visible
	assert not view.board_move_enabled
	assert not view.lobby_section_visible and not view.challenge_section_visible


def test_active_game_move_requires_live_play_turn_and_authorization():
	allowed = project_online_activity(_state(
		game=GameLifecycle.ACTIVE,
		current_game_id="game-1",
		game_connection=OnlineSessionState.PLAYING,
		has_position_source=True,
	))
	assert allowed.board_move_enabled
	for change in (
		{"historical_position": True},
		{"interaction_mode": InteractionMode.VIEW},
		{"turn": "black"},
		{"policy_allows_move": False},
		{"pending_action": "resign"},
	):
		assert not project_online_activity(_state(
			game=GameLifecycle.ACTIVE,
			current_game_id="game-1",
			game_connection=OnlineSessionState.PLAYING,
			has_position_source=True,
			**change,
		)).board_move_enabled


def test_completed_game_preserves_review_surface_and_authoritative_result():
	view = project_online_activity(_state(
		game=GameLifecycle.COMPLETED,
		current_game_id="game-1",
		game_connection=OnlineSessionState.FINALIZING,
		has_position_source=True,
		game_result="You won by checkmate.",
	))
	assert view.title == "Game Finished"
	assert view.current_game_id == "game-1"
	assert view.status == "You won by checkmate."
	assert view.board_visible and view.board_inspection_enabled
	assert view.result_actions_visible
	assert not view.save_pgn_visible
	assert not view.analysis_allowed
	assert not view.board_move_enabled
	assert not view.account_section_visible and not view.lobby_section_visible
	assert not view.retry_sync_visible


def test_completed_game_exposes_save_pgn_when_export_repository_is_available():
	view = project_online_activity(_state(
		game=GameLifecycle.COMPLETED,
		current_game_id="game-1",
		has_position_source=True,
		game_result="Game ended.",
		can_export_completed_game=True,
	))
	assert view.save_pgn_visible
	assert view.save_pgn_enabled
	pending = project_online_activity(_state(
		game=GameLifecycle.COMPLETED,
		current_game_id="game-1",
		has_position_source=True,
		game_result="Game ended.",
		can_export_completed_game=True,
		completed_export_pending=True,
	))
	assert pending.save_pgn_visible and not pending.save_pgn_enabled


def test_completed_game_projects_engine_authorization_from_source_policy():
	view = project_online_activity(_state(
		game=GameLifecycle.COMPLETED,
		current_game_id="game-1",
		has_position_source=True,
		game_result="Game ended.",
		policy_allows_analysis=True,
	))
	assert view.analysis_allowed


def test_post_game_actions_follow_their_own_availability_facts():
	view = project_online_activity(_state(
		game=GameLifecycle.COMPLETED,
		current_game_id="game-1",
		has_position_source=True,
		game_result="Game ended.",
		game_origin=GameOrigin.MATCHMAKING,
		review_available=True,
		rematch_available=True,
		find_another_available=True,
		follow_opponent_available=True,
		open_game_page_available=True,
	))
	assert view.game_origin is GameOrigin.MATCHMAKING
	assert view.review_visible
	assert view.rematch_visible
	assert view.find_another_visible
	assert view.follow_opponent_visible
	assert view.open_game_page_visible

	limited = project_online_activity(_state(
		game=GameLifecycle.COMPLETED,
		current_game_id="game-1",
		has_position_source=True,
		game_result="Game ended.",
	))
	assert limited.result_actions_visible
	assert not any((
		limited.review_visible,
		limited.rematch_visible,
		limited.find_another_visible,
		limited.follow_opponent_visible,
		limited.open_game_page_visible,
	))


def test_opponent_gone_status_waits_for_the_claim_countdown():
	waiting = project_online_activity(_state(
		game=GameLifecycle.ACTIVE,
		current_game_id="game-1",
		has_position_source=True,
		game_connection=OnlineSessionState.PLAYING,
		opponent_gone=True,
		claim_eligible=False,
	))
	assert "countdown ends" in waiting.status
	ready = project_online_activity(_state(
		game=GameLifecycle.ACTIVE,
		current_game_id="game-1",
		has_position_source=True,
		game_connection=OnlineSessionState.PLAYING,
		opponent_gone=True,
		claim_eligible=True,
	))
	assert "You can now claim victory or a draw." in ready.status


@pytest.mark.parametrize(
	("draw_offer_by", "player_color", "expected"),
	[
		("white", "white", "You offered a draw. Waiting for your opponent."),
		("black", "white", "Your opponent offered a draw. Accept or decline the offer."),
	],
)
def test_active_game_status_explains_the_current_draw_offer(draw_offer_by, player_color, expected):
	view = project_online_activity(_state(
		game=GameLifecycle.ACTIVE,
		current_game_id="game-1",
		game_connection=OnlineSessionState.PLAYING,
		has_position_source=True,
		draw_offer_by=draw_offer_by,
		player_color=player_color,
	))
	assert view.status == expected


def test_finalizing_game_exposes_final_sync_recovery():
	view = project_online_activity(_state(
		game=GameLifecycle.FINALIZING,
		current_game_id="game-1",
		game_connection=OnlineSessionState.FINALIZING,
		has_position_source=True,
	))
	assert view.retry_sync_visible
	assert view.retry_sync_enabled
	assert not view.result_actions_visible
	pending = project_online_activity(_state(
		game=GameLifecycle.FINALIZING,
		current_game_id="game-1",
		game_connection=OnlineSessionState.FINALIZING,
		has_position_source=True,
		final_sync_pending=True,
	))
	assert pending.retry_sync_visible and not pending.retry_sync_enabled


@pytest.mark.parametrize(
	"changes",
	[
		{"game": GameLifecycle.ACTIVE, "current_game_id": "game-1", "has_position_source": False},
		{"game": GameLifecycle.COMPLETED, "current_game_id": "game-1", "has_position_source": True},
		{"game": GameLifecycle.NONE, "game_connection": OnlineSessionState.PLAYING},
		{"position_source_id": "source-without-position"},
	],
)
def test_rejects_contradictory_or_incomplete_lifecycle_inputs(changes):
	with pytest.raises(ValueError):
		_state(**changes)
