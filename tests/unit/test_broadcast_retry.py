from __future__ import annotations

import sys
import types
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

_PKG_ROOT = Path(__file__).resolve().parents[2] / "addon" / "globalPlugins" / "accessibleLichess"
_VENDOR_ROOT = _PKG_ROOT / "vendor"
for _p in (str(_VENDOR_ROOT), str(_PKG_ROOT)):
	if _p not in sys.path:
		sys.path.insert(0, _p)

from accessible_lichess.lichess.broadcasts import BroadcastGame


def _ensure_fake_wx_and_nvda() -> None:
	if "wx" not in sys.modules:
		wx_mod = types.ModuleType("wx")
		wx_mod.VERTICAL = 1
		wx_mod.HORIZONTAL = 2
		wx_mod.ALL = 4
		wx_mod.EXPAND = 8
		wx_mod.LEFT = 16
		wx_mod.RIGHT = 32
		wx_mod.BOTTOM = 64
		wx_mod.ALIGN_RIGHT = 128
		wx_mod.ALIGN_CENTER_VERTICAL = 256
		wx_mod.DEFAULT_DIALOG_STYLE = 512
		wx_mod.RESIZE_BORDER = 1024
		wx_mod.TE_PROCESS_ENTER = 2048
		wx_mod.NOT_FOUND = -1
		wx_mod.ID_CANCEL = 5101
		wx_mod.WXK_ESCAPE = 27
		wx_mod.EVT_TEXT = "EVT_TEXT"
		wx_mod.EVT_TEXT_ENTER = "EVT_TEXT_ENTER"
		wx_mod.EVT_BUTTON = "EVT_BUTTON"
		wx_mod.EVT_LISTBOX = "EVT_LISTBOX"
		wx_mod.EVT_LISTBOX_DCLICK = "EVT_LISTBOX_DCLICK"
		wx_mod.EVT_CHAR_HOOK = "EVT_CHAR_HOOK"
		wx_mod.EVT_CLOSE = "EVT_CLOSE"
		wx_mod.EVT_TIMER = "EVT_TIMER"

		class _Window:
			def __init__(self, parent=None, **_kwargs):
				self._parent = parent
				self._label = ""
				self._name = ""
				self._shown = True
				self._enabled = True
				self._bindings = {}

			def SetName(self, name: str) -> None:
				self._name = name

			def GetName(self) -> str:
				return self._name

			def SetLabel(self, label: str) -> None:
				self._label = label

			def GetLabel(self) -> str:
				return self._label

			def Show(self, show: bool = True) -> None:
				self._shown = bool(show)

			def Hide(self) -> None:
				self._shown = False

			def IsShown(self) -> bool:
				return self._shown

			def Enable(self, enable: bool = True) -> None:
				self._enabled = bool(enable)

			def Disable(self) -> None:
				self._enabled = False

			def IsEnabled(self) -> bool:
				return self._enabled

			def Bind(self, event, handler, *_args) -> None:
				self._bindings[event] = handler

			def Layout(self) -> None:
				pass

			def SetSizer(self, _sizer) -> None:
				pass

			def SetAccessible(self, _acc) -> None:
				pass

			def GetParent(self):
				return self._parent

			@staticmethod
			def FindFocus():
				return None

		class _Dialog(_Window):
			def IsModal(self) -> bool:
				return False

			def EndModal(self, _code: int) -> None:
				pass

			def Destroy(self) -> None:
				pass

		class _Button(_Window):
			def __init__(self, parent=None, label: str = "", **_kwargs):
				super().__init__(parent, **_kwargs)
				self._label = label

		class _StaticText(_Window):
			def __init__(self, parent=None, label: str = "", **_kwargs):
				super().__init__(parent, **_kwargs)
				self._label = label

			def Wrap(self, _w: int) -> None:
				pass

		class _ListBox(_Window):
			def __init__(self, parent=None, choices=None, **_kwargs):
				super().__init__(parent, **_kwargs)
				self._items = list(choices or [])
				self._selection = -1

			def Clear(self) -> None:
				self._items.clear()
				self._selection = -1

			def Set(self, items) -> None:
				self._items = list(items)

			def GetSelection(self) -> int:
				return self._selection

			def SetSelection(self, idx: int) -> None:
				self._selection = idx

			def GetCount(self) -> int:
				return len(self._items)

		class _Sizer:
			def Add(self, *_args, **_kwargs) -> None:
				pass

		class _Timer:
			def __init__(self, *_args):
				pass

			def Start(self, *_args) -> None:
				pass

			def Stop(self) -> None:
				pass

		wx_mod.Window = _Window
		wx_mod.Dialog = _Dialog
		wx_mod.Panel = _Window
		wx_mod.Button = _Button
		wx_mod.StaticText = _StaticText
		wx_mod.TextCtrl = _Window
		wx_mod.ListBox = _ListBox
		wx_mod.BoxSizer = _Sizer
		wx_mod.GridSizer = _Sizer
		wx_mod.Timer = _Timer
		wx_mod.Accessible = object
		wx_mod.CallAfter = lambda *_args, **_kwargs: None
		wx_mod.CallLater = object
		wx_mod.CloseEvent = object
		wx_mod.CommandEvent = object
		wx_mod.KeyEvent = object
		wx_mod.TimerEvent = object
		sys.modules["wx"] = wx_mod

	if "logHandler" not in sys.modules:
		lh = types.ModuleType("logHandler")
		lh.log = SimpleNamespace(warning=lambda *_a, **_k: None, error=lambda *_a, **_k: None)
		sys.modules["logHandler"] = lh

	if "speech" not in sys.modules:
		sp = types.ModuleType("speech")
		sp.speakMessage = lambda *_a, **_k: None
		sp.cancelSpeech = lambda: None
		sys.modules["speech"] = sp

	if "ui" not in sys.modules:
		ui_mod = types.ModuleType("ui")
		ui_mod.message = lambda *_a, **_k: None
		sys.modules["ui"] = ui_mod


