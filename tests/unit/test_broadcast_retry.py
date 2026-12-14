from __future__ import annotations

import sys
import threading
import types
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.support.analysis_intent import AnalysisIntentStub

_PKG_ROOT = Path(__file__).resolve().parents[2] / "addon" / "globalPlugins" / "accessibleLichess"
_VENDOR_ROOT = _PKG_ROOT / "vendor"
for _p in (str(_VENDOR_ROOT), str(_PKG_ROOT)):
	if _p not in sys.path:
		sys.path.insert(0, _p)

from accessible_lichess.application.broadcast_browser import (
	BroadcastAccountState,
	BroadcastBrowserController,
	DiscoverySource,
)
from accessible_lichess.application.commands import parse_board_command
from accessible_lichess.application.operations import OperationCoordinator
from accessible_lichess.engine.models import AnalysisStatus
from accessible_lichess.lichess.broadcasts import BroadcastGame, BroadcastRound
from accessible_lichess.ui.accessible_list import AccessibleListAdapter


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
		wx_mod.WXK_RETURN = 13
		wx_mod.WXK_LEFT = 314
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

			def SetFocus(self) -> None:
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
				self._set_calls = 0

			def Clear(self) -> None:
				self._items.clear()
				self._selection = -1

			def Set(self, items) -> None:
				self._set_calls = getattr(self, "_set_calls", 0) + 1
				self._items = list(items)

			def Append(self, item) -> None:
				self._items.append(item)

			def SetString(self, index, item) -> None:
				self._items[index] = item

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

from accessible_lichess.ui import broadcast_dialog, spectator_dialogs


@dataclass
class _FakeRoundService:
	client: object
	round_id: str
	events: list[SimpleNamespace]
	started: bool = False
	closed: bool = False

	def start(self) -> None:
		self.started = True

	def close(self, join_timeout: float = 1.0) -> None:
		self.closed = True

	def drain_events(self, limit: int = 256) -> list[SimpleNamespace]:
		drained = list(self.events[:limit])
		del self.events[:limit]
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
	dlg = broadcast_dialog.OfficialBroadcastsDialog.__new__(broadcast_dialog.OfficialBroadcastsDialog)
	class _ImmediateExecutor:
		@staticmethod
		def submit(task, complete):
			complete(task(), None)

	dlg._closing = False
	dlg._executor = _ImmediateExecutor()
	dlg._games = {}
	dlg._visible_games = ()
	dlg._rounds = (SimpleNamespace(id="round-1", name="Round 1"),)
	dlg._all_rounds = dlg._rounds
	dlg._round_filter = broadcast_dialog.RoundFilter()
	dlg._game_filter = broadcast_dialog.GameFilter()
	dlg._event_filter = broadcast_dialog.EventFilter()
	dlg._round_session = broadcast_dialog.BroadcastRoundSession(
		lambda client, round_id: _FakeRoundService(client, round_id, [])
	)
	dlg._authenticated_discovery_factory = lambda *_args: SimpleNamespace(get_round_pgn=lambda _round_id: ())
	dlg._round_client = None
	dlg._active_round_id = None
	dlg._direct_url_generation = 0
	dlg._round_connection_status = "Waiting for live updates."
	dlg._round_retry_available = False
	dlg._round_retry_connecting = False
	dlg._watcher = None
	dlg._speech = SimpleNamespace(cancel_and_speak=lambda *_a, **_k: None)
	dlg._last_account_control_state = "ok"
	dlg._last_account_id = "account-1"
	dlg._list_cancel = threading.Event()
	dlg._search_generation = 0
	dlg._event_detail_generation = 0
	dlg._completed_round_generation = 0
	dlg._round_export_generation = 0
	dlg._loading = False
	client = object()
	dlg._workspace = SimpleNamespace(
		account_control_state="ok",
		account_id="account-1",
		authenticated_client=lambda: client,
		connect_account=lambda: None,
		disconnect_account=lambda: None,
	)
	dlg._controller = BroadcastBrowserController(
		discovery=SimpleNamespace(),
		operations=OperationCoordinator("broadcast-test"),
		executor=dlg._executor,
		account=BroadcastAccountState(account_id="account-1", client=client),
		account_port=dlg._workspace,
		authenticated_discovery_factory=dlg._authenticated_discovery_factory,
		round_session=dlg._round_session,
	)
	dlg.status = SimpleNamespace(SetLabel=lambda _s: None)
	dlg.game_list = sys.modules["wx"].ListBox()
	dlg._game_rows = AccessibleListAdapter(dlg.game_list)
	dlg.event_details_button = sys.modules["wx"].Button()
	dlg.watch_button = sys.modules["wx"].Button()
	dlg.game_details_button = sys.modules["wx"].Button()
	dlg.previous_game_button = sys.modules["wx"].Button()
	dlg.next_game_button = sys.modules["wx"].Button()
	dlg.open_event_button = sys.modules["wx"].Button()
	dlg.load_round_button = sys.modules["wx"].Button()
	dlg.export_round_button = sys.modules["wx"].Button()
	dlg.tournament_list = sys.modules["wx"].ListBox()
	dlg._event_rows = AccessibleListAdapter(dlg.tournament_list)
	dlg.round_list = sys.modules["wx"].ListBox()
	dlg._round_rows = AccessibleListAdapter(dlg.round_list)
	dlg.round_filter_input = SimpleNamespace(GetValue=lambda: "")
	dlg.game_filter_input = SimpleNamespace(GetValue=lambda: "")
	dlg._event_detail_generation = 0
	dlg._event_details_loading = False
	dlg._cancel_filter_announcement = lambda: None
	dlg._set_status = lambda _s, announce=False: None
	return dlg


@pytest.mark.parametrize("result", ["open", "missing", "cancelled", "live", "upcoming"])
def test_recently_watched_reopens_saved_game_after_rendering_round(monkeypatch, result):
	dlg = _make_bare_broadcast_dialog()
	dlg._browser_page = "events"
	dlg._sync_round_controls = lambda _filter: None
	dlg._sync_game_controls = lambda _filter: None
	game = _make_game("game0001")
	round_item = BroadcastRound(
		"round001", "Round 1", "round-1", "https://lichess.org", result == "live",
		starts_at=1, finished_at=None if result == "upcoming" else 1,
	)
	dlg._preferences = SimpleNamespace(recently_watched=lambda: (
		broadcast_dialog.RecentlyWatchedBroadcast(
			None, "Official broadcast", None, round_item.id, round_item.name, game.game_id, "White versus Black", 1,
		),
	))
	details = broadcast_dialog.BroadcastRoundDetails(round_item, ())
	discovery = SimpleNamespace(
		get_round=lambda _round_id: details,
		get_round_pgn=lambda _round_id: () if result == "missing" else (game,),
	)
	monkeypatch.setattr(dlg._controller, "authenticated_discovery", lambda *_args: discovery)
	monkeypatch.setattr(broadcast_dialog.wx, "ID_OK", 5100, raising=False)
	choice = SimpleNamespace(ShowModal=lambda: 5100, GetSelection=lambda: 0, Destroy=lambda: None)
	monkeypatch.setattr(broadcast_dialog.wx, "SingleChoiceDialog", lambda *_args: choice, raising=False)
	queued = []
	opened = []
	statuses = []
	monkeypatch.setattr(broadcast_dialog.wx, "CallAfter", lambda fn, *args: queued.append((fn, args)))
	dlg._watch_selected_game = lambda *, game_id: opened.append((dlg._browser_page, game_id))
	dlg._set_status = lambda message, **_kwargs: statuses.append(message)

	# Model the synchronous controller subscriber overwriting the dialog projection.
	def render(state):
		if not getattr(dlg, "_suppress_controller_sync", False):
			dlg._games = {item.game_id: item for item in state.all_games}

	dlg._controller.subscribe(render)
	if result == "upcoming":
		def fail_start(_service):
			raise RuntimeError("No stream before the round starts")

		monkeypatch.setattr(_FakeRoundService, "start", fail_start)
	dlg._open_recently_watched()

	assert dlg._browser_page == "games"
	assert not opened
	if result == "live":
		assert not queued
		snapshot = SimpleNamespace(
			round_id=round_item.id, games={game.game_id: game}, state=SimpleNamespace(value="connected"),
		)
		dlg._on_round_session_snapshot(snapshot)
		dlg._on_round_session_snapshot(snapshot)
	if result == "upcoming":
		assert not queued
		assert dlg._round_session.active_service is None
		dlg._round_session.apply_confirmed_game(game)
		dlg._poll_round_stream(None)
		dlg._poll_round_stream(None)
	if result == "missing":
		assert not queued
		assert "not present in the completed round PGN" in statuses[-1]
		return
	assert set(dlg._games) == {game.game_id}
	assert len(queued) == 1
	if result == "cancelled":
		dlg._invalidate_navigation_intent()
	callback, args = queued[0]
	callback(*args)
	assert opened == ([] if result == "cancelled" else [("games", game.game_id)])


def test_open_event_highlights_default_round_for_load_action():
	dlg = _make_bare_broadcast_dialog()
	round_item = BroadcastRound("round-1", "Round 1", "round-1", "https://lichess.org", False)
	event = broadcast_dialog.BroadcastTournament(
		"event001", "Event", "event", "https://lichess.org", (round_item,), default_round_id="round-1"
	)
	dlg._controller.set_events((event,), source=DiscoverySource.PUBLIC_INDEX)
	dlg._controller.highlight_event(event.id)
	dlg._controller.commit_event()

	dlg._show_event_rounds(event)

	assert dlg._controller.state.round_selection.highlighted_id == "round-1"
	assert broadcast_dialog.project_broadcast_browser(dlg._controller.state).controls.primary.enabled
	assert dlg.load_round_button.IsEnabled()


def test_broadcast_monotonic_revision_and_identity_discard(monkeypatch):
	dlg = _make_bare_broadcast_dialog()
	created: list[_FakeRoundService] = []

	def _factory(client, round_id):
		svc = _FakeRoundService(client, round_id, [])
		created.append(svc)
		return svc

	monkeypatch.setattr(dlg._round_session, "_service_factory", _factory)

	assert dlg._start_round_stream(object(), "round-1") is True
	first_svc = created[0]
	first_svc.events.append(SimpleNamespace(kind="game", game=_make_game("g1", revision=1)))
	first_svc.events.append(SimpleNamespace(kind="game", game=_make_game("g1", revision=2)))
	dlg._poll_round_stream(None)

	assert dlg._games["g1"].revision == 2
	assert dlg._round_session.snapshot().revision == 2

	# Retry is ignored when retry is not available
	dlg._retry_round_stream()
	assert len(created) == 1

	# After an error, retry becomes available and replaces the service; new stream's game starts at revision=1 but is bumped to 3
	first_svc.events.append(SimpleNamespace(kind="error", message="dropped"))
	dlg._poll_round_stream(None)
	assert dlg._round_retry_available is True
	dlg._retry_round_stream()
	second_svc = created[1]
	assert dlg._round_session.active_service is second_svc
	assert "g1" in dlg._games  # retry keeps _games intact

	# Old service events cannot refill the active round session
	first_svc.events.append(SimpleNamespace(kind="error", message="stale"))
	second_svc.events.append(SimpleNamespace(kind="game", game=_make_game("g1", revision=1)))
	dlg._poll_round_stream(None)

	assert dlg._games["g1"].revision == 3
	assert dlg._round_connection_status == "Connected."
	assert dlg._round_retry_available is False


def test_broadcast_account_change_closes_stream_and_invalidates_account_work(monkeypatch):
	dlg = _make_bare_broadcast_dialog()
	created = []

	def _factory(client, round_id):
		svc = _FakeRoundService(client, round_id, [])
		created.append(svc)
		return svc

	monkeypatch.setattr(dlg._round_session, "_service_factory", _factory)
	assert dlg._start_round_stream(object(), "round-1") is True
	old_cancel = dlg._list_cancel
	dlg._search_generation = 4
	dlg._event_detail_generation = 5
	dlg._completed_round_generation = 6
	dlg._round_export_generation = 7
	dlg._workspace.account_id = "account-2"

	dlg._poll_round_stream(None)

	assert created[0].closed is True
	assert dlg._round_session.active_service is None
	assert dlg._active_round_id is None
	assert dlg._games == {}
	assert dlg._list_cancel is not old_cancel
	assert old_cancel.is_set()
	assert dlg._search_generation == 5
	assert dlg._event_detail_generation == 6
	assert dlg._completed_round_generation == 7
	assert dlg._round_export_generation == 8


def test_watch_game_initial_render_uses_initialized_engine_service():
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg.engine_analysis_toggle_button = sys.modules["wx"].Button()
	dlg.engine_controller = SimpleNamespace(auto_analysis_enabled=False)
	dlg.analysis_orchestrator = AnalysisIntentStub(active_search_id=None)
	dlg.analysis_orchestrator.set_branch_analysis_auto_enabled(False)
	dlg.engine_exploration = SimpleNamespace(has_active_job=False)
	dlg._engine_service = SimpleNamespace(get_analysis_status=lambda: AnalysisStatus.IDLE)
	dlg.workspace_session = SimpleNamespace(
		availability=lambda: SimpleNamespace(is_enabled=lambda _op: True, denial_reason=lambda _op: None)
	)
	dlg.cursor = SimpleNamespace(position_available=True)

	dlg._update_engine_analysis_controls()

	assert dlg.engine_analysis_toggle_button.IsEnabled() is True
	assert dlg.engine_analysis_toggle_button.GetLabel() == "Analyze current position"


def test_watch_game_position_listener_handles_early_initial_snapshot():
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg.analysis_orchestrator = AnalysisIntentStub()
	dlg._closing = False
	dlg.engine_results = sys.modules["wx"].ListBox()
	dlg._analysis_result = None
	dlg._analysis_mode_state = SimpleNamespace(mode=None)
	dlg.engine_controller = SimpleNamespace(auto_analysis_enabled=False)
	dlg.analysis_status = sys.modules["wx"].StaticText()
	renders = []
	dlg._render_position = lambda: renders.append(True)

	dlg._on_view_position_changed()

	assert renders == [True]


def test_live_source_advance_preserves_selected_engine_variation():
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._closing = False
	dlg.engine_results = sys.modules["wx"].ListBox()
	dlg.engine_results.Set(["candidate"])
	dlg._analysis_result = object()
	dlg._analysis_mode_state = SimpleNamespace(mode=None)
	dlg.analysis_modes = SimpleNamespace(clear_exploration_lines=lambda: None)
	dlg._pending_engine_action = None
	dlg._variation_navigator = object()
	dlg._variation_from_branch = False
	dlg._variation_root_fen = "root fen"
	dlg._variation_root_position_id = "root position"
	dlg.engine_controller = SimpleNamespace(auto_analysis_enabled=False)
	dlg.analysis_status = sys.modules["wx"].StaticText()
	renders = []
	dlg._render_position = lambda: renders.append(True)

	dlg._on_view_position_changed()

	assert dlg._variation_navigator is not None
	assert dlg._variation_root_fen == "root fen"
	assert dlg._analysis_result is not None
	assert dlg.engine_results._items == ["candidate"]
	assert renders == []


def test_broadcast_viewer_replays_skipped_correction_before_later_normal_update():
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_models import BroadcastGame

	def game(revision: int, moves: tuple[str, ...]) -> BroadcastGame:
		return BroadcastGame(
			"game0001", "White", "Black", "fen", ("start",), moves, None, "*", "", revision=revision
		)

	before = game(1, ("e2e4",))
	corrected = game(2, ("d2d4",))
	latest = game(3, ("d2d4", "d7d5"))
	dlg._closing = False
	dlg._last_snapshot = before
	dlg._broadcast_session = SimpleNamespace(snapshot=lambda: SimpleNamespace(generation=7))
	applications = []
	dlg.apply_broadcast_game = lambda current, **kwargs: applications.append((current, kwargs))

	dlg._apply_broadcast_round_snapshot(7, latest, corrected, corrected.revision)

	assert applications == [
		(corrected, {"authoritative_correction": True}),
		(latest, {}),
	]


def test_broadcast_viewer_reconciles_skipped_correction_before_new_move_feedback():
	from accessible_lichess.application.interaction_mode import InteractionMode
	from accessible_lichess.application.sound_coordinator import SoundCoordinator
	from accessible_lichess.application.sound_events import SoundCue
	from accessible_lichess.application.sound_preferences import SoundPreferencesStore
	from accessible_lichess.lichess.broadcasts import broadcast_game_snapshot, parse_broadcast_pgn
	from accessible_lichess.lichess.spectator_stream import SpectatorSession
	from accessible_lichess.presentation.sound_feedback_service import SoundFeedbackService
	from accessible_lichess.sessions.broadcast_round import BroadcastRoundSession
	from accessible_lichess.sessions.spectator import SpectatorCursor

	url = "https://lichess.org/broadcast/event/round001/game0001"
	def game(moves: str) -> object:
		return parse_broadcast_pgn(
			f'[Event "Round"]\n[GameURL "{url}"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n'
			f"{moves} *\n"
		)

	class Service:
		def start(self):
			pass

		def close(self, join_timeout=1.0):
			pass

		def drain_events(self, limit=256):
			return ()

	base = game("1. e4")
	played = game("1. e4 e5")
	correction = game("1. d4")
	continued = game("1. d4 e5")
	round_session = BroadcastRoundSession(lambda *_args: Service())
	round_session.open_round(object(), "round001", account_id="user1")
	accepted_base = round_session.apply_confirmed_game(base)
	accepted_played = round_session.apply_confirmed_game(played)
	accepted_correction = round_session.apply_confirmed_game(correction, allow_correction=True)
	assert accepted_base is not None and accepted_played is not None and accepted_correction is not None
	round_snapshot = round_session.apply_stream_events(
		(SimpleNamespace(kind="game", game=continued),),
		generation=1,
	)
	latest = round_snapshot.games["game0001"]

	announcements = []
	class SoundSink:
		def __init__(self):
			self.events = []

		def play(self, event, volume):
			self.events.append((event, volume))

	sound_sink = SoundSink()
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._broadcast_mode = True
	dlg._closing = False
	dlg.session = SpectatorSession("game0001")
	dlg.cursor = SpectatorCursor("game0001")
	dlg._broadcast_session = round_session
	dlg._last_snapshot = None
	dlg._speech_session_id = "broadcast-viewer"
	dlg._analysis_mode_state = SimpleNamespace(mode=InteractionMode.ANALYZE)
	dlg._analysis_branch = object()
	dlg._spectator_history = None
	dlg._pgn_text = ""
	dlg._time_control = None
	dlg.status_info = sys.modules["wx"].StaticText()
	dlg._ensure_position_source = lambda: None
	dlg._is_displaying_live_source = lambda: False
	dlg._render_position = lambda: None
	dlg._update_game_info = lambda _snapshot: None
	dlg._update_history_controls = lambda: None
	dlg._announce = lambda text, **_kwargs: announcements.append(text)
	dlg._sound_feedback = SoundFeedbackService(
		SoundCoordinator(sound_sink),
		SoundPreferencesStore({
			"enabled": True,
			"volume": 70,
			"theme": "chessbeacon",
			"customPackPath": "",
			"playHistory": False,
			"playHypothetical": True,
			"playVariations": False,
			"playResults": True,
			"playLowTime": True,
		}),
	)
	spectator_dialogs.WatchGameDialog.apply_broadcast_game(dlg, accepted_base)
	spectator_dialogs.WatchGameDialog.apply_broadcast_game(dlg, accepted_played)
	announcements.clear()

	spectator_dialogs.WatchGameDialog._apply_broadcast_round_snapshot(
		dlg,
		round_snapshot.generation,
		latest,
		round_snapshot.correction_games["game0001"],
		round_snapshot.correction_revisions["game0001"],
	)

	assert dlg._last_snapshot.fen == latest.fen
	assert dlg.cursor.validated_history().moves == latest.uci_moves
	assert len(announcements) == 1
	assert announcements[0] == "Black pawn e5."
	assert len(sound_sink.events) == 2
	assert all(event.cue is SoundCue.MOVE for event, _volume in sound_sink.events)
	assert sound_sink.events[0][0].event_id != sound_sink.events[1][0].event_id
	assert "e7e5" in sound_sink.events[1][0].event_id
	assert dlg.cursor.view.fen == broadcast_game_snapshot(latest).fen


