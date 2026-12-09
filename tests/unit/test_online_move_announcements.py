from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.presentation import announcements


def test_online_move_announcement_planner_omits_own_moves() -> None:
	planned = announcements.plan_opponent_move_announcements(
		game_id="game-1",
		previous_fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		previous_moves=(),
		current_moves=("e2e4",),
		player_color="white",
	)

	assert planned == ()


def test_online_move_announcement_planner_describes_opponent_capture_from_move_facts() -> None:
	planned = announcements.plan_opponent_move_announcements(
		game_id="game-1",
		previous_fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		previous_moves=(),
		current_moves=("e2e4", "d7d5", "e4d5", "d8d5"),
		player_color="white",
	)

	assert [move.text for move in planned] == [
		"Black pawn from d7 to d5",
		"Black queen from d8 captures the white pawn on d5",
	]
	assert planned[-1].event_id == "online-move:game-1:ply:4:d8d5"


def test_online_move_announcement_planner_uses_ply_identity_for_repeated_uci() -> None:
	planned = announcements.plan_opponent_move_announcements(
		game_id="game-1",
		previous_fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		previous_moves=(),
		current_moves=("g1f3", "g8f6", "f3g1", "f6g8", "g1f3", "g8f6"),
		player_color="white",
	)

	assert [move.event_id for move in planned] == [
		"online-move:game-1:ply:2:g8f6",
		"online-move:game-1:ply:4:f6g8",
		"online-move:game-1:ply:6:g8f6",
	]


def test_online_move_announcement_planner_does_not_treat_history_correction_as_new_moves() -> None:
	planned = announcements.plan_opponent_move_announcements(
		game_id="game-1",
		previous_fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		previous_moves=("e2e4", "e7e5"),
		current_moves=("d2d4",),
		player_color="white",
	)

	assert planned == ()


def test_online_catch_up_summary_requires_multiple_moves_and_uses_plain_language() -> None:
	assert announcements.format_online_move_catch_up(3) == (
		"Your opponent made 3 moves while the game was catching up."
	)
	try:
		announcements.format_online_move_catch_up(1)
	except ValueError as error:
		assert "at least two" in str(error)
	else:
		raise AssertionError("A one-move update should use the ordinary move announcement")
