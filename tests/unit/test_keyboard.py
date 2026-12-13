import pytest
from globalPlugins.accessibleLichess.accessible_lichess.controller.keyboard import (
	KeyGesture,
	map_board_gesture,
)


@pytest.mark.parametrize(
	("gesture", "action", "argument"),
	[
		(KeyGesture("UP"), "move_focus", "up"),
		(KeyGesture("DOWN"), "move_focus", "down"),
		(KeyGesture("LEFT"), "move_focus", "left"),
		(KeyGesture("RIGHT"), "move_focus", "right"),
		(KeyGesture("SPACE"), "activate", None),
		(KeyGesture("ENTER"), "activate", None),
		(KeyGesture("ESCAPE"), "escape", None),
		(KeyGesture("F"), "flip", None),
		(KeyGesture("O"), "announce_square", None),
		(KeyGesture("O", shift=True), "inspect_square", None),
		(KeyGesture("C"), "announce_capture", None),
		(KeyGesture("L"), "announce_last_move", None),
		(KeyGesture("T"), "announce_clock", None),
		(KeyGesture("I"), "command_input", None),
		(KeyGesture("M"), "announce_legal_moves", None),
		(KeyGesture("M", shift=True), "announce_legal_captures", None),
		(KeyGesture("V"), "analysis_eval", None),
		(KeyGesture("G"), "analysis_best", None),
		(KeyGesture("G", shift=True), "analysis_play_best", None),
		(KeyGesture("A", shift=True), "previous_move", None),
		(KeyGesture("D", shift=True), "next_move", None),
		(KeyGesture("PAGEUP"), "previous_board_move", None),
		(KeyGesture("PAGEDOWN"), "next_board_move", None),
		(KeyGesture("3"), "navigate_rank", "3"),
		(KeyGesture("#", shift=True), "navigate_file", "3"),
		(KeyGesture("X"), "diagonal_ray", None),
		(KeyGesture("X", shift=True), "reverse_diagonal_ray", None),
		(KeyGesture("X", alt=True), "rank_file_ray", None),
		(KeyGesture("X", alt=True, shift=True), "reverse_ray", None),
		(KeyGesture("N"), "cycle_piece", "n"),
		(KeyGesture("N", shift=True), "cycle_piece_reverse", "n"),
		(KeyGesture("Z"), "toggle_engine_analysis", None),
		(KeyGesture("F", control=True), "announce_fen", None),
		(KeyGesture("O", control=True), "open_pgn", None),
	],
)
def test_each_documented_board_shortcut_maps_to_its_semantic_action(gesture, action, argument):
	actual = map_board_gesture(gesture, board_focused=True, command_focused=False)
	assert actual is not None
	assert (actual.name, actual.argument) == (action, argument)


def test_space_and_enter_share_one_activation_action() -> None:
	assert map_board_gesture(KeyGesture("SPACE"), board_focused=True, command_focused=False).name == "activate"
	assert map_board_gesture(KeyGesture("ENTER"), board_focused=True, command_focused=False).name == "activate"


def test_command_text_and_unknown_modified_keys_pass_through() -> None:
	assert map_board_gesture(KeyGesture("A"), board_focused=True, command_focused=True) is None
	assert map_board_gesture(KeyGesture("Q", control=True), board_focused=True, command_focused=False) is None
	assert map_board_gesture(KeyGesture("LEFT", alt=True), board_focused=True, command_focused=False) is None


def test_lichess_board_commands_and_supported_shortcuts_map_once() -> None:
	assert map_board_gesture(KeyGesture("F"), board_focused=True, command_focused=False).name == "flip"
	assert map_board_gesture(KeyGesture("O"), board_focused=True, command_focused=False).name == "announce_square"
	assert map_board_gesture(KeyGesture("A", shift=True), board_focused=True, command_focused=False).name == "previous_move"
	assert map_board_gesture(KeyGesture("PAGEUP"), board_focused=True, command_focused=False).name == "previous_board_move"
	assert map_board_gesture(KeyGesture("PAGEDOWN"), board_focused=True, command_focused=False).name == "next_board_move"
	assert map_board_gesture(KeyGesture("X", alt=True, shift=True), board_focused=True, command_focused=False).name == "reverse_ray"
	assert map_board_gesture(KeyGesture("!", shift=True), board_focused=True, command_focused=False).argument == "1"


def test_non_board_focus_is_not_intercepted() -> None:
	assert map_board_gesture(KeyGesture("SPACE"), board_focused=False, command_focused=False) is None
	assert map_board_gesture(KeyGesture("O", control=True), board_focused=False, command_focused=False) is None


def test_game_actions_do_not_bind_keys_while_command_input_has_focus() -> None:
	for gesture in (KeyGesture("N"), KeyGesture("R"), KeyGesture("U"), KeyGesture("SPACE"), KeyGesture("ENTER")):
		assert map_board_gesture(gesture, board_focused=True, command_focused=True) is None


