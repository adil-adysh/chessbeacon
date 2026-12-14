from __future__ import annotations

import importlib
import sys
from types import SimpleNamespace

import chess
import pytest

from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda


class FakeEvent:
	def __init__(self, key_code: int, *, shift: bool = False, control: bool = False, alt: bool = False):
		self.key_code = key_code
		self.shift = shift
		self.control = control
		self.alt = alt
		self.skipped = False

	def GetKeyCode(self) -> int:
		return self.key_code

	def ShiftDown(self) -> bool:
		return self.shift

	def ControlDown(self) -> bool:
		return self.control

	def AltDown(self) -> bool:
		return self.alt

	def Skip(self) -> None:
		self.skipped = True


@pytest.fixture
def puzzle_dialog_module(monkeypatch):
	before = set(sys.modules)
	_ensure_fake_wx_and_nvda()
	module = importlib.import_module("accessible_lichess.ui.puzzles_dialog")
	for key, value in {
		"WXK_F1": 340,
		"WXK_SPACE": 32,
		"WXK_RETURN": 13,
		"WXK_NUMPAD_ENTER": 370,
		"WXK_ESCAPE": 27,
		"WXK_LEFT": 314,
		"WXK_RIGHT": 316,
		"WXK_UP": 315,
		"WXK_DOWN": 317,
		"WXK_TAB": 9,
		"WXK_PAGEUP": 366,
		"WXK_PAGEDOWN": 367,
		"WXK_HOME": 313,
		"WXK_END": 312,
	}.items():
		monkeypatch.setattr(module.wx, key, value, raising=False)
	yield module
	for module_name in list(sys.modules):
		if module_name not in before and module_name.startswith("accessible_lichess.ui."):
			sys.modules.pop(module_name, None)


def _dialog(module):
	dialog = module.PuzzlesDialog.__new__(module.PuzzlesDialog)
	return module, dialog


def test_unhandled_board_keys_propagate_and_enter_space_activate_square(puzzle_dialog_module) -> None:
	module, dialog = _dialog(puzzle_dialog_module)
	button = object()
	dialog._board = SimpleNamespace(buttons={"e2": button})
	dialog._command_input = object()
	dialog.FindFocus = lambda: button
	dialog._focused_square = lambda: "e2"
	activated = []
	dialog._on_square = activated.append
	dialog._session = None
	dialog._selection = None

	for event in (
		FakeEvent(ord("x")),
		FakeEvent(module.wx.WXK_SPACE, shift=True),
		FakeEvent(module.wx.WXK_RETURN, alt=True),
		FakeEvent(module.wx.WXK_NUMPAD_ENTER, alt=True),
		FakeEvent(module.wx.WXK_LEFT, shift=True),
		FakeEvent(module.wx.WXK_ESCAPE, control=True),
	):
		dialog._on_key(event)
		assert event.skipped

	for key_code in (module.wx.WXK_SPACE, module.wx.WXK_RETURN, module.wx.WXK_NUMPAD_ENTER):
		event = FakeEvent(key_code)
		dialog._on_key(event)
		assert not event.skipped
	assert activated == ["e2", "e2", "e2"]


def test_tab_leaves_board_for_input_and_shift_tab_for_back_button(puzzle_dialog_module) -> None:
	module, dialog = _dialog(puzzle_dialog_module)
	square, command_input, back_button = object(), object(), object()
	focused = [square]
	dialog._board = SimpleNamespace(buttons={"e2": square})
	dialog._command_input = SimpleNamespace(SetFocus=lambda: focused.__setitem__(0, command_input))
	dialog._back_button = SimpleNamespace(SetFocus=lambda: focused.__setitem__(0, back_button))
	dialog.FindFocus = lambda: focused[0]
	dialog._session = None
	dialog._selection = None

	for event, expected in (
		(FakeEvent(module.wx.WXK_TAB), command_input),
		(FakeEvent(module.wx.WXK_TAB, shift=True), back_button),
	):
		dialog._on_key(event)
		assert focused[0] is expected
		assert not event.skipped
		focused[0] = square


def test_escape_closes_picker_dropdown_before_navigating_back(puzzle_dialog_module) -> None:
	module, dialog = _dialog(puzzle_dialog_module)
	dialog.FindFocus = lambda: object()
	dialog._command_input = object()
	dialog._board = SimpleNamespace(buttons={})
	dialog._selection = None
	dialog._picker_dropdown_open = False
	dialog._read_context_help = lambda: None
	dialog._board_panel = SimpleNamespace(IsShown=lambda: False)
	dialog._picker_page = "training"
	dialog._picker_return_focus = None
	page_changes = []
	dialog._show_picker_page = lambda *args: page_changes.append(args)
	dialog._picker_dropdown_opened(FakeEvent(0))
	event = FakeEvent(module.wx.WXK_ESCAPE)

	dialog._on_key(event)

	assert dialog._picker_dropdown_open
	assert event.skipped
	assert page_changes == []
	dialog._picker_dropdown_closed(FakeEvent(0))
	dialog._on_key(FakeEvent(module.wx.WXK_ESCAPE))
	assert not dialog._picker_dropdown_open
	assert page_changes == [("menu", None)]