def test_broadcast_viewer_preserves_other_game_analysis_anchor_across_correction_and_retry():
	from accessible_lichess.application.analysis_modes import AnalysisModeCoordinator, ViewSnapshot
	from accessible_lichess.application.interaction_mode import InteractionMode, InteractionModeState
	from accessible_lichess.lichess.broadcasts import (
		broadcast_game_snapshot,
		parse_broadcast_pgn,
	)
	from accessible_lichess.lichess.spectator_stream import SpectatorSession
	from accessible_lichess.sessions.broadcast_round import BroadcastRoundSession
	from accessible_lichess.sessions.spectator import SpectatorCursor, spectator_history_from_broadcast
	from accessible_lichess.ui import spectator_dialogs

	def game(game_id: str, moves: str) -> object:
		url = f"https://lichess.org/broadcast/event/round001/{game_id}"
		return parse_broadcast_pgn(
			f'[Event "Round"]\n[GameURL "{url}"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n'
			f"{moves} *\n"
		)

	class Service:
		def start(self):
			pass

		def close(self, join_timeout=1.0):
			pass

		def drain_events(self, limit=256):
			return ()

	base_other = game("game0001", "1. e4")
	correction_other = game("game0001", "1. d4")
	continued_other = game("game0001", "1. d4 d5")
	base_watched = game("game0002", "1. d4")
	continued_watched = game("game0002", "1. d4 Nf6")
	round_session = BroadcastRoundSession(lambda *_args: Service())
	old_generation = round_session.open_round(object(), "round001", account_id="user1")
	assert round_session.apply_confirmed_game(base_other) is not None
	assert round_session.apply_confirmed_game(base_watched) is not None
	correction = round_session.apply_confirmed_game(correction_other, allow_correction=True)
	assert correction is not None
	round_snapshot = round_session.apply_stream_events(
		(SimpleNamespace(kind="game", game=continued_other),), generation=old_generation
	)
	round_snapshot = round_session.apply_stream_events(
		(SimpleNamespace(kind="game", game=continued_watched),), generation=old_generation
	)
	latest_watched = round_snapshot.games["game0002"]

	cursor = SpectatorCursor("game0002")
	initial_snapshot = broadcast_game_snapshot(base_watched)
	assert cursor.install_snapshot_with_history(
		initial_snapshot, spectator_history_from_broadcast(base_watched)
	)
	mode = InteractionModeState()
	coordinator = AnalysisModeCoordinator(
		"broadcast-viewer",
		mode,
		get_source_position=lambda: (cursor.view.fen, cursor.view.position_id),
		get_view_snapshot=lambda: ViewSnapshot(
			"broadcast-viewer", cursor.view.position_id, cursor.view.fen, "e2", True
		),
		restore_view=lambda _snapshot: None,
		show_branch=lambda _branch: None,
		can_analyze=lambda: True,
		can_play=lambda: False,
		announce_mode=lambda _mode: None,
	)
	coordinator.set_mode(InteractionMode.ANALYZE)
	anchored_branch = coordinator.active_branch
	assert anchored_branch is not None
	anchored_branch.push_notation("Nf6")
	from dataclasses import replace
	cached_result = SimpleNamespace(fen=anchored_branch.current_fen, variations=("candidate",))
	anchored_branch._nodes[anchored_branch.current_node_id] = replace(
		anchored_branch.current_node, evaluation=cached_result
	)

	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._broadcast_mode = True
	dlg._closing = False
	dlg.session = SpectatorSession("game0002")
	dlg.cursor = cursor
	dlg._broadcast_session = round_session
	dlg._last_snapshot = initial_snapshot
	dlg._analysis_mode_state = mode
	dlg.analysis_modes = coordinator
	dlg._analysis_branch = anchored_branch
	dlg._analysis_result = cached_result
	dlg._speech_session_id = "broadcast-game0002"
	dlg._sound_feedback = None
	dlg._spectator_history = spectator_history_from_broadcast(base_watched)
	dlg._pgn_text = base_watched.pgn
	dlg._time_control = None
	dlg.status_info = sys.modules["wx"].StaticText()
	dlg._ensure_position_source = lambda: None
	dlg._is_displaying_live_source = lambda: False
	dlg._render_position = lambda: None
	dlg._update_game_info = lambda _snapshot: None
	dlg._update_history_controls = lambda: None
	dlg._announce = lambda *_args, **_kwargs: None
	dlg.engine_results = SimpleNamespace(Clear=lambda: None)
	dlg._variation_navigator = None
	dlg._view_snapshot_override = None
	dlg._before_workspace_branch_change = lambda: None
	dlg._analysis_move_origin = None
	dlg.analysis_orchestrator = AnalysisIntentStub()
	dlg._pending_engine_action = None
	dlg._variation_from_branch = False
	dlg._variation_root_fen = None
	dlg._variation_root_position_id = None
	dlg.engine_controller = SimpleNamespace(auto_analysis_enabled=False)
	dlg.analysis_status = sys.modules["wx"].StaticText()
	coordinator._show_branch_callback = lambda branch: setattr(dlg, "_analysis_branch", branch)
	cursor.subscribe_position_changes(
		lambda: spectator_dialogs.WatchGameDialog._on_view_position_changed(dlg)
	)

	correction_game = round_snapshot.correction_games["game0001"]
	correction_revision = round_snapshot.correction_revisions["game0001"]
	spectator_dialogs.WatchGameDialog._apply_broadcast_round_snapshot(
		dlg, old_generation, latest_watched, correction_game, correction_revision
	)

	assert dlg._last_snapshot.fen == broadcast_game_snapshot(latest_watched).fen
	assert dlg.cursor.view.fen == broadcast_game_snapshot(latest_watched).fen
	assert coordinator.active_branch is not anchored_branch
	assert coordinator.analysis_workspace.owns_branch(anchored_branch)
	assert anchored_branch.current_node.evaluation is cached_result

	assert round_session.mark_disconnected() is None
	assert round_session.retry() is True
	assert round_session.snapshot().generation == old_generation + 1
	stale = game("game0002", "1. d4 d5")
	before_stale = round_session.snapshot().games["game0002"]
	round_session.apply_stream_events(
		(SimpleNamespace(kind="game", game=stale),), generation=old_generation
	)
	assert round_session.snapshot().games["game0002"] == before_stale
	active_branch = coordinator.active_branch
	spectator_dialogs.WatchGameDialog._apply_broadcast_round_snapshot(
		dlg, old_generation, before_stale, correction_game, correction_revision
	)
	assert coordinator.active_branch is active_branch
	assert dlg._last_snapshot.fen == before_stale.fen


@pytest.mark.parametrize("exploring_engine_line", [False, True])
def test_live_spectator_arrival_advances_analysis_branch_and_preserves_previous_branch(exploring_engine_line):
	from accessible_lichess.application.analysis_modes import AnalysisModeCoordinator, ViewSnapshot
	from accessible_lichess.application.engine_line_viewer import EngineLineViewer
	from accessible_lichess.application.interaction_mode import InteractionMode, InteractionModeState
	from accessible_lichess.chess_core.board import BoardState
	from accessible_lichess.engine.models import Variation
	from accessible_lichess.lichess.spectator_stream import SpectatorPlayer, SpectatorSnapshot
	from accessible_lichess.sessions.spectator import SpectatorCursor
	from accessible_lichess.ui import spectator_dialogs

	start_fen = BoardState().fen
	after_e4 = BoardState()
	after_e4.push_uci("e2e4")
	cursor = SpectatorCursor("spectator-branch")
	initial = SpectatorSnapshot(
		"spectator-branch", start_fen, start_fen, 0, "started", None, None,
		SpectatorPlayer(), SpectatorPlayer(), "standard", "blitz", False, None, None, 1,
		history_fens=(start_fen,), history_moves=(),
	)
	assert cursor.update_live(initial)
	mode = InteractionModeState()
	displayed = []
	coordinator = AnalysisModeCoordinator(
		"broadcast-session",
		mode,
		get_source_position=lambda: (cursor.view.fen, cursor.view.position_id),
		get_view_snapshot=lambda: ViewSnapshot(
			"broadcast-session", cursor.view.position_id, cursor.view.fen, "e2", True
		),
		restore_view=lambda _snapshot: None,
		show_branch=displayed.append,
		can_analyze=lambda: True,
		can_play=lambda: False,
		announce_mode=lambda _mode: None,
	)
	coordinator.set_mode(InteractionMode.ANALYZE)
	old_branch = coordinator.active_branch
	assert old_branch is not None
	old_branch.push_notation("d4")
	next_position_id = f"spectator-branch:1:{after_e4.fen}"
	next_branch = coordinator.branch_for("broadcast-session", next_position_id, after_e4.fen)
	next_branch.push_notation("d5")
	from dataclasses import replace
	cached_result = SimpleNamespace(fen=next_branch.current_fen, variations=("candidate",))
	next_branch._nodes[next_branch.current_node_id] = replace(
		next_branch.current_node, evaluation=cached_result
	)

	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._closing = False
	class Results:
		def __init__(self):
			self.rows = []

		def Clear(self):
			self.rows.clear()

		def Set(self, rows):
			self.rows = list(rows)

		def SetSelection(self, _index):
			pass

	dlg.engine_results = Results()
	dlg._variation_navigator = None
	dlg._view_snapshot_override = None
	dlg._analysis_branch = old_branch
	dlg._focused_square = "e2"
	dlg.analysis_orchestrator = AnalysisIntentStub()
	dlg._focus_square = lambda _square: None
	dlg.analysis_orchestrator.set_branch_analysis_auto_enabled(False)
	dlg._analysis_mode_state = mode
	dlg.analysis_modes = coordinator
	coordinator._show_branch_callback = lambda branch: spectator_dialogs.WatchGameDialog._show_analysis_branch(
		dlg, branch
	)
	dlg._before_workspace_branch_change = lambda: None
	dlg._analysis_move_origin = "e2"
	dlg._can_analyze_mode = lambda: True
	dlg._engine_presenter = SimpleNamespace(variation=lambda variation, _fen: variation)
	dlg.cursor = cursor
	dlg._analysis_result = object()
	dlg._pending_engine_action = object()
	dlg._variation_from_branch = False
	dlg._variation_root_fen = None
	dlg._variation_root_position_id = None
	dlg.engine_controller = SimpleNamespace(auto_analysis_enabled=False)
	dlg.analysis_status = sys.modules["wx"].StaticText()
	renders = []
	dlg._render_position = lambda: renders.append(True)
	cursor.subscribe_position_changes(
		lambda: spectator_dialogs.WatchGameDialog._on_view_position_changed(dlg)
	)
	if exploring_engine_line:
		viewer = EngineLineViewer(
			old_branch.current_fen, (Variation(1, 0, None, ("d7d5",), ("d5",), 12),),
			old_branch.current_node.position_id,
		)
		coordinator.set_engine_line_viewer(viewer, origin_branch=old_branch)
		dlg._show_engine_line(viewer)
		assert viewer.move_forward()
		renders.clear()
	updated = SpectatorSnapshot(
		"spectator-branch", after_e4.fen, start_fen, 1, "started", "e2e4", False,
		SpectatorPlayer(), SpectatorPlayer(), "standard", "blitz", False, None, None, 2,
		history_fens=(start_fen, after_e4.fen), history_moves=("e2e4",),
	)
	assert cursor.update_live(updated)
	if exploring_engine_line:
		assert dlg._variation_navigator is viewer
		assert dlg._analysis_branch is old_branch
		dlg._announce = lambda _message: None
		assert dlg._return_from_line_preview()

	assert coordinator.active_branch is next_branch
	assert dlg._analysis_branch is next_branch
	assert cursor.view.following_live is True
	assert next_branch.root_fen == after_e4.fen
	assert next_branch.current_node.san == "d5"
	assert coordinator.analysis_workspace.owns_branch(old_branch)
	assert old_branch.current_node.san == "d4"
	assert dlg._analysis_result is cached_result
	assert dlg.engine_results.rows == ["candidate"]
	assert dlg._analysis_move_origin is None
	assert renders == [True]


def test_public_spectator_announces_and_sounds_latest_move_during_analysis(monkeypatch):
	from accessible_lichess.application.analysis_modes import AnalysisModeCoordinator, ViewSnapshot
	from accessible_lichess.application.interaction_mode import InteractionMode, InteractionModeState
	from accessible_lichess.application.sound_coordinator import SoundCoordinator
	from accessible_lichess.application.sound_events import SoundCue
	from accessible_lichess.application.sound_preferences import SoundPreferencesStore
	from accessible_lichess.chess_core.board import BoardState
	from accessible_lichess.lichess.spectator_stream import (
		SpectatorConnectionState,
		SpectatorPlayer,
		SpectatorSnapshot,
	)
	from accessible_lichess.presentation.sound_feedback_service import SoundFeedbackService
	from accessible_lichess.sessions.spectator import SpectatorCursor
	from accessible_lichess.ui import spectator_dialogs

	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	start = BoardState()
	start_fen = start.fen
	e4 = BoardState(start_fen)
	e4.push_uci("e2e4")
	e5 = BoardState(e4.fen)
	e5.push_uci("e7e5")
	nf3 = BoardState(e5.fen)
	nf3.push_uci("g1f3")
	nc6 = BoardState(nf3.fen)
	nc6.push_uci("b8c6")
	gap_position = BoardState(nc6.fen)
	gap_position.push_uci("f1b5")
	latest_a6 = BoardState(gap_position.fen)
	latest_a6.push_uci("a7a6")
	ba4 = BoardState(latest_a6.fen)
	ba4.push_uci("b5a4")
	nf6 = BoardState(ba4.fen)
	nf6.push_uci("g8f6")
	castle = BoardState(nf6.fen)
	castle.push_uci("e1g1")
	first = SpectatorSnapshot(
		"public01", e4.fen, start_fen, 1, "started", "e2e4", False,
		SpectatorPlayer(name="White"), SpectatorPlayer(name="Black"), "standard", "blitz", False,
		None, None, 1,
	)
	metadata = SpectatorSnapshot(
		"public01", e4.fen, start_fen, 2, "started", "e2e4", False,
		SpectatorPlayer(name="White"), SpectatorPlayer(name="Black"), "standard", "blitz", False,
		None, None, 2,
	)
	latest = SpectatorSnapshot(
		"public01", e5.fen, start_fen, 2, "started", "e7e5", False,
		SpectatorPlayer(name="White"), SpectatorPlayer(name="Black"), "standard", "blitz", False,
		None, None, 3,
	)
	intermediate = SpectatorSnapshot(
		"public01", gap_position.fen, start_fen, 5, "started", "f1b5", False,
		SpectatorPlayer(name="White"), SpectatorPlayer(name="Black"), "standard", "blitz", False,
		None, None, 4,
	)
	catchup = SpectatorSnapshot(
		"public01", latest_a6.fen, start_fen, 6, "started", "a7a6", False,
		SpectatorPlayer(name="White"), SpectatorPlayer(name="Black"), "standard", "blitz", False,
		None, None, 5,
	)

	class Stream:
		terminal_reason = None

		def __init__(self):
			self.snapshots = [metadata, latest]

		def get_snapshot(self, timeout=0):
			return self.snapshots.pop(0) if self.snapshots else None

	class SoundSink:
		def __init__(self):
			self.events = []

		def play(self, event, volume):
			self.events.append((event, volume))

	cursor = SpectatorCursor("public01")
	assert cursor.update_live(first)
	mode = InteractionModeState()
	analysis_allowed = [True]
	displayed_branches = []
	coordinator = AnalysisModeCoordinator(
		"public-session",
		mode,
		get_source_position=lambda: (cursor.view.fen, cursor.view.position_id),
		get_view_snapshot=lambda: ViewSnapshot(
			"public-session", cursor.view.position_id, cursor.view.fen, "e2", True
		),
		restore_view=lambda _snapshot: None,
		show_branch=displayed_branches.append,
		can_analyze=lambda: analysis_allowed[0],
		can_play=lambda: False,
		announce_mode=lambda _mode: None,
	)
	coordinator.set_mode(InteractionMode.ANALYZE)
	old_branch = coordinator.active_branch
	assert old_branch is not None
	old_branch.push_notation("d5")
	next_position_id = f"public01:2:{e5.fen}"
	next_branch = coordinator.branch_for("public-session", next_position_id, e5.fen)
	next_branch.push_notation("Nf3")
	sink = SoundSink()
	spoken = []
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._closing = False
	dlg._broadcast_mode = False
	dlg.cursor = cursor
	dlg.session = SimpleNamespace(
		connection_state=SpectatorConnectionState.CONNECTED,
		synchronized=True,
		clock_reading=None,
	)
	dlg.stream = Stream()
	dlg._last_connection = SpectatorConnectionState.CONNECTED
	dlg._last_snapshot = first
	dlg._last_clock_render_at = 0.0
	dlg._time_control = None
	dlg._spectator_history = None
	dlg._pgn_text = ""
	dlg._analysis_mode_state = mode
	dlg._analysis_branch = old_branch
	dlg.analysis_modes = coordinator
	dlg.analysis_source = SimpleNamespace(set_analysis_position=lambda *_args: None)
	dlg.analysis_orchestrator = AnalysisIntentStub()
	dlg._before_workspace_branch_change = lambda: None
	dlg.engine_results = sys.modules["wx"].ListBox()
	dlg._analysis_result = None
	dlg._pending_engine_action = None
	dlg._variation_navigator = None
	dlg._view_snapshot_override = None
	dlg._variation_from_branch = False
	dlg._variation_root_fen = None
	dlg._variation_root_position_id = None
	dlg.engine_controller = SimpleNamespace(auto_analysis_enabled=False)
	dlg.analysis_status = sys.modules["wx"].StaticText()
	dlg._speech_session_id = "public-viewer"
	dlg._sound_feedback = SoundFeedbackService(
		SoundCoordinator(sink),
		SoundPreferencesStore({
			"enabled": True,
			"volume": 70,
			"theme": "chessbeacon",
			"customPackPath": "",
			"playHistory": False,
			"playHypothetical": True,
			"playVariations": False,
			"playResults": True,
			"playLowTime": True,
		}),
	)
	dlg.connection_info = sys.modules["wx"].StaticText()
	dlg.status_info = sys.modules["wx"].StaticText()
	dlg._ensure_position_source = lambda: None
	dlg._is_displaying_live_source = lambda: False
	dlg._render_position = lambda: None
	dlg._update_game_info = lambda _snapshot: None
	dlg._update_history_controls = lambda: None
	dlg._reconcile_export_history = lambda: False
	dlg._request_history_reconciliation = lambda: None
	dlg._display_last_move = lambda: None
	dlg._announce = lambda text, **_kwargs: spoken.append(text)
	cursor.subscribe_position_changes(
		lambda: spectator_dialogs.WatchGameDialog._on_view_position_changed(dlg)
	)

	spectator_dialogs.WatchGameDialog._poll_stream(dlg, None)

	assert cursor.view.fen == e5.fen
	assert coordinator.active_branch is next_branch
	assert dlg._analysis_branch is next_branch
	assert next_branch.root_fen == e5.fen
	assert coordinator.analysis_workspace.owns_branch(old_branch)
	assert old_branch.current_node.san == "d5"
	assert spoken == ["Black pawn e5."]
	assert len(sink.events) == 1
	assert sink.events[0][0].cue is SoundCue.MOVE
	assert ":ply:2:e7e5:" in sink.events[0][0].event_id

	dlg.stream.snapshots.append(latest)
	spectator_dialogs.WatchGameDialog._poll_stream(dlg, None)
	assert spoken == ["Black pawn e5."]
	assert len(sink.events) == 1

	dlg.stream.snapshots.extend((intermediate, catchup))
	spectator_dialogs.WatchGameDialog._poll_stream(dlg, None)
	assert cursor.view.fen == latest_a6.fen
	assert spoken == ["Black pawn e5.", "Black pawn a6."]
	assert len(sink.events) == 2
	assert ":ply:6:a7a6:" in sink.events[-1][0].event_id

	gap_end = SpectatorSnapshot(
		"public01", ba4.fen, start_fen, 7, "started", "b5a4", False,
		SpectatorPlayer(name="White"), SpectatorPlayer(name="Black"), "standard", "blitz", False,
		None, None, 6,
	)
	latest_after_gap = SpectatorSnapshot(
		"public01", castle.fen, start_fen, 9, "started", "e1g1", False,
		SpectatorPlayer(name="White"), SpectatorPlayer(name="Black"), "standard", "blitz", False,
		None, None, 7,
	)
	dlg.stream.snapshots.extend((gap_end, latest_after_gap))
	spectator_dialogs.WatchGameDialog._poll_stream(dlg, None)
	assert spoken == ["Black pawn e5.", "Black pawn a6."]
	assert len(sink.events) == 2

	coordinator.set_mode(InteractionMode.VIEW)
	dlg._is_displaying_live_source = lambda: True
	transient_d5 = BoardState(castle.fen)
	transient_d5.push_uci("d7d5")
	corrected_b5 = BoardState(castle.fen)
	corrected_b5.push_uci("b7b5")
	corrected_bxb5 = BoardState(corrected_b5.fen)
	corrected_bxb5.push_uci("a4b5")
	transient_snapshot = SpectatorSnapshot(
		"public01", transient_d5.fen, start_fen, 10, "started", "d7d5", False,
		SpectatorPlayer(name="White"), SpectatorPlayer(name="Black"), "standard", "blitz", False,
		None, None, 8,
	)
	correction_snapshot = SpectatorSnapshot(
		"public01", corrected_b5.fen, start_fen, 10, "started", "b7b5", False,
		SpectatorPlayer(name="White"), SpectatorPlayer(name="Black"), "standard", "blitz", False,
		None, None, 9,
	)
	after_correction = SpectatorSnapshot(
		"public01", corrected_bxb5.fen, start_fen, 11, "started", "a4b5", False,
		SpectatorPlayer(name="White"), SpectatorPlayer(name="Black"), "standard", "blitz", False,
		None, None, 10,
	)
	dlg.stream.snapshots.extend((transient_snapshot, correction_snapshot, after_correction))
	spectator_dialogs.WatchGameDialog._poll_stream(dlg, None)
	assert len(sink.events) == 3
	assert ":ply:11:a4b5:" in sink.events[-1][0].event_id
	assert all(":ply:10:d7d5:" not in event.event_id for event, _volume in sink.events)

	coordinator.set_mode(InteractionMode.ANALYZE)
	analysis_allowed[0] = False
	policy_position = BoardState(after_correction.fen)
	policy_position.push_uci("d7d6")
	policy_update = SpectatorSnapshot(
		"public01", policy_position.fen, start_fen, 12, "started", "d7d6", False,
		SpectatorPlayer(name="White"), SpectatorPlayer(name="Black"), "standard", "blitz", False,
		None, None, 11,
	)
	dlg.stream.snapshots.append(policy_update)
	spectator_dialogs.WatchGameDialog._poll_stream(dlg, None)
	assert mode.mode is InteractionMode.VIEW
	assert dlg._last_snapshot is policy_update
	assert dlg._defer_live_render is False


def test_public_spectator_keeps_last_position_across_metadata_and_resets_after_correction():
	from accessible_lichess.chess_core.board import BoardState
	from accessible_lichess.lichess.spectator_stream import SpectatorSession
	from accessible_lichess.sessions.spectator import SpectatorCursor
	from accessible_lichess.ui.spectator_dialogs import _public_spectator_move_updates

	e4 = BoardState()
	e4.push_uci("e2e4")
	e5 = BoardState(e4.fen)
	e5.push_uci("e7e5")

	session = SpectatorSession("public01")
	assert session.apply_event({
		"id": "public01", "fen": e4.fen, "turns": 1, "lm": "e2e4", "status": "started",
	})
	joined = session.snapshot
	assert joined is not None
	assert session.apply_event({
		"id": "public01", "turns": 2, "status": "started",
		"players": {"white": {"user": {"name": "Alice"}}},
	})
	metadata = session.snapshot
	assert metadata is not None and metadata.fen == joined.fen and metadata.turns == joined.turns
	assert session.apply_event({"fen": e5.fen, "lm": "e7e5"})
	arrived = session.snapshot
	assert arrived is not None and arrived.fen == e5.fen and arrived.turns == 2

	cursor = SpectatorCursor("public01")
	assert cursor.update_live(joined)
	accepted = cursor.update_live_batch((replace(metadata, turns=2), replace(arrived, revision=3)))
	updates = _public_spectator_move_updates(joined, accepted)
	assert [(move.san, ply) for move, ply, _before, _after in updates] == [("e5", 2)]
	assert updates[0][2] == joined.fen
	assert updates[0][3] == arrived.fen

	base = BoardState()
	base.push_uci("e2e4")
	base.push_uci("d7d5")
	exd5 = BoardState(base.fen)
	exd5.push_uci("e4d5")
	nc3 = BoardState(base.fen)
	nc3.push_uci("b1c3")
	nf6 = BoardState(nc3.fen)
	nf6.push_uci("g8f6")

	corrected_session = SpectatorSession("public02")
	assert corrected_session.apply_event({
		"id": "public02", "fen": base.fen, "turns": 2, "lm": "d7d5", "status": "started",
	})
	before_correction = corrected_session.snapshot
	assert before_correction is not None
	assert corrected_session.apply_event({"fen": exd5.fen, "lm": "e4d5"})
	transient = corrected_session.snapshot
	assert transient is not None
	assert corrected_session.apply_event({"fen": nc3.fen, "lm": "b1c3"})
	correction = corrected_session.snapshot
	assert correction is not None
	assert corrected_session.apply_event({"fen": nf6.fen, "lm": "g8f6"})
	latest_after_correction = corrected_session.snapshot
	assert latest_after_correction is not None

	corrected_cursor = SpectatorCursor("public02")
	assert corrected_cursor.update_live(before_correction)
	accepted_corrections = corrected_cursor.update_live_batch((transient, correction, latest_after_correction))
	corrected_updates = _public_spectator_move_updates(before_correction, accepted_corrections)
	assert [(move.san, ply) for move, ply, _before, _after in corrected_updates] == [("Nf6", 4)]