_ensure_fake_wx_and_nvda()

from accessible_lichess.ui import spectator_dialogs


@dataclass
class _FakeRoundService:
	client: object
	round_id: str
	events: list[SimpleNamespace]
	started: bool = False
	closed: bool = False

	def start(self) -> None:
		self.started = True

	def close(self) -> None:
		self.closed = True

	def drain_events(self) -> list[SimpleNamespace]:
		drained = list(self.events)
		self.events.clear()
		return drained


def _make_game(game_id: str, revision: int = 1) -> BroadcastGame:
	return BroadcastGame(
		game_id=game_id,
		white="White",
		black="Black",
		fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
		fens=(),
		uci_moves=(),
		last_move_san=None,
		result="*",
		pgn="1. e4 e5 *",
		revision=revision,
	)


def _make_bare_broadcast_dialog():
	dlg = spectator_dialogs.OfficialBroadcastsDialog.__new__(spectator_dialogs.OfficialBroadcastsDialog)
	dlg._closing = False
	dlg._games = {}
	dlg._rounds = (SimpleNamespace(id="round-1", name="Round 1"),)
	dlg._round_service = None
	dlg._active_round_id = None
	dlg._broadcast_game_revision = 0
	dlg._round_connection_status = "Waiting for live updates."
	dlg._round_retry_available = False
	dlg._round_retry_connecting = False
	dlg._watcher = None
	dlg._speech = SimpleNamespace(cancel_and_speak=lambda *_a, **_k: None)
	dlg._last_account_control_state = "ok"
	dlg._workspace = SimpleNamespace(
		account_control_state="ok",
		authenticated_client=lambda: object(),
		connect_account=lambda: None,
	)
	dlg.status = SimpleNamespace(SetLabel=lambda _s: None)
	dlg.game_list = sys.modules["wx"].ListBox()
	dlg.watch_button = sys.modules["wx"].Button()
	dlg._cancel_filter_announcement = lambda: None
	dlg._set_status = lambda _s, announce=False: None
	return dlg


def test_broadcast_monotonic_revision_and_identity_discard(monkeypatch):
	dlg = _make_bare_broadcast_dialog()
	created: list[_FakeRoundService] = []

	def _factory(client, round_id):
		svc = _FakeRoundService(client, round_id, [])
		created.append(svc)
		return svc

	monkeypatch.setattr(spectator_dialogs, "BroadcastRoundStreamService", _factory)

	assert dlg._start_round_stream(object(), "round-1") is True
	first_svc = created[0]
	first_svc.events.append(SimpleNamespace(kind="game", game=_make_game("g1", revision=1)))
	first_svc.events.append(SimpleNamespace(kind="game", game=_make_game("g1", revision=2)))
	dlg._poll_round_stream(None)

	assert dlg._games["g1"].revision == 2
	assert dlg._broadcast_game_revision == 2

	# Retry is ignored when retry is not available
	dlg._retry_round_stream()
	assert len(created) == 1

	# After an error, retry becomes available and replaces the service; new stream's game starts at revision=1 but is bumped to 3
	first_svc.events.append(SimpleNamespace(kind="error", message="dropped"))
	dlg._poll_round_stream(None)
	assert dlg._round_retry_available is True
	dlg._retry_round_stream()
	second_svc = created[1]
	assert dlg._round_service is second_svc
	assert "g1" in dlg._games  # retry keeps _games intact

	# Old service event is ignored if _round_service is not that service
	first_svc.events.append(SimpleNamespace(kind="error", message="stale"))
	second_svc.events.append(SimpleNamespace(kind="game", game=_make_game("g1", revision=1)))
	dlg._poll_round_stream(None)

	assert dlg._games["g1"].revision == 3
	assert dlg._round_connection_status == "Connected."
	assert dlg._round_retry_available is False


