import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.line_document import (
	LineHistory,
	MoveDocument,
	MoveEntry,
	branch_line_history,
	number_moves,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.branch import AnalysisBranch
from globalPlugins.accessibleLichess.accessible_lichess.presentation.line_document import (
	render_move_document_html,
	render_move_document_notation,
	render_move_document_text,
)
from globalPlugins.accessibleLichess.accessible_lichess.ui.line_document_view import (
	MOVE_DOCUMENT_ANNOUNCEMENT,
	present_move_document,
)


def _entries(section) -> tuple[tuple[int, str, str], ...]:
	return tuple((entry.fullmove, entry.color, entry.san) for entry in section.entries)


def test_number_moves_assigns_number_and_color_across_the_move_pair() -> None:
	assert number_moves(["e4", "e5", "Nf3"], fullmove=12) == (
		MoveEntry(12, "white", "e4"),
		MoveEntry(12, "black", "e5"),
		MoveEntry(13, "white", "Nf3"),
	)
	assert number_moves(["e5", "Nf3"], fullmove=12, side="black") == (
		MoveEntry(12, "black", "e5"),
		MoveEntry(13, "white", "Nf3"),
	)


def test_line_document_lists_previous_moves_and_the_line_under_two_headings() -> None:
	document = LineHistory(("e4", "e5", "Nf3"), 1, "white").followed_by(("Nc6", "Bb5"))

	sections = document.sections

	assert [section.heading for section in sections] == ["Previous moves", "Current line"]
	assert _entries(sections[0]) == (
		(1, "white", "e4"),
		(1, "black", "e5"),
		(2, "white", "Nf3"),
	)
	assert _entries(sections[1]) == ((2, "black", "Nc6"), (3, "white", "Bb5"))


def test_line_from_the_first_move_is_one_heading() -> None:
	document = MoveDocument((), ("e4", "e5"))

	assert len(document.sections) == 1
	assert document.sections[0].heading == "Current line"
	assert _entries(document.sections[0]) == ((1, "white", "e4"), (1, "black", "e5"))


def test_line_history_reads_the_full_board_stack_and_its_starting_numbering() -> None:
	board = chess.Board("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR b KQkq - 4 3")
	for move in ("e7e5", "g1f3"):
		board.push_uci(move)

	history = LineHistory.from_board(board)

	assert history.previous_moves == ("e5", "Nf3")
	assert history.first_fullmove == 3
	assert history.first_side == "black"
	assert _entries(history.followed_by(("Nc6",)).sections[1]) == ((4, "black", "Nc6"),)


def test_line_history_rejects_an_illegal_saved_move() -> None:
	with pytest.raises(ValueError):
		LineHistory.from_uci(chess.STARTING_FEN, ("e2e5",))


def test_branch_history_uses_the_branch_own_path() -> None:
	branch = AnalysisBranch("session", "position", chess.STARTING_FEN)
	branch.push_notation("e4")
	branch.push_notation("e5")

	history = branch_line_history(branch)

	assert history.previous_moves == ("e4", "e5")
	assert history.first_fullmove == 1


def test_html_rendering_uses_one_heading_per_section_and_names_the_color() -> None:
	document = LineHistory(("e4",), 1, "white").followed_by(("e5",))

	html = render_move_document_html(document)

	assert html == (
		"<h1>Previous moves</h1><ul><li>1. White pawn to e4</li></ul>"
		"<h2>Current line</h2><ul><li>1. Black pawn to e5</li></ul>"
	)
	assert "<h2>" not in render_move_document_html(MoveDocument((), ("e4",)))
	assert "&lt;" not in render_move_document_html(MoveDocument((), ("e4",)))


def test_the_accessible_list_does_not_depend_on_move_number_punctuation() -> None:
	document = LineHistory(("e4", "e5"), 1, "white").followed_by(("Nf3",))

	text = render_move_document_text(document)

	assert "..." not in text
	assert "White pawn to e4" in text
	assert "Black pawn to e5" in text
	assert "White knight to f3" in text


def test_plain_text_fallback_names_both_sections() -> None:
	text = render_move_document_text(LineHistory(("e4",), 1, "white").followed_by(("e5",)))

	assert text == "Previous moves\n1. White pawn to e4\n\nCurrent line\n1. Black pawn to e5"


def test_notation_rendering_keeps_standard_numbered_san() -> None:
	document = LineHistory(("e4",), 1, "white").followed_by(("e5",))

	assert render_move_document_notation(document) == "1. e4 1... e5"


def test_present_move_document_opens_the_view_and_announces_once() -> None:
	announced: list[str] = []
	delivered: list[tuple[str, str]] = []
	document = LineHistory(("e4",), 1, "white").followed_by(("e5",))

	shown = present_move_document(
		document,
		announced.append,
		deliver=lambda html, title: delivered.append((html, title)) or True,
	)

	assert shown is True
	assert announced == [MOVE_DOCUMENT_ANNOUNCEMENT]
	assert delivered[0][1] == "Move list"
	assert "<h1>" in delivered[0][0]


def test_present_move_document_falls_back_to_plain_speech() -> None:
	announced: list[str] = []

	shown = present_move_document(
		LineHistory(("e4",), 1, "white").followed_by(("e5",)),
		announced.append,
		deliver=lambda _html, _title: False,
	)

	assert shown is False
	assert announced == ["Previous moves\n1. White pawn to e4\n\nCurrent line\n1. Black pawn to e5"]