def test_public_spectator_uses_relative_offset_for_midgame_join_history():
	from accessible_lichess.chess_core.board import BoardState
	from accessible_lichess.lichess.spectator_stream import SpectatorSession
	from accessible_lichess.sessions.spectator import SpectatorCursor
	from accessible_lichess.ui.spectator_dialogs import _public_spectator_move_updates

	e4 = BoardState()
	e4.push_uci("e2e4")
	e5 = BoardState(e4.fen)
	e5.push_uci("e7e5")
	nf3 = BoardState(e5.fen)
	nf3.push_uci("g1f3")

	session = SpectatorSession("public03")
	assert session.apply_event({"id": "public03", "fen": e4.fen, "turns": 1, "status": "started"})
	joined = session.snapshot
	assert joined is not None
	assert session.apply_event({"fen": e5.fen, "lm": "e7e5"})
	assert session.apply_event({"fen": nf3.fen, "lm": "g1f3"})
	latest = session.snapshot
	assert latest is not None
	assert latest.history_fens == (e4.fen, e5.fen, nf3.fen)
	assert latest.history_moves == ("e7e5", "g1f3")

	cursor = SpectatorCursor("public03")
	assert cursor.update_live(joined)
	accepted = cursor.update_live_batch((latest,))
	updates = _public_spectator_move_updates(joined, accepted)
	assert [(move.san, ply) for move, ply, _before, _after in updates] == [("e5", 2), ("Nf3", 3)]
	assert updates[-1][2] == e5.fen
	assert updates[-1][3] == nf3.fen


def test_history_retry_is_scheduled_by_poll_timer_without_another_stream_event(monkeypatch):
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import (
		SpectatorConnectionState,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorCursor

	now = [0.0]
	threads = []

	class FakeThread:
		def __init__(self, *, target, args, name, daemon):
			self.target = target
			self.args = args
			self.name = name
			self.daemon = daemon
			self.started = False
			threads.append(self)

		def start(self):
			self.started = True

	class EmptyStream:
		terminal_reason = None

		def get_snapshot(self, timeout=0):
			return None

	monkeypatch.setattr(spectator_dialogs, "monotonic", lambda: now[0])
	monkeypatch.setattr(spectator_dialogs.threading, "Thread", FakeThread)

	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._closing = False
	dlg._broadcast_mode = False
	dlg.cursor = SpectatorCursor("retry001")
	dlg.session = SimpleNamespace(
		connection_state=SpectatorConnectionState.CONNECTED,
		synchronized=True,
	)
	dlg.stream = EmptyStream()
	dlg._last_connection = SpectatorConnectionState.CONNECTED
	dlg._last_snapshot = None
	dlg._connection_revision = 0
	dlg._last_clock_render_at = float("-inf")
	dlg.status_info = sys.modules["wx"].StaticText()
	dlg.connection_info = sys.modules["wx"].StaticText()
	dlg._poll_stream(None)
	assert len(threads) == 1
	first_generation = threads[0].args[0]
	assert dlg.cursor.history_reconciliation.fail(first_generation, now=now[0])

	now[0] = 0.99
	dlg._poll_stream(None)
	assert len(threads) == 1
	now[0] = 1.0
	dlg._poll_stream(None)

	assert len(threads) == 2
	assert threads[1].args[0] == first_generation + 1
	assert all(thread.started for thread in threads)


@pytest.mark.parametrize("waiting_for_retry", [False, True])
def test_closing_spectator_cancels_history_fetch_or_scheduled_retry(monkeypatch, waiting_for_retry):
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorCursor

	class FakeThread:
		def __init__(self, **_kwargs):
			pass

		def start(self):
			pass

	monkeypatch.setattr(spectator_dialogs.threading, "Thread", FakeThread)
	cursor = SpectatorCursor("close001")
	generation = cursor.history_reconciliation.begin(0.0)
	assert generation is not None
	if waiting_for_retry:
		assert cursor.history_reconciliation.fail(generation, now=0.0)

	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._closing = False
	dlg.cursor = cursor
	dlg.workspace_session = SimpleNamespace(close=lambda: None)
	dlg.analysis_job_manager = SimpleNamespace(cancel_workspace=lambda _workspace: None)
	dlg._analysis_job_workspace_id = "close001"
	dlg.analysis_orchestrator = SimpleNamespace(close=lambda: None)
	dlg._unsubscribe_policy_revision = lambda: None
	dlg._unsubscribe_broadcast_session = lambda: None
	dlg._speech_session_id = "close001"
	dlg._speech = SimpleNamespace(
		foreground_session=None,
		invalidate_session=lambda _session: None,
		set_foreground_session=lambda _session: None,
	)
	dlg._sound_feedback = None
	dlg._timer = SimpleNamespace(Stop=lambda: None)
	dlg._unsubscribe_cursor = lambda: None
	dlg.position_source = None
	dlg.engine_exploration = SimpleNamespace(close=lambda: None)
	dlg._stop_branch_analysis = lambda *_args: None
	dlg.engine_controller = SimpleNamespace(release=lambda: None)
	dlg._engine_service = SimpleNamespace(shutdown=lambda: None)
	dlg.analysis_source = SimpleNamespace(close=lambda: None)
	dlg.stream = None
	dlg.IsModal = lambda: False
	event = SimpleNamespace(Skip=lambda: None)

	dlg._on_close(event)

	assert dlg._closing is True
	assert cursor.history_reconciliation.is_current(generation) is False
	assert cursor.history_reconciliation.is_fetching(generation) is False
	assert cursor.history_reconciliation.begin(10_000.0) is None


def test_history_retry_without_stream_event_eventually_installs_export(monkeypatch):
	from accessible_lichess.chess_core.board import BoardState
	from accessible_lichess.lichess.spectator import SpectatorPlayer
	from accessible_lichess.lichess.spectator_stream import (
		SpectatorConnectionState,
		SpectatorSnapshot,
	)
	from accessible_lichess.sessions.spectator import SpectatorCursor

	now = [0.0]
	threads = []
	start = BoardState()
	start_fen = start.fen
	start.push_uci("e2e4")
	current = SpectatorSnapshot(
		game_id="retry004",
		fen=start.fen,
		initial_fen=start_fen,
		turns=1,
		status="started",
		last_move="e2e4",
		last_move_capture=False,
		white=SpectatorPlayer(),
		black=SpectatorPlayer(),
		variant="standard",
		speed="blitz",
		rated=False,
		white_centiseconds=None,
		black_centiseconds=None,
		revision=1,
	)

	class FakeThread:
		def __init__(self, *, target, args, **_kwargs):
			self.target = target
			self.args = args
			threads.append(self)

		def start(self):
			self.target(*self.args)

	class EmptyStream:
		terminal_reason = None

		def get_snapshot(self, timeout=0):
			return None

	class Client:
		calls = 0

		def export_pgn(self, _game_id):
			self.calls += 1
			if self.calls == 1:
				raise OSError("temporary export failure")
			return '[Event "Retry"]\n\n1. e4 *\n'

	monkeypatch.setattr(spectator_dialogs, "monotonic", lambda: now[0])
	monkeypatch.setattr(spectator_dialogs.threading, "Thread", FakeThread)
	monkeypatch.setattr(spectator_dialogs.wx, "CallAfter", lambda callback, *args: callback(*args))
	cursor = SpectatorCursor("retry004")
	assert cursor.update_live(current)
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._closing = False
	dlg._broadcast_mode = False
	dlg.cursor = cursor
	dlg._client = Client()
	dlg.session = SimpleNamespace(game_id="retry004", connection_state=SpectatorConnectionState.CONNECTED, synchronized=True)
	dlg.stream = EmptyStream()
	dlg._last_connection = SpectatorConnectionState.CONNECTED
	dlg._last_snapshot = current
	dlg._last_clock_render_at = float("-inf")
	dlg._update_game_info = lambda _snapshot: None
	dlg.status_info = sys.modules["wx"].StaticText()
	dlg.connection_info = sys.modules["wx"].StaticText()
	dlg._render_position = lambda: None

	dlg._poll_stream(None)
	assert dlg._client.calls == 1
	assert cursor.history_reconciliation.state.value == "waiting_for_retry"

	now[0] = 1.0
	dlg._poll_stream(None)

	assert dlg._client.calls == 2
	assert len(threads) == 2
	assert cursor.history_reconciliation.state.value == "completed"
	assert cursor.view.history_complete is True
	assert cursor.view.history_available is True


def test_spectator_export_is_validated_against_latest_live_position_before_install(monkeypatch):
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator import SpectatorPlayer
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import SpectatorSnapshot
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
		SpectatorCursor,
		parse_spectator_history,
	)

	game_id = "retry002"
	start_fen = BoardState().fen
	after_e4 = BoardState()
	after_e4.push_uci("e2e4")
	after_e5 = BoardState(after_e4.fen)
	after_e5.push_uci("e7e5")
	current = SpectatorSnapshot(
		game_id,
		after_e5.fen,
		start_fen,
		2,
		"started",
		"e7e5",
		SpectatorPlayer(),
		SpectatorPlayer(),
		"standard",
		None,
		False,
		None,
		None,
		None,
		4,
	)

	cursor = SpectatorCursor(game_id)
	assert cursor.update_live(current)
	generation = cursor.history_reconciliation.begin(0.0)
	assert generation is not None
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._closing = False
	dlg.cursor = cursor
	dlg._last_snapshot = current
	dlg._spectator_history = None
	dlg._time_control = None
	dlg.status_info = sys.modules["wx"].StaticText()
	dlg._render_position = lambda: None
	monkeypatch.setattr(spectator_dialogs, "monotonic", lambda: 5.0)
	stale_history = parse_spectator_history('[Event "Old export"]\n\n1. e4 *\n')

	dlg._export_loaded('[Event "Old export"]\n\n1. e4 *\n', stale_history, generation)

	assert cursor.view.fen == current.fen
	assert cursor.view.history_available is False
	assert cursor.view.history_reconciliation_required is True
	assert cursor.history_reconciliation.state.value == "waiting_for_retry"


def test_history_export_rate_limit_uses_lichess_default_cooldown(monkeypatch):
	from accessible_lichess.lichess.client import LichessRateLimitError
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorCursor

	now = [100.0]
	monkeypatch.setattr(spectator_dialogs, "monotonic", lambda: now[0])
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	def rate_limited_export(_game_id):
		raise LichessRateLimitError(None)

	dlg._client = SimpleNamespace(export_pgn=rate_limited_export)
	dlg.session = SimpleNamespace(game_id="retry003")
	dlg.cursor = SpectatorCursor("retry003")
	generation = dlg.cursor.history_reconciliation.begin(now[0])
	assert generation is not None
	dlg._load_export(generation)

	assert dlg.cursor.history_reconciliation.state.value == "waiting_for_retry"
	assert dlg.cursor.history_reconciliation.retry_at == 160.0


def test_quiet_stream_clock_refresh_updates_only_the_label_projection(monkeypatch):
	from accessible_lichess.application.clock_models import (
		ClockFreshness,
		ClockReading,
		ClockSource,
		ClockState,
	)
	from accessible_lichess.lichess.spectator import SpectatorPlayer
	from accessible_lichess.lichess.spectator_stream import SpectatorConnectionState, SpectatorSnapshot
	from accessible_lichess.sessions.spectator import SpectatorCursor

	now = [0.0]
	monkeypatch.setattr(spectator_dialogs, "monotonic", lambda: now[0])
	fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
	snapshot = SpectatorSnapshot(
		game_id="clock001",
		fen=fen,
		initial_fen=fen,
		turns=0,
		status="started",
		last_move=None,
		last_move_capture=None,
		white=SpectatorPlayer(),
		black=SpectatorPlayer(),
		variant="standard",
		speed="blitz",
		rated=False,
		white_centiseconds=None,
		black_centiseconds=None,
		revision=4,
	)
	cursor = SpectatorCursor("clock001")
	assert cursor.update_live(snapshot)
	focus = object()

	class EmptyStream:
		terminal_reason = None

		def get_snapshot(self, timeout=0):
			return None

	class ClockSession:
		def clock_reading(self, game_id):
			return ClockReading(
				game_id=game_id,
				white_ms=60_000 - max(0, int(now[0] - 1.0)) * 1_000,
				black_ms=90_000,
				active_color="white",
				state=ClockState.ESTIMATED,
				freshness=ClockFreshness.ESTIMATED,
				source=ClockSource.OFFICIAL_BROADCAST,
				measurement_id=f"clock:{now[0]}",
				received_at=now[0],
				precision_ms=1_000,
			)

	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._closing = False
	dlg._broadcast_mode = True
	dlg._broadcast_connection_status = "connected"
	dlg.cursor = cursor
	dlg.stream = EmptyStream()
	dlg._broadcast_session = ClockSession()
	dlg.session = SimpleNamespace(
		connection_state=SpectatorConnectionState.CONNECTED,
		synchronized=True,
	)
	dlg._last_connection = SpectatorConnectionState.CONNECTED
	dlg._last_snapshot = snapshot
	dlg._last_clock_render_at = 0.0
	dlg._variation_navigator = None
	dlg._analysis_branch = None
	dlg._view_snapshot_override = None
	dlg._connection_revision = 0
	dlg._focused_square = focus
	dlg._sound_feedback = None
	dlg.game_info = sys.modules["wx"].StaticText()
	dlg.connection_info = sys.modules["wx"].StaticText()
	dlg._announce = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("clock ticks must not speak"))
	dlg._render_position = lambda: (_ for _ in ()).throw(AssertionError("clock ticks must not render the board"))
	position_before = cursor.view.position_id
	revision_before = cursor.view.revision

	labels = []
	for tick in (0.5, 1.0, 1.5, 2.0):
		now[0] = tick
		dlg._poll_stream(None)
		labels.append(dlg.game_info.GetLabel())

	assert labels[0] == ""
	assert "White 1:00" in labels[1] and labels[1] == labels[2]
	assert "White 0:59" in labels[3]
	assert cursor.view.position_id == position_before
	assert cursor.view.revision == revision_before
	assert dlg._focused_square is focus


def test_engine_line_navigation_feedback_matches_typed_shortcut_and_native_button(monkeypatch):
	from accessible_lichess.application.commands import CommandResult, NavigationEffect, parse_board_command
	from accessible_lichess.application.sound_events import FeedbackOrigin
	from accessible_lichess.chess_core.board import BoardState
	from accessible_lichess.controller.keyboard import KeyGesture, map_board_gesture
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog

	monkeypatch.setattr(spectator_dialogs.wx, "NOT_FOUND", -1, raising=False)
	record = BoardState().push_uci("g1f3")

	def invoke(adapter: str):
		spoken = []
		sounds = []

		class FakeWorkspace:
			def dispatch(self, command):
				assert command.name == "analysis_prev_line"
				return CommandResult(
					True,
					True,
					"Position 0 of 3 in this engine line.",
					navigation_effect=NavigationEffect.CHANGED,
					move=record,
				)

		dlg = SimpleNamespace(
			workspace_session=FakeWorkspace(),
			_last_command_presentation=None,
			_speech_session_id=f"line-{adapter}",
			_announce=spoken.append,
			_present_command_result=lambda result: spoken.append(result.message),
			_sound_feedback=SimpleNamespace(
				moves=lambda workspace_id, moves, **kwargs: sounds.append(
					(workspace_id, moves, kwargs["origin"])
				)
			),
		)
		dlg._run_workspace_command = lambda command: workspace_dialog.ChessDialog._run_workspace_command(dlg, command)
		if adapter == "typed":
			accepted = workspace_dialog.ChessDialog._execute_command(dlg, parse_board_command("prev line"))
		elif adapter == "keyboard":
			action = map_board_gesture(
				KeyGesture("A", shift=True, alt=True),
				board_focused=True,
				command_focused=False,
			)
			assert action is not None and action.workspace_command is not None
			accepted = dlg._run_workspace_command(action.workspace_command)
		else:
			accepted = workspace_dialog.ChessDialog._execute_semantic_action(dlg, "analysis_prev_line")
		return accepted, spoken, [(items, origin) for _workspace, items, origin in sounds]

	typed = invoke("typed")
	keyboard = invoke("keyboard")
	button = invoke("button")

	assert typed == keyboard == button
	assert typed[0] is True
	assert typed[1] == ["1. White knight f3. Position 0 of 3 in this engine line."]
	assert typed[2] == [((record,), FeedbackOrigin.VARIATION)]


def test_spectator_engine_line_navigation_uses_the_same_move_outcome_for_each_adapter():
	from accessible_lichess.application.commands import CommandResult, NavigationEffect, parse_board_command
	from accessible_lichess.application.sound_events import FeedbackOrigin
	from accessible_lichess.chess_core.board import BoardState
	from accessible_lichess.controller.keyboard import KeyGesture, map_board_gesture

	record = BoardState().push_uci("g1f3")

	def invoke(adapter: str):
		spoken = []
		sounds = []
		class FakeWorkspace:
			def dispatch(self, command):
				assert command.name == "analysis_prev_line"
				return CommandResult(
					True,
					True,
					"Position 0 of 3 in this engine line.",
					navigation_effect=NavigationEffect.CHANGED,
					move=record,
				)

		dlg = SimpleNamespace(
			workspace_session=FakeWorkspace(),
			_speech_session_id=f"spectator-line-{adapter}",
			_announce=spoken.append,
			_present_command_result=lambda result: spoken.append(result.message),
			_sound_feedback=SimpleNamespace(
				moves=lambda workspace_id, moves, **kwargs: sounds.append(
					(workspace_id, moves, kwargs["origin"])
				)
			),
		)
		dlg._run_workspace_command = lambda command: spectator_dialogs.WatchGameDialog._run_workspace_command(
			dlg, command
		)
		if adapter == "typed":
			accepted = spectator_dialogs.WatchGameDialog._execute_command(
				dlg, parse_board_command("prev line")
			)
		elif adapter == "keyboard":
			action = map_board_gesture(
				KeyGesture("A", shift=True, alt=True),
				board_focused=True,
				command_focused=False,
				spectator_mode=True,
			)
			assert action is not None and action.workspace_command is not None
			accepted = dlg._run_workspace_command(action.workspace_command)
		else:
			accepted = spectator_dialogs.WatchGameDialog._execute_semantic_action(
				dlg, "analysis_prev_line"
			)
		return accepted, spoken, [(items, origin) for _workspace, items, origin in sounds]

	typed = invoke("typed")
	keyboard = invoke("keyboard")
	button = invoke("button")
	assert typed == keyboard == button
	assert typed[1] == ["1. White knight f3. Position 0 of 3 in this engine line."]
	assert typed[2] == [((record,), FeedbackOrigin.VARIATION)]


def test_typed_last_move_command_matches_spectator_keyboard_query():
	from accessible_lichess.application.commands import parse_board_command
	from accessible_lichess.controller.keyboard import KeyGesture, map_board_gesture

	spoken = []
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._announce_last_move = lambda: spoken.append("last move")
	shortcut = map_board_gesture(
		KeyGesture("L"),
		board_focused=True,
		command_focused=False,
		spectator_mode=True,
	)
	assert shortcut is not None and shortcut.name == "announce_last_move"

	accepted = spectator_dialogs.WatchGameDialog._execute_command(
		dlg,
		parse_board_command("last"),
	)

	assert accepted is True
	assert spoken == ["last move"]


def test_online_poll_applies_queued_revisions_against_pinned_source_projection(monkeypatch):
	from accessible_lichess.application.position_sources import OnlineGamePositionSource
	from accessible_lichess.controller.controller import ChessController
	from accessible_lichess.lichess.models import MoveSubmissionState
	from accessible_lichess.lichess.online_session import OnlineGameSession
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog

	class API:
		def post(self, _path):
			return b""

	class QueueStream:
		terminal_reason = None

		def __init__(self, snapshots):
			self.snapshots = list(snapshots)

		def get_snapshot(self, timeout=0):
			return self.snapshots.pop(0) if self.snapshots else None

	controller = ChessController()
	controller.begin_online_game("game-1")
	session = OnlineGameSession(API(), "me", controller, monotonic=lambda: 100.0)
	session.apply_event({
		"type": "gameFull",
		"id": "game-1",
		"rated": True,
		"variant": {"key": "standard"},
		"clock": {"initial": 300, "increment": 2},
		"white": {"id": "me", "name": "Local"},
		"black": {"id": "opponent", "name": "Other"},
		"state": {"moves": "", "wtime": 300000, "btime": 300000, "status": "started"},
	})
	initial = session.snapshot
	assert initial is not None
	assert controller.apply_online_snapshot(initial)
	session.submit_move("e2e4")
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	first = session.snapshot
	session.apply_event({"type": "gameState", "moves": "e2e4 e7e5", "wtime": 299000, "btime": 299000, "status": "started"})
	latest = session.snapshot
	source = OnlineGamePositionSource(session, game_id="game-1")
	assert source.previous_position()
	assert source.previous_position()
	assert source.history_state.current_index == 0

	applied = []
	pending_announcements = []
	original_apply = controller.apply_online_snapshot
	def capture_apply(snapshot, *, displayed_fen=None):
		applied.append((snapshot.revision, displayed_fen))
		return original_apply(snapshot, displayed_fen=displayed_fen)
	controller.apply_online_snapshot = capture_apply
	dlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dlg._online_closed = False
	dlg._account_events = None
	dlg._game_session = session
	dlg._game_stream = QueueStream((first, latest))
	dlg._position_source = source
	dlg.controller = controller
	dlg.online_clock = sys.modules["wx"].StaticText()
	dlg._format_online_clock = lambda: "clock"
	dlg._clock_warnings = SimpleNamespace(warning=lambda *_args: None)
	dlg._last_game_connection = session.state
	dlg._last_account_connection = None
	dlg._last_online_snapshot = initial
	dlg._last_online_update_state = workspace_dialog.ChessDialog._online_game_update_state(initial)
	dlg._online_event_revision = 0
	dlg._sound_feedback = None
	dlg._announce = lambda *_args, **_kwargs: None
	dlg._announce_connection = lambda *_args, **_kwargs: None
	dlg._announce_pending_move = lambda item: pending_announcements.append(item.state)
	dlg._announce_online_moves = lambda *_args, **_kwargs: None
	dlg._render_all = lambda: None
	dlg._update_online_game_controls = lambda: None

	workspace_dialog.ChessDialog._poll_online(dlg, None)

	assert applied == [(first.revision, initial.fen), (latest.revision, initial.fen)]
	assert controller.fen == initial.fen
	assert source.current_position.fen == initial.fen
	assert source.history_state.live_index == len(latest.moves)
	assert source.history_state.current_index == 0
	assert source.move_writable is False
	assert session.pending_move.state is MoveSubmissionState.CONFIRMED
	assert pending_announcements == [MoveSubmissionState.CONFIRMED]
	source.close()