def test_direct_puzzle_shortcuts_dispatch_only_from_the_board(puzzle_dialog_module) -> None:
	module, dialog = _dialog(puzzle_dialog_module)
	button = object()
	dialog._board = SimpleNamespace(buttons={"e2": button})
	dialog._command_input = object()
	dialog.FindFocus = lambda: button
	dialog._session = SimpleNamespace(state=module.PuzzleState.SOLVING)
	calls = []
	dialog._hint = lambda: calls.append("hint")
	dialog._reveal = lambda: calls.append("reveal")
	dialog._retry_current = lambda: calls.append("retry")
	dialog._next = lambda: calls.append("next")
	dialog._read_puzzle_info = lambda: calls.append("info")

	for event in (
		FakeEvent(ord("h")),
		FakeEvent(ord("h"), shift=True),
		FakeEvent(ord("r"), control=True),
		FakeEvent(module.wx.WXK_RETURN, control=True),
		FakeEvent(ord("i"), control=True),
	):
		dialog._on_key(event)
		assert not event.skipped

	assert calls == ["hint", "reveal", "retry", "next", "info"]


def test_revealed_solution_navigation_keys_are_board_scoped(puzzle_dialog_module) -> None:
	module, dialog = _dialog(puzzle_dialog_module)
	button = object()
	dialog._board = SimpleNamespace(buttons={"e2": button})
	dialog._command_input = object()
	dialog.FindFocus = lambda: button
	dialog._read_context_help = lambda: None
	dialog._session = SimpleNamespace(state=puzzle_dialog_module.PuzzleState.REVEALED)
	calls = []
	dialog._step_solution_review = lambda delta: calls.append(delta)
	dialog._jump_solution_review = lambda *, end: calls.append("end" if end else "home")

	for key in (
		module.wx.WXK_PAGEUP,
		module.wx.WXK_PAGEDOWN,
		module.wx.WXK_HOME,
		module.wx.WXK_END,
	):
		event = FakeEvent(key)
		dialog._on_key(event)
		assert not event.skipped

	assert calls == [-1, 1, "home", "end"]


def test_completed_puzzle_rejects_move_without_raising_and_clears_selection(puzzle_dialog_module) -> None:
	from accessible_lichess.puzzles.models import Puzzle
	from accessible_lichess.puzzles.session import PuzzleSession

	_module, dialog = _dialog(puzzle_dialog_module)
	dialog._session = PuzzleSession(Puzzle("p1", None, chess.STARTING_FEN, ("e2e4",)))
	dialog._session.play("e2e4")
	dialog._loading = False
	dialog._selection = chess.E2
	announcements = []
	dialog._say = announcements.append

	assert dialog._play("d2d4") is False
	assert dialog._selection is None
	assert "Puzzle complete" in announcements[-1]


def test_typed_move_uses_shared_pipeline_and_invalidates_square_selection(puzzle_dialog_module) -> None:
	from accessible_lichess.puzzles.models import Puzzle
	from accessible_lichess.puzzles.session import PuzzleSession

	_, dialog = _dialog(puzzle_dialog_module)
	dialog._session = PuzzleSession(Puzzle("p1", None, chess.STARTING_FEN, ("e2e4", "e7e5", "g1f3")))
	dialog._loading = False
	dialog._selection = chess.E2
	dialog._current_verbosity = lambda: puzzle_dialog_module.Verbosity.STANDARD
	dialog._say = lambda *_args, **_kwargs: None
	dialog._render_board = lambda: None

	assert dialog._play("e2e4") is True
	assert dialog._selection is None
	dialog._on_square("f2")
	assert dialog._selection == chess.F2
	assert dialog._session.board.piece_at(chess.E2) is None


def test_san_command_move_preserves_input_focus_target(puzzle_dialog_module) -> None:
	from accessible_lichess.application.commands import parse_board_command

	_, dialog = _dialog(puzzle_dialog_module)
	dialog._session = SimpleNamespace(board=chess.Board(), state=None, puzzle=SimpleNamespace(id="p1"))
	dialog._play = lambda _move: True
	result = dialog._dispatch_puzzle_command(parse_board_command("Nf3"))

	assert result.accepted
	assert result.focus_target is None
	assert dialog._command_focus_target == "f3"