def test_watch_dialog_retry_button_lifecycle():
	wx_mod = sys.modules["wx"]
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._broadcast_mode = True
	dlg._closing = False
	called = []
	dlg._on_retry_broadcast = lambda: called.append(True)
	dlg.connection_info = wx_mod.StaticText()
	dlg.retry_broadcast_button = wx_mod.Button(label="Retry broadcast")
	dlg.retry_broadcast_button.SetName("Retry official broadcast round stream")
	dlg.retry_broadcast_button.Hide()
	dlg.Layout = lambda: None

	dlg.set_broadcast_connection_status("Disconnected.", retry_available=True, retry_connecting=False)
	assert dlg.retry_broadcast_button.IsShown() is True
	assert dlg.retry_broadcast_button.IsEnabled() is True

	dlg._on_retry_broadcast_clicked(None)
	assert called == [True]

	dlg.set_broadcast_connection_status("Waiting for live updates.", retry_available=False, retry_connecting=True)
	assert dlg.retry_broadcast_button.IsShown() is True
	assert dlg.retry_broadcast_button.IsEnabled() is False

	dlg.set_broadcast_connection_status("Connected.", retry_available=False, retry_connecting=False)
	assert dlg.retry_broadcast_button.IsShown() is False


def test_broadcast_rejects_shorter_stale_pgn_history(monkeypatch):
	dlg = _make_bare_broadcast_dialog()
	created: list[_FakeRoundService] = []

	def _factory(client, round_id):
		svc = _FakeRoundService(client, round_id, [])
		created.append(svc)
		return svc

	monkeypatch.setattr(spectator_dialogs, "BroadcastRoundStreamService", _factory)
	applied: list[BroadcastGame] = []
	dlg._watcher = SimpleNamespace(
		apply_broadcast_game=lambda g: applied.append(g),
		set_broadcast_connection_status=lambda *_a, **_kw: None,
	)

	assert dlg._start_round_stream(object(), "round-1") is True
	svc = created[0]
	longer = BroadcastGame(
		game_id="g1",
		white="White",
		black="Black",
		fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
		fens=("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",),
		uci_moves=("e2e4", "e7e5"),
		last_move_san="e5",
		result="*",
		pgn="1. e4 e5 *",
		revision=1,
	)
	svc.events.append(SimpleNamespace(kind="game", game=longer))
	dlg._poll_round_stream(None)
	assert len(dlg._games["g1"].uci_moves) == 2
	assert len(applied) == 1

	# Shorter stale PGN from a replacement stream must be ignored
	shorter = BroadcastGame(
		game_id="g1",
		white="White",
		black="Black",
		fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
		fens=("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",),
		uci_moves=("e2e4",),
		last_move_san="e4",
		result="*",
		pgn="1. e4 *",
		revision=1,
	)
	svc.events.append(SimpleNamespace(kind="game", game=shorter))
	dlg._poll_round_stream(None)
	assert len(dlg._games["g1"].uci_moves) == 2
	assert dlg._broadcast_game_revision == 1
	assert len(applied) == 1


def test_watch_dialog_restores_focus_before_disabling_retry_button(monkeypatch):
	wx_mod = sys.modules["wx"]
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._broadcast_mode = True
	dlg._closing = False
	dlg._focused_square = "e4"
	focused: list[str] = []
	dlg.square_buttons = {"e4": SimpleNamespace(SetFocus=lambda: focused.append("e4"))}
	dlg.connection_info = wx_mod.StaticText()
	dlg.retry_broadcast_button = wx_mod.Button(label="Retry broadcast")
	dlg.Layout = lambda: None

	monkeypatch.setattr(wx_mod.Window, "FindFocus", staticmethod(lambda: dlg.retry_broadcast_button))
	dlg.set_broadcast_connection_status("Waiting for live updates.", retry_available=False, retry_connecting=True)
	assert focused == ["e4"]
	assert dlg.retry_broadcast_button.IsEnabled() is False
