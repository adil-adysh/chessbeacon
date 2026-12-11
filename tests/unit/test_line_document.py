import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.inspection_spec import InspectionReport
from globalPlugins.accessibleLichess.accessible_lichess.application.line_document import (
	LineHistory,
	MoveDocument,
	MoveEntry,
	branch_line_history,
	number_moves,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.text_document import ReadOnlyTextDocument
from globalPlugins.accessibleLichess.accessible_lichess.engine.branch import AnalysisBranch
from globalPlugins.accessibleLichess.accessible_lichess.presentation.line_document import (
	render_move_document_html,
	render_move_document_notation,
	render_move_document_text,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.move_speech import Verbosity
from globalPlugins.accessibleLichess.accessible_lichess.ui.line_document_view import (
	MOVE_DOCUMENT_ANNOUNCEMENT,
	present_inspection_report,
	present_move_document,
	present_text_document,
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
		"<h1>Previous moves</h1><ul><li>1. White pawn e4</li></ul>"
		"<h2>Current line</h2><ul><li>1. Black pawn e5</li></ul>"
	)
	assert "<h2>" not in render_move_document_html(MoveDocument((), ("e4",)))
	assert "&lt;" not in render_move_document_html(MoveDocument((), ("e4",)))


def test_the_accessible_list_does_not_depend_on_move_number_punctuation() -> None:
	document = LineHistory(("e4", "e5"), 1, "white").followed_by(("Nf3",))

	text = render_move_document_text(document)

	assert "..." not in text
	assert "White pawn e4" in text
	assert "Black pawn e5" in text
	assert "White knight f3" in text


def test_plain_text_fallback_names_both_sections() -> None:
	text = render_move_document_text(LineHistory(("e4",), 1, "white").followed_by(("e5",)))

	assert text == "Previous moves\n1. White pawn e4\n\nCurrent line\n1. Black pawn e5"


def test_notation_rendering_keeps_standard_numbered_san() -> None:
	document = LineHistory(("e4",), 1, "white").followed_by(("e5",))

	assert render_move_document_notation(document) == "1. e4 1... e5"


def test_game_history_without_an_engine_line_has_a_single_game_section() -> None:
	document = LineHistory(("Nf6", "Nf3"), 40, "black").followed_by(())
	assert render_move_document_text(document) == "Game moves\n40. Black knight f6\n41. White knight f3"
	assert render_move_document_notation(document) == "40... Nf6 41. Nf3"


def test_move_document_uses_shared_verbosity_and_only_uses_known_origins() -> None:
	root = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR b KQkq - 0 16"
	known = LineHistory.from_uci(root, ("g8f6",)).followed_by(())
	assert render_move_document_text(known, Verbosity.BEGINNER) == (
		"Game moves\n16. Black knight from g8 to f6"
	)
	assert render_move_document_text(known, Verbosity.INTERMEDIATE) == "Game moves\n16. Black knight f6"
	assert render_move_document_text(known, Verbosity.ADVANCED) == "Game moves\n16. Black Nf6"
	unknown = MoveDocument((), ("Nf6",), 16, "black")
	assert render_move_document_text(unknown, Verbosity.BEGINNER) == "Current line\n16. Black knight to f6"


def test_present_move_document_opens_the_view_and_announces_once() -> None:
	announced: list[str] = []
	delivered: list[tuple[str, str]] = []
	document = LineHistory(("e4",), 1, "white").followed_by(("e5",))

	shown = present_move_document(
		document,
		announced.append,
		deliver=lambda text, title: delivered.append((text, title)) or True,
	)

	assert shown is True
	assert announced == [MOVE_DOCUMENT_ANNOUNCEMENT]
	assert delivered[0][1] == "Move list"
	assert "Previous moves\n1. White pawn e4" in delivered[0][0]


def test_present_move_document_falls_back_to_plain_speech() -> None:
	announced: list[str] = []

	shown = present_move_document(
		LineHistory(("e4",), 1, "white").followed_by(("e5",)),
		announced.append,
		deliver=lambda _html, _title: False,
	)

	assert shown is False
	assert announced == ["Previous moves\n1. White pawn e4\n\nCurrent line\n1. Black pawn e5"]


def test_present_text_document_and_inspection_alias_share_viewer_and_fallback() -> None:
	announced: list[str] = []
	delivered: list[tuple[str, str]] = []
	doc = ReadOnlyTextDocument("Command help", "Topics:\n- moves: Moves")

	assert present_text_document(
		doc,
		announced.append,
		deliver=lambda text, title: delivered.append((text, title)) or True,
	) is True
	assert delivered == [("Topics:\n- moves: Moves", "Command help")]
	assert announced == ["Command help opened."]

	report = InspectionReport("Files overview", "File a (closed): a2 white pawn")
	assert present_inspection_report(
		report,
		announced.append,
		deliver=lambda text, title: delivered.append((text, title)) or True,
	) is True
	assert delivered[-1] == ("File a (closed): a2 white pawn", "Files overview")

	fallback_speech: list[str] = []
	assert present_text_document(
		doc,
		fallback_speech.append,
		deliver=lambda _text, _title: False,
	) is False
	assert fallback_speech == ["Topics:\n- moves: Moves"]


def test_show_read_only_document_handles_escape_and_restores_focus(monkeypatch) -> None:
	import sys
	import types

	from globalPlugins.accessibleLichess.accessible_lichess.ui.line_document_view import (
		show_read_only_document,
	)

	events: list[str] = []
	prior_control = types.SimpleNamespace(SetFocus=lambda: events.append("restore_focus"))

	class FakeDialog:
		def __init__(self, parent, *, title, size, style):
			self.title = title
			self.bindings = {}

		def SetEscapeId(self, item_id):
			events.append(f"escape_id:{item_id}")

		def Bind(self, event_type, handler):
			self.bindings[event_type] = handler

		def SetSizer(self, _sizer):
			pass

		def EndModal(self, code):
			events.append(f"end_modal:{code}")

		def ShowModal(self):
			events.append("show_modal")
			handler = self.bindings["CHAR_HOOK"]
			escape_event = types.SimpleNamespace(
				GetKeyCode=lambda: 27,
				ControlDown=lambda: False,
				AltDown=lambda: False,
				ShiftDown=lambda: False,
				Skip=lambda: events.append("skip"),
			)
			handler(escape_event)

		def Destroy(self):
			events.append("destroy")

	class FakeWidget:
		def __init__(self, *args, **kwargs):
			pass

		def SetName(self, _name):
			pass

		def SetInsertionPoint(self, _pos):
			pass

		def SetFocus(self):
			events.append("focus_body")

		def Bind(self, *_args):
			pass

	class FakeSizer:
		def __init__(self, _orient):
			pass

		def Add(self, *_args):
			pass

	fake_wx = types.SimpleNamespace(
		DEFAULT_DIALOG_STYLE=1,
		RESIZE_BORDER=2,
		VERTICAL=4,
		HORIZONTAL=8,
		TE_MULTILINE=16,
		TE_READONLY=32,
		EXPAND=64,
		ALL=128,
		RIGHT=256,
		ALIGN_RIGHT=512,
		ID_CANCEL=5101,
		EVT_BUTTON="BUTTON",
		EVT_CHAR_HOOK="CHAR_HOOK",
		WXK_ESCAPE=27,
		Window=types.SimpleNamespace(FindFocus=lambda: prior_control),
		Dialog=FakeDialog,
		BoxSizer=FakeSizer,
		TextCtrl=FakeWidget,
		Button=FakeWidget,
	)
	monkeypatch.setitem(sys.modules, "wx", fake_wx)

	show_read_only_document(None, "Uncontrolled squares", "42 squares uncontrolled by white.")

	assert events == [
		"escape_id:5101",
		"focus_body",
		"show_modal",
		"end_modal:5101",
		"destroy",
		"restore_focus",
	]


def test_show_read_only_document_uses_accessible_panel_richedit_and_copy_feedback(monkeypatch) -> None:
	import sys
	import types

	from globalPlugins.accessibleLichess.accessible_lichess.application.text_document import (
		ReadOnlyTextDocument,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui.line_document_view import (
		present_text_document,
	)

	events: list[object] = []
	copy_handlers: list[object] = []
	clipboard: list[str] = []
	spoken: list[str] = []
	created_styles: list[int] = []
	button_names: list[str] = []

	class FakePanel:
		def __init__(self, parent):
			events.append(("panel", parent.title))

		def SetSizer(self, _sizer):
			pass

	class FakeDialog:
		def __init__(self, parent, *, title, size, style):
			self.title = title
			self.bindings = {}

		def SetEscapeId(self, item_id):
			pass

		def Bind(self, event_type, handler):
			self.bindings[event_type] = handler

		def SetSizer(self, _sizer):
			pass

		def EndModal(self, _code):
			pass

		def ShowModal(self):
			if "INIT_DIALOG" in self.bindings:
				self.bindings["INIT_DIALOG"](None)
			for handler in copy_handlers:
				handler(None)

		def Destroy(self):
			events.append("destroy")

	class FakeWidget:
		def __init__(self, parent, *args, value="", style=0, label="", **_kwargs):
			if value:
				created_styles.append(style)
				events.append(("body_parent", type(parent).__name__))
			if not label and len(args) >= 2 and isinstance(args[1], str):
				label = args[1]
			self.label = label
			self.bindings = {}

		def SetName(self, name):
			if self.label:
				button_names.append(name)

		def SetInsertionPoint(self, pos):
			events.append(f"caret:{pos}")

		def ShowPosition(self, pos):
			events.append(f"scroll:{pos}")

		def SetFocus(self):
			events.append("focus_body")

		def Bind(self, event_type, handler):
			self.bindings[event_type] = handler
			if self.label == "&Copy all":
				copy_handlers.append(handler)

	class FakeSizer:
		def __init__(self, _orient):
			pass

		def Add(self, *_args):
			pass

	fake_wx = types.SimpleNamespace(
		DEFAULT_DIALOG_STYLE=1,
		RESIZE_BORDER=2,
		VERTICAL=4,
		HORIZONTAL=8,
		TE_MULTILINE=16,
		TE_READONLY=32,
		TE_RICH2=64,
		EXPAND=128,
		ALL=256,
		RIGHT=512,
		ALIGN_RIGHT=1024,
		ID_CANCEL=5101,
		EVT_BUTTON="BUTTON",
		EVT_CHAR_HOOK="CHAR_HOOK",
		EVT_INIT_DIALOG="INIT_DIALOG",
		WXK_ESCAPE=27,
		Window=types.SimpleNamespace(FindFocus=lambda: None),
		Dialog=FakeDialog,
		Panel=FakePanel,
		BoxSizer=FakeSizer,
		TextCtrl=FakeWidget,
		Button=FakeWidget,
		TextDataObject=lambda text: text,
		TheClipboard=types.SimpleNamespace(
			Open=lambda: True,
			SetData=lambda data: clipboard.append(data),
			Close=lambda: None,
		),
	)
	monkeypatch.setitem(sys.modules, "wx", fake_wx)

	doc = ReadOnlyTextDocument("Rank 7", "Rank 7.\nLine 2", copy_text="Copy rank 7")
	assert present_text_document(doc, spoken.append) is True
	assert created_styles == [16 | 32 | 64]
	assert ("body_parent", "FakePanel") in events
	assert button_names == ["Copy all", "Close"]
	assert "caret:0" in events and "scroll:0" in events
	assert clipboard == ["Copy rank 7"]
	assert spoken == ["Copied to clipboard."]