def test_lichess_clock_analysis_and_variation_gestures_map_to_semantic_actions() -> None:
	assert map_board_gesture(KeyGesture("T"), board_focused=True, command_focused=False).name == "announce_clock"
	assert map_board_gesture(KeyGesture("V"), board_focused=True, command_focused=False).name == "analysis_eval"
	assert map_board_gesture(KeyGesture("G"), board_focused=True, command_focused=False).name == "analysis_best"
	assert map_board_gesture(KeyGesture("G", shift=True), board_focused=True, command_focused=False).name == "analysis_play_best"
	assert map_board_gesture(KeyGesture("A", shift=True, alt=True), board_focused=True, command_focused=False).name == "analysis_prev_line"
	assert map_board_gesture(KeyGesture("D", shift=True, alt=True), board_focused=True, command_focused=False).name == "analysis_next_line"
	assert map_board_gesture(KeyGesture("V"), board_focused=False, command_focused=False) is None


def test_local_engine_toggle_uses_l_only_when_an_engine_control_has_focus() -> None:
	assert map_board_gesture(
		KeyGesture("L"), board_focused=False, command_focused=False, engine_controls_focused=True
	).name == "toggle_engine_analysis"
	assert map_board_gesture(
		KeyGesture("L"), board_focused=True, command_focused=False, engine_controls_focused=True
	).name == "announce_last_move"
	assert map_board_gesture(
		KeyGesture("L"), board_focused=False, command_focused=True, engine_controls_focused=True
	) is None
	assert map_board_gesture(
		KeyGesture("L"), board_focused=False, command_focused=False, engine_controls_focused=False
	) is None


def test_z_toggles_local_engine_without_stealing_command_text() -> None:
	assert map_board_gesture(KeyGesture("Z"), board_focused=True, command_focused=False).name == "toggle_engine_analysis"
	assert map_board_gesture(
		KeyGesture("Z"), board_focused=False, command_focused=False, engine_controls_focused=True
	).name == "toggle_engine_analysis"
	assert map_board_gesture(KeyGesture("Z"), board_focused=True, command_focused=True) is None
	assert map_board_gesture(KeyGesture("Z"), board_focused=False, command_focused=False) is None


def test_spectator_home_and_end_return_to_live_and_latest_pgn_positions() -> None:
	assert map_board_gesture(
		KeyGesture("HOME"), board_focused=True, command_focused=False, spectator_mode=True
	).name == "return_live"
	assert map_board_gesture(
		KeyGesture("END"), board_focused=True, command_focused=False, spectator_mode=True
	).name == "latest_position"
	assert map_board_gesture(
		KeyGesture("HOME"), board_focused=True, command_focused=True, spectator_mode=True
	) is None
	assert map_board_gesture(KeyGesture("HOME"), board_focused=True, command_focused=False) is None


def test_spectator_does_not_consume_ctrl_o_for_an_unavailable_pgn_picker() -> None:
	assert map_board_gesture(
		KeyGesture("O", control=True), board_focused=True, command_focused=False, spectator_mode=True
	) is None
	assert map_board_gesture(
		KeyGesture("F", control=True), board_focused=True, command_focused=False, spectator_mode=True
	).name == "announce_fen"


def test_line_shortcuts_only_intercept_the_board_and_escape_exits_preview_first():
	select = KeyGesture("2", alt=True)
	assert map_board_gesture(select, board_focused=True, command_focused=False).argument == "2"
	assert map_board_gesture(select, board_focused=False, command_focused=False) is None
	assert map_board_gesture(select, board_focused=False, command_focused=True) is None
	assert map_board_gesture(
		KeyGesture("8", alt=True), board_focused=True, command_focused=False
	).argument == "8"
	assert map_board_gesture(
		KeyGesture("9", alt=True), board_focused=True, command_focused=False
	) is None
	for spectator in (False, True):
		options = {"board_focused": True, "command_focused": False, "spectator_mode": spectator}
		assert map_board_gesture(KeyGesture("ESCAPE"), **options).name == "escape"
		assert map_board_gesture(
			KeyGesture("ESCAPE"), **options, line_preview_open=True,
		).name == "analysis_return_line"
		assert map_board_gesture(
			KeyGesture("ESCAPE"), **options, analysis_branch_active=True,
		).name == "analysis_back"
		assert map_board_gesture(
			KeyGesture("ESCAPE"), **options, line_preview_open=True, analysis_branch_active=True,
		).name == "analysis_return_line"
		assert map_board_gesture(
			KeyGesture("ESCAPE"), **options, line_preview_open=True,
			analysis_branch_active=True, selected_piece_active=True,
		).name == "cancel_selection"


def test_played_moves_and_engine_moves_have_distinct_shortcuts_in_review_and_spectating():
	for spectator in (False, True):
		options = {"board_focused": True, "command_focused": False, "spectator_mode": spectator}
		for key, played, preview in (
			("PAGEUP", "previous_board_move", "analysis_prev_line"),
			("PAGEDOWN", "next_board_move", "analysis_next_line"),
		):
			assert map_board_gesture(KeyGesture(key), **options).name == played
			assert map_board_gesture(KeyGesture(key, control=True), **options).name == preview


@pytest.mark.parametrize("spectator_mode", [False, True])
@pytest.mark.parametrize(
	("gesture", "expected"),
	[(KeyGesture("4", shift=True), "d5"), (KeyGesture("$", shift=True), "d5"), (KeyGesture("4"), "e4")],
)
def test_rank_and_file_shortcuts_resolve_to_valid_squares(gesture, expected, spectator_mode):
	action = map_board_gesture(
		gesture, board_focused=True, command_focused=False, spectator_mode=spectator_mode,
	)
	assert action is not None
	assert action.rank_or_file_target("e5") == expected
