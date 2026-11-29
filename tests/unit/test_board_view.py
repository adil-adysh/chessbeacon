from globalPlugins.accessibleLichess.accessible_lichess.presentation.board_view import BoardViewDriver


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