def test_online_poll_discards_queued_snapshot_after_source_replacement(monkeypatch):
	from accessible_lichess.application.position_sources import OnlineGamePositionSource
	from accessible_lichess.controller.controller import ChessController
	from accessible_lichess.lichess.online_session import OnlineGameSession
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog

	class API:
		def post(self, _path):
			return b""

	class QueueStream:
		terminal_reason = None

		def __init__(self, snapshots):
			self.snapshots = list(snapshots)

		def get_snapshot(self, timeout=0):
			return self.snapshots.pop(0) if self.snapshots else None

	def start_game(controller, game_id):
		controller.begin_online_game(game_id)
		session = OnlineGameSession(API(), "me", controller, monotonic=lambda: 100.0)
		session.apply_event({
			"type": "gameFull",
			"id": game_id,
			"rated": True,
			"variant": {"key": "standard"},
			"clock": {"initial": 300, "increment": 2},
			"white": {"id": "me", "name": "Local"},
			"black": {"id": "opponent", "name": "Other"},
			"state": {"moves": "", "wtime": 300000, "btime": 300000, "status": "started"},
		})
		return session

	controller = ChessController()
	session = start_game(controller, "game-1")
	initial = session.snapshot
	assert initial is not None and controller.apply_online_snapshot(initial)
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	first = session.snapshot
	controller2 = ChessController()
	other_session = start_game(controller2, "game-2")
	other_source = OnlineGamePositionSource(other_session, game_id="game-2")
	assert first is not None

	apply_calls = []
	dlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dlg._online_closed = False
	dlg._account_events = None
	dlg._game_session = session
	dlg._game_stream = QueueStream((first,))
	dlg._position_source = other_source
	dlg.controller = controller
	dlg.online_clock = sys.modules["wx"].StaticText()
	dlg._format_online_clock = lambda: "clock"
	dlg._clock_warnings = SimpleNamespace(warning=lambda *_args: None)
	dlg._last_game_connection = session.state
	dlg._last_account_connection = None
	dlg._last_online_snapshot = initial
	dlg._last_online_update_state = workspace_dialog.ChessDialog._online_game_update_state(initial)
	dlg._online_event_revision = 0
	dlg._sound_feedback = None
	dlg._announce = lambda *_args, **_kwargs: None
	dlg._announce_connection = lambda *_args, **_kwargs: None
	dlg._announce_pending_move = lambda *_args, **_kwargs: None
	dlg._render_all = lambda: None
	dlg._update_online_game_controls = lambda: None
	original_apply = controller.apply_online_snapshot
	controller.apply_online_snapshot = lambda snapshot, **kwargs: apply_calls.append(snapshot) or original_apply(
		snapshot, **kwargs
	)

	workspace_dialog.ChessDialog._poll_online(dlg, None)

	assert apply_calls == []
	assert controller.fen == initial.fen
	assert dlg._last_online_snapshot is initial
	assert other_source.current_position.fen == other_session.snapshot.fen
	other_source.close()


def test_online_poll_drains_confirmed_move_before_terminal_backlog(monkeypatch):
	from accessible_lichess.application.position_sources import OnlineGamePositionSource
	from accessible_lichess.controller.controller import ChessController
	from accessible_lichess.lichess.online_session import OnlineGameSession
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog

	class API:
		def post(self, _path):
			return b""

	class QueueStream:
		terminal_reason = None

		def __init__(self, snapshots):
			self.snapshots = list(snapshots)
			self.closed = False

		def get_snapshot(self, timeout=0):
			return self.snapshots.pop(0) if self.snapshots else None

		def close(self):
			self.closed = True

	class InlineThread:
		def __init__(self, *, target, **_kwargs):
			self.target = target

		def start(self):
			self.target()

	controller = ChessController()
	controller.begin_online_game("game-2")
	session = OnlineGameSession(API(), "me", controller, monotonic=lambda: 100.0)
	session.apply_event({
		"type": "gameFull",
		"id": "game-2",
		"rated": True,
		"variant": {"key": "standard"},
		"clock": {"initial": 300, "increment": 2},
		"white": {"id": "me", "name": "Local"},
		"black": {"id": "opponent", "name": "Other"},
		"state": {"moves": "", "wtime": 300000, "btime": 300000, "status": "started"},
	})
	initial = session.snapshot
	assert initial is not None and controller.apply_online_snapshot(initial)
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	move = session.snapshot
	session.apply_event({
		"type": "gameState",
		"moves": "e2e4",
		"wtime": 299000,
		"btime": 300000,
		"status": "mate",
		"winner": "white",
	})
	terminal = session.snapshot
	source = OnlineGamePositionSource(session, game_id="game-2")
	stream = QueueStream((move, terminal))
	applied = []
	original_apply = controller.apply_online_snapshot
	def capture_apply(snapshot, *, displayed_fen=None):
		applied.append(snapshot.revision)
		return original_apply(snapshot, displayed_fen=displayed_fen)
	controller.apply_online_snapshot = capture_apply
	dlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dlg._online_closed = False
	dlg._account_events = None
	dlg._game_session = session
	dlg._game_stream = stream
	dlg._position_source = source
	dlg.controller = controller
	dlg.online_clock = sys.modules["wx"].StaticText()
	dlg.online_game_status = sys.modules["wx"].StaticText()
	dlg._format_online_clock = lambda: "clock"
	dlg._clock_warnings = SimpleNamespace(warning=lambda *_args: None)
	dlg._last_game_connection = session.state
	dlg._last_account_connection = None
	dlg._last_online_snapshot = initial
	dlg._last_online_update_state = workspace_dialog.ChessDialog._online_game_update_state(initial)
	dlg._online_event_revision = 0
	dlg._current_game_id = "game-2"
	dlg._sound_feedback = None
	announcements = []
	dlg._announce = lambda text, **_kwargs: announcements.append(text)
	dlg._announce_connection = lambda *_args, **_kwargs: None
	dlg._announce_pending_move = lambda *_args, **_kwargs: None
	dlg._announce_online_moves = lambda *_args, **_kwargs: None
	dlg._render_all = lambda: None
	dlg._update_online_game_controls = lambda: None
	dlg._update_online_activity_surfaces = lambda: None
	dlg._update_online_action_controls = lambda: None
	dlg._persist_active_game_marker = lambda: None
	dlg.workspace_session = SimpleNamespace(dispatch=lambda _command: None)
	monkeypatch.setattr(workspace_dialog.threading, "Thread", InlineThread)
	workspace_dialog.ChessDialog._poll_online(dlg, None)

	assert applied == [move.revision, terminal.revision]
	assert controller.fen == terminal.fen
	assert controller.active_competitive_game_ids == frozenset()
	assert dlg._game_stream is None
	assert stream.closed is True
	assert dlg.online_game_status.GetLabel() == announcements[-1]
	source.close()


def test_online_poll_reconnects_without_losing_pinned_source_position(monkeypatch):
	from accessible_lichess.application.position_sources import OnlineGamePositionSource
	from accessible_lichess.controller.controller import ChessController
	from accessible_lichess.lichess.models import OnlineSessionState
	from accessible_lichess.lichess.online_session import OnlineGameSession
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog

	class API:
		def post(self, _path):
			return b""

	class QueueStream:
		terminal_reason = None

		def __init__(self):
			self.snapshots = []

		def get_snapshot(self, timeout=0):
			return self.snapshots.pop(0) if self.snapshots else None

	controller = ChessController()
	controller.begin_online_game("game-3")
	session = OnlineGameSession(API(), "me", controller, monotonic=lambda: 100.0)
	session.apply_event({
		"type": "gameFull",
		"id": "game-3",
		"rated": True,
		"variant": {"key": "standard"},
		"clock": {"initial": 300, "increment": 2},
		"white": {"id": "me", "name": "Local"},
		"black": {"id": "opponent", "name": "Other"},
		"state": {"moves": "", "wtime": 300000, "btime": 300000, "status": "started"},
	})
	initial = session.snapshot
	assert initial is not None and controller.apply_online_snapshot(initial)
	session.apply_event({"type": "gameState", "moves": "e2e4", "wtime": 299000, "btime": 300000, "status": "started"})
	before_reconnect = session.snapshot
	assert before_reconnect is not None and controller.apply_online_snapshot(before_reconnect)
	source = OnlineGamePositionSource(session, game_id="game-3")
	assert source.previous_position()
	stream = QueueStream()
	announcements = []
	apply_calls = []
	original_apply = controller.apply_online_snapshot
	def capture_apply(snapshot, *, displayed_fen=None):
		apply_calls.append((snapshot.revision, displayed_fen))
		return original_apply(snapshot, displayed_fen=displayed_fen)
	controller.apply_online_snapshot = capture_apply
	dlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dlg._online_closed = False
	dlg._account_events = None
	dlg._game_session = session
	dlg._game_stream = stream
	dlg._position_source = source
	dlg.controller = controller
	dlg.online_clock = sys.modules["wx"].StaticText()
	dlg._format_online_clock = lambda: "clock"
	dlg._clock_warnings = SimpleNamespace(warning=lambda *_args: None)
	dlg._last_game_connection = OnlineSessionState.PLAYING
	dlg._last_account_connection = None
	dlg._last_online_snapshot = before_reconnect
	dlg._last_online_update_state = workspace_dialog.ChessDialog._online_game_update_state(before_reconnect)
	dlg._online_event_revision = 0
	dlg._sound_feedback = None
	dlg._announce = lambda *_args, **_kwargs: None
	dlg._announce_connection = lambda announcement: announcements.append(announcement)
	dlg._announce_pending_move = lambda *_args, **_kwargs: None
	dlg._announce_online_moves = lambda *_args, **_kwargs: None
	dlg._render_all = lambda: None
	dlg._update_online_game_controls = lambda: None

	session.mark_reconnecting()
	workspace_dialog.ChessDialog._poll_online(dlg, None)
	assert session.state is OnlineSessionState.RECONNECTING
	assert apply_calls == []
	assert source.current_position.fen == initial.fen

	session.apply_event({"type": "gameState", "moves": "e2e4 e7e5", "wtime": 299000, "btime": 299000, "status": "started"})
	reconnected = session.snapshot
	assert reconnected is not None and session.state is OnlineSessionState.PLAYING
	stream.snapshots.append(reconnected)
	workspace_dialog.ChessDialog._poll_online(dlg, None)

	assert apply_calls == [(reconnected.revision, initial.fen)]
	assert controller.fen == initial.fen
	assert source.current_position.fen == initial.fen
	assert source.history_state.live_index == len(reconnected.moves)
	assert len(announcements) == 2
	source.close()


def test_authoritative_broadcast_correction_does_not_announce_as_a_live_move():
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import (
		broadcast_game_snapshot,
		parse_broadcast_pgn,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
		SpectatorCursor,
		spectator_history_from_broadcast,
	)

	def game(move_text: str, revision: int):
		parsed = parse_broadcast_pgn(
			'[Event "Round"]\n[GameURL "https://lichess.org/broadcast/event/round001/game0001"]\n'
			'[White "A"]\n[Black "B"]\n[Result "*"]\n\n'
			f"{move_text} *\n",
		)
		return replace(parsed, revision=revision)

	before = game("1. e4 e5", 1)
	corrected = game("1. d4 d5", 2)
	before_snapshot = broadcast_game_snapshot(before)
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._broadcast_mode = True
	dlg._closing = False
	dlg.session = SimpleNamespace(
		game_id=before.game_id,
		mark_connected=lambda: None,
		mark_synchronized=lambda: None,
	)
	dlg._broadcast_session = None
	dlg._last_snapshot = before_snapshot
	dlg._time_control = None
	dlg._speech_session_id = "viewer-test"
	dlg.cursor = SpectatorCursor(before.game_id)
	assert dlg.cursor.install_snapshot_with_history(before_snapshot, spectator_history_from_broadcast(before))
	dlg._is_displaying_live_source = lambda: True
	dlg._ensure_position_source = lambda: None
	dlg.position_source = object()
	dlg._render_position = lambda: None
	dlg._update_game_info = lambda _snapshot: None
	dlg._update_history_controls = lambda: None
	dlg.status_info = sys.modules["wx"].StaticText()
	def unexpected_feedback(*_args, **_kwargs):
		raise AssertionError("authoritative correction must not produce live-move feedback")

	dlg._announce = unexpected_feedback
	dlg._sound_feedback = SimpleNamespace(moves=unexpected_feedback, cue=unexpected_feedback)
	dlg.apply_broadcast_game(corrected, authoritative_correction=True)

	assert dlg.cursor.view.fen == corrected.fen


def test_watch_game_clock_label_uses_recorded_history_and_ignores_the_engine_temp_board():
	from accessible_lichess.lichess.spectator import SpectatorPlayer
	from accessible_lichess.lichess.spectator_stream import SpectatorSnapshot
	from accessible_lichess.sessions.spectator import SpectatorCursor, parse_spectator_history

	history = parse_spectator_history(
		'[Event "Clocked game"]\n\n'
		'1. e4 {[%clk 0:04:58]} e5 {[%clk 0:04:57]} *\n'
	)
	cursor = SpectatorCursor("abcd1234")
	assert cursor.load_history(history, expected_fen=history.fens[-1])
	cursor.update_live(
		SpectatorSnapshot(
			"abcd1234", history.fens[-1], history.fens[0], 2, "started", "e7e5",
			SpectatorPlayer(), SpectatorPlayer(), "standard", None, False, None, None, None, 1,
		)
	)
	assert cursor.previous_move()
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg.cursor = cursor
	dlg._broadcast_mode = False
	dlg._variation_navigator = None
	dlg._analysis_branch = None
	dlg._view_snapshot_override = None
	dlg.session = SimpleNamespace(clock_reading=None)

	historical = dlg._clock_text(SimpleNamespace(game_id="abcd1234"))
	assert "Historical clocks at move 1" in historical
	assert "White 4:58" in historical

	dlg._variation_navigator = object()
	# A temporary engine board has no clock of its own; the label stays bound to
	# the game position instead of disappearing.
	assert "Historical clocks at move 1" in dlg._clock_text(SimpleNamespace(game_id="abcd1234"))
	assert "White 4:58" in dlg._clock_text(SimpleNamespace(game_id="abcd1234"))
	dlg._variation_navigator = None
	dlg._analysis_branch = object()
	assert "Historical clocks at move 1" in dlg._clock_text(SimpleNamespace(game_id="abcd1234"))
	dlg._analysis_branch = None
	dlg._view_snapshot_override = object()
	assert "Historical clocks at move 1" in dlg._clock_text(SimpleNamespace(game_id="abcd1234"))