def test_correct_ply_resets_move_specific_hint_progression(puzzle_dialog_module) -> None:
	from accessible_lichess.presentation.move_speech import Verbosity
	from accessible_lichess.puzzles.models import Puzzle
	from accessible_lichess.puzzles.session import PuzzleSession

	_, dialog = _dialog(puzzle_dialog_module)
	dialog._session = PuzzleSession(Puzzle("p1", None, chess.STARTING_FEN, ("e2e4", "e7e5", "g1f3")))
	dialog._loading = False
	dialog._selection = chess.E2
	dialog._hint_step = 3
	dialog._hint_theme_given = True
	dialog._current_verbosity = lambda: Verbosity.STANDARD
	dialog._say = lambda *_args, **_kwargs: None
	dialog._render_board = lambda: None
	dialog._action_available = lambda _action: True

	assert dialog._play("e2e4")
	assert dialog._session.solution_progress == 2
	assert dialog._hint_step == 0
	assert dialog._hint_theme_given is False


def test_theme_hint_is_followed_by_piece_hint_without_skipping(puzzle_dialog_module, monkeypatch) -> None:
	from accessible_lichess.presentation.move_speech import Verbosity
	from accessible_lichess.puzzles.models import Puzzle
	from accessible_lichess.puzzles.session import PuzzleSession

	module, dialog = _dialog(puzzle_dialog_module)
	dialog._session = PuzzleSession(Puzzle("p1", None, chess.STARTING_FEN, ("g1f3",), themes=("fork",)))
	dialog._action_available = lambda _action: True
	dialog._current_verbosity = lambda: Verbosity.STANDARD
	dialog._hint_step = 0
	dialog._hint_theme_given = False
	dialog._review_button = SimpleNamespace(Show=lambda: None)
	dialog._layout_puzzle_panel = lambda: None
	announcements = []
	dialog._say = lambda text, **_kwargs: announcements.append(text)

	class FakeConfirmation:
		def __init__(self, *_args):
			pass

		def ShowModal(self):
			return 5101

		def Destroy(self):
			pass

	monkeypatch.setattr(module.wx, "MessageDialog", FakeConfirmation, raising=False)
	monkeypatch.setattr(module.wx, "ID_YES", 5101, raising=False)
	monkeypatch.setattr(module.wx, "YES_NO", 1, raising=False)
	monkeypatch.setattr(module.wx, "NO_DEFAULT", 2, raising=False)
	monkeypatch.setattr(module.wx, "ICON_QUESTION", 4, raising=False)

	dialog._hint()
	dialog._hint()

	assert announcements == [
		"Practice hint. Look for a fork.",
		"Practice hint. Consider moving a knight.",
	]


def test_revealed_move_history_reads_the_complete_described_solution(puzzle_dialog_module) -> None:
	from accessible_lichess.presentation.move_speech import Verbosity
	from accessible_lichess.puzzles.models import Puzzle
	from accessible_lichess.puzzles.session import PuzzleSession

	_, dialog = _dialog(puzzle_dialog_module)
	dialog._session = PuzzleSession(Puzzle("p1", None, chess.STARTING_FEN, ("e2e4", "e7e5")))
	dialog._session.reveal_solution()
	dialog._current_verbosity = lambda: Verbosity.BEGINNER

	document = dialog._puzzle_move_history()

	assert document.title == "Complete puzzle solution"
	assert "White pawn from e2 to e4" in document.contents
	assert "Black pawn from e7 to e5" in document.contents
	assert "e2e4" not in document.contents


def test_revealed_solution_steps_update_position_and_speak_described_moves(puzzle_dialog_module) -> None:
	from accessible_lichess.presentation.move_speech import Verbosity
	from accessible_lichess.puzzles.models import Puzzle
	from accessible_lichess.puzzles.session import PuzzleSession

	_, dialog = _dialog(puzzle_dialog_module)
	dialog._session = PuzzleSession(Puzzle("p1", None, chess.STARTING_FEN, ("e2e4", "e7e5")))
	dialog._session.reveal_solution()
	dialog._current_verbosity = lambda: Verbosity.BEGINNER
	dialog._render_board = lambda: None
	announcements = []
	dialog._say = lambda text, **_kwargs: announcements.append(text)

	dialog._step_solution_review(1)
	assert dialog._session.solution_review_cursor == 1
	assert dialog._session.board.piece_at(chess.E4) == chess.Piece(chess.PAWN, chess.WHITE)
	assert announcements[-1] == "Solution move 1 of 2: White pawn from e2 to e4."
	dialog._jump_solution_review(end=True)
	assert dialog._session.solution_review_cursor == 2
	assert dialog._session.board.piece_at(chess.E5) == chess.Piece(chess.PAWN, chess.BLACK)
	dialog._jump_solution_review(end=False)
	assert dialog._session.solution_review_cursor == 0
	assert dialog._session.position_fen == chess.STARTING_FEN


