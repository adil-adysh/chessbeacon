from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.application.sound_events import (
	FeedbackOrigin,
	NavigationDirection,
	SoundCue,
	SoundPreferences,
	offline_result_cue,
	online_result_cue,
	spectator_result_cue,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.presentation.sound_feedback import (
	MoveFeedbackContext,
	plan_boundary_sound,
	plan_move_sounds,
)


def move(fen: str, uci: str):
	return BoardState(fen).push_uci(uci)


def test_online_result_sounds_distinguish_abort_draw_and_player_outcome() -> None:
	assert online_result_cue("aborted", None, "white") is SoundCue.GAME_COMPLETED
	assert online_result_cue("noStart", None, "black") is SoundCue.GAME_COMPLETED
	assert online_result_cue("draw", None, "white") is SoundCue.DRAW
	assert online_result_cue("mate", "white", "white") is SoundCue.VICTORY
	assert online_result_cue("resign", "black", "white") is SoundCue.DEFEAT
	assert online_result_cue("unknownFinish", None, "white") is SoundCue.GAME_COMPLETED


def test_offline_result_sounds_distinguish_human_outcome_from_spectator_role() -> None:
	assert offline_result_cue("1-0", "white", "white") is SoundCue.VICTORY
	assert offline_result_cue("0-1", "black", "white") is SoundCue.DEFEAT
	assert offline_result_cue("1/2-1/2", None, "white") is SoundCue.DRAW
	assert offline_result_cue("1-0", "white", None) is SoundCue.GAME_COMPLETED
	assert offline_result_cue("unfinished", None, "white") is SoundCue.GAME_COMPLETED


def test_semantic_move_facts_select_capture_castling_promotion_check_and_move_cues() -> None:
	castle = move("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", "e1g1")
	promotion = move("8/P7/7k/8/8/8/8/4K3 w - - 0 1", "a7a8q")
	capture = move("4k3/8/8/8/8/8/4p3/4K3 w - - 0 1", "e1e2")
	ordinary = move(BoardState().fen, "e2e4")

	assert plan_move_sounds((castle,), MoveFeedbackContext(FeedbackOrigin.OFFLINE), SoundPreferences()) == (
		SoundCue.CASTLE,
	)
	assert plan_move_sounds((promotion,), MoveFeedbackContext(FeedbackOrigin.OFFLINE), SoundPreferences()) == (
		SoundCue.PROMOTION,
	)
	assert plan_move_sounds((capture,), MoveFeedbackContext(FeedbackOrigin.OFFLINE), SoundPreferences()) == (
		SoundCue.CAPTURE,
	)
	assert plan_move_sounds((ordinary,), MoveFeedbackContext(FeedbackOrigin.OFFLINE), SoundPreferences()) == (
		SoundCue.MOVE,
	)


def test_capture_takes_precedence_over_check_and_check_is_optional_by_pack_mapping() -> None:
	checking_capture = move("4k3/8/8/8/8/8/4p3/4R1K1 w - - 0 1", "e1e2")
	checking_move = move("4k3/8/8/8/8/8/8/R6K w - - 0 1", "a1e1")

	assert checking_capture.capture and checking_capture.check
	assert plan_move_sounds(
		(checking_capture,), MoveFeedbackContext(FeedbackOrigin.OFFLINE), SoundPreferences()
	) == (SoundCue.CAPTURE,)
	assert checking_move.check
	assert plan_move_sounds(
		(checking_move,), MoveFeedbackContext(FeedbackOrigin.OFFLINE), SoundPreferences()
	) == (SoundCue.CHECK,)


def test_unconfirmed_online_and_pinned_live_moves_are_silent() -> None:
	confirmed_move = move(BoardState().fen, "e2e4")
	assert plan_move_sounds(
		(confirmed_move,),
		MoveFeedbackContext(FeedbackOrigin.LIVE, confirmed=False),
		SoundPreferences(),
	) == ()
	assert plan_move_sounds(
		(confirmed_move,),
		MoveFeedbackContext(FeedbackOrigin.LIVE, pinned=True),
		SoundPreferences(),
	) == ()
	assert plan_move_sounds(
		(confirmed_move,),
		MoveFeedbackContext(FeedbackOrigin.CATCH_UP, pinned=True),
		SoundPreferences(),
	) == ()


def test_history_variation_and_hypothetical_sound_preferences_are_independent() -> None:
	confirmed_move = move(BoardState().fen, "e2e4")
	preferences = SoundPreferences(play_history=False, play_variations=True, play_hypothetical=False)

	assert plan_move_sounds(
		(confirmed_move,), MoveFeedbackContext(FeedbackOrigin.HISTORY), preferences
	) == ()
	assert plan_move_sounds(
		(confirmed_move,), MoveFeedbackContext(FeedbackOrigin.VARIATION), preferences
	) == (SoundCue.MOVE,)
	assert plan_move_sounds(
		(confirmed_move,), MoveFeedbackContext(FeedbackOrigin.HYPOTHETICAL), preferences
	) == ()


def test_reconnect_catch_up_plays_one_latest_move_cue_and_muted_settings_are_silent() -> None:
	board = BoardState()
	moves = []
	for uci in ("e2e4", "e7e5", "g1f3"):
		moves.append(board.push_uci(uci))
	assert len(plan_move_sounds(
		tuple(moves), MoveFeedbackContext(FeedbackOrigin.CATCH_UP), SoundPreferences()
	)) == 1
	assert plan_move_sounds(
		(moves[-1],),
		MoveFeedbackContext(FeedbackOrigin.OFFLINE),
		SoundPreferences(enabled=False),
	) == ()


def test_sound_preferences_validate_volume_and_theme() -> None:
	import pytest

	assert SoundPreferences().play_history is True
	with pytest.raises(ValueError):
		SoundPreferences(volume=1.1)
	with pytest.raises(ValueError):
		SoundPreferences(theme="")


def test_spectator_result_cue_distinguishes_draw_from_decisive_and_aborted() -> None:
	assert spectator_result_cue("draw", None) is SoundCue.DRAW
	assert spectator_result_cue("stalemate", None) is SoundCue.DRAW
	assert spectator_result_cue("outoftime", None) is SoundCue.DRAW
	assert spectator_result_cue("finished", None, result="1/2-1/2") is SoundCue.DRAW
	assert spectator_result_cue("mate", "white") is SoundCue.GAME_COMPLETED
	assert spectator_result_cue("finished", None, result="1-0") is SoundCue.GAME_COMPLETED
	assert spectator_result_cue("aborted", None) is SoundCue.GAME_COMPLETED


def test_backward_direction_maps_distinct_move_cues_with_same_precedence() -> None:
	castle = move("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", "e1g1")
	promotion = move("8/P7/7k/8/8/8/8/4K3 w - - 0 1", "a7a8q")
	checking_capture = move("4k3/8/8/8/8/8/4p3/4R1K1 w - - 0 1", "e1e2")
	checking_move = move("4k3/8/8/8/8/8/8/R6K w - - 0 1", "a1e1")
	ordinary = move(BoardState().fen, "e2e4")
	prefs = SoundPreferences(play_history=True)
	ctx = MoveFeedbackContext(FeedbackOrigin.HISTORY, direction=NavigationDirection.BACKWARD)

	assert plan_move_sounds((castle,), ctx, prefs) == (SoundCue.CASTLE_BACK,)
	assert plan_move_sounds((promotion,), ctx, prefs) == (SoundCue.PROMOTION_BACK,)
	assert plan_move_sounds((checking_capture,), ctx, prefs) == (SoundCue.CAPTURE_BACK,)
	assert plan_move_sounds((checking_move,), ctx, prefs) == (SoundCue.CHECK_BACK,)
	assert plan_move_sounds((ordinary,), ctx, prefs) == (SoundCue.MOVE_BACK,)


def test_boundary_sound_respects_master_and_origin_preferences() -> None:
	assert plan_boundary_sound(FeedbackOrigin.ALERT, SoundPreferences()) is SoundCue.BOUNDARY
	assert plan_boundary_sound(FeedbackOrigin.ALERT, SoundPreferences(enabled=False)) is None
	assert plan_boundary_sound(FeedbackOrigin.ALERT, SoundPreferences(volume=0.0)) is None
	assert plan_boundary_sound(FeedbackOrigin.HISTORY, SoundPreferences(play_history=False)) is None
	assert plan_boundary_sound(FeedbackOrigin.HISTORY, SoundPreferences(play_history=True)) is SoundCue.BOUNDARY
	assert plan_boundary_sound(FeedbackOrigin.HYPOTHETICAL, SoundPreferences(play_hypothetical=False)) is None
	assert plan_boundary_sound(FeedbackOrigin.VARIATION, SoundPreferences(play_variations=False)) is None
	assert plan_boundary_sound(FeedbackOrigin.VARIATION, SoundPreferences(play_variations=True)) is SoundCue.BOUNDARY