def test_spectator_sync_command_reports_following_or_review_distance():
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._last_snapshot = SimpleNamespace(fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 41")
	dlg._broadcast_mode = False
	dlg._broadcast_session = None
	dlg.session = SimpleNamespace(connection_state=SimpleNamespace(value="connected"), synchronized=True)
	dlg._variation_navigator = None
	dlg._analysis_branch = None
	dlg._analysis_mode_state = SimpleNamespace(mode=None)
	dlg._view_snapshot_override = None
	spoken = []
	dlg._announce = lambda text, **_kw: spoken.append(text)

	dlg.cursor = SimpleNamespace(
		position_available=True,
		view=SimpleNamespace(
			following_live=True,
			full_move_number=41,
			side_to_move="white",
			plies_behind_live=0,
			history_reconciliation_required=False,
		),
	)
	dlg._announce_live_position_status()
	assert "Following the latest confirmed position, move 41, white to move." in spoken[-1]
	assert "connected and synchronized" in spoken[-1]

	dlg.cursor.view = SimpleNamespace(
		following_live=False,
		full_move_number=40,
		side_to_move="black",
		plies_behind_live=1,
		history_reconciliation_required=False,
	)
	dlg._announce_live_position_status()
	assert "Reviewing move 40, black to move, 1 ply behind" in spoken[-1]
	assert "latest confirmed position, move 41" in spoken[-1]
	assert "Use live to return" in spoken[-1]

	dlg.cursor.view.plies_behind_live = 3
	dlg._announce_live_position_status()
	assert "Reviewing move 40, black to move, 3 plies behind" in spoken[-1]


def test_watch_game_clock_commands_reach_clock_announcer():
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	announced = []
	dlg._announce_clock = lambda *, live=False: announced.append(live)

	assert dlg._execute_command(parse_board_command("clock")) is True
	assert dlg._execute_command(parse_board_command("clock live")) is True
	assert announced == [False, True]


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


def test_broadcast_poll_does_not_replace_round_stream_connection_status():
	wx_mod = sys.modules["wx"]
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._broadcast_mode = True
	dlg._closing = False
	dlg.connection_info = wx_mod.StaticText()
	dlg.retry_broadcast_button = None
	dlg._on_retry_broadcast = None
	dlg.set_broadcast_connection_status("Disconnected.", retry_available=True, retry_connecting=False)

	connected = SimpleNamespace(value="connected")
	dlg._last_connection = connected
	dlg.session = SimpleNamespace(connection_state=connected, synchronized=True)
	dlg.stream = None
	dlg._last_snapshot = None
	dlg._connection_revision = 0
	dlg._sound_feedback = None

	dlg._poll_stream(None)

	assert dlg.connection_info.GetLabel() == "Broadcast connection: Disconnected."


def test_broadcast_rejects_shorter_stale_pgn_history(monkeypatch):
	dlg = _make_bare_broadcast_dialog()
	created: list[_FakeRoundService] = []

	def _factory(client, round_id):
		svc = _FakeRoundService(client, round_id, [])
		created.append(svc)
		return svc

	monkeypatch.setattr(dlg._round_session, "_service_factory", _factory)
	snapshots = []
	dlg._watcher = SimpleNamespace(
		set_broadcast_connection_status=lambda *_a, **_kw: None,
	)

	assert dlg._start_round_stream(object(), "round-1") is True
	dlg._round_session.subscribe(snapshots.append)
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
	assert snapshots[-1].games["g1"].uci_moves == longer.uci_moves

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
	assert dlg._round_session.snapshot().revision == 1
	assert snapshots[-1].games["g1"].uci_moves == longer.uci_moves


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


def test_event_selection_and_filter_preserve_round_stream_and_prevent_stale_refill(monkeypatch):
	dlg = _make_bare_broadcast_dialog()
	created: list[_FakeRoundService] = []

	def _factory(client, round_id):
		svc = _FakeRoundService(client, round_id, [])
		created.append(svc)
		return svc

	monkeypatch.setattr(dlg._round_session, "_service_factory", _factory)
	wx_mod = sys.modules["wx"]
	dlg.event_filter_input = SimpleNamespace(GetValue=lambda: "")
	dlg.tournament_list = wx_mod.ListBox()
	dlg.round_list = wx_mod.ListBox()
	dlg.load_round_button = wx_mod.Button(label="Load round")
	dlg._all_tournaments = (
		SimpleNamespace(id="t1", name="Event 1", description=None, label="Event 1", rounds=()),
		SimpleNamespace(
			id="t2",
			name="Event 2",
			description=None,
			label="Event 2",
			rounds_complete=True,
			rounds=(
				BroadcastRound("round002", "Round 2", "round-2", "https://lichess.org", False),
			),
		),
	)
	dlg._tournaments = dlg._all_tournaments
	dlg._result_source = "public list"

	assert dlg._start_round_stream(object(), "round-1") is True
	svc1 = created[0]
	game = BroadcastGame(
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

	# Highlighting another event preserves the committed round and its confirmed games.
	dlg.tournament_list.SetSelection(1)
	dlg._on_tournament_selected(None)
	assert dlg._round_session.active_service is svc1
	assert dlg._active_round_id == "round-1"
	assert dlg._games == {}
	assert dlg.game_list.GetCount() == 0
	svc1.events.append(SimpleNamespace(kind="game", game=game))
	dlg._poll_round_stream(None)
	assert dlg._games == {game.game_id: game}
	assert dlg.game_list.GetCount() == 1

	# Filtering only changes the event projection; the opened round remains active.
	svc2 = svc1
	dlg._apply_local_filter()
	assert dlg._round_session.active_service is svc2
	assert dlg._active_round_id == "round-1"
	assert dlg._games == {game.game_id: game}

	# Explicitly loading another round retires the old stream; late old events cannot refill it.
	assert dlg._start_round_stream(object(), "round-3") is True
	svc3 = created[1]
	dlg.round_list.Set(["Round 2"])
	dlg.round_list.SetSelection(0)
	dlg._on_round_selected(None)
	assert dlg._round_session.active_service is svc3
	assert dlg._active_round_id == "round-3"
	assert dlg.load_round_button.IsEnabled() is True
	svc2.events.append(SimpleNamespace(kind="game", game=game))
	dlg._poll_round_stream(None)
	assert dlg._games == {}
	assert dlg.game_list.GetCount() == 0


def test_round_game_and_command_filtering_update_status_preserve_color_and_clear_cleanly():
	from accessible_lichess.application.broadcast_browser import BroadcastBrowserController
	from accessible_lichess.application.operations import OperationCoordinator

	dlg = _make_bare_broadcast_dialog()
	wx_mod = sys.modules["wx"]

	class _Choice(wx_mod.Window):
		def __init__(self, selection=0):
			super().__init__()
			self._sel = selection

		def GetSelection(self):
			return self._sel

		def SetSelection(self, sel):
			self._sel = sel

	class _Text(wx_mod.Window):
		def __init__(self, text=""):
			super().__init__()
			self._text = text

		def GetValue(self):
			return self._text

		def SetValue(self, v):
			self._text = v
			handler = self._bindings.get(wx_mod.EVT_TEXT)
			if handler is not None:
				handler(None)

		def ChangeValue(self, v):
			self._text = v

	ctrl = BroadcastBrowserController(
		SimpleNamespace(list_official=lambda *_a, **_k: ()),
		OperationCoordinator("filter-test"),
	)
	dlg._controller = ctrl
	dlg._speech_session_id = "filter-test"
	spoken = []
	dlg._speech = SimpleNamespace(
		cancel_and_speak=lambda *_a, **_k: None,
		announce=lambda event, *_a, **_k: spoken.append(event.text),
	)
	del dlg._set_status
	dlg.status = wx_mod.StaticText()
	dlg.tournament_list = wx_mod.ListBox()
	dlg._event_rows = broadcast_dialog.AccessibleListAdapter(dlg.tournament_list)
	dlg.event_filter_input = _Text()
	dlg.event_status_choice = _Choice()
	dlg.event_sort_choice = _Choice()
	dlg.round_filter_input = _Text()
	dlg.round_status_choice = _Choice()
	dlg.round_sort_choice = _Choice()
	dlg.game_filter_input = _Text()
	dlg.game_status_choice = _Choice()
	dlg.game_color_choice = _Choice()
	dlg.game_sort_choice = _Choice()
	dlg.command_input = _Text()
	dlg.clear_filters_button = wx_mod.Button(label="Clear filters")
	dlg.open_event_button = wx_mod.Button()
	dlg.event_details_button = wx_mod.Button()
	dlg.load_round_button = wx_mod.Button()
	dlg.export_round_button = wx_mod.Button()
	dlg.watch_button = wx_mod.Button()
	dlg.game_details_button = wx_mod.Button()
	dlg.previous_game_button = wx_mod.Button()
	dlg.next_game_button = wx_mod.Button()

	r1 = BroadcastRound("r1", "Round 1", "r1", "https://lichess.org/b/e/r1", False, finished_at=100)
	r2 = BroadcastRound("r2", "Round 2", "r2", "https://lichess.org/b/e/r2", True)
	dlg._all_rounds = (r1, r2)
	dlg._browser_page = "rounds"
	dlg._round_rows.render(tuple(
		broadcast_dialog.AccessibleListItem(r.id, r.name) for r in dlg._all_rounds
	))
	dlg._round_rows.select("r1")

	# Filter rounds by Live: status updates to round counts, fallback selects r2, load enabled
	dlg.round_status_choice.SetSelection(1)
	dlg._on_round_filter(None)
	assert [r.id for r in dlg._rounds] == ["r2"]
	assert dlg._round_rows.selected_id() == "r2"
	assert dlg.load_round_button.IsEnabled() is True
	assert "1 of 2 rounds" in dlg.status.GetLabel()

	# Games page: command 'player gukesh color white' keeps color="white" even without EVT_TEXT loss
	g1 = BroadcastGame("g1", "Gukesh", "Carlsen", "fen", (), (), None, "*", "*", revision=1)
	g2 = BroadcastGame("g2", "Carlsen", "Gukesh", "fen", (), (), None, "1-0", "*", revision=1)
	dlg._games = {"g1": g1, "g2": g2}
	dlg._browser_page = "games"
	dlg.command_input.ChangeValue("player gukesh color white")
	dlg._run_broadcast_command()
	assert dlg.command_input.GetValue() == ""
	assert [g.game_id for g in dlg._visible_games] == ["g1"]
	assert dlg._game_filter.color == "white"
	assert dlg.game_color_choice.GetSelection() == 1
	assert "1 of 2 games" in dlg.status.GetLabel()

	# Clear filters resets all controls, sort choices, and announces cleared state
	dlg._clear_filters()
	assert len(dlg._rounds) == 2
	assert len(dlg._visible_games) == 2
	assert dlg.round_status_choice.GetSelection() == 0
	assert dlg.game_color_choice.GetSelection() == 0
	assert "Filters cleared." in dlg.status.GetLabel()


def test_opening_event_stops_on_rounds_and_direct_back_focuses_events(monkeypatch):
	dlg = _make_bare_broadcast_dialog()
	wx_mod = sys.modules["wx"]
	focus_log: list[object] = []
	dlg.tournament_list.SetFocus = lambda: focus_log.append("events")
	dlg.round_list.SetFocus = lambda: focus_log.append("rounds")
	dlg.back_button = wx_mod.Button()
	auto_calls: list[object] = []
	monkeypatch.setattr(wx_mod, "CallAfter", lambda fn, *args: auto_calls.append((fn, args)))

	round_item = BroadcastRound("round-1", "Round 1", "round-1", "https://lichess.org/b/e/r1", True)
	event = broadcast_dialog.BroadcastTournament(
		"event-1", "Event 1", "event-1", "https://lichess.org/b/e", (round_item,), default_round_id="round-1"
	)
	dlg._all_tournaments = (event,)
	dlg._tournaments = (event,)
	dlg._controller.set_events((event,), source=DiscoverySource.PUBLIC_INDEX)
	dlg._show_event_rounds(event, focus=True)

	# Broadcast > Events > Rounds: must stop at rounds and NOT auto-jump into games
	assert dlg._browser_page == "rounds"
	assert dlg._controller.state.navigation.page.value == "rounds"
	assert dlg._round_rows.selected_id() == "round-1"
	assert auto_calls == []
	assert focus_log[-1] == "rounds"

	# Direct round open from EVENTS: GAMES -> Back goes to EVENTS and focuses tournament_list, not hidden round_list
	dlg._controller.back()
	assert dlg._controller.state.navigation.page.value == "events"
	dlg._controller.open_round("round-1")
	dlg._browser_page = "games"
	dlg._navigate_back()
	assert dlg._browser_page == "events"
	assert focus_log[-1] == "events"


def test_game_update_replaces_only_its_visible_row(monkeypatch):
	dlg = _make_bare_broadcast_dialog()
	services = []
	monkeypatch.setattr(
		dlg._round_session,
		"_service_factory",
		lambda client, round_id: services.append(_FakeRoundService(client, round_id, [])) or services[-1],
	)
	assert dlg._start_round_stream(object(), "round-1")
	service = services[0]
	first = _make_game("g1", revision=1)
	service.events.append(SimpleNamespace(kind="game", game=first))
	dlg._poll_round_stream(None)
	set_calls = dlg.game_list._set_calls
	updated = replace(first, uci_moves=("e2e4", "e7e5"), revision=2)
	service.events.append(SimpleNamespace(kind="game", game=updated))
	dlg._poll_round_stream(None)
	assert dlg.game_list._set_calls == set_calls
	assert dlg.game_list.GetCount() == 1


def test_browser_status_uses_stable_session_scoped_speech_identity(monkeypatch):
	from accessible_lichess.presentation.speech import SpeechCoordinator

	spoken = []
	monkeypatch.setattr(spectator_dialogs, "_deliver_speech_message", lambda message, _priority: spoken.append(message))
	speech = SpeechCoordinator()
	speech.set_foreground_session("broadcast-browser")
	broadcast_dialog._announce_browser_status(
		speech, "Three events loaded.", source="official-broadcast-browser", session_id="broadcast-browser"
	)
	broadcast_dialog._announce_browser_status(
		speech, "Three events loaded.", source="official-broadcast-browser", session_id="broadcast-browser"
	)

	assert spoken == ["Three events loaded."]


def test_browser_keyboard_enter_and_escape_follow_list_and_page_semantics(monkeypatch):
	dlg = _make_bare_broadcast_dialog()
	dlg.back_button = sys.modules["wx"].Button()
	dlg._controller.set_events((SimpleNamespace(id="event-1"),), source=DiscoverySource.PUBLIC_INDEX)
	dlg._controller.highlight_event("event-1")
	dlg._controller.commit_event()
	dlg._controller.open_round("round-1")
	dlg._browser_page = "games"
	dlg._update_back_control()
	assert dlg.back_button.GetLabel() == "Back to rounds"
	dlg._navigate_back()
	assert dlg._browser_page == "rounds"
	dlg._navigate_back()
	assert dlg._browser_page == "events"

	calls = []
	dlg._open_selected_event = lambda: calls.append("event")
	dlg._load_selected_round = lambda: calls.append("round")
	dlg._watch_selected_game = lambda: calls.append("game")
	monkeypatch.setattr(sys.modules["wx"].Window, "FindFocus", staticmethod(lambda: dlg.round_list))
	dlg._on_key(SimpleNamespace(GetKeyCode=lambda: sys.modules["wx"].WXK_RETURN, Skip=lambda: None))
	assert calls == ["round"]
	monkeypatch.setattr(sys.modules["wx"].Window, "FindFocus", staticmethod(lambda: None))
	dlg._on_key(SimpleNamespace(GetKeyCode=lambda: sys.modules["wx"].WXK_RETURN, Skip=lambda: None))
	assert calls == ["round"]


def test_watching_game_keeps_browser_on_games_page_while_viewer_is_modal(monkeypatch):
	dlg = _make_bare_broadcast_dialog()
	game = _make_game("game-1")
	dlg._games = {game.game_id: game}
	dlg._visible_games = (game,)
	dlg._preferences = None
	dlg.game_list = SimpleNamespace(GetSelection=lambda: 0)
	dlg._controller.set_games((game,))
	dlg._controller.highlight_game(game.game_id)
	dlg._controller.open_round("round-1")
	assert dlg._controller.state.navigation.page.value == "games"

	page_seen_by_viewer = []

	class Viewer:
		def set_broadcast_connection_status(self, *_args, **_kwargs):
			pass

		def ShowModal(self):
			page_seen_by_viewer.append(dlg._controller.state.navigation.page.value)

		def Destroy(self):
			pass

	dlg._viewer_factory = lambda *_args: Viewer()
	monkeypatch.setattr(broadcast_dialog, "_restore_modal_focus", lambda *_args: None)

	dlg._watch_selected_game()

	assert page_seen_by_viewer == ["games"]
	assert dlg._controller.state.navigation.page.value == "games"


def test_first_arriving_game_is_selected_and_watchable(monkeypatch):
	dlg = _make_bare_broadcast_dialog()
	first = _make_game("game-1")
	second = _make_game("game-2")
	dlg._active_round_id = "round-1"
	dlg.game_list = sys.modules["wx"].ListBox()
	dlg._game_rows = AccessibleListAdapter(dlg.game_list)
	dlg.watch_button = sys.modules["wx"].Button()
	dlg.game_details_button = sys.modules["wx"].Button()
	dlg.previous_game_button = sys.modules["wx"].Button()
	dlg.next_game_button = sys.modules["wx"].Button()
	dlg._set_round_connection_status = lambda *_args, **_kwargs: None

	dlg._on_round_session_snapshot(SimpleNamespace(
		round_id="round-1",
		games={first.game_id: first, second.game_id: second},
		state=SimpleNamespace(value="connected"),
	))

	assert dlg.game_list.GetSelection() == 0
	assert dlg._game_rows.selected_id() == "game-1"
	assert dlg._controller.state.game_selection.highlighted_id == "game-1"
	assert dlg.watch_button.IsEnabled()
	assert dlg.game_details_button.IsEnabled()


def test_official_broadcasts_dialog_reconnecting_preserves_last_confirmed_state(monkeypatch) -> None:
	_ensure_fake_wx_and_nvda()

	class FakeService:
		def __init__(self, _client, _round_id):
			self.events = []
			self.closed = False

		def start(self):
			pass

		def drain_events(self, limit=256):
			out = tuple(self.events)
			self.events.clear()
			return out[:limit]

		def close(self):
			self.closed = True

	dlg = _make_bare_broadcast_dialog()
	monkeypatch.setattr(dlg._round_session, "_service_factory", FakeService)
	assert dlg._start_round_stream(object(), "round-1") is True
	svc = dlg._round_session.active_service

	game = BroadcastGame(
		game_id="game-1",
		white="White",
		black="Black",
		result="*",
		fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
		fens=("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",),
		last_move_san="e4",
		pgn='[Event "E"]\n\n1. e4 *',
		uci_moves=("e2e4",),
		revision=1,
	)
	svc.events.append(SimpleNamespace(kind="game", game=game))
	dlg._poll_round_stream(None)
	assert "game-1" in dlg._games
	assert dlg.game_list.GetCount() == 1

	svc.events.append(SimpleNamespace(kind="reconnecting", message="Reconnecting to broadcast stream (attempt 1 of 3)..."))
	dlg._poll_round_stream(None)
	assert "Reconnecting." in dlg._round_connection_status
	assert "game-1" in dlg._games
	assert dlg.game_list.GetCount() == 1

	svc.events.append(SimpleNamespace(kind="complete"))
	dlg._poll_round_stream(None)
	assert "Stream ended." in dlg._round_connection_status
	assert "game-1" in dlg._games


def test_official_broadcasts_dialog_reconnected_restores_connected_status_without_duplicate_game_update(
	monkeypatch,
) -> None:
	_ensure_fake_wx_and_nvda()

	class FakeService:
		def __init__(self, _client, _round_id):
			self.events = []
			self.closed = False

		def start(self):
			pass

		def drain_events(self, limit=256):
			out = tuple(self.events)
			self.events.clear()
			return out[:limit]

		def close(self):
			self.closed = True

	dlg = _make_bare_broadcast_dialog()
	monkeypatch.setattr(dlg._round_session, "_service_factory", FakeService)
	assert dlg._start_round_stream(object(), "round-1") is True
	svc = dlg._round_session.active_service

	game = BroadcastGame(
		game_id="game-1",
		white="White",
		black="Black",
		result="*",
		fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
		fens=("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",),
		last_move_san="e4",
		pgn='[Event "E"]\n\n1. e4 *',
		uci_moves=("e2e4",),
		revision=1,
	)
	svc.events.append(SimpleNamespace(kind="game", game=game))
	dlg._poll_round_stream(None)
	assert dlg._round_session.snapshot().revision == 1

	svc.events.append(SimpleNamespace(kind="reconnecting", message="Reconnecting to broadcast stream (attempt 1 of 3)..."))
	dlg._poll_round_stream(None)
	assert "Reconnecting." in dlg._round_connection_status

	svc.events.append(SimpleNamespace(kind="reconnected", message="Reconnected to broadcast stream."))
	dlg._poll_round_stream(None)
	assert dlg._round_connection_status == "Connected."
	assert dlg._round_session.snapshot().revision == 1
	assert dlg._round_retry_connecting is False
	assert dlg._round_retry_available is False


@pytest.mark.parametrize("engine_preview_open", [False, True])
def test_watch_dialog_batches_midgame_stream_burst_into_single_announcement(engine_preview_open: bool) -> None:
	import json

	from accessible_lichess.application.sound_coordinator import SoundCoordinator
	from accessible_lichess.application.sound_events import SoundCue, SoundPreferences
	from accessible_lichess.lichess.spectator_stream import SpectatorSession
	from accessible_lichess.presentation.sound_feedback_service import SoundFeedbackService
	from accessible_lichess.sessions.spectator import SpectatorCursor

	from tests.support.headless_workspace import RecordingSoundSink

	_ensure_fake_wx_and_nvda()
	fixture = (
		Path(__file__).resolve().parents[1]
		/ "fixtures"
		/ "lichess"
		/ "real"
		/ "game_stream_midgame_bullet.ndjson"
	)
	events = [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines() if line.strip()]
	session = SpectatorSession("24WZaDdO")
	snapshots = []
	for ev in events:
		if session.apply_event(ev) and session.snapshot is not None:
			snapshots.append(session.snapshot)

	class FakeStream:
		def __init__(self, items):
			self._items = list(items)
			self.terminal_reason = None

		def get_snapshot(self, timeout=0):
			return self._items.pop(0) if self._items else None

	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._broadcast_mode = False
	dlg._closing = False
	dlg._sound_feedback = None
	dlg.session = session
	dlg.cursor = SpectatorCursor("24WZaDdO")
	dlg.stream = FakeStream(snapshots[:1] if engine_preview_open else snapshots)
	dlg.position_source = object()
	dlg._last_snapshot = None
	dlg._last_connection = None
	dlg._last_clock_render_at = float("inf")
	dlg._connection_revision = 0
	dlg._spectator_history = None
	dlg._time_control = None
	dlg._analysis_mode_state = SimpleNamespace(mode=None)
	dlg._variation_navigator = None
	dlg._view_snapshot_override = None
	dlg._ensure_position_source = lambda: None
	dlg._reconcile_export_history = lambda: True
	dlg._is_displaying_live_source = lambda: False
	dlg._display_last_move = lambda: None
	renders = []
	dlg._render_position = lambda: renders.append(True)
	spoken = []
	dlg._announce = lambda text, **_kw: spoken.append(text)
	dlg.status_info = sys.modules["wx"].StaticText()
	dlg.connection_info = sys.modules["wx"].StaticText()

	dlg._poll_stream(None)

	assert len(renders) == 1
	assert len(spoken) == 1
	assert "Game loaded." in spoken[0]
	if engine_preview_open:
		preview = object()
		dlg._variation_navigator = preview
		dlg._speech_session_id = "public-preview"
		sounds = RecordingSoundSink()
		dlg._sound_feedback = SoundFeedbackService(SoundCoordinator(sounds), SimpleNamespace(current=SoundPreferences))
		dlg.stream = FakeStream(snapshots[1:])
		spoken.clear()
		dlg._poll_stream(None)
		assert dlg._variation_navigator is preview
		expected = (
			"Live game. White pawn d4. Black knight f6. White knight f3. Black pawn e6. "
			"White bishop g5. Black bishop e7. White bishop h4. Black castles kingside. White pawn c3. "
			"Black pawn c5. White pawn e3. Black pawn b6. White knight d2. Black bishop b7. "
			"White rook c1. Black pawn d6. White bishop d3. Black knight d7. White castles kingside. "
			"Black queen c7. White queen e2. Black pawn e5. White pawn captures the black pawn on e5."
		)
		assert spoken == [expected]
		assert [event.cue for event, _ in sounds.events] == [SoundCue.CAPTURE]
	assert dlg.cursor.view.history_available is True
	assert dlg.cursor.view.ply == 23

def test_save_pgn_runs_as_a_runtime_task(monkeypatch, tmp_path):
	"""The dialog's save action must not download and write on a worker thread."""
	import threading
	import time

	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog
	from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import (
		ApplicationRuntime,
	)

	runtime = ApplicationRuntime(name="ChessBeaconSavePgnRuntime")
	runtime.start()
	target = tmp_path / "game.pgn"
	calls = []
	announcements = []

	class Exports:
		async def save_pgn_async(self, game_id, path, *, account_id=None):
			calls.append((game_id, path, account_id))
			target.write_text("[Event \"Saved\"]\n\n1. e4 *\n", encoding="utf-8")

	dlg = SimpleNamespace(
		_platform=SimpleNamespace(runtime=runtime),
		_online_closed=False,
		_online_worker_slots=threading.Semaphore(2),
		_online_workers_lock=threading.Lock(),
		_online_submissions=set(),
		_announce_online_action=announcements.append,
		_announce=announcements.append,
	)

	# The task announces through wx.CallAfter; run it inline so the test is
	# deterministic without a UI loop.
	monkeypatch.setattr(
		workspace_dialog.wx, "CallAfter", lambda callback, *args: callback(*args), raising=False
	)
	try:
		started = workspace_dialog.ChessDialog._start_pgn_save_task(
			dlg, Exports(), "game0001", str(target), "me"
		)

		assert started is True
		deadline = time.monotonic() + 5.0
		while time.monotonic() < deadline and not announcements:
			time.sleep(0.005)
		assert calls == [("game0001", str(target), "me")]
		assert target.exists()
		assert announcements == [f"PGN saved to {target}."]
		# The admission slot and the tracked submission are released by the task.
		assert dlg._online_submissions == set()
		assert dlg._online_worker_slots.acquire(blocking=False) is True
		dlg._online_worker_slots.release()
	finally:
		runtime.shutdown(timeout=2.0)

def test_engine_manager_preferences_refresh_analysis_workspace(monkeypatch):
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog

	class Planner:
		policy = None
		def update_policy(self, policy) -> None:
			self.policy = policy

	policy = object()
	refreshes = []
	dlg = SimpleNamespace(
		engine_results=object(),
		_engine_announcements=Planner(),
		_update_engine_analysis_controls=lambda: refreshes.append(True),
		engine_settings=SimpleNamespace(
			current=lambda: SimpleNamespace(announcements=policy)
		),
	)

	workspace_dialog.ChessDialog._refresh_engine_controls_from_store(dlg)

	assert dlg._engine_announcements.policy is policy
	assert refreshes == [True]


def test_game_action_dispatches_from_the_latest_offline_session_state(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.sessions.models import SessionAction
	from accessible_lichess.ui.workspace_dialog import ChessDialog

	dlg = ChessDialog.__new__(ChessDialog)
	dlg.session = SimpleNamespace(
		snapshot=SimpleNamespace(actions=frozenset({SessionAction.PAUSE})),
		settings=SimpleNamespace(analysis_only=False),
	)
	performed = []
	dlg._toggle_pause = lambda: performed.append("pause")
	dlg._restart_game = lambda: performed.append("restart")

	ChessDialog._perform_game_action(dlg)
	dlg.session.snapshot = SimpleNamespace(actions=frozenset({SessionAction.RESTART}))
	ChessDialog._perform_game_action(dlg)

	assert performed == ["pause", "restart"]


def test_analysis_button_dispatches_from_current_engine_work_state(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.application.interaction_mode import InteractionMode
	from accessible_lichess.engine.models import AnalysisStatus
	from accessible_lichess.ui.workspace_dialog import ChessDialog

	dlg = ChessDialog.__new__(ChessDialog)
	dlg.engine_controller = SimpleNamespace(auto_analysis_enabled=False)
	dlg.analysis_orchestrator = AnalysisIntentStub(active_search_id=None)
	dlg.analysis_orchestrator.set_branch_analysis_auto_enabled(False)
	dlg.engine_exploration = SimpleNamespace(has_active_job=False)
	dlg.engine_service = SimpleNamespace(get_analysis_status=lambda: status[0])
	dlg.controller = SimpleNamespace(interaction_mode=InteractionMode.VIEW)
	status = [AnalysisStatus.IDLE]
	performed = []
	dlg._start_engine_analysis = lambda _event=None: performed.append("start")
	dlg._stop_workspace_analysis = lambda: performed.append("stop")

	ChessDialog._activate_engine_analysis_toggle(dlg)
	status[0] = AnalysisStatus.ANALYZING
	ChessDialog._activate_engine_analysis_toggle(dlg)

	assert performed == ["start", "stop"]


def test_square_inspection_uses_actual_focused_button_when_branch_cursor_is_stale(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	import chess
	from accessible_lichess.application.interaction_mode import InteractionMode
	from accessible_lichess.chess_core.board import BoardState
	from accessible_lichess.ui.workspace_dialog import ChessDialog

	dialog = ChessDialog.__new__(ChessDialog)
	dialog.controller = SimpleNamespace(
		interaction_mode=InteractionMode.ANALYZE,
		board=BoardState(chess.STARTING_FEN),
		focused_square="e4",
		move_origin=None,
	)
	dialog._analysis_branch = SimpleNamespace(board=chess.Board(chess.STARTING_FEN))
	dialog._analysis_square = "a2"
	dialog._analysis_move_origin = None
	dialog._variation_navigator = None
	dialog._focused_button_coordinate = lambda: "e4"
	dialog.square_buttons = {"e4": SimpleNamespace(SetFocus=lambda: None)}
	dialog._square_inspection_repeat = None
	commands = []
	dialog._run_workspace_command = lambda command, **_kwargs: commands.append(command) or True
	dialog._announce = lambda *_args, **_kwargs: None

	ChessDialog._inspect_focused_square(dialog)

	assert dialog._analysis_square == "e4"
	assert len(commands) == 1
	assert commands[0].spatial_query is not None
	assert chess.square_name(commands[0].spatial_query.square) == "e4"
	assert dialog.controller.board.fen == chess.STARTING_FEN
	assert dialog.controller.focused_square == "e4"


def test_square_inspection_preserves_focused_preview_square(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	import chess
	from accessible_lichess.application.interaction_mode import InteractionMode
	from accessible_lichess.chess_core.board import BoardState
	from accessible_lichess.ui.workspace_dialog import ChessDialog

	focus = ["e4"]
	commands = []

	class Button:
		def SetFocus(self):
			focus[0] = "e4"

	dialog = ChessDialog.__new__(ChessDialog)
	dialog.controller = SimpleNamespace(
		interaction_mode=InteractionMode.ANALYZE,
		board=BoardState(chess.STARTING_FEN),
		move_origin=None,
		focused_square="e4",
	)
	dialog._analysis_branch = SimpleNamespace(board=chess.Board(chess.STARTING_FEN))
	dialog._variation_navigator = SimpleNamespace(board=chess.Board(chess.STARTING_FEN))
	dialog._variation_square = "a3"
	dialog._analysis_square = "a2"
	dialog._analysis_move_origin = None
	dialog._square_inspection_repeat = None
	dialog.square_buttons = {"e4": Button()}
	dialog._focused_button_coordinate = lambda: focus[0]

	def dispatch(command, **_kwargs):
		commands.append(command)
		focus[0] = "a3"
		return True
	dialog._run_workspace_command = dispatch
	dialog._announce = lambda *_args, **_kwargs: None

	ChessDialog._inspect_focused_square(dialog)

	assert dialog._variation_square == "e4"
	assert focus[0] == "e4"
	assert commands[0].spatial_query is not None
	assert chess.square_name(commands[0].spatial_query.square) == "e4"


def test_square_inspection_details_are_announced_without_opening_a_report_viewer(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.application.commands import BoardCommand, CommandResult
	from accessible_lichess.ui.workspace_dialog import ChessDialog

	announcements = []
	dialog = ChessDialog.__new__(ChessDialog)
	dialog.workspace_session = SimpleNamespace(
		dispatch=lambda _command: CommandResult(
			True,
			True,
			"Concise facts.",
			report=SimpleNamespace(contents="Expanded tactical facts."),
		)
	)
	dialog._announce = lambda text, **_kwargs: announcements.append(text)

	accepted = ChessDialog._run_workspace_command(
		dialog,
		BoardCommand("inspect_threats"),
		_report_inline=True,
	)

	assert accepted is True
	assert announcements == ["Expanded tactical facts."]


def test_best_move_query_in_preview_starts_search_for_preview_position(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	import chess
	from accessible_lichess.chess_core.board import BoardState
	from accessible_lichess.ui.workspace_dialog import ChessDialog

	searches = []
	dialog = ChessDialog.__new__(ChessDialog)
	displayed_fen = chess.Board().fen()
	dialog.controller = SimpleNamespace(board=BoardState(chess.STARTING_FEN))
	dialog._variation_navigator = SimpleNamespace(board=chess.Board(chess.STARTING_FEN))
	dialog.analysis_orchestrator = SimpleNamespace(
		pending_engine_action=None,
		active_position_request=None,
	)
	dialog._current_engine_result = lambda **_kwargs: None
	dialog._request_candidate_search = lambda rank, action="best_move": searches.append((rank, action)) or True

	assert ChessDialog._announce_best_move(dialog, move_only=True)
	assert searches == [(1, "best_move_only")]

	dialog.analysis_orchestrator.active_position_request = SimpleNamespace(
		target=SimpleNamespace(fen=displayed_fen),
	)
	searches.clear()
	assert ChessDialog._announce_best_move(dialog, move_only=True)
	assert searches == []


def test_workspace_and_spectator_dialogs_share_read_only_viewer_for_inspection_reports(monkeypatch):
	from accessible_lichess.application.commands import CommandResult, parse_board_command
	from accessible_lichess.application.inspection_spec import InspectionReport

	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import line_document_view, spectator_dialogs, workspace_dialog

	shown: list[tuple[object, str, str, str | None]] = []
	monkeypatch.setattr(
		line_document_view,
		"show_read_only_document",
		lambda parent, title, contents, *, copy_text=None: shown.append((parent, title, contents, copy_text)),
	)
	report = InspectionReport("Rank 4", "Rank 4 details", "Rank 4 details")

	class FakeWorkspace:
		def dispatch(self, command):
			assert command.name == "inspect"
			assert command.argument == "rank"
			assert command.details is True
			return CommandResult(True, True, "Rank 4.", report=report)

	ws_spoken: list[str] = []
	ws_dlg = SimpleNamespace(
		workspace_session=FakeWorkspace(),
		_last_command_presentation=None,
		_speech_session_id="ws-inspect",
		_announce=ws_spoken.append,
		_sound_feedback=None,
	)
	ws_dlg._present_command_result = lambda result: workspace_dialog.ChessDialog._present_command_result(
		ws_dlg, result
	)
	ws_dlg._run_workspace_command = lambda command: workspace_dialog.ChessDialog._run_workspace_command(
		ws_dlg, command
	)

	sp_spoken: list[str] = []
	sp_dlg = SimpleNamespace(
		workspace_session=FakeWorkspace(),
		_speech_session_id="sp-inspect",
		_announce=sp_spoken.append,
		_sound_feedback=None,
	)
	sp_dlg._present_command_result = lambda result: spectator_dialogs.WatchGameDialog._present_command_result(
		sp_dlg, result
	)
	sp_dlg._run_workspace_command = lambda command: spectator_dialogs.WatchGameDialog._run_workspace_command(
		sp_dlg, command
	)

	assert workspace_dialog.ChessDialog._execute_command(ws_dlg, parse_board_command("rank 4 details")) is True
	assert spectator_dialogs.WatchGameDialog._execute_command(sp_dlg, parse_board_command("rank 4 details")) is True
	assert shown == [
		(ws_dlg, "Rank 4", "Rank 4 details", "Rank 4 details"),
		(sp_dlg, "Rank 4", "Rank 4 details", "Rank 4 details"),
	]


def test_help_entry_points_open_shared_viewer_without_post_close_speech(monkeypatch):
	from accessible_lichess.application.commands import parse_board_command
	from accessible_lichess.ui import (
		broadcast_dialog,
		line_document_view,
		spectator_dialogs,
		workspace_dialog,
	)

	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	monkeypatch.setattr(spectator_dialogs.wx, "NOT_FOUND", -1, raising=False)

	opened: list[tuple[object, str, str, str | None]] = []
	monkeypatch.setattr(
		line_document_view,
		"show_read_only_document",
		lambda parent, title, contents, *, copy_text=None: opened.append((parent, title, contents, copy_text)),
	)

	ws_spoken: list[str] = []
	ws_dlg = SimpleNamespace(
		workspace_session=SimpleNamespace(),
		_last_command_presentation=None,
		_speech_session_id="ws-help",
		_announce=ws_spoken.append,
		_sound_feedback=None,
	)
	ws_dlg._present_command_result = lambda result: workspace_dialog.ChessDialog._present_command_result(
		ws_dlg, result
	)
	ws_dlg._run_workspace_command = lambda command: workspace_dialog.ChessDialog._run_workspace_command(
		ws_dlg, command
	)

	for cmd in ("help", "help line", "help all"):
		result = workspace_dialog.ChessDialog._execute_command(ws_dlg, parse_board_command(cmd))
		assert result.accepted and result.report is not None
		ws_dlg._present_command_result(result)
	workspace_dialog.ChessDialog._read_command_help(ws_dlg)
	assert ws_spoken == []

	bad_result = workspace_dialog.ChessDialog._execute_command(ws_dlg, parse_board_command("help teleport"))
	assert bad_result.accepted is False and bad_result.report is None
	ws_dlg._present_command_result(bad_result)
	assert len(ws_spoken) == 1 and "Did you mean" not in ws_spoken[0] and "Available topics:" in ws_spoken[0]

	sp_spoken: list[str] = []
	sp_dlg = SimpleNamespace(
		_speech_session_id="sp-help",
		_announce=sp_spoken.append,
		_broadcast_mode=False,
		session=SimpleNamespace(game_id="arena-1"),
	)
	sp_dlg._help_title_prefix = lambda: spectator_dialogs.WatchGameDialog._help_title_prefix(sp_dlg)
	sp_dlg._present_command_result = lambda result: spectator_dialogs.WatchGameDialog._present_command_result(
		sp_dlg, result
	)
	for cmd in ("help", "help navigation", "help all"):
		result = spectator_dialogs.WatchGameDialog._execute_command(sp_dlg, parse_board_command(cmd))
		assert result.accepted and result.report is not None
		sp_dlg._present_command_result(result)
	spectator_dialogs.WatchGameDialog._read_command_help(sp_dlg)
	spectator_dialogs.WatchGameDialog._open_context_help(sp_dlg)
	assert sp_spoken == []

	bc_watch_dlg = SimpleNamespace(
		_speech_session_id="bc-watch-help",
		_announce=sp_spoken.append,
		_broadcast_mode=True,
		session=SimpleNamespace(game_id="bc-game-99"),
	)
	bc_watch_dlg._help_title_prefix = lambda: spectator_dialogs.WatchGameDialog._help_title_prefix(bc_watch_dlg)
	bc_watch_dlg._present_command_result = lambda result: spectator_dialogs.WatchGameDialog._present_command_result(
		bc_watch_dlg, result
	)
	bc_cmd_res = spectator_dialogs.WatchGameDialog._execute_command(bc_watch_dlg, parse_board_command("help"))
	assert bc_cmd_res.accepted and bc_cmd_res.report is not None
	bc_watch_dlg._present_command_result(bc_cmd_res)
	spectator_dialogs.WatchGameDialog._open_context_help(bc_watch_dlg)
	assert sp_spoken == []

	restricted_result = spectator_dialogs.WatchGameDialog._execute_command(sp_dlg, parse_board_command("help moves"))
	assert restricted_result.accepted is False and restricted_result.report is None
	sp_dlg._present_command_result(restricted_result)
	assert len(sp_spoken) == 1 and "Available topics:" in sp_spoken[0]

	bc_spoken: list[str] = []
	bc_dlg = SimpleNamespace(
		_speech=SimpleNamespace(announce=lambda event, _deliver: bc_spoken.append(event.text)),
		_speech_session_id="bc-help",
		_navigate_back=lambda: None,
	)
	monkeypatch.setattr(broadcast_dialog.wx, "WXK_F1", 340, raising=False)
	monkeypatch.setattr(broadcast_dialog.wx.Window, "FindFocus", staticmethod(lambda: None), raising=False)
	f1_event = SimpleNamespace(
		GetKeyCode=lambda: 340,
		AltDown=lambda: False,
		ControlDown=lambda: False,
		ShiftDown=lambda: False,
	)
	broadcast_dialog.OfficialBroadcastsDialog._on_key(bc_dlg, f1_event)
	assert bc_spoken == []

	wl_spoken: list[str] = []
	wl_dlg = SimpleNamespace(
		_speech=SimpleNamespace(announce=lambda event, _deliver: wl_spoken.append(event.text)),
		_speech_session_id="wl-help",
		FindFocus=lambda: None,
	)
	monkeypatch.setattr(spectator_dialogs.wx, "WXK_RETURN", 13, raising=False)
	monkeypatch.setattr(spectator_dialogs.wx, "WXK_NUMPAD_ENTER", 370, raising=False)
	monkeypatch.setattr(spectator_dialogs.wx, "WXK_F1", 340, raising=False)
	spectator_dialogs.WatchLiveDialog._on_key(wl_dlg, f1_event)
	assert wl_spoken == []

	monkeypatch.setitem(
		sys.modules,
		"globalPluginHandler",
		types.SimpleNamespace(GlobalPlugin=type("GlobalPlugin", (), {})),
	)
	monkeypatch.setitem(sys.modules, "gui", types.SimpleNamespace(mainFrame=None))
	monkeypatch.setitem(sys.modules, "scriptHandler", types.SimpleNamespace(script=lambda **_kw: (lambda fn: fn)))
	import globalPlugins.accessibleLichess.accessible_lichess.ui.line_document_view as nvda_line_view
	import globalPlugins.accessibleLichess.nvda_integration as nvda_mod

	monkeypatch.setattr(
		nvda_line_view,
		"show_read_only_document",
		lambda parent, title, contents, *, copy_text=None: opened.append((parent, title, contents, copy_text)),
	)
	menu_calls: list[str] = []
	app_spoken: list[str] = []
	fake_menu = SimpleNamespace(IsShown=lambda: True, focus=lambda: menu_calls.append("menu_focus"))
	fake_open_button = SimpleNamespace(name="open_button")
	fake_offline = SimpleNamespace(IsShown=lambda: True)
	from accessible_lichess.application.activity_registry import ActivityRegistry

	workspace_registry = ActivityRegistry({"offline": lambda: fake_offline})
	workspace_registry.install("offline", fake_offline)
	plugin = SimpleNamespace(
		_menu=fake_menu,
		_workspace_registry=workspace_registry,
		_WORKSPACE_ACTIVITIES={nvda_mod.Activity.OFFLINE: "offline"},
		_announce_application=app_spoken.append,
	)
	plugin._help_parent = lambda activity: nvda_mod.GlobalPlugin._help_parent(plugin, activity)
	monkeypatch.setattr(nvda_mod.wx, "CallAfter", lambda fn, *a: fn(*a), raising=False)
	monkeypatch.setattr(nvda_mod.wx.Window, "FindFocus", staticmethod(lambda: fake_open_button), raising=False)
	nvda_mod.GlobalPlugin._show_context_help(plugin, nvda_mod.Activity.MAIN_MENU)
	assert menu_calls == []  # Preserves button focus instead of forcing activity_list focus.
	monkeypatch.setattr(nvda_mod.wx.Window, "FindFocus", staticmethod(lambda: None), raising=False)
	nvda_mod.GlobalPlugin._show_context_help(plugin, nvda_mod.Activity.MAIN_MENU)
	assert menu_calls == ["menu_focus"]
	nvda_mod.GlobalPlugin._show_context_help(plugin, nvda_mod.Activity.OFFLINE)
	assert app_spoken == []

	assert [item[0] for item in opened] == [
		ws_dlg, ws_dlg, ws_dlg, ws_dlg,
		sp_dlg, sp_dlg, sp_dlg, sp_dlg, sp_dlg,
		bc_watch_dlg, bc_watch_dlg,
		bc_dlg,
		wl_dlg,
		fake_menu,
		fake_menu,
		fake_offline,
	]
	assert opened[0][1] == "Command help"
	assert opened[1][1] == "Command help: Ranked exploration"
	assert opened[2][1] == "All command help"
	assert opened[4][1] == "Watch Game command help"
	assert opened[9][1] == "Broadcast game command help"
	assert opened[10][1] == "ChessBeacon Help — Official broadcast game bc-game-99"
	assert opened[11][1] == "ChessBeacon Help — Official broadcasts"
	assert opened[13][1] == "ChessBeacon Help — Main menu"
	assert opened[15][1] == "ChessBeacon Help — Offline game"


@pytest.mark.parametrize("fail_to_show", [False, True])
def test_global_menu_gesture_uses_nvda_popup_lifecycle(monkeypatch, fail_to_show):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	monkeypatch.setitem(sys.modules, "globalPluginHandler", SimpleNamespace(GlobalPlugin=object))
	monkeypatch.setitem(sys.modules, "scriptHandler", SimpleNamespace(script=lambda **_kw: lambda fn: fn))
	monkeypatch.setitem(sys.modules, "gui", SimpleNamespace(mainFrame=None))
	from globalPlugins.accessibleLichess import nvda_integration

	events = []
	queued = []
	frame = SimpleNamespace(
		prePopup=lambda: events.append("prePopup"),
		postPopup=lambda: events.append("postPopup"),
	)
	monkeypatch.setattr(nvda_integration.gui, "mainFrame", frame)
	monkeypatch.setattr(nvda_integration.wx, "CallAfter", queued.append, raising=False)
	monkeypatch.setattr(nvda_integration, "log", SimpleNamespace(exception=lambda _message: None))
	platform = object()

	def present(parent, loaded_platform):
		assert parent is frame
		assert loaded_platform is platform
		events.append("present")
		plugin._show_main_menu()
		if fail_to_show:
			raise RuntimeError("wx show failed")

	plugin = SimpleNamespace(
		_terminated=False,
		_opening_main_menu=False,
		_active_modal_dialog=lambda: None,
		_ensure_platform=lambda: platform,
		_present_main_menu=present,
		_announce_application=lambda message: events.append(message),
	)
	plugin._show_main_menu = lambda: nvda_integration.GlobalPlugin._show_main_menu(plugin)
	nvda_integration.GlobalPlugin.script_openChessBoard(plugin, None)

	assert not events
	assert len(queued) == 1
	queued[0]()
	expected = ["prePopup", "present", "postPopup"]
	if fail_to_show:
		expected.append("Unable to open the ChessBeacon main menu.")
	assert events == expected
	assert not plugin._opening_main_menu

	modal = SimpleNamespace(Raise=lambda: events.append("raise modal"))
	plugin._active_modal_dialog = lambda: modal
	plugin._show_main_menu()
	assert events == [*expected, "raise modal"]

	unrelated = nvda_integration.wx.Dialog()
	menu = nvda_integration.wx.Dialog()
	child = nvda_integration.wx.Dialog(menu)
	for dialog in (unrelated, child):
		monkeypatch.setattr(dialog, "IsModal", lambda: True, raising=False)
		monkeypatch.setattr(dialog, "IsEnabled", lambda: True)
	monkeypatch.setattr(child, "GetParent", lambda: menu, raising=False)
	monkeypatch.setattr(unrelated, "GetParent", lambda: None, raising=False)
	monkeypatch.setattr(nvda_integration.wx, "GetTopLevelWindows", lambda: [unrelated, child], raising=False)
	plugin._menu = menu
	for name in (
		"_dialog", "_offline_dialog", "_review_dialog", "_account_window", "_my_games_window",
		"_watch_live_window", "_broadcast_window", "_engine_manager_window",
	):
		setattr(plugin, name, None)
	assert nvda_integration.GlobalPlugin._active_modal_dialog(plugin) is child
	monkeypatch.setattr(child, "IsModal", lambda: False)
	assert nvda_integration.GlobalPlugin._active_modal_dialog(plugin) is None


def test_public_seek_can_be_canceled_before_open_and_blocks_a_duplicate(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog as module

	callbacks, workers, requests = [], [], []
	monkeypatch.setattr(module.wx, "CallAfter", lambda fn, *args: callbacks.append((fn, args)))
	monkeypatch.setattr(
		module.wx, "CallLater", lambda *_args: SimpleNamespace(Stop=lambda: None), raising=False,
	)
	state = SimpleNamespace(account_id="account-1", session_generation=3, is_verified=True)
	dlg = SimpleNamespace(
		_seek_cancel=None, _seek_stream=None, _seek_match_generation=0, _seek_match_timer=None, _ongoing_games=(),
		_challenges=SimpleNamespace(seek=lambda **options: requests.append(options)),
		_online_account=SimpleNamespace(id="account-1"), _online_api=object(),
		_online_closed=False, _logout_pending=False,
		_platform=SimpleNamespace(account_service=SimpleNamespace(state=lambda: state, event_stream_connected=True)),
		_challenge_streams_lock=threading.Lock(),
		_start_online_worker=lambda fn, _name: workers.append(fn) or True,
		_announce=lambda _text: None, _update_seek_controls=lambda: None,
		_update_challenge_controls=lambda: None,
		_public_seek_availability=lambda: module.ChessDialog._public_seek_availability(dlg),
		_stop_seek_match_timer=lambda: module.ChessDialog._stop_seek_match_timer(dlg),
		_schedule_seek_match_expiry=lambda message: module.ChessDialog._schedule_seek_match_expiry(dlg, message),
		_expire_seek_match_window=lambda *args: module.ChessDialog._expire_seek_match_window(dlg, *args),
		seek_minutes=SimpleNamespace(GetValue=lambda: 10), seek_increment=SimpleNamespace(GetValue=lambda: 0),
		seek_color=SimpleNamespace(GetSelection=lambda: 0), seek_rated=SimpleNamespace(GetValue=lambda: False),
		seek_rating_min=SimpleNamespace(GetValue=lambda: 1200), seek_rating_max=SimpleNamespace(GetValue=lambda: 1800),
		seek_mode=SimpleNamespace(GetSelection=lambda: 0),
		seek_days=SimpleNamespace(GetValue=lambda: 3),
		_matchmaking_config=lambda: module.ChessDialog._matchmaking_config(dlg),
	)
	dlg._finish_public_seek = lambda *args: module.ChessDialog._finish_public_seek(dlg, *args)
	module.ChessDialog._start_public_seek(dlg)
	module.ChessDialog._cancel_public_seek(dlg)
	module.ChessDialog._start_public_seek(dlg)

	assert len(workers) == 1
	workers[0]()
	assert requests == []
	callback, args = callbacks.pop()
	callback(*args)
	assert dlg._seek_cancel is None


def test_platform_matchmaking_game_start_automatically_opens_the_confirmed_game(monkeypatch):
	_ensure_fake_wx_and_nvda()
	from accessible_lichess.ui import workspace_dialog as module

	opened, canceled, refreshed = [], [], []
	dlg = SimpleNamespace(
		_online_closed=False,
		_seek_cancel=None,
		_seek_match_pending=True,
		_seek_match_timer=None,
		_seek_known_games=frozenset(),
		_matched_seek_game_id=None,
		_ongoing_games=(),
		_cancel_public_seek=lambda **kwargs: canceled.append(kwargs),
		_render_ongoing_games=lambda games: None,
		_start_online_game=lambda game_id, **kwargs: opened.append((game_id, kwargs.get("announce"))),
		_refresh_lichess_lists=lambda **kwargs: refreshed.append(kwargs),
		_stop_seek_match_timer=lambda: module.ChessDialog._stop_seek_match_timer(dlg),
		_expire_seek_match_window=lambda *args: module.ChessDialog._expire_seek_match_window(dlg, *args),
	)
	event = SimpleNamespace(
		kind=module.AccountEventKind.GAME_START,
		entity_id="matched-game",
		payload={"game": {"source": "lobby", "opponent": {"username": "Opponent"}}},
	)

	module.ChessDialog._handle_platform_account_event(dlg, event)

	assert opened == [("matched-game", "Game found. Connecting to your game with Opponent.")]
	assert canceled == [{"announce": False}]
	assert refreshed == [{"force_challenges": False}]
	assert dlg._matched_seek_game_id is None


def test_public_seek_cancel_is_announced_complete_only_after_worker_finishes(monkeypatch):
	_ensure_fake_wx_and_nvda()
	from accessible_lichess.ui import workspace_dialog as module

	announcements = []
	cancel = threading.Event()
	dlg = SimpleNamespace(
		_seek_cancel=cancel,
		_online_closed=False,
		_seek_match_generation=1,
		_seek_match_pending=False,
		_seek_match_timer=None,
		_matched_seek_game_id=None,
		_announce=announcements.append,
		_update_seek_controls=lambda: None,
		_update_challenge_controls=lambda: None,
		_refresh_lichess_lists=lambda **_kwargs: None,
		_schedule_seek_match_expiry=lambda message: module.ChessDialog._schedule_seek_match_expiry(dlg, message),
		_stop_seek_match_timer=lambda: module.ChessDialog._stop_seek_match_timer(dlg),
		_expire_seek_match_window=lambda *args: module.ChessDialog._expire_seek_match_window(dlg, *args),
	)
	callbacks = []
	monkeypatch.setattr(
		module.wx,
		"CallLater",
		lambda delay, callback, *args: callbacks.append((delay, callback, args))
		or SimpleNamespace(Stop=lambda: None),
		raising=False,
	)
	module.ChessDialog._finish_public_seek(dlg, cancel, "Search completed.")
	assert announcements == []
	delay, callback, args = callbacks.pop()
	assert delay == 1500
	callback(*args)
	assert announcements == ["Search completed."]

	cancel.set()
	dlg._seek_cancel = cancel
	module.ChessDialog._finish_public_seek(dlg, cancel, "")
	delay, callback, args = callbacks.pop()
	callback(*args)
	assert announcements[-1] == "Public game search canceled."


def test_match_found_during_seek_cancellation_does_not_announce_canceled_search(monkeypatch):
	_ensure_fake_wx_and_nvda()
	from accessible_lichess.ui import workspace_dialog as module

	announcements = []
	cancel = threading.Event()
	cancel.set()
	dlg = SimpleNamespace(
		_seek_cancel=cancel,
		_online_closed=False,
		_matched_seek_game_id="matched-game",
		_announce=announcements.append,
		_update_seek_controls=lambda: None,
		_update_challenge_controls=lambda: None,
		_refresh_lichess_lists=lambda **_kwargs: None,
	)
	module.ChessDialog._finish_public_seek(dlg, cancel, "")
	assert dlg._seek_cancel is None
	assert announcements == []


def test_stale_search_completion_cannot_reset_a_new_search(monkeypatch):
	_ensure_fake_wx_and_nvda()
	from accessible_lichess.ui import workspace_dialog as module

	old_search, current_search = threading.Event(), threading.Event()
	announcements = []
	dlg = SimpleNamespace(
		_seek_cancel=current_search,
		_online_closed=False,
		_matched_seek_game_id=None,
		_announce=announcements.append,
		_update_seek_controls=lambda: None,
		_update_challenge_controls=lambda: None,
		_refresh_lichess_lists=lambda **_kwargs: None,
	)
	module.ChessDialog._finish_public_seek(dlg, old_search, "Old search ended.")
	assert dlg._seek_cancel is current_search
	assert announcements == []


def test_cancel_public_seek_announces_request_without_claiming_completion(monkeypatch):
	_ensure_fake_wx_and_nvda()
	from accessible_lichess.ui import workspace_dialog as module

	cancel = threading.Event()
	announcements = []
	dlg = SimpleNamespace(
		_seek_cancel=cancel,
		_seek_stream=None,
		_challenge_streams_lock=threading.Lock(),
		_update_seek_controls=lambda: None,
		_announce=announcements.append,
	)
	module.ChessDialog._cancel_public_seek(dlg)
	assert cancel.is_set()
	assert announcements == ["Canceling public game search."]


def test_account_event_stream_loss_cancels_a_public_search(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.lichess.streams import AccountConnectionState
	from accessible_lichess.ui import workspace_dialog as module

	canceled, announcements, control_updates = [], [], []
	dlg = SimpleNamespace(
		_online_closed=False,
		_account_events=SimpleNamespace(
			state=AccountConnectionState.RECONNECTING,
			last_failure_was_clean_eof=False,
			terminal_reason=None,
			get_event=lambda **_kwargs: None,
		),
		_last_account_connection=AccountConnectionState.CONNECTED,
		_online_event_revision=0,
		_update_online_action_controls=lambda: control_updates.append(True),
		_last_game_connection=None,
		_game_session=None,
		_game_stream=None,
		_seek_cancel=threading.Event(),
		controller=SimpleNamespace(policy_service=SimpleNamespace(mark_account_activity_unknown=lambda: None)),
		_schedule_active_game_marker_persist=lambda: None,
		_cancel_public_seek=lambda **kwargs: canceled.append(kwargs),
		_announce=lambda text, **_kwargs: announcements.append(text),
		_announce_connection=lambda *_args, **_kwargs: None,
	)
	module.ChessDialog._poll_online(dlg, None)
	assert canceled == [{"announce": False}]
	assert control_updates == [True]
	assert any("event connection was lost" in message for message in announcements)


@pytest.mark.parametrize("initial_selection, expected_selection", [(-1, 1), (0, 0)])
def test_public_match_is_selected_only_if_no_ongoing_game_is_selected(
	monkeypatch, initial_selection, expected_selection,
):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog as module

	selection = [initial_selection]
	labels = [""]
	game = module.OngoingGame("existing", "white", True, False, "standard", "Opponent", "")
	match_game = module.OngoingGame("match", "black", False, False, "standard", "Matched opponent", "")

	def set_labels(updated):
		labels[:] = updated
		selection[0] = -1

	dlg = SimpleNamespace(
		_matched_seek_game_id="match", _ongoing_games=[game], _all_ongoing_games=(),
		_update_online_activity_surfaces=lambda: None,
		ongoing_games=SimpleNamespace(
			GetSelection=lambda: selection[0], GetStrings=lambda: labels, Set=set_labels,
			SetSelection=lambda index: selection.__setitem__(0, index),
		),
		_on_ongoing_game_selected=lambda _event: None,
	)
	dlg._filtered_ongoing_games = lambda games: module.ChessDialog._filtered_ongoing_games(dlg, games)
	module.ChessDialog._render_ongoing_games(dlg, (game,))
	assert dlg._matched_seek_game_id == "match"
	module.ChessDialog._render_ongoing_games(dlg, (game, match_game))
	assert selection[0] == expected_selection
	assert dlg._matched_seek_game_id == "match"


def test_ongoing_filter_rerenders_previously_hidden_games_and_announces_the_count(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog as module

	my_correspondence = module.OngoingGame(
		"a", "white", True, False, "standard", "A", "", days_per_turn=3
	)
	their_correspondence = module.OngoingGame(
		"b", "white", False, False, "standard", "B", "", days_per_turn=3
	)
	my_rapid = module.OngoingGame("c", "white", True, False, "standard", "C", "", speed="rapid")
	rendered, announcements = [], []
	dlg = SimpleNamespace(
		_all_ongoing_games=(my_correspondence, their_correspondence, my_rapid),
		_ongoing_games=[their_correspondence],
		ongoing_filter=SimpleNamespace(
			GetSelection=lambda: 3, GetStringSelection=lambda: "Correspondence, my turn",
		),
		_render_ongoing_games=lambda games: rendered.append(games),
		_announce=lambda text, **_kwargs: announcements.append(text),
	)
	dlg._filtered_ongoing_games = lambda games: module.ChessDialog._filtered_ongoing_games(dlg, games)

	module.ChessDialog._on_ongoing_filter_changed(dlg, None)

	assert rendered == [(my_correspondence, their_correspondence, my_rapid)], (
		"the filter must re-render from the full list, not the already-filtered one"
	)
	assert announcements == ["Showing 1 of 3 ongoing games. Correspondence, my turn."]


def test_ongoing_filter_with_no_matches_reports_the_authoritative_total(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog as module

	their_turn = module.OngoingGame("b", "white", False, False, "standard", "B", "")
	announcements = []
	dlg = SimpleNamespace(
		_all_ongoing_games=(their_turn,),
		_ongoing_games=[their_turn],
		ongoing_filter=SimpleNamespace(GetSelection=lambda: 1, GetStringSelection=lambda: "My turn"),
		_render_ongoing_games=lambda _games: None,
		_announce=lambda text, **_kwargs: announcements.append(text),
	)
	dlg._filtered_ongoing_games = lambda games: module.ChessDialog._filtered_ongoing_games(dlg, games)

	module.ChessDialog._on_ongoing_filter_changed(dlg, None)

	assert announcements == ["No games match My turn. 1 ongoing games in total."]


def test_a_game_hidden_by_a_filter_can_still_be_opened(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog as module

	hidden = module.OngoingGame("hidden", "white", False, False, "standard", "Opponent", "")
	started, announcements = [], []
	dlg = SimpleNamespace(
		_all_ongoing_games=(hidden,),
		_ongoing_games=[],
		_online_account=SimpleNamespace(id="account"),
		_logout_pending=False,
		_current_game_id=None,
		_platform=None,
		_announce=lambda text, **_kwargs: announcements.append(text),
		_start_online_game=lambda game_id, **kwargs: started.append((game_id, kwargs)),
	)
	module.ChessDialog.continue_online_game(dlg, "hidden")

	assert started and started[0][0] == "hidden"
	assert started[0][1]["origin"] is module.GameOrigin.RESUMED
	assert announcements == []


def test_play_again_refuses_settings_not_owned_by_the_completed_game(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog as module

	announcements = []
	dlg = SimpleNamespace(
		_game_seek_config=None,
		_game_seek_game_id=None,
		_completed_opponent_snapshot=lambda: SimpleNamespace(game_id="game-2"),
		_announce=lambda text, **_kwargs: announcements.append(text),
		_return_to_online_lobby_after_game=lambda **_kwargs: pytest.fail("must not leave the game"),
	)
	module.ChessDialog._play_again_same_settings(dlg)

	assert announcements and "not created by a public search" in announcements[0]


def test_opponent_gone_countdown_controls_the_claim_announcements(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog as module

	snapshot = module.OnlineGameSnapshot(
		game_id="game-1", player_color="white", opponent="Opponent", variant="standard",
		rated=False, moves=("e2e4",), fen="", turn="black", status="started", winner=None,
		draw_offered_by=None, opponent_gone=True, opponent_gone_claim_seconds=45,
	)
	announcements = []
	dlg = SimpleNamespace(
		_last_opponent_gone=False,
		_claim_game_id=None,
		_claim_deadline=None,
		_claim_ready_announced=False,
		_notification_allowed=lambda _kind: True,
		_announce=lambda text, **_kwargs: announcements.append(text),
		_refresh_claim_surfaces=lambda: None,
	)
	module.ChessDialog._sync_opponent_gone(dlg, snapshot)
	assert announcements == ["Your opponent disconnected. You can claim victory in 45 seconds."]
	assert not module.ChessDialog._claim_is_eligible(dlg, snapshot)

	dlg._claim_deadline = module.monotonic() - 1
	module.ChessDialog._sync_opponent_gone(dlg, snapshot)
	assert announcements[-1] == "You can now claim victory or a draw."
	assert module.ChessDialog._claim_is_eligible(dlg, snapshot)

	reconnected = replace(snapshot, opponent_gone=False, opponent_gone_claim_seconds=None)
	module.ChessDialog._sync_opponent_gone(dlg, reconnected)
	assert announcements[-1] == "Your opponent reconnected."
	assert not module.ChessDialog._claim_is_eligible(dlg, reconnected)


def test_focus_restoration_never_decides_resume_eligibility(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog as module

	game = module.OngoingGame("game-1", "white", True, False, "standard", "Opponent", "")
	selection = [-1]
	recorded = []
	focused = []
	monkeypatch.setattr(module, "focus_if_available", lambda control: focused.append(control))
	dlg = SimpleNamespace(
		_activity=module.Activity.ONLINE,
		account_username="account",
		_current_game_id=None,
		_ongoing_games=[game],
		_all_ongoing_games=(game,),
		_focus_policy=SimpleNamespace(target=lambda *_args: None),
		_focus_target_is_valid=lambda _target: False,
		ongoing_games=SimpleNamespace(
			GetSelection=lambda: selection[0],
			SetSelection=lambda index: selection.__setitem__(0, index),
		),
		resume_game_button=SimpleNamespace(
			Enable=lambda value: recorded.append(("enable", value)),
			SetFocus=lambda: recorded.append(("resume-focus",)),
		),
		_on_ongoing_game_selected=lambda _event: recorded.append(("policy",)),
		_update_online_activity_surfaces=lambda: recorded.append(("render",)),
	)

	module.ChessDialog.focus(dlg)

	assert selection[0] == 0
	assert ("policy",) in recorded
	assert ("render",) in recorded
	assert focused == [dlg.ongoing_games], "focus belongs on the game list, not Resume game"
	assert not any(entry[0] == "resume-focus" for entry in recorded)


def test_follow_is_offered_only_for_an_unfollowed_human_opponent(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog as module

	snapshot = SimpleNamespace(opponent="Opponent", opponent_id="opponent", opponent_is_ai=False)
	followed = SimpleNamespace(
		has_value=True,
		players=(SimpleNamespace(id="opponent", username="Opponent"),),
	)
	unfollowed = SimpleNamespace(has_value=True, players=())
	dlg = SimpleNamespace(
		_platform=SimpleNamespace(social=SimpleNamespace(snapshot=lambda: followed)),
	)
	assert not module.ChessDialog._opponent_is_not_followed(dlg, snapshot)

	dlg._platform = SimpleNamespace(social=SimpleNamespace(snapshot=lambda: unfollowed))
	assert module.ChessDialog._opponent_is_not_followed(dlg, snapshot)

	ai = SimpleNamespace(opponent="Stockfish level 3", opponent_id=None, opponent_is_ai=True)
	assert not module.ChessDialog._opponent_is_not_followed(dlg, ai)


def test_challenge_filter_clears_a_stale_selection_when_no_rows_match(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog as module

	selection = [0]
	labels = ["Old row"]
	dlg = SimpleNamespace(
		_displayed_challenges=module.ChallengeLists((), ()),
		_current_challenge_filter=lambda: module.ChallengeFilter(opponent="nobody"),
		_selected_challenge_id_quiet=lambda: "old",
		_challenge_ids=["old"],
		_incoming_challenge_ids=set(),
		_outgoing_challenge_ids=set(),
		_eligible_challenge_ids=set(),
		challenge_list=SimpleNamespace(
			GetStrings=lambda: list(labels),
			Set=lambda rows: labels.__setitem__(slice(None), rows),
			GetSelection=lambda: selection[0],
			SetSelection=lambda index: selection.__setitem__(0, index),
		),
		challenge_status=SimpleNamespace(SetLabel=lambda _text: None),
		_update_challenge_controls=lambda: None,
		_update_online_activity_surfaces=lambda: None,
	)

	module.ChessDialog._render_challenge_lists(
		dlg, module.ChallengeLists((), ()), fresh=True,
	)

	assert labels == []
	assert selection[0] == -1, "a filtered-out challenge must not stay selected"


def test_challenge_that_disappears_never_reaches_accept_endpoint(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog as module

	actions, accepted = [], []
	dlg = SimpleNamespace(
		_selected_challenge_id=lambda: "challenge-1",
		_online_account=SimpleNamespace(id="account-1"), _seek_cancel=None, _platform=None,
		_current_game_id=None,
		_online_closed=False, _logout_pending=False,
		_legacy_lists_fresh=True,
		_incoming_challenge_ids={"challenge-1"}, _outgoing_challenge_ids=set(),
		controller=SimpleNamespace(active_competitive_game_ids=()),
		_eligible_challenge_ids={"challenge-1"},
		_challenges=SimpleNamespace(list_challenges=lambda **_options: module.ChallengeLists((), ()), accept=accepted.append),
		_run_online_action=lambda action, _message, **_kwargs: actions.append(action),
		_refresh_challenges_after_action=lambda: None,
	)
	dlg._challenge_mutation_block_reason = module.ChessDialog._challenge_mutation_block_reason.__get__(
		dlg, module.ChessDialog,
	)
	dlg._run_challenge_mutation = module.ChessDialog._run_challenge_mutation.__get__(dlg, module.ChessDialog)
	module.ChessDialog._accept_challenge(dlg)
	with pytest.raises(ValueError, match="no longer available"):
		actions[0]()
	assert accepted == []


def test_resignation_confirmation_is_fenced_to_the_game_that_opened_it(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog as module

	calls = []
	old_session = SimpleNamespace(
		state=module.OnlineSessionState.PLAYING,
		snapshot=SimpleNamespace(game_id="old-game"),
		resign=lambda **kwargs: calls.append(("old-game", kwargs)),
	)
	new_session = SimpleNamespace(state=module.OnlineSessionState.PLAYING, snapshot=SimpleNamespace(game_id="new-game"))
	dlg = SimpleNamespace(
		_game_session=old_session,
		_announce=calls.append,
		_run_online_action=lambda action, _message: calls.append(action),
	)

	class Confirmation:
		def ShowModal(self):
			dlg._game_session = new_session
			return module.wx.ID_YES

		def Destroy(self):
			pass

	monkeypatch.setattr(module.wx, "YES_NO", 0, raising=False)
	monkeypatch.setattr(module.wx, "ICON_WARNING", 0, raising=False)
	monkeypatch.setattr(module.wx, "ID_YES", 1, raising=False)
	monkeypatch.setattr(module.wx, "MessageDialog", lambda *_args: Confirmation(), raising=False)
	module.ChessDialog._resign_online_game(dlg)
	assert len(calls) == 1
	assert "changed" in calls[0].lower()


def test_settings_escape_returns_to_menu_without_acting_on_a_retained_preview(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog

	calls = []
	dlg = SimpleNamespace(
		_activity=workspace_dialog.Activity.SETTINGS,
		_variation_navigator=object(),
		_handle_menu_action=lambda: calls.append("menu"),
		_execute_semantic_action=calls.append,
		command_input=object(),
		square_buttons={},
		FindFocus=lambda: object(),
	)
	event = SimpleNamespace(GetKeyCode=lambda: workspace_dialog.wx.WXK_ESCAPE, Skip=lambda: calls.append("skip"))
	workspace_dialog.ChessDialog._on_key(dlg, event)
	assert calls == ["menu"]


def test_modifier_key_events_on_board_buttons_do_not_fall_through_to_native_focus_handling(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import workspace_dialog

	button = object()
	calls = []
	dlg = SimpleNamespace(
		command_input=object(),
		square_buttons={"e4": button},
		FindFocus=lambda: button,
	)
	for key_code in (
		getattr(workspace_dialog.wx, "WXK_SHIFT", 306),
		getattr(workspace_dialog.wx, "WXK_CONTROL", 308),
		getattr(workspace_dialog.wx, "WXK_ALT", 307),
	):
		event = SimpleNamespace(
			GetKeyCode=lambda key_code=key_code: key_code,
			ShiftDown=lambda: False,
			ControlDown=lambda: False,
			AltDown=lambda: False,
			Skip=lambda key_code=key_code: calls.append(key_code),
		)
		workspace_dialog.ChessDialog._on_key(dlg, event)
	assert calls == []


def test_unmodified_f1_opens_help_from_command_input_without_clobbering_text(monkeypatch):
	from accessible_lichess.ui import spectator_dialogs, workspace_dialog
	from accessible_lichess.ui.navigation import Activity

	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	monkeypatch.setattr(workspace_dialog.wx, "WXK_F1", 340, raising=False)
	monkeypatch.setattr(spectator_dialogs.wx, "WXK_F1", 340, raising=False)

	class FakeTextCtrl:
		def __init__(self, text: str):
			self.text = text

	monkeypatch.setattr(workspace_dialog.wx, "TextCtrl", FakeTextCtrl, raising=False)
	monkeypatch.setattr(spectator_dialogs.wx, "TextCtrl", FakeTextCtrl, raising=False)

	ws_cmd_input = FakeTextCtrl("e2e")
	ws_forwarded: list[int] = []
	ws_help_calls: list[Activity] = []
	ws_dlg = SimpleNamespace(
		command_input=ws_cmd_input,
		_activity=Activity.OFFLINE,
		_command_field=SimpleNamespace(on_key=lambda evt: ws_forwarded.append(evt.GetKeyCode())),
		_on_help=ws_help_calls.append,
		FindFocus=lambda: ws_cmd_input,
	)

	unmodified_f1 = SimpleNamespace(
		GetKeyCode=lambda: 340, ShiftDown=lambda: False, ControlDown=lambda: False, AltDown=lambda: False,
	)
	shift_f1 = SimpleNamespace(
		GetKeyCode=lambda: 340, ShiftDown=lambda: True, ControlDown=lambda: False, AltDown=lambda: False,
	)
	normal_key = SimpleNamespace(
		GetKeyCode=lambda: ord("4"), ShiftDown=lambda: False, ControlDown=lambda: False, AltDown=lambda: False,
	)

	workspace_dialog.ChessDialog._on_key(ws_dlg, unmodified_f1)
	assert ws_help_calls == [Activity.OFFLINE]
	assert ws_cmd_input.text == "e2e"
	assert ws_forwarded == []

	workspace_dialog.ChessDialog._on_key(ws_dlg, shift_f1)
	workspace_dialog.ChessDialog._on_key(ws_dlg, normal_key)
	assert ws_help_calls == [Activity.OFFLINE]
	assert ws_forwarded == [340, ord("4")]

	sp_cmd_input = FakeTextCtrl("nf")
	sp_forwarded: list[int] = []
	sp_help_calls: list[str] = []
	sp_dlg = SimpleNamespace(
		command_input=sp_cmd_input,
		_command_field=SimpleNamespace(on_key=lambda evt: sp_forwarded.append(evt.GetKeyCode())),
		_open_context_help=lambda: sp_help_calls.append("opened"),
		FindFocus=lambda: sp_cmd_input,
	)

	spectator_dialogs.WatchGameDialog._on_key(sp_dlg, unmodified_f1)
	assert sp_help_calls == ["opened"]
	assert sp_cmd_input.text == "nf"
	assert sp_forwarded == []

	spectator_dialogs.WatchGameDialog._on_key(sp_dlg, shift_f1)
	spectator_dialogs.WatchGameDialog._on_key(sp_dlg, normal_key)
	assert sp_help_calls == ["opened"]
	assert sp_forwarded == [340, ord("4")]


def test_normal_command_field_submission_i_shortcut_inspection_whatif_and_viewer_order(monkeypatch):
	from accessible_lichess.application.analysis_modes import AnalysisModeCoordinator
	from accessible_lichess.application.board_workspace import BoardWorkspaceSession
	from accessible_lichess.application.interaction_mode import InteractionMode, InteractionModeState
	from accessible_lichess.application.workspace import (
		DisplayKind,
		DisplayPosition,
		PositionRef,
		SourceIdentity,
		WorkspaceSnapshot,
	)
	from accessible_lichess.chess_core.board import BoardState
	from accessible_lichess.presentation.inspection import inspect_position
	from accessible_lichess.presentation.speech import AnnouncementPriority, SpeechCoordinator
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.ui import command_field as cf_mod
	from accessible_lichess.ui import line_document_view, spectator_dialogs, workspace_dialog

	for wx_mod in (spectator_dialogs.wx, workspace_dialog.wx):
		for code, attr in enumerate(
			(
				"WXK_F1", "WXK_UP", "WXK_DOWN", "WXK_LEFT", "WXK_RIGHT", "WXK_SPACE",
				"WXK_RETURN", "WXK_NUMPAD_ENTER", "WXK_ESCAPE", "WXK_PAGEUP", "WXK_PAGEDOWN",
				"WXK_HOME", "WXK_END",
			),
			start=300,
		):
			if not hasattr(wx_mod, attr):
				monkeypatch.setattr(wx_mod, attr, code, raising=False)

	delivered: list[tuple[str, AnnouncementPriority]] = []
	monkeypatch.setattr(
		spectator_dialogs,
		"_deliver_speech_message",
		lambda message, priority: delivered.append((message, priority)),
	)
	monkeypatch.setattr(
		workspace_dialog,
		"_deliver_speech_message",
		lambda message, priority: delivered.append((message, priority)),
	)

	opened_docs: list[tuple[str, str]] = []
	monkeypatch.setattr(
		line_document_view,
		"show_read_only_document",
		lambda parent, title, contents, *, copy_text=None, **_kwargs: opened_docs.append((title, field_box.value)),
	)

	class FakeCommandTextCtrl:
		def __init__(self):
			self.value = ""
			self.focused = False
			self.selected: tuple[int, int] | None = None
			self.name = ""
			self.hint = ""
			self.enter_handler = None
			self.focus_calls = 0

		def SetName(self, name):
			self.name = name

		def SetHint(self, hint):
			self.hint = hint

		def Bind(self, _event, handler):
			self.enter_handler = handler

		def GetValue(self):
			return self.value

		def ChangeValue(self, value):
			self.value = value

		def SetInsertionPointEnd(self):
			pass

		def SetFocus(self):
			self.focused = True
			self.focus_calls += 1

		def SetSelection(self, start, end):
			self.selected = (start, end)

	def build_real_workspace(fen: str, session_id: str, speech: SpeechCoordinator):
		state = InteractionModeState(InteractionMode.VIEW)
		modes = AnalysisModeCoordinator(
			session_id,
			state,
			get_source_position=lambda: PositionRef(SourceIdentity("src"), "0", fen),
			get_view_snapshot=lambda: None,
			restore_view=lambda _snap: None,
			show_branch=lambda _node: None,
			show_engine_line=lambda _line: None,
			can_analyze=lambda: True,
			can_use_engine=lambda: True,
			analyze_denial=lambda: "denied",
			engine_denial=lambda: "denied",
			can_play=lambda: False,
			announce_mode=lambda _m: None,
		)
		return BoardWorkspaceSession(
			session_id,
			modes,
			snapshot_provider=lambda rev: WorkspaceSnapshot(
				session_id,
				rev,
				PositionRef(SourceIdentity("src"), "0", fen),
				DisplayPosition(PositionRef(SourceIdentity("src"), "0", fen), "e4", True, DisplayKind.SOURCE),
				InteractionMode.VIEW,
			),
			before_mode_change=lambda _m: None,
			before_branch_change=lambda: None,
			on_branch_position_changed=lambda _n: None,
			start_exploration=lambda _r, _q: False,
			request_branch_analysis=lambda _r, _p: False,
			cycle_engine_variation=lambda _p: False,
			stop_analysis=lambda: False,
			format_line_summary=lambda _l: "",
			format_inspection=inspect_position,
			format_line_details=lambda _l: "",
			format_branch_choices=lambda _m: "",
			fallback=lambda _c: False,
		)

	# 1. Verify board shortcut `I` focuses command_input & selects text in both WatchGameDialog and ChessDialog,
	#    while typing `i` inside command_input skips back to native TextCtrl entry.
	def verify_shortcut_i(dialog_cls) -> None:
		cmd_ctrl = FakeCommandTextCtrl()
		board_btn = object()
		focused = [board_btn]
		skipped: list[str] = []
		dlg = dialog_cls.__new__(dialog_cls)
		dlg.command_input = cmd_ctrl
		dlg._activity = None
		dlg.square_buttons = {"e4": board_btn}
		dlg._engine_analysis_controls = ()
		dlg.stop_analysis_button = object()
		dlg.engine_results = object()
		if dialog_cls is spectator_dialogs.WatchGameDialog:
			dlg.analysis_status = object()
		else:
			dlg.engine_status = object()
		dlg._variation_navigator = None
		dlg._command_field = cf_mod.CommandField(cmd_ctrl, lambda _c: False, lambda: None, lambda _r: None)
		dlg.FindFocus = lambda: focused[0]
		if dialog_cls is workspace_dialog.ChessDialog:
			dlg._gesture_from_event = lambda evt: workspace_dialog.key_gesture_from_event(
				evt, workspace_dialog.wx_special_key_map(workspace_dialog.wx)
			)

		i_event = SimpleNamespace(
			GetKeyCode=lambda: ord("I"),
			ShiftDown=lambda: False,
			ControlDown=lambda: False,
			AltDown=lambda: False,
			Skip=lambda: skipped.append("skipped"),
		)
		dialog_cls._on_key(dlg, i_event)
		assert cmd_ctrl.focused is True
		assert cmd_ctrl.selected == (-1, -1)
		assert skipped == []

		focused[0] = cmd_ctrl
		dialog_cls._on_key(dlg, i_event)
		assert skipped == ["skipped"]

	for dialog_cls in (spectator_dialogs.WatchGameDialog, workspace_dialog.ChessDialog):
		verify_shortcut_i(dialog_cls)

	# 2. Verify normal CommandField Enter flow in WatchGameDialog (broadcast watcher) for
	#    control/access/file/rank, illegal whatif Nf3, legal whatif Nf3, uncontrolled viewer, and help.
	speech = SpeechCoordinator()
	session_id = "watch-broadcast-field"
	speech.set_foreground_session(session_id)

	field_box = FakeCommandTextCtrl()
	# Board position after 1. e4 e5 2. Nf3? No, start position first so Nf3 is legal, then after 1. e4 (Black to move) Nf3 is illegal.
	sp_dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	sp_dlg._speech = speech
	sp_dlg._speech_session_id = session_id
	sp_dlg._broadcast_mode = True
	sp_dlg.session = SimpleNamespace(game_id="bc-live-1")
	sp_dlg._sound_feedback = None
	sp_dlg.analysis_modes = SimpleNamespace(engine_line_viewer=None)
	sp_dlg.workspace_session = build_real_workspace(BoardState().fen, session_id, speech)
	sp_dlg._help_title_prefix = lambda: spectator_dialogs.WatchGameDialog._help_title_prefix(sp_dlg)
	sp_dlg._announce = lambda message, **kwargs: spectator_dialogs.WatchGameDialog._announce(sp_dlg, message, **kwargs)
	sp_dlg._present_command_result = lambda result: spectator_dialogs.WatchGameDialog._present_command_result(
		sp_dlg, result
	)
	sp_dlg._dispatch_command = lambda cmd, *, present_here: spectator_dialogs.WatchGameDialog._dispatch_command(
		sp_dlg, cmd, present_here=present_here
	)
	sp_dlg._execute_command_field = lambda cmd: spectator_dialogs.WatchGameDialog._execute_command_field(sp_dlg, cmd)
	adapter = cf_mod.CommandField(
		field_box,
		sp_dlg._execute_command_field,
		lambda: None,
		sp_dlg._present_command_result,
	)

	enter_event = SimpleNamespace(StopPropagation=lambda: None)
	for cmd_text in ("control d5", "access d5", "file c", "rank 7", "whatif Nf3"):
		field_box.value = cmd_text
		field_box.enter_handler(enter_event)
		assert field_box.value == ""
	assert len(delivered) == 5
	assert all(priority is AnnouncementPriority.USER_REQUESTED for _msg, priority in delivered)
	assert "Nf3" in delivered[-1][0]

	# Now switch to black-to-move (after 1. e4) so `whatif Nf3` is illegal.
	black_board = BoardState()
	black_board.push_san("e4")
	sp_dlg.workspace_session = build_real_workspace(black_board.fen, session_id, speech)
	delivered.clear()
	field_box.value = "whatif Nf3"
	field_box.enter_handler(enter_event)
	assert field_box.value == ""
	assert len(delivered) == 1
	assert delivered[0][1] is AnnouncementPriority.USER_REQUESTED
	assert "Nf3" in delivered[0][0]
	# Illegal whatif command was NOT stored in CommandHistory; previous legal whatif remains at top.
	assert adapter._history.recall("", previous=True) == "whatif Nf3"

	# Opening an explicit inspection report or help clears field_box BEFORE ShowModal runs,
	# and restores/focuses once rather than double-focusing after close.
	field_box.focus_calls = 0
	for viewer_cmd in ("uncontrolled full", "help"):
		field_box.value = viewer_cmd
		field_box.enter_handler(enter_event)
	assert opened_docs == [("Uncontrolled squares (either side)", ""), ("Broadcast game command help", "")]
	assert field_box.focus_calls == 2

	# 3. Verify ChessDialog._execute_command_field follows the same deferred USER_REQUESTED path.
	ws_session_id = "workspace-field"
	speech.set_foreground_session(ws_session_id)
	ws_dlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	ws_dlg._speech = speech
	ws_dlg._speech_session_id = ws_session_id
	ws_dlg._sound_feedback = None
	ws_dlg.analysis_modes = SimpleNamespace(engine_line_viewer=None)
	ws_dlg.workspace_session = build_real_workspace(black_board.fen, ws_session_id, speech)
	ws_dlg._announce = lambda message, **kwargs: workspace_dialog.ChessDialog._announce(ws_dlg, message, **kwargs)
	ws_dlg._present_command_result = lambda result: workspace_dialog.ChessDialog._present_command_result(
		ws_dlg, result
	)
	ws_dlg._execute_command_field = lambda cmd: workspace_dialog.ChessDialog._execute_command_field(ws_dlg, cmd)
	ws_box = FakeCommandTextCtrl()
	cf_mod.CommandField(ws_box, ws_dlg._execute_command_field, lambda: None, ws_dlg._present_command_result)
	delivered.clear()
	for cmd_text in ("control d5", "whatif Nf3"):
		ws_box.value = cmd_text
		ws_box.enter_handler(enter_event)
		assert ws_box.value == ""
	assert len(delivered) == 2
	assert all(priority is AnnouncementPriority.USER_REQUESTED for _msg, priority in delivered)
	assert "Nf3" in delivered[1][0]

def test_stale_online_action_completion_is_discarded_and_releases_action_lock():
	from accessible_lichess.application.operations import OperationCoordinator, OperationKind
	from accessible_lichess.ui import workspace_dialog

	coordinator = OperationCoordinator("workspace")
	ticket = coordinator.begin(OperationKind.ONLINE_GAME_ACTION, identity="game-1")
	assert coordinator.start(ticket)
	lock = threading.Lock()
	lock.acquire()
	announcements = []
	updates = []
	dlg = SimpleNamespace(
		_online_closed=False,
		_operations=coordinator,
		_online_action_lock=lock,
		_announce_online_action=announcements.append,
		_update_online_action_controls=lambda: updates.append(True),
	)
	coordinator.advance_generation()

	workspace_dialog.ChessDialog._finish_online_action(
		dlg, ticket, None, None, None, "Draw accepted.", None,
	)

	assert not lock.locked()
	assert announcements == []
	assert updates == [True]

def test_account_game_finish_before_first_position_keeps_session_finalizing(monkeypatch):
	_ensure_fake_wx_and_nvda()
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from accessible_lichess.lichess.streams import AccountEvent, AccountEventKind
	from accessible_lichess.ui import workspace_dialog

	class Session:
		state = "connecting"
		snapshot = None

		def mark_finalizing(self):
			self.state = "finalizing"

	announcements, recoveries, updates = [], [], []
	session = Session()
	dlg = SimpleNamespace(
		_online_closed=False,
		_current_game_id="game-finish",
		_game_session=session,
		_update_online_game_controls=lambda: updates.append(True),
		_recover_final_game_from_export=lambda game_id: recoveries.append(game_id),
		_announce=announcements.append,
	)
	workspace_dialog.ChessDialog._handle_platform_account_event(
		dlg,
		AccountEvent(AccountEventKind.GAME_FINISH, "game-finish", {}, "finish"),
	)

	assert session.state == "finalizing"
	assert recoveries == ["game-finish"]
	assert updates == [True]
	assert announcements == ["A Lichess game has finished; synchronizing its final position."]

def test_stale_completed_game_export_is_discarded_after_account_switch(monkeypatch):
	from accessible_lichess.application.operations import OperationCoordinator, OperationKind, OperationState
	from accessible_lichess.ui import workspace_dialog

	coordinator = OperationCoordinator("workspace")
	ticket = coordinator.begin(
		OperationKind.COMPLETED_GAME_EXPORT,
		identity="game-1:account-1:4:path",
	)
	assert coordinator.start(ticket)
	announcements, updates = [], []
	dlg = SimpleNamespace(
		_online_closed=False,
		_operations=coordinator,
		_platform=SimpleNamespace(
			account_service=SimpleNamespace(
				state=lambda: SimpleNamespace(account_id="account-2", session_generation=5),
			),
		),
		_last_online_snapshot=SimpleNamespace(game_id="game-1"),
		_online_account=SimpleNamespace(id="account-2"),
		_update_online_activity_surfaces=lambda: updates.append(True),
		_announce_online_action=announcements.append,
	)

	workspace_dialog.ChessDialog._complete_finished_pgn_export(
		dlg, ticket, "game.pgn", "game-1", "account-1", 4, None,
	)

	assert coordinator.status(ticket).state is OperationState.FAILED
	assert announcements == []
	assert updates == [True]

def _waiting_workspace_session():
	from accessible_lichess.application.analysis_modes import AnalysisModeCoordinator, ViewSnapshot
	from accessible_lichess.application.board_workspace import BoardWorkspaceSession
	from accessible_lichess.application.commands import CommandResult
	from accessible_lichess.application.interaction_mode import InteractionModeState
	from accessible_lichess.application.workspace import (
		DisplayPosition,
		PositionReadiness,
		PositionRef,
		SourceIdentity,
		WorkspaceSnapshot,
	)

	mode = InteractionModeState()
	position = PositionRef(
		SourceIdentity("spectator-session"),
		"spectator:0",
		"rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
	)
	snapshot_calls = []

	def snapshot_provider(revision: int) -> WorkspaceSnapshot:
		snapshot_calls.append(revision)
		return WorkspaceSnapshot(
			"spectator-session",
			revision,
			position,
			DisplayPosition(position, "e4", True),
			mode.mode,
		)

	coordinator = AnalysisModeCoordinator(
		"spectator-session",
		mode,
		get_source_position=lambda: (position.fen, position.cursor_id),
		get_view_snapshot=lambda: ViewSnapshot("spectator-session", position.cursor_id, position.fen, "e4", True),
		restore_view=lambda _snapshot: None,
		show_branch=lambda _branch: None,
		can_analyze=lambda: False,
		can_use_engine=lambda: False,
		can_play=lambda: False,
		announce_mode=lambda _mode: None,
		get_source_session_id=lambda: "spectator-session",
	)
	workspace = BoardWorkspaceSession(
		"spectator-session",
		coordinator,
		snapshot_provider=snapshot_provider,
		before_mode_change=lambda _mode: None,
		before_branch_change=lambda: None,
		on_branch_position_changed=lambda _node: None,
		start_exploration=lambda _action, _request: True,
		request_branch_analysis=lambda _action, _rank: True,
		cycle_engine_variation=lambda _forward: True,
		stop_analysis=lambda: True,
		format_line_summary=str,
		format_inspection=lambda _fen, _query: "inspection",
		format_line_details=str,
		format_branch_choices=lambda _moves: "choices",
		fallback=lambda _command: CommandResult(False, False, "unsupported"),
		position_readiness=lambda: PositionReadiness.WAITING,
	)
	return workspace, snapshot_calls


def test_watch_game_engine_controls_do_not_require_the_first_position():
	workspace, snapshot_calls = _waiting_workspace_session()
	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg.engine_analysis_toggle_button = sys.modules["wx"].Button()
	dlg.engine_controller = SimpleNamespace(auto_analysis_enabled=False)
	dlg.analysis_orchestrator = AnalysisIntentStub(active_search_id=None)
	dlg.engine_exploration = SimpleNamespace(has_active_job=False)
	dlg._engine_service = SimpleNamespace(get_analysis_status=lambda: AnalysisStatus.IDLE)
	dlg.workspace_session = workspace
	dlg.cursor = SimpleNamespace(
		position_available=False,
		view=property(lambda _self: (_ for _ in ()).throw(RuntimeError("no position"))),
	)

	dlg._update_workspace_availability_controls()

	assert dlg.engine_analysis_toggle_button.IsEnabled() is False
	assert "waitingForPosition" in dlg.engine_analysis_toggle_button.GetName()
	assert snapshot_calls == []


def test_spectator_close_before_first_position_releases_workspace_and_shared_jobs():
	from accessible_lichess.application.analysis_jobs import AnalysisCancellationReason, AnalysisJobManager
	from accessible_lichess.sessions.spectator import SpectatorCursor

	shared_manager = AnalysisJobManager()
	workspace, snapshot_calls = _waiting_workspace_session()
	ticket = shared_manager.begin(
		"other-workspace", "other-source", "other-position", "analysis"
	)

	closed = []
	cancelled = []

	class _Speech:
		foreground_session = None

		def invalidate_session(self, session_id):
			cancelled.append(("speech", session_id))

		def set_foreground_session(self, session_id):
			cancelled.append(("foreground", session_id))

	class _Timer:
		def Stop(self):
			cancelled.append(("timer", None))

	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._closing = False
	dlg._unsubscribe_engine_settings = None
	dlg._unsubscribe_engine_selection = None
	dlg.cursor = SpectatorCursor("game-1")
	dlg.workspace_session = workspace
	dlg._analysis_job_workspace_id = "spectator-workspace"
	dlg.analysis_job_manager = shared_manager
	dlg.analysis_orchestrator = SimpleNamespace(close=lambda: cancelled.append(("orchestrator", None)))
	dlg._unsubscribe_policy_revision = lambda: cancelled.append(("policy", None))
	dlg._unsubscribe_broadcast_session = lambda: cancelled.append(("broadcast", None))
	dlg._speech = _Speech()
	dlg._speech_session_id = "spectator-session"
	dlg._sound_feedback = None
	dlg._timer = _Timer()
	dlg._unsubscribe_cursor = lambda: cancelled.append(("cursor", None))
	dlg.position_source = None
	dlg.engine_exploration = SimpleNamespace(close=lambda: cancelled.append(("exploration", None)))
	dlg._stop_branch_analysis = lambda reason: cancelled.append(("branch", reason))
	dlg.engine_controller = SimpleNamespace(release=lambda: cancelled.append(("controller", None)))
	dlg._engine_service = SimpleNamespace(shutdown=lambda: closed.append("engine"))
	dlg.analysis_source = SimpleNamespace(close=lambda: cancelled.append(("analysis-source", None)))
	dlg.stream = None
	dlg.workspace_session.subscribe(lambda event: closed.append(event))

	dlg._begin_close()
	dlg._begin_close()

	assert snapshot_calls == []
	close_events = [
		event for event in closed if getattr(event, "workspace_id", None) == "spectator-session"
	]
	assert len(close_events) == 1
	assert close_events[0].kind.value == "closed"
	assert ("timer", None) in cancelled
	assert ("analysis-source", None) in cancelled
	# The borrowed manager must remain usable for the other activity.
	assert shared_manager.is_current(ticket)
	assert shared_manager.cancel(ticket, reason=AnalysisCancellationReason.USER_STOPPED) is True


def test_workspace_dialog_shutdown_borrows_the_shared_job_manager():
	from accessible_lichess.application.analysis_jobs import AnalysisJobManager
	from accessible_lichess.ui import workspace_dialog

	shared_manager = AnalysisJobManager()
	workspace, _snapshot_calls = _waiting_workspace_session()
	calls = []

	class _Speech:
		def invalidate_session(self, _session_id):
			calls.append("speech")

	class _Timer:
		def Stop(self):
			calls.append("timer")

	dlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dlg._engine_shutdown = False
	dlg._owns_analysis_job_manager = False
	dlg.analysis_job_manager = shared_manager
	dlg._analysis_job_workspace_id = "review-workspace"
	dlg.workspace_session = workspace
	dlg._position_source = None
	dlg.analysis_orchestrator = SimpleNamespace(close=lambda: calls.append("orchestrator"))
	dlg._unsubscribe_policy_revision = lambda: calls.append("policy")
	dlg._speech = _Speech()
	dlg._speech_session_id = "review-session"
	dlg._sound_feedback = None
	dlg._clock_timer = _Timer()
	dlg._game_unsubscribe = [lambda: calls.append("game-event")]
	dlg.game_controller = SimpleNamespace(close=lambda: calls.append("game-controller"))
	dlg.engine_exploration = SimpleNamespace(close=lambda: calls.append("exploration"))
	dlg._stop_branch_analysis = lambda _reason: calls.append("branch")
	dlg.engine_controller = SimpleNamespace(
		stop_analysis=lambda _reason: calls.append("stop-analysis"),
		shutdown=lambda: calls.append("engine"),
	)
	dlg._displayed_analysis_source = SimpleNamespace(close=lambda: calls.append("displayed-source"))
	dlg._shutdown_online = lambda: calls.append("online")
	dlg._unsubscribe_engine_settings = None
	dlg._unsub_engine_selection = None
	dlg._engine_shutdown_thread = None

	dlg._shutdown_engine()
	dlg._shutdown_engine()

	assert "timer" in calls
	assert "engine" in calls
	assert "online" in calls
	# The shared manager is borrowed, so it still accepts a new job afterwards.
	shared_manager.begin("review-workspace", "source", "position", "analysis")


def test_workspace_dialog_shutdown_closes_its_own_job_manager():
	from accessible_lichess.application.analysis_jobs import AnalysisJobManager
	from accessible_lichess.ui import workspace_dialog

	owned_manager = AnalysisJobManager()
	workspace, _snapshot_calls = _waiting_workspace_session()

	dlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dlg._engine_shutdown = False
	dlg._owns_analysis_job_manager = True
	dlg.analysis_job_manager = owned_manager
	dlg._analysis_job_workspace_id = "offline-workspace"
	dlg.workspace_session = workspace
	dlg._position_source = None
	dlg.analysis_orchestrator = SimpleNamespace(close=lambda: None)
	dlg._unsubscribe_policy_revision = lambda: None
	dlg._speech = SimpleNamespace(invalidate_session=lambda _session: None)
	dlg._speech_session_id = "offline-session"
	dlg._sound_feedback = None
	dlg._clock_timer = SimpleNamespace(Stop=lambda: None)
	dlg._game_unsubscribe = []
	dlg.game_controller = SimpleNamespace(close=lambda: None)
	dlg.engine_exploration = SimpleNamespace(close=lambda: None)
	dlg._stop_branch_analysis = lambda _reason: None
	dlg.engine_controller = SimpleNamespace(stop_analysis=lambda _reason: None, shutdown=lambda: None)
	dlg._displayed_analysis_source = SimpleNamespace(close=lambda: None)
	dlg._shutdown_online = lambda: None
	dlg._unsubscribe_engine_settings = None
	dlg._unsub_engine_selection = None
	dlg._engine_shutdown_thread = None

	dlg._shutdown_engine()

	with pytest.raises(RuntimeError, match="closed"):
		owned_manager.begin("offline-workspace", "source", "position", "analysis")

def test_spectator_readiness_distinguishes_waiting_ready_and_failed_streams():
	from accessible_lichess.application.workspace import PositionReadiness
	from accessible_lichess.lichess.spectator_stream import SpectatorConnectionState

	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._broadcast_mode = False
	dlg.cursor = SimpleNamespace(position_available=False)
	dlg.session = SimpleNamespace(connection_state=SpectatorConnectionState.FAILED)
	assert dlg._spectator_position_readiness() is PositionReadiness.FAILED

	dlg.session.connection_state = SpectatorConnectionState.RECONNECTING
	assert dlg._spectator_position_readiness() is PositionReadiness.WAITING

	dlg._broadcast_mode = True
	dlg.session.connection_state = SpectatorConnectionState.FAILED
	assert dlg._spectator_position_readiness() is PositionReadiness.WAITING

	dlg.cursor.position_available = True
	dlg._broadcast_mode = False
	assert dlg._spectator_position_readiness() is PositionReadiness.READY
