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
		FakeEvent(9),
		FakeEvent(9, shift=True),
		FakeEvent(ord("x")),
		FakeEvent(module.wx.WXK_SPACE, shift=True),
		FakeEvent(module.wx.WXK_RETURN, control=True),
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


def test_completed_puzzle_rejects_move_without_raising_and_clears_selection(puzzle_dialog_module) -> None:
	from accessible_lichess.puzzles.models import Puzzle
	from accessible_lichess.puzzles.session import PuzzleSession

	_, dialog = _dialog(puzzle_dialog_module)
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
