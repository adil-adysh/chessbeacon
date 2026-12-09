from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import (
	DisplayKind,
	DisplayPosition,
	PositionRef,
	SourceIdentity,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.presentation.board_view import (
	BoardViewDriver,
	apply_display_projection,
)


def test_focus_only_moves_native_focus_and_skips_redundant_focus() -> None:
	calls = []
	focused = ["e4"]
	driver = BoardViewDriver(lambda: focused[0], lambda square: calls.append(("focus", square)))
	driver.focus_square("e4")
	assert calls == []
	driver.focus_square("f4")
	assert calls == [("focus", "f4")]


def test_square_updates_only_apply_the_supplied_names() -> None:
	calls = []
	driver = BoardViewDriver(lambda: "e4", lambda square: None, lambda square, name: calls.append((square, name)))
	driver.update_squares({"e2": "E2, empty", "e4": "E4, white pawn"})
	assert calls == [("e2", "E2, empty"), ("e4", "E4, white pawn")]


def test_summary_and_orientation_are_scoped_and_external_update_does_not_focus() -> None:
	calls = []
	driver = BoardViewDriver(
		lambda: "e4",
		lambda square: calls.append(("focus", square)),
		lambda square, name: calls.append(("name", square, name)),
		lambda summary: calls.append(("summary", summary)),
		lambda squares: calls.append(("order", tuple(squares))),
	)
	driver.update_summary("White to move.")
	driver.update_summary("White to move.")
	driver.reorder_squares(["a1", "b1"])
	driver.update_squares({"a1": "A1, white rook"})
	assert calls == [("summary", "White to move."), ("order", ("a1", "b1")), ("name", "a1", "A1, white rook")]


def test_apply_display_projection_updates_names_move_origin_and_optional_focus() -> None:
	calls = []
	board = BoardState()
	display = DisplayPosition(
		PositionRef(SourceIdentity("session"), "pos-1", board.fen),
		"e2",
		False,
		DisplayKind.SOURCE,
	)
	driver = BoardViewDriver(
		lambda: "a1",
		lambda square: calls.append(("focus", square)),
		lambda square, name: calls.append(("name", square, name)),
		reorder_controls=lambda squares: calls.append(("order", tuple(squares[:2]))),
	)
	apply_display_projection(
		driver,
		display,
		board=board,
		squares=("e2", "e4"),
		move_origin="e2",
		focus_board=False,
	)
	assert calls == [
		("name", "e2", "E2, white pawn, move origin"),
		("name", "e4", "E4, empty"),
	]
	calls.clear()
	apply_display_projection(driver, display, board=board, squares=("e2",), focus_board=True)
	assert calls == [("name", "e2", "E2, white pawn"), ("focus", "e2")]


def test_spectator_workspace_position_changed_focuses_only_on_return_live_from_square() -> None:
	from types import SimpleNamespace

	from accessible_lichess.controller.commands import BoardCommand
	from accessible_lichess.ui.spectator_dialogs import WatchGameDialog

	def make_fake(focused_square: str | None) -> tuple[SimpleNamespace, list[tuple]]:
		calls: list[tuple] = []
		fake = SimpleNamespace(
			_view_snapshot_override="stale",
			_leave_variation=lambda: calls.append(("leave_variation",)),
			analysis_source=SimpleNamespace(
				set_analysis_position=lambda *args: calls.append(("set_analysis", args))
			),
			_focused_button_coordinate=lambda: focused_square,
			_render_position=lambda *, focus_board=False: calls.append(("render", focus_board)),
			_announce=lambda msg: calls.append(("announce", msg)),
			_announce_view=lambda **kwargs: calls.append(("announce_view", kwargs)),
			_sound_feedback=None,
		)
		return fake, calls

	fake_square, calls = make_fake("e4")
	WatchGameDialog._on_workspace_source_position_changed(
		fake_square, BoardCommand("return_live"), None, False
	)
	assert ("render", True) in calls
	assert ("announce", "Returned to live position.") in calls
	assert fake_square._view_snapshot_override is None

	fake_input, calls = make_fake(None)
	WatchGameDialog._on_workspace_source_position_changed(
		fake_input, BoardCommand("return_live"), None, True
	)
	assert ("render", False) in calls
	assert ("announce", "Following the latest available position.") in calls

	fake_nav, calls = make_fake("e4")
	WatchGameDialog._on_workspace_source_position_changed(
		fake_nav, BoardCommand("previous_move"), None, False
	)
	assert ("render", False) in calls
	assert ("announce_view", {"navigation_backward": True}) in calls