@pytest.mark.parametrize(
	("interaction_mode", "expected_focus"),
	[("board", ("board", "g1")), ("input", ("input", None))],
)
def test_review_button_restores_last_interaction_mode(
	puzzle_dialog_module, monkeypatch, interaction_mode, expected_focus
) -> None:
	from accessible_lichess.puzzles.models import Puzzle
	from accessible_lichess.puzzles.session import PuzzleSession

	module, dialog = _dialog(puzzle_dialog_module)
	dialog._session = PuzzleSession(Puzzle("p1", None, chess.STARTING_FEN, ("e2e4",)))
	dialog._review_button = object()
	dialog._command_input = object()
	dialog._board = SimpleNamespace(buttons={})
	dialog._last_board_focus_square = "g1"
	dialog._last_interaction_mode = interaction_mode
	dialog.FindFocus = lambda: dialog._review_button
	dialog._action_available = lambda _action: True
	dialog._record_offline_attempt = lambda: None
	dialog.EndModal = lambda _result: None
	monkeypatch.setattr(module.wx, "ID_OK", 5100, raising=False)

	dialog._request_review()

	assert dialog._resume_focus == expected_focus


def test_initial_load_announcement_reports_the_preceding_black_move(puzzle_dialog_module) -> None:
	from accessible_lichess.presentation.move_speech import Verbosity
	from accessible_lichess.puzzles.models import Puzzle, PuzzleSource

	_module, dialog = _dialog(puzzle_dialog_module)
	puzzle = Puzzle(
		"p1",
		"g1",
		"rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq e6 0 2",
		("g1f3",),
		initial_ply=1,
		game_pgn="1. e4 e5",
	)
	setters = SimpleNamespace(
		Show=lambda: None,
		Hide=lambda: None,
		SetLabel=lambda _value: None,
		SetName=lambda _value: None,
	)
	announcements = []
	dialog._closed = False
	dialog._generation = 4
	dialog._account_context = lambda: ("user", 2)
	dialog._session = None
	dialog._record_offline_attempt = lambda: None
	dialog._board_panel = setters
	dialog._picker_panel = setters
	dialog._review_button = setters
	dialog._back_button = setters
	dialog._command_input = setters
	dialog._layout_puzzle_panel = lambda: None
	dialog._render_board = lambda: None
	dialog._status = setters
	dialog._current_verbosity = lambda: Verbosity.BEGINNER
	dialog._board = SimpleNamespace(
		buttons={square: SimpleNamespace(SetFocus=lambda: None) for square in chess.SQUARE_NAMES}
	)
	dialog._offline_mistake_ids = ()
	dialog._say = lambda text, **_kwargs: announcements.append(text)
	dialog._loaded(4, ("user", 2), PuzzleSource.DAILY, puzzle, None)

	assert "White to move. Last move: Black pawn from e7 to e5. Find the best move." in announcements
	assert dialog._last_move_message() == "Last move: Black pawn from e7 to e5."


@pytest.mark.parametrize(("choice_result", "selection", "expected_move"), [(5100, 3, "a7a8n"), (5101, 0, None)])
def test_square_promotion_offers_underpromotion_and_cancel_keeps_position(
	puzzle_dialog_module, monkeypatch, choice_result, selection, expected_move
) -> None:
	from accessible_lichess.puzzles.models import Puzzle
	from accessible_lichess.puzzles.session import PuzzleSession

	module, dialog = _dialog(puzzle_dialog_module)
	fen = "7k/P7/8/8/8/8/8/7K w - - 0 1"
	dialog._session = PuzzleSession(Puzzle("p1", None, fen, ("a7a8n",)))
	dialog._selection = chess.A7
	dialog._action_available = lambda _action: True
	dialog._say = lambda *_args, **_kwargs: None
	played = []
	choices_seen = []
	dialog._play = played.append

	class FakePromotionDialog:
		def __init__(self, _parent, _message, _title, choices):
			self.choices = choices
			choices_seen.extend(choices)

		def ShowModal(self):
			return choice_result

		def GetSelection(self):
			return selection

		def Destroy(self):
			pass

	monkeypatch.setattr(module.wx, "SingleChoiceDialog", FakePromotionDialog, raising=False)
	monkeypatch.setattr(module.wx, "ID_OK", 5100, raising=False)
	monkeypatch.setattr(module.wx, "ID_CANCEL", 5101, raising=False)

	dialog._on_square("a8")

	assert dialog._selection is None
	assert dialog._session.position_fen == fen
	assert choices_seen == ["Queen", "Rook", "Bishop", "Knight"]
	assert played == ([expected_move] if expected_move else [])
