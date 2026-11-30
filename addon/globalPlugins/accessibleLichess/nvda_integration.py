from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from typing import Literal
from uuid import uuid4

import chess
import config
import globalPluginHandler
import gui
import logHandler
import speech
import ui
import wx
from scriptHandler import script

from .accessible_lichess.chess_core.board import BoardState, resolve_move_notation
from .accessible_lichess.controller.commands import BoardCommand, execute_board_command
from .accessible_lichess.controller.controller import AppMode, ChessController
from .accessible_lichess.controller.game_controller import OfflineGameController
from .accessible_lichess.controller.interaction_mode import InteractionMode, InteractionModeState
from .accessible_lichess.controller.keyboard import KeyGesture, map_board_gesture
from .accessible_lichess.engine.branch import AnalysisBranch
from .accessible_lichess.engine.configuration import save_engine_options
from .accessible_lichess.engine.controller import EngineAnalysisController
from .accessible_lichess.engine.exploration import EngineExplorationService
from .accessible_lichess.engine.models import (
	AnalysisResult,
	AnalysisStatus,
	EngineOptions,
	ExplorationResult,
)
from .accessible_lichess.engine.opponent import EngineOpponentController
from .accessible_lichess.engine.presentation import (
	format_engine_error,
	format_evaluation,
	format_variation,
	speak_san_move,
	variation_by_rank,
)
from .accessible_lichess.engine.service import EngineService
from .accessible_lichess.engine.variation import (
	StaleVariationError,
	VariationNavigator,
	cycle_variation_piece,
	legal_variation_moves,
	move_variation_selection,
	scan_variation_ray,
)
from .accessible_lichess.lichess.auth import LichessAccount, LichessOAuth, OAuthError
from .accessible_lichess.lichess.broadcast_stream import BroadcastRoundStreamService
from .accessible_lichess.lichess.broadcasts import (
	BroadcastGame,
	BroadcastRound,
	BroadcastTournament,
	LichessBroadcastClient,
	broadcast_game_snapshot,
)
from .accessible_lichess.lichess.challenges import ChallengeLists, LichessChallenges
from .accessible_lichess.lichess.client import AuthenticatedLichessClient, LichessAPIError, LichessClient
from .accessible_lichess.lichess.credentials import WindowsCredentialStore
from .accessible_lichess.lichess.game_history import LichessGameHistory
from .accessible_lichess.lichess.games import LichessGames, OngoingGame
from .accessible_lichess.lichess.models import (
	MoveSubmissionState,
	OnlineGameSnapshot,
	OnlineSessionState,
	PendingMove,
)
from .accessible_lichess.lichess.online_session import AccountRefreshFence, OnlineGameSession
from .accessible_lichess.lichess.spectator import LichessSpectator
from .accessible_lichess.lichess.spectator_stream import (
	SpectatorConnectionState,
	SpectatorSession,
	SpectatorSnapshot,
	SpectatorStreamService,
)
from .accessible_lichess.lichess.streams import (
	AccountConnectionState,
	AccountEvent,
	AccountEventKind,
	AccountEventService,
	OnlineGameStreamService,
)
from .accessible_lichess.lichess.tournament_watch import (
	LichessTournamentClient,
	TournamentDiscoveryService,
	TournamentGame,
)
from .accessible_lichess.offline.game_settings import GameSettings, OpponentKind, PlayerColor
from .accessible_lichess.offline.persistence import (
	LoadedGame,
	parse_pgn_collection,
	resume_game,
	serialize_session,
)
from .accessible_lichess.offline.preferences import save_game_preferences
from .accessible_lichess.policies.capabilities import Capability, PolicyError
from .accessible_lichess.presentation.announcements import (
	ClockWarningTracker,
	format_clock_announcement,
	format_coordinate_move,
	format_game_status,
	format_history_move,
	format_move_announcement,
	format_online_result,
	format_pgn_boundary,
	format_square,
	square_accessible_name,
	summary_announcement,
)
from .accessible_lichess.presentation.board_view import BoardViewDriver
from .accessible_lichess.presentation.speech import (
	AnnouncementCategory,
	AnnouncementPriority,
	SpeechCoordinator,
	SpeechEvent,
	format_exploration_line,
	format_exploration_request,
	format_exploration_summary,
)
from .accessible_lichess.sessions.models import MoveRejected, SessionStatus
from .accessible_lichess.sessions.offline import OfflineGameSession
from .accessible_lichess.sessions.spectator import (
	SpectatorAnalysisPositionSource,
	SpectatorCursor,
	SpectatorHistory,
	parse_spectator_history,
)
from .accessible_lichess.ui.analysis_modes import AnalysisModeCoordinator, ViewSnapshot
from .accessible_lichess.ui.dialog_lifecycle import dismiss_dialog
from .accessible_lichess.ui.main_menu import MainMenuDialog
from .accessible_lichess.ui.navigation import (
	Activity,
	ApplicationCoordinator,
	ContinueSource,
	FocusPolicy,
	NavigationModel,
	OngoingGameSummary,
	WorkspacePage,
	context_help_text,
	continue_game_choices,
	format_ongoing_game_label,
	workspace_page_for,
)

log = logHandler.log
_ENGINE_CONFIG_SECTION = "chessbeaconEngine"
_GAME_CONFIG_SECTION = "chessbeaconOfflineGame"


def _deliver_speech_message(text: str, priority: AnnouncementPriority) -> None:
	nvda_priority = {
		AnnouncementPriority.CRITICAL: speech.Spri.NOW,
		AnnouncementPriority.USER_REQUESTED: speech.Spri.NOW,
		AnnouncementPriority.NORMAL: None,
		AnnouncementPriority.BACKGROUND: speech.Spri.NEXT,
	}[priority]
	ui.message(text, speechPriority=nvda_priority)


def _register_engine_config() -> None:
	config.conf.spec[_ENGINE_CONFIG_SECTION] = {
		"path": 'string(default="")',
		"threads": "integer(default=1, min=1, max=128)",
		"hashMb": "integer(default=64, min=1, max=65536)",
		"multipv": "integer(default=3, min=1, max=128)",
		"timeLimit": "integer(default=2, min=1, max=600)",
		"depthLimit": "integer(default=0, min=0, max=256)",
		"pvLength": "integer(default=12, min=1, max=256)",
		"verbosity": 'option("minimal", "standard", "detailed", default="standard")',
	}
	config.conf.spec[_GAME_CONFIG_SECTION] = {
		"opponent": 'option("analysis", "human", "engine", default="analysis")',
		"playerColor": 'option("white", "black", "random", default="white")',
		"engineDifficulty": 'option("beginner", "easy", "medium", "hard", "maximum", default="medium")',
		"clockMinutes": "integer(default=0, min=0, max=240)",
		"incrementSeconds": "integer(default=0, min=0, max=120)",
		"autoFlip": "boolean(default=False)",
		"whiteName": 'string(default="White")',
		"blackName": 'string(default="Black")',
	}
class _NamedAccessible(wx.Accessible):
	"""Expose an authored control name through the native MSAA accessibility API."""

	def __init__(self, window: wx.Window, name: str):
		super().__init__(window)
		self.name = name

	def GetName(self, child_id: int) -> tuple[int, str]:
		if child_id == 0:
			return wx.ACC_OK, self.name
		return wx.ACC_NOT_IMPLEMENTED, ""


class ChessDialog(wx.Dialog):
	"""A screen-reader-friendly, keyboard-driven offline chess board."""

	def __init__(
		self,
		parent: wx.Window,
		on_destroy: Callable[[ChessDialog], None],
		on_menu: Callable[[], None],
		on_help: Callable[[Activity], None],
		speech: SpeechCoordinator | None = None,
	):
		display = wx.GetDisplaySize()
		size = (min(1440, max(800, display.width - 48)), min(900, max(560, display.height - 80)))
		super().__init__(parent, title="ChessBeacon", size=size, style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
		self.SetMinSize((min(size[0], 960), min(size[1], 640)))
		self.Centre()
		self.controller = ChessController()
		self.controller.select_square("e4")
		self.session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, analysis_only=True))
		self.engine_opponent_controller = None
		self.game_controller = OfflineGameController(
			self.session,
			self.controller,
			dispatch=lambda callback: wx.CallAfter(callback),
		)
		self.engine_service = EngineService(
			authorize=lambda: self.controller.require_capability(Capability.ENGINE_RECOMMENDATIONS),
			authorize_opponent=self._authorize_engine_opponent,
		)
		self.engine_controller = EngineAnalysisController(self.controller, self.engine_service)
		self.engine_exploration = EngineExplorationService(self.engine_service)
		self._engine_shutdown = False
		self._dirty = False
		self._clock_warnings = ClockWarningTracker()
		self._last_announced_moves: tuple[str, ...] = ()
		self._last_announced_result = None
		self._last_announced_status = self.session.snapshot.status
		self._engine_shutdown_thread: threading.Thread | None = None
		self._analysis_result: AnalysisResult | None = None
		self._pending_engine_action: str | None = None
		self._variation_navigator: VariationNavigator | None = None
		self._variation_root_fen: str | None = None
		self._variation_root_position_id: str | None = None
		self._variation_square = "e4"
		self._analysis_branch: AnalysisBranch | None = None
		self._analysis_square = self.controller.focused_square
		self._analysis_move_origin: str | None = None
		self._branch_analysis_search_id: str | None = None
		self._branch_analysis_auto = False
		self._selection_before_variation = self.controller.focused_square
		self._on_destroy = on_destroy
		self._on_menu = on_menu
		self._on_help = on_help
		self._activity = Activity.OFFLINE
		self._focus_policy = FocusPolicy()
		self._speech = speech or SpeechCoordinator()
		self._speech_session_id = f"workspace-{uuid4().hex}"
		self._ray_indexes = {True: 0, False: 0}
		self._ray_square = self.controller.focused_square
		self._online_closed = False
		self._online_oauth: LichessOAuth | None = None
		self._online_api: AuthenticatedLichessClient | None = None
		self._online_account: LichessAccount | None = None
		self._account_events: AccountEventService | None = None
		self._challenges: LichessChallenges | None = None
		self._games: LichessGames | None = None
		self._history: LichessGameHistory | None = None
		self._game_session: OnlineGameSession | None = None
		self._game_stream: OnlineGameStreamService | None = None
		self._current_game_id: str | None = None
		self._challenge_streams = []
		self._last_online_snapshot: OnlineGameSnapshot | None = None
		self._last_account_connection: AccountConnectionState | None = None
		self._last_game_connection: OnlineSessionState | None = None
		self._online_event_revision = 0
		self._announced_move_states: dict[str, MoveSubmissionState] = {}
		self._pending_command_move: tuple[str | None, str] | None = None
		self._challenge_ids: list[str] = []
		self._outgoing_challenge_ids: set[str] = set()
		self._ongoing_games: list[OngoingGame] = []
		self._online_timer = wx.Timer(self)
		self._online_cancel = threading.Event()
		self._logout_pending = False
		self._online_action_lock = threading.Lock()
		self._online_connect_lock = threading.Lock()
		self._online_worker_slots = threading.BoundedSemaphore(4)
		self._online_workers_lock = threading.Lock()
		self._online_workers: set[threading.Thread] = set()
		self._account_refresh_fence = AccountRefreshFence()
		self._challenge_streams_lock = threading.Lock()
		self._active_game_guard = WindowsCredentialStore("ChessBeacon/Lichess/ActiveGame")
		stored_game_ids = self._active_game_guard.load()
		self._guarded_game_ids = set(stored_game_ids.split(",")) if stored_game_ids else set()
		self._active_game_guard_saved = bool(self._guarded_game_ids)
		for game_id in sorted(self._guarded_game_ids):
			self.controller.register_active_competitive_game(game_id)
		active_game_id = min(self._guarded_game_ids, default=None)
		if active_game_id:
			self.controller.begin_online_game(active_game_id)
		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.HORIZONTAL)
		board_container = wx.Panel(panel)
		board_layout = wx.BoxSizer(wx.VERTICAL)
		instructions = wx.StaticText(
			board_container,
			label=(
				"Arrows: move square. Space or Enter: select/move. O: square and piece. M: legal moves. F: flip. "
				"Shift+A/D and Page Up/Down: previous/next source history move. Ctrl+F: FEN. Ctrl+O: open PGN. "
				"V/G: evaluation/best move. Shift+G applies the best move only in Analyze or eligible Play. "
				"Z toggles analysis. Alt+Shift+A/D cycles candidates or steps a selected staged line. I: commands. "
				"Commands view, analyze, and play switch modes. Analyze moves are hypothetical branches. "
				"Use line <ranks>(<plies>), lines <count>(<plies>), selectline <rank>, and readline. Escape: close."
			),
		)
		instructions.Wrap(720)
		board_layout.Add(instructions, 0, wx.ALL | wx.EXPAND, 8)
		menu_button = wx.Button(board_container, label="Main menu")
		menu_button.SetName("Return to the ChessBeacon main menu without ending the game")
		menu_button.Bind(wx.EVT_BUTTON, lambda _event: self._on_menu())
		board_layout.Add(menu_button, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		board_layout.Add(wx.StaticText(board_container, label="Current position"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
		self.position = wx.TextCtrl(board_container, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2)
		self.position.SetName("Chessboard position and selected square")
		board_layout.Add(self.position, 0, wx.ALL | wx.EXPAND, 8)
		board_layout.Add(wx.StaticText(board_container, label="Board squares"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
		self.board_panel = wx.Panel(board_container)
		self.board_panel.SetName("Chessboard squares")
		self.board_grid = wx.GridSizer(rows=8, cols=8, vgap=1, hgap=1)
		self.square_buttons: dict[str, wx.Button] = {}
		self._square_accessibility: dict[str, _NamedAccessible] = {}
		for coordinate in self.controller.ordered_squares():
			button = wx.Button(self.board_panel, label=coordinate.upper(), style=wx.BU_EXACTFIT)
			accessible_name = self._square_accessible_name(coordinate)
			if hasattr(button, "SetAccessibleName"):
				button.SetAccessibleName(accessible_name)
			else:
				accessible = _NamedAccessible(button, accessible_name)
				button.SetAccessible(accessible)
				self._square_accessibility[coordinate] = accessible
			button.SetMinSize((64, 38))
			button.Bind(wx.EVT_BUTTON, lambda _event, square=coordinate: self._on_square_button(square))
			self.square_buttons[coordinate] = button
			self.board_grid.Add(button, 1, wx.EXPAND)
		self.board_panel.SetSizer(self.board_grid)
		board_layout.Add(self.board_panel, 1, wx.ALL | wx.EXPAND, 8)
		board_layout.Add(wx.StaticText(board_container, label="Command input"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
		self.command_input = wx.TextCtrl(board_container)
		self.command_input.SetName("Command input")
		self.command_input.SetHint("Commands: view, analyze, play, line 1(4), lines 3(6), selectline 1, or readline")
		board_layout.Add(self.command_input, 0, wx.ALL | wx.EXPAND, 8)
		board_container.SetSizer(board_layout)
		self.activity_notebook = wx.Notebook(panel)
		self.activity_notebook.SetName("ChessBeacon activity workspace")
		self.offline_panel = self._new_activity_page("Play Offline")
		offline_layout = wx.BoxSizer(wx.VERTICAL)
		self._build_game_controls(self.offline_panel, offline_layout)
		self.offline_panel.SetSizer(offline_layout)
		self.offline_panel.FitInside()
		self.online_panel = self._new_activity_page("Play Online")
		online_layout = wx.BoxSizer(wx.VERTICAL)
		self._build_online_controls(self.online_panel, online_layout)
		self.online_panel.SetSizer(online_layout)
		self.online_panel.FitInside()
		self.review_panel = self._new_activity_page("Review & Analyze")
		review_layout = wx.BoxSizer(wx.VERTICAL)
		self._build_review_controls(self.review_panel, review_layout)
		self._build_engine_controls(self.review_panel, review_layout)
		self.review_panel.SetSizer(review_layout)
		self.review_panel.FitInside()
		self.settings_panel = self._new_activity_page("Settings")
		settings_layout = wx.BoxSizer(wx.VERTICAL)
		self._build_settings_controls(self.settings_panel, settings_layout)
		self.settings_panel.SetSizer(settings_layout)
		self.settings_panel.FitInside()
		layout.Add(board_container, 3, wx.ALL | wx.EXPAND, 8)
		layout.Add(self.activity_notebook, 2, wx.ALL | wx.EXPAND, 8)
		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizer(outer)
		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)
		self.Bind(wx.EVT_TIMER, self._poll_online, self._online_timer)
		self.view = BoardViewDriver(
			self._focused_button_coordinate,
			self._focus_square_button,
			self._set_square_accessible_name,
			self.position.SetValue,
			self._reorder_square_buttons,
		)
		self.analysis_modes = AnalysisModeCoordinator(
			self._speech_session_id,
			self.controller.interaction_mode_state,
			get_source_position=self._mode_source_position,
			get_view_snapshot=self._capture_view_snapshot,
			restore_view=self._restore_view_snapshot,
			show_branch=self._show_analysis_branch,
			can_analyze=self._can_analyze_mode,
			can_play=self._can_play_mode,
			announce=lambda message: self._announce(message, category=AnnouncementCategory.APPLICATION_STATE),
		)
		if self.controller.interaction_mode is InteractionMode.ANALYZE:
			self.analysis_modes.set_mode(InteractionMode.ANALYZE)
		self._game_unsubscribe = (
			self.game_controller.subscribe_position_changes(lambda: wx.CallAfter(self._on_game_position_change)),
			self.game_controller.subscribe_move_rejections(
				lambda event: wx.CallAfter(self._on_move_rejected, event)
			),
		)
		self._clock_timer = wx.Timer(self)
		self.Bind(wx.EVT_TIMER, self._on_clock_timer, self._clock_timer)
		self._clock_timer.Start(1000)
		self._render_all()
		self._update_game_controls()
		self._online_timer.Start(250)
		if active_game_id:
			self.online_status.SetLabel("A prior online game may still be active. Connect to Lichess to restore its state.")

	def _square_accessible_name(self, coordinate: str) -> str:
		return square_accessible_name(
			self._display_board,
			coordinate,
			is_move_origin=(
				self._variation_navigator is None
				and coordinate == (
					self._analysis_move_origin
					if self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE
					else self.controller.move_origin
				)
			),
		)

	def _mode_source_position(self) -> tuple[str, str]:
		if self._variation_navigator is not None and self._variation_root_fen and self._variation_root_position_id:
			return self._variation_root_fen, self._variation_root_position_id
		return self.controller.fen, self.controller.position_id

	def _capture_view_snapshot(self) -> ViewSnapshot:
		fen, position_id = self._mode_source_position()
		return ViewSnapshot(
			self._speech_session_id, position_id, fen, self.controller.focused_square,
			self.controller.white_at_bottom,
		)

	def _restore_view_snapshot(self, snapshot: ViewSnapshot) -> None:
		self._analysis_branch = None
		self._analysis_move_origin = None
		self._variation_navigator = None
		self.controller.select_square(snapshot.selected_square)
		self.controller.set_orientation(snapshot.white_at_bottom)
		self._render_all()

	def _show_analysis_branch(self, branch: AnalysisBranch) -> None:
		self._analysis_branch = branch
		self._analysis_move_origin = None
		self._analysis_square = self.controller.focused_square
		self._variation_navigator = None
		self._render_all()

	def _can_analyze_mode(self) -> bool:
		try:
			self.controller.require_capability(Capability.ENGINE_RECOMMENDATIONS)
			return True
		except PolicyError:
			return False

	def _can_play_mode(self) -> bool:
		if self.controller.mode is AppMode.ONLINE_GAME:
			return self.controller.is_live_online_position and self._game_session is not None
		if self.controller.mode in (AppMode.OFFLINE_BOARD, AppMode.ANALYSIS):
			return (
				not self.session.settings.analysis_only
				and self.session.snapshot.status.value == "active"
			)
		return False

	@property
	def _display_board(self):
		if self._variation_navigator is not None:
			return type(self.controller.board)(self._variation_navigator.board)
		if self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE:
			return type(self.controller.board)(self._analysis_branch.board)
		return self.controller.board

	@property
	def _display_square(self) -> str:
		if self._variation_navigator is not None:
			return self._variation_square
		if self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE:
			return self._analysis_square
		return self.controller.focused_square

	def _focused_button_coordinate(self) -> str | None:
		focused = wx.Window.FindFocus()
		return next((square for square, button in self.square_buttons.items() if button is focused), None)

	def _focus_square_button(self, coordinate: str) -> None:
		self.square_buttons[coordinate].SetFocus()

	def _set_square_accessible_name(self, coordinate: str, name: str) -> None:
		button = self.square_buttons[coordinate]
		if hasattr(button, "SetAccessibleName"):
			button.SetAccessibleName(name)
		elif coordinate in self._square_accessibility:
			self._square_accessibility[coordinate].name = name

	def _reorder_square_buttons(self, coordinates) -> None:
		self.board_grid.Clear(False)
		for coordinate in coordinates:
			self.board_grid.Add(self.square_buttons[coordinate], 1, wx.EXPAND)
		for previous, current in pairwise(coordinates):
			self.square_buttons[current].MoveAfterInTabOrder(self.square_buttons[previous])
		self.board_grid.Layout()

	def focus_selected_square(self) -> None:
		self.view.focus_square(self._display_square)

	def show(self) -> None:
		self.Show()
		self.Raise()
		self._speech.set_foreground_session(self._speech_session_id)
		# wx may restore notebook focus after Show; reapply the activity's intended focus afterward.
		wx.CallAfter(self.focus)

	def hide(self) -> None:
		self._remember_current_focus()
		self.Hide()
		if self._speech.foreground_session == self._speech_session_id:
			self._speech.set_foreground_session(None)

	def focus(self) -> None:
		target = self._focus_policy.target(self._activity, self._focus_target_is_valid, None)
		if target is not None and self._restore_focus_target(target):
			return
		if self._activity is Activity.SETTINGS:
			self.edit_game_preferences_button.SetFocus()
		elif self._activity is Activity.ONLINE:
			if self._online_account is None:
				self.connect_account_button.SetFocus()
			else:
				self.refresh_lichess_button.SetFocus()
		else:
			self.focus_selected_square()

	def _remember_current_focus(self) -> None:
		focused = wx.Window.FindFocus()
		window = focused
		while window is not None and window is not self:
			window = window.GetParent()
		if window is not self or focused is None:
			return
		coordinate = next((square for square, button in self.square_buttons.items() if button is focused), None)
		if coordinate is not None:
			self._focus_policy.remember(self._activity, f"square:{coordinate}")
			return
		name = focused.GetName()
		if name:
			self._focus_policy.remember(self._activity, f"name:{name}")
		else:
			self._focus_policy.remember(self._activity, f"id:{focused.GetId()}")

	def _focus_target_window(self, target: str):
		if target.startswith("square:"):
			return self.square_buttons.get(target.removeprefix("square:"))
		windows = [self]
		while windows:
			parent = windows.pop()
			for child in parent.GetChildren():
				windows.append(child)
				if target.startswith("name:") and child.GetName() == target.removeprefix("name:"):
					return child
				if target.startswith("id:") and str(child.GetId()) == target.removeprefix("id:"):
					return child
		return None

	def _focus_target_is_valid(self, target: str) -> bool:
		window = self._focus_target_window(target)
		return window is not None and window.IsEnabled() and window.IsShown()

	def _restore_focus_target(self, target: str) -> bool:
		window = self._focus_target_window(target)
		if window is None or not window.IsEnabled() or not window.IsShown():
			return False
		window.SetFocus()
		return True

	def show_activity(self, activity: Activity) -> None:
		page = workspace_page_for(activity)
		self.activity_notebook.SetSelection({
			WorkspacePage.OFFLINE: 0,
			WorkspacePage.ONLINE: 1,
			WorkspacePage.REVIEW_ANALYZE: 2,
			WorkspacePage.SETTINGS: 3,
		}[page])
		self._activity = activity

	@property
	def account_username(self) -> str | None:
		return self._online_account.username if self._online_account is not None else None

	def _on_square_button(self, coordinate: str) -> None:
		if self._variation_navigator is not None:
			self._variation_square = coordinate
			self._announce(format_square(self._display_board, coordinate))
			return
		if self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE:
			if not self._guard_analysis_mode():
				return
			self._analysis_square = coordinate
			self._activate_analysis_square()
			return
		self.controller.select_square(coordinate)
		self._reset_ray_cycle()
		self._activate_square()

	def _on_key(self, event: wx.KeyEvent) -> None:
		if self.FindFocus() is self.command_input:
			if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
				self._on_command_enter(event)
			elif event.GetKeyCode() == wx.WXK_ESCAPE:
				self.command_input.SetValue("")
				self.focus_selected_square()
			else:
				event.Skip()
			return
		if isinstance(self.FindFocus(), wx.TextCtrl):
			event.Skip()
			return
		if event.GetKeyCode() == wx.WXK_F1:
			self._on_help(self._activity)
			return
		if event.GetKeyCode() == wx.WXK_ESCAPE and self.FindFocus() not in self.square_buttons.values():
			self._on_menu()
			return
		gesture = self._gesture_from_event(event)
		board_focused = self.FindFocus() in self.square_buttons.values()
		engine_controls_focused = self.FindFocus() in {
			getattr(self, "engine_toggle_button", None),
			getattr(self, "engine_results", None),
			getattr(self, "engine_status", None),
		}
		action = map_board_gesture(
			gesture,
			board_focused=board_focused,
			command_focused=False,
			engine_controls_focused=engine_controls_focused,
		)
		if action is None:
			event.Skip()
			return
		try:
			if action.name == "escape":
				self._on_menu()
			elif action.name == "move_focus" and action.argument == "up":
				self._move_square(0, 1)
			elif action.name == "move_focus" and action.argument == "down":
				self._move_square(0, -1)
			elif action.name == "move_focus" and action.argument == "left":
				self._move_square(-1, 0)
			elif action.name == "move_focus" and action.argument == "right":
				self._move_square(1, 0)
			elif action.name == "activate":
				self._activate_square()
			elif action.name == "open_pgn":
				self._open_pgn()
			elif action.name == "announce_fen":
				self._announce_fen()
			elif action.name == "command_input":
				self.command_input.SetFocus()
				self.command_input.SetSelection(-1, -1)
			elif action.name == "announce_square":
				self._announce_square()
			elif action.name == "announce_capture":
				self._announce_capture()
			elif action.name == "announce_last_move":
				self._announce_last_move()
			elif action.name in ("announce_legal_moves", "announce_legal_captures"):
				self._announce_legal_moves(captures_only=action.name == "announce_legal_captures")
			elif action.name == "flip":
				self._flip_board()
			elif action.name in {"previous_move", "previous_pgn", "next_move", "next_pgn"}:
				self._execute_semantic_action(
					"previous_move" if action.name in {"previous_move", "previous_pgn"} else "next_move"
				)
			elif action.name in {
				"announce_clock", "analysis_eval", "analysis_best", "analysis_play_best",
				"analysis_prev_line", "analysis_next_line", "toggle_engine_analysis",
			}:
				self._execute_semantic_action(action.name, action.argument)
			elif action.name in ("navigate_rank", "navigate_file"):
				self._navigate_rank_or_file(action.argument, action.name == "navigate_file")
			elif action.name in ("diagonal_ray", "reverse_diagonal_ray", "rank_file_ray", "reverse_ray"):
				self._announce_ray(diagonal=action.name in ("diagonal_ray", "reverse_diagonal_ray"), reverse=action.name in ("reverse_diagonal_ray", "reverse_ray"))
			elif action.name in ("cycle_piece", "cycle_piece_reverse"):
				self._cycle_piece(action.argument, reverse=action.name == "cycle_piece_reverse")
			elif action.name == "focus_square" and action.argument:
				if self._variation_navigator is not None:
					self._variation_square = action.argument
				elif self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE:
					self._analysis_square = action.argument
				else:
					self.controller.select_square(action.argument)
				self.focus_selected_square()
			else:
				event.Skip()
		except Exception:
			log.exception("Chess dialog command failed")
			self._announce("The chess command could not be completed.")

	@staticmethod
	def _gesture_from_event(event: wx.KeyEvent) -> KeyGesture:
		key_code = event.GetKeyCode()
		special = {
			wx.WXK_UP: "UP",
			wx.WXK_DOWN: "DOWN",
			wx.WXK_LEFT: "LEFT",
			wx.WXK_RIGHT: "RIGHT",
			wx.WXK_SPACE: "SPACE",
			wx.WXK_RETURN: "ENTER",
			wx.WXK_NUMPAD_ENTER: "ENTER",
			wx.WXK_ESCAPE: "ESCAPE",
			wx.WXK_PAGEUP: "PAGEUP",
			wx.WXK_PAGEDOWN: "PAGEDOWN",
			wx.WXK_HOME: "HOME",
			wx.WXK_END: "END",
		}
		key = special.get(key_code, chr(key_code).upper() if 0 <= key_code < 128 else "")
		return KeyGesture(key, event.ShiftDown(), event.ControlDown(), event.AltDown())

	def _move_square(self, file_delta: int, rank_delta: int) -> None:
		previous = self._display_square
		if self._variation_navigator is not None:
			self._variation_square = move_variation_selection(
				self._variation_square,
				file_delta,
				rank_delta,
				white_at_bottom=self.controller.white_at_bottom,
			)
		elif self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE:
			self._analysis_square = move_variation_selection(
				self._analysis_square,
				file_delta,
				rank_delta,
				white_at_bottom=self.controller.white_at_bottom,
			)
		else:
			self.controller.move_selection(file_delta, rank_delta)
		self._reset_ray_cycle()
		if self._display_square != previous:
			self.focus_selected_square()
		else:
			self._announce(f"Board edge. {self._square_accessible_name(previous)}")

	def _activate_square(self) -> None:
		if self.controller.mode is AppMode.ONLINE_GAME and not self.controller.is_live_online_position:
			self._announce("Historical online positions are read only. Return to the live position to move.")
			return
		if self._variation_navigator is not None:
			self._announce("Engine variations are read only.")
			return
		if self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE:
			if not self._guard_analysis_mode():
				return
			self._activate_analysis_square()
			return
		if self.controller.interaction_mode is InteractionMode.VIEW:
			self._announce("Switch to Analyze or Play mode before making a move.")
			return
		if self.controller.mode is AppMode.PGN_REVIEW:
			self._announce("PGN review is read only.")
			return
		coordinate = self.controller.focused_square
		piece = self.controller.board.describe_square(coordinate).piece
		if self.controller.move_origin is None:
			try:
				self.controller.select_move_origin(coordinate)
			except ValueError:
				self._announce(f"No legal moves from {coordinate}.")
				return
			self.view.update_squares({coordinate: self._square_accessible_name(coordinate)})
			self._announce(f"Selected {piece} on {coordinate}. Choose a destination.")
			return
		if coordinate == self.controller.move_origin:
			self.controller.cancel_move_selection()
			self.view.update_squares({coordinate: self._square_accessible_name(coordinate)})
			self._announce("Move selection cancelled.")
			return
		if piece and self.controller.legal_moves(coordinate):
			previous_origin = self.controller.move_origin
			self.controller.select_move_origin(coordinate)
			self.view.update_squares({square: self._square_accessible_name(square) for square in {coordinate, previous_origin}})
			self._announce(f"Selected {piece} on {coordinate}. Choose a destination.")
			return
		origin = self.controller.move_origin
		promotion = None
		candidates = [
			move for move in self.controller.legal_moves(origin)
			if move.to_square == coordinate and len(move.uci) == 5
		]
		if candidates:
			choices = [("Queen", "q"), ("Rook", "r"), ("Bishop", "b"), ("Knight", "n")]
			dialog = wx.SingleChoiceDialog(self, "Promote pawn to:", "Pawn promotion", [label for label, _ in choices])
			try:
				if dialog.ShowModal() != wx.ID_OK:
					return
				promotion = choices[dialog.GetSelection()][1]
			finally:
				dialog.Destroy()
		if self.controller.mode is AppMode.ONLINE_GAME:
			uci = origin + coordinate + (promotion or "")
			self.controller.cancel_move_selection()
			self.view.update_squares({origin: self._square_accessible_name(origin)})
			self._submit_online_move(uci)
			return
		try:
			self.game_controller.request_move(origin + coordinate + (promotion or ""))
		except ValueError:
			self._announce(f"Illegal move from {origin} to {coordinate}. Choose a legal destination or cancel selection.")
			return
		self._reset_ray_cycle()

	def _activate_analysis_square(self) -> None:
		if not self._guard_analysis_mode():
			return
		branch = self._analysis_branch
		if branch is None:
			return
		board = branch.board
		coordinate = self._analysis_square
		if self._analysis_move_origin is None:
			piece = board.piece_at(chess.parse_square(coordinate))
			if piece is None or piece.color != board.turn:
				self._announce(f"No legal moves from {coordinate}.")
				return
			self._analysis_move_origin = coordinate
			self.view.update_squares({coordinate: self._square_accessible_name(coordinate)})
			self._announce(f"Selected {piece.symbol()} on {coordinate}. Choose a destination.")
			return
		origin = self._analysis_move_origin
		candidates = [move for move in board.legal_moves if move.from_square == chess.parse_square(origin)
			and move.to_square == chess.parse_square(coordinate)]
		if not candidates:
			self._announce(f"Illegal move from {origin} to {coordinate}.")
			return
		move = candidates[0]
		if len(candidates) > 1:
			choices = [("Queen", "q"), ("Rook", "r"), ("Bishop", "b"), ("Knight", "n")]
			dialog = wx.SingleChoiceDialog(self, "Promote pawn to:", "Pawn promotion", [label for label, _ in choices])
			try:
				if dialog.ShowModal() != wx.ID_OK:
					return
				promotion_symbol = choices[dialog.GetSelection()][1]
				move = next(
					candidate for candidate in candidates
					if candidate.promotion == chess.Piece.from_symbol(promotion_symbol).piece_type
				)
			finally:
				dialog.Destroy()
		san = board.san(move)
		try:
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self._leave_variation()
			branch.push_notation(move.uci(), source="user")
			self.analysis_modes.clear_exploration_lines()
		except ValueError as error:
			self._announce(str(error))
			return
		self._analysis_move_origin = None
		self._analysis_square = move.uci()[2:4]
		self._render_all()
		self._branch_position_changed()
		self._announce(san, category=AnnouncementCategory.USER_REQUESTED)

	def _render_all(self) -> None:
		if self._variation_navigator is not None:
			try:
				position_id = (
					self._analysis_branch.position_id
					if self.controller.interaction_mode is InteractionMode.ANALYZE and self._analysis_branch is not None
					else self.controller.position_id
				)
				self._variation_navigator.assert_current(position_id)
			except StaleVariationError:
				self._variation_navigator = None
		board = self._display_board
		self.view.update_squares({square: self._square_accessible_name(square) for square in self.square_buttons})
		self.view.update_summary(summary_announcement(board))

	def _render_move(self, move) -> None:
		self.view.update_squares({square: self._square_accessible_name(square) for square in move.changed_squares})
		self.view.update_summary(summary_announcement(self._display_board))

	def _announce(
		self,
		text: str,
		*,
		category: AnnouncementCategory = AnnouncementCategory.GAME_EVENT,
		priority: AnnouncementPriority = AnnouncementPriority.NORMAL,
		event_id: str | None = None,
		revision: int | str | None = None,
	) -> None:
		self._speech.announce(
			SpeechEvent(
				text=text,
				category=category,
				priority=priority,
				source="chess-workspace",
				session_id=self._speech_session_id,
				revision=revision,
				event_id=event_id,
			),
			lambda message: _deliver_speech_message(message, priority),
		)

	def _announce_if_open(self, text: str) -> None:
		if not self._engine_shutdown:
			self._announce(text)

	def _announce_square(self) -> None:
		self._announce(
			format_square(self._display_board, self._display_square),
			category=AnnouncementCategory.USER_REQUESTED,
			priority=AnnouncementPriority.USER_REQUESTED,
		)

	def _announce_fen(self) -> None:
		self._announce(
			self._display_board.fen,
			category=AnnouncementCategory.USER_REQUESTED,
			priority=AnnouncementPriority.USER_REQUESTED,
		)

	def _announce_capture(self) -> None:
		move = self._display_board.last_move
		self._announce(
			f"Captured {move.captured_piece}." if move and move.captured_piece else "No piece was captured on the last move.",
			category=AnnouncementCategory.USER_REQUESTED,
			priority=AnnouncementPriority.USER_REQUESTED,
		)

	def _announce_last_move(self) -> None:
		move = self._display_board.last_move
		self._announce(
			format_move_announcement(move, self._display_board) if move else "No moves have been made.",
			category=AnnouncementCategory.USER_REQUESTED,
			priority=AnnouncementPriority.USER_REQUESTED,
		)

	def _announce_move(self, move) -> None:
		self._announce(format_move_announcement(move, self.controller.board))

	def _announce_legal_moves(self, *, captures_only: bool = False) -> None:
		if self._variation_navigator is not None:
			moves = legal_variation_moves(
				self._variation_navigator.board,
				self._display_square,
				captures_only=captures_only,
			)
			move_names = moves
		elif self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE:
			moves = legal_variation_moves(
				self._analysis_branch.board,
				self._display_square,
				captures_only=captures_only,
			)
			move_names = moves
		else:
			moves = self.controller.legal_moves()
			if captures_only:
				moves = [move for move in moves if move.capture]
			move_names = tuple(move.san for move in moves)
		if not moves:
			message = "No legal captures." if captures_only else f"No legal moves from {self._display_square}."
		else:
			label = "Legal captures" if captures_only else "Legal moves"
			message = f"{label} from {self._display_square}: " + ", ".join(move_names)
		self._announce(
			message,
			category=AnnouncementCategory.USER_REQUESTED,
			priority=AnnouncementPriority.USER_REQUESTED,
		)

	def _flip_board(self) -> None:
		white_at_bottom = self.controller.toggle_orientation()
		self.view.reorder_squares(self.controller.ordered_squares())
		self._announce("Board flipped. White at bottom." if white_at_bottom else "Board flipped. Black at bottom.")

	def _cycle_piece(self, piece_symbol: str, *, reverse: bool) -> None:
		if self._variation_navigator is not None:
			square = cycle_variation_piece(
				self._variation_navigator.board,
				self._variation_square,
				piece_symbol,
				reverse=reverse,
				white_at_bottom=self.controller.white_at_bottom,
			)
			if square is not None:
				self._variation_square = square
		elif self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE:
			square = cycle_variation_piece(
				self._analysis_branch.board,
				self._analysis_square,
				piece_symbol,
				reverse=reverse,
				white_at_bottom=self.controller.white_at_bottom,
			)
			if square is not None:
				self._analysis_square = square
		else:
			square = self.controller.cycle_piece(piece_symbol, reverse=reverse)
		if square is None:
			self._announce(f"No {piece_symbol} pieces on the board.")
			return
		self.focus_selected_square()

	def _navigate_rank_or_file(self, value: str, shift: bool) -> None:
		value = chr(ord("a") + int(value) - 1) if shift else value
		current_square = self._display_square
		if shift:
			coordinate = f"{value}{current_square[1]}"
		else:
			coordinate = f"{current_square[0]}{int(value)}"
		if self._variation_navigator is not None:
			self._variation_square = coordinate
		elif self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE:
			self._analysis_square = coordinate
		else:
			self.controller.select_square(coordinate)
		self._reset_ray_cycle()
		self.focus_selected_square()
		if self._display_square == current_square:
			self._announce_square()

	def _announce_ray(self, *, diagonal: bool, reverse: bool) -> None:
		if self._ray_square != self._display_square:
			self._reset_ray_cycle()
		self._ray_square = self._display_square
		if self._variation_navigator is not None:
			rays = scan_variation_ray(
				self._variation_square,
				diagonal=diagonal,
				reverse=reverse,
				white_at_bottom=self.controller.white_at_bottom,
			)
		elif self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE:
			rays = scan_variation_ray(
				self._analysis_square,
				diagonal=diagonal,
				reverse=reverse,
				white_at_bottom=self.controller.white_at_bottom,
			)
		else:
			rays = self.controller.scan_ray(diagonal=diagonal, reverse=reverse)
		index = self._ray_indexes[diagonal]
		self._ray_indexes[diagonal] = (index + 1) % len(rays)
		ray = rays[index]
		kind = "diagonal" if diagonal else "rank/file"
		if not ray:
			self._announce(f"No squares along this {kind} ray.")
			return
		items = [
			f"{square}, {self._display_board.describe_square(square).piece or 'empty'}"
			for square in ray
		]
		self._announce(f"{kind.capitalize()} ray: " + "; ".join(items))

	def _reset_ray_cycle(self) -> None:
		self._ray_indexes = {True: 0, False: 0}
		self._ray_square = self._display_square

	def _on_command_enter(self, _event: wx.CommandEvent) -> None:
		_event.StopPropagation()
		_event.Skip(False)
		command_text = self.command_input.GetValue()
		result = execute_board_command(command_text, self._execute_command)
		if result.error:
			self._announce(result.error)
		if result.succeeded:
			self.command_input.SetValue("")
			self.focus_selected_square()

	def _execute_command(self, command: BoardCommand) -> bool:
		if command.name in {
			"previous_move", "next_move", "analysis_eval", "analysis_best",
			"analysis_prev_line", "analysis_next_line", "announce_clock", "announce_last_move",
			"announce_opponent", "return_live", "analysis_stop", "mode_view", "mode_analyze", "mode_play",
			"analysis_line", "analysis_lines", "analysis_nextline", "analysis_select_line",
			"analysis_read_line", "analysis_branch", "analysis_parent", "analysis_root", "analysis_back",
			"analysis_undo", "analysis_redo",
		}:
			self._execute_semantic_action(command.name, command.argument)
			return True
		if command.name == "move":
			if self._variation_navigator is not None:
				self._announce("Engine variations are read only.")
				return False
			if self.controller.interaction_mode is InteractionMode.ANALYZE:
				if not self._guard_analysis_mode():
					return False
				if self._analysis_branch is None:
					self.analysis_modes.set_mode(InteractionMode.ANALYZE)
				self.engine_exploration.cancel()
				self._stop_branch_analysis()
				self._leave_variation()
				self._analysis_branch.push_notation(command.argument, source="user")
				self.analysis_modes.clear_exploration_lines()
				self._analysis_move_origin = None
				self._render_all()
				self._branch_position_changed()
				self._announce(self._analysis_branch.current_node.san, category=AnnouncementCategory.USER_REQUESTED)
				return True
			if self.controller.mode is AppMode.PGN_REVIEW:
				self._announce("PGN review is read only. Switch to Analyze mode to make a hypothetical move.")
				return False
			if self.controller.interaction_mode is InteractionMode.VIEW:
				self._announce("Switch to Analyze or Play mode before making a move.")
				return False
			move = resolve_move_notation(self.controller.board.board, command.argument)
			if self.controller.mode is AppMode.ONLINE_GAME:
				self._submit_online_move(move.uci(), command.argument)
				return False
			snapshot = self.game_controller.session.snapshot
			if snapshot.status.value != "active":
				self._announce("The offline game is not active.")
				return False
			current_player = snapshot.white if snapshot.turn == "white" else snapshot.black
			if current_player.kind.value != "human":
				self._announce("It is the engine's turn.")
				return False
			revision = snapshot.position_revision
			self.game_controller.request_move(move.uci())
			accepted = self.game_controller.session.snapshot.position_revision > revision
			if accepted:
				self._reset_ray_cycle()
			return accepted
		elif command.name == "board":
			if command.argument is not None:
				if self._variation_navigator is not None:
					self._variation_square = command.argument
				else:
					self.controller.select_square(command.argument)
			self._reset_ray_cycle()
			self.focus_selected_square()
			return True
		elif command.name == "pieces":
			self._announce_pieces(command.argument)
			return True
		elif command.name == "scan":
			self._announce_rank_or_file(command.argument)
			return True
		elif command.name == "help":
			self._announce(
				"Commands: SAN or UCI moves, b <square>, p <piece>, s <rank or file>, "
				"c/clock, l/last, o, eval, best [1-128], view, analyze, play, line/lines/nextline, "
				"selectline, readline, branch, parent, root, back, undo, redo, prev, next, or help."
			)
			return True
		return False

	def _execute_semantic_action(self, name: str, argument: str | None = None) -> None:
		if name in ("mode_view", "mode_analyze", "mode_play"):
			mode = {
				"mode_view": InteractionMode.VIEW,
				"mode_analyze": InteractionMode.ANALYZE,
				"mode_play": InteractionMode.PLAY,
			}[name]
			try:
				if mode is not InteractionMode.ANALYZE:
					self._branch_analysis_auto = False
				self.engine_controller.stop_analysis()
				if mode is not InteractionMode.ANALYZE:
					self.engine_exploration.cancel()
					self._stop_branch_analysis()
				self.analysis_modes.set_mode(mode)
			except (PolicyError, RuntimeError) as error:
				self._announce(str(error))
			return
		elif name in ("analysis_line", "analysis_nextline", "analysis_lines"):
			self._start_branch_exploration(name, argument)
		elif name == "analysis_select_line":
			try:
				line = self.analysis_modes.select_line(int(argument))
				self._analysis_square = self.controller.focused_square
				self._render_all()
				self._branch_position_changed()
				self._announce_line_summary(line)
			except ValueError as error:
				self._announce(str(error))
		elif name == "analysis_read_line":
			line = self.analysis_modes.selected_line
			self._announce("No engine line is selected." if line is None else " ".join(line.san_moves))
		elif name == "analysis_branch":
			branch = self.analysis_modes.active_branch
			if branch is None or not branch.current_node.child_ids:
				self._announce("No saved branches at this position.")
			elif argument is not None:
				self._navigate_analysis_branch(name, argument)
			else:
				choices = [child.san for child in branch.current_children]
				self._announce("Branch choices: " + ", ".join(choices))
		elif name in ("analysis_parent", "analysis_root", "analysis_undo", "analysis_redo"):
			self._navigate_analysis_branch(name, argument)
		elif name == "analysis_back":
			self._branch_analysis_auto = False
			self.engine_exploration.cancel()
			self.analysis_modes.set_mode(InteractionMode.VIEW)
			self._render_all()
		elif name == "previous_move":
			if self.controller.interaction_mode is InteractionMode.ANALYZE:
				self._branch_analysis_auto = False
				self.engine_exploration.cancel()
				self._stop_branch_analysis()
				self.analysis_modes.set_mode(InteractionMode.VIEW)
			self._navigate_pgn(forward=False)
		elif name == "next_move":
			if self.controller.interaction_mode is InteractionMode.ANALYZE:
				self._branch_analysis_auto = False
				self.engine_exploration.cancel()
				self._stop_branch_analysis()
				self.analysis_modes.set_mode(InteractionMode.VIEW)
			self._navigate_pgn(forward=True)
		elif name == "announce_clock":
			self._read_online_clock()
		elif name == "announce_last_move":
			self._announce_last_move()
		elif name == "announce_opponent":
			self._announce_opponent()
		elif name == "analysis_eval":
			if self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE:
				self._analyze_branch_position("evaluation")
			else:
				self._announce_current_evaluation()
		elif name == "analysis_best":
			if self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE:
				self._analyze_branch_position("best", int(argument) if argument else 1)
			else:
				self._announce_best_move(int(argument) if argument else 1)
		elif name == "analysis_play_best":
			self._play_best_move()
		elif name == "toggle_engine_analysis":
			self._toggle_engine_analysis()
		elif name == "analysis_prev_line":
			self._cycle_analysis_line(forward=False)
		elif name == "analysis_next_line":
			self._cycle_analysis_line(forward=True)
		elif name == "return_live":
			self._announce("Use live in the Watch Game workspace to return to the latest spectator position.")
		elif name == "analysis_stop":
			was_auto_running = self._branch_analysis_auto
			self._branch_analysis_auto = False
			exploration_stopped = self.engine_exploration.cancel()
			if self.controller.interaction_mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
				was_running = was_auto_running or exploration_stopped or self._branch_analysis_search_id is not None
				was_running = self.engine_controller.stop_analysis() or was_running
				self._stop_branch_analysis()
				self._announce(
					"Stopped analysis of the current branch."
					if was_running
					else "No analysis is running for the current branch."
				)
				return
			self._stop_branch_analysis()
			self._stop_engine_analysis(None)

	def _start_branch_exploration(self, name: str, argument: str | None) -> None:
		try:
			if self.controller.interaction_mode is not InteractionMode.ANALYZE:
				self.analysis_modes.set_mode(InteractionMode.ANALYZE)
			if not self._guard_analysis_mode():
				return
			branch = self.analysis_modes.active_branch
			if branch is None:
				raise ValueError("Analysis branch is unavailable")
			path_text, length_text = (argument or "").split("|", 1)
			plies = int(length_text)
			self.analysis_modes.clear_exploration_lines()
			self.engine_controller.stop_analysis()
			is_current = lambda position_id: (
				self.analysis_modes.active_branch is branch
				and branch.position_id == position_id
				and self._mode_source_position() == (branch.root_fen, branch.source_position_id)
				and self.controller.interaction_mode is InteractionMode.ANALYZE
				and self._can_analyze_mode()
			)
			callback = lambda result: wx.CallAfter(self._apply_exploration_result, branch, result)
			if name == "analysis_lines":
				count = int(path_text)
				request_speech = format_exploration_request((), plies, line_count=count)
				self.engine_exploration.explore_lines(
					branch.current_fen, branch.position_id, count, plies, self._engine_options(),
					authorize=self._can_analyze_mode, is_current=is_current, callback=callback,
				)
			else:
				rank_path = tuple(int(rank) for rank in path_text.split(">"))
				request_speech = format_exploration_request(rank_path, plies)
				self.engine_exploration.explore_line(
					branch.current_fen, branch.position_id, rank_path, plies, self._engine_options(),
					authorize=self._can_analyze_mode, is_current=is_current, callback=callback,
				)
			self._announce(request_speech, category=AnnouncementCategory.APPLICATION_STATE)
		except (PolicyError, ValueError, RuntimeError) as error:
			self._announce(str(error))

	def _analyze_branch_position(self, action: str, rank: int = 1) -> None:
		branch = self._analysis_branch
		if branch is None:
			self._announce("Analysis is not allowed for this source position.")
			return
		if not self._guard_analysis_mode():
			return
		self.engine_exploration.cancel()
		self.engine_controller.stop_analysis()
		self._stop_branch_analysis()
		position_id = branch.position_id
		try:
			self._branch_analysis_search_id = self.engine_service.start_analysis(
				branch.current_fen, self._engine_options(), position_id=position_id,
				callback=lambda result: wx.CallAfter(
					self._apply_branch_analysis, branch, position_id, action, rank, result
				),
			)
		except (PolicyError, ValueError, RuntimeError) as error:
			self._announce(str(error))

	def _stop_branch_analysis(self) -> None:
		search_id = self._branch_analysis_search_id
		self._branch_analysis_search_id = None
		if search_id is not None:
			self.engine_service.stop_analysis(search_id)

	def _apply_branch_analysis(self, branch, position_id, action, rank, result: AnalysisResult) -> None:
		if self._branch_analysis_search_id == result.search_id:
			self._branch_analysis_search_id = None
		if (
			self._analysis_branch is not branch or branch.position_id != position_id
			or self.controller.interaction_mode is not InteractionMode.ANALYZE
		):
			return
		if not self._guard_analysis_mode():
			return
		if result.status is AnalysisStatus.CANCELLED:
			return
		if result.status is not AnalysisStatus.COMPLETE:
			self._announce(format_engine_error(result.error.code) if result.error else "Engine analysis failed.")
			return
		branch.associate_engine_result(result)
		self._analysis_result = result
		self.engine_results.Set([format_variation(variation, "standard") for variation in result.variations])
		if result.variations:
			self.engine_results.SetSelection(0)
		if action == "play_best":
			if not result.variations or not result.variations[0].uci_moves:
				self._announce("No best move is available from the current analysis.")
				return
			move = branch.push_notation(result.variations[0].uci_moves[0], source="engine")
			self.analysis_modes.clear_exploration_lines()
			self._analysis_move_origin = None
			self._analysis_square = move.uci[2:4]
			self._render_all()
			self._branch_position_changed()
			self._announce(f"Applied {move.san} to the analysis branch.")
			return
		if action == "evaluation":
			self._announce(format_evaluation(result.variations[0]) if result.variations else "Evaluation unavailable.")
		else:
			variation = variation_by_rank(result.variations, rank)
			if variation is None:
				self._announce(f"Engine candidate {rank} is unavailable.")
			else:
				self._announce(format_variation(variation))

	def _apply_exploration_result(self, branch: AnalysisBranch, result: ExplorationResult) -> None:
		if (
			self._engine_shutdown
			or self.analysis_modes.active_branch is not branch
			or branch.position_id != result.source_position_id
			or self._mode_source_position() != (branch.root_fen, branch.source_position_id)
			or self.controller.interaction_mode is not InteractionMode.ANALYZE
			or not self._can_analyze_mode()
		):
			return
		if result.error:
			self._announce(format_exploration_summary(result))
			return
		self.analysis_modes.set_exploration_lines(result)
		self._announce(format_exploration_summary(result))

	def _announce_line_summary(self, line) -> None:
		self._announce(format_exploration_line(line))

	def _guard_analysis_mode(self) -> bool:
		try:
			self.analysis_modes.require_analyze()
		except PolicyError as error:
			self._branch_analysis_auto = False
			self.engine_controller.stop_analysis()
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self._render_all()
			self._announce(str(error))
			return False
		return True

	def _branch_position_changed(self) -> None:
		branch = self.analysis_modes.active_branch
		result = branch.current_node.evaluation if branch is not None else None
		self._analysis_result = result
		if result is None:
			self.engine_results.Clear()
		else:
			self.engine_results.Set([format_variation(variation, "standard") for variation in result.variations])
			if result.variations:
				self.engine_results.SetSelection(0)
		if (
			self._branch_analysis_auto
			and self.controller.interaction_mode is InteractionMode.ANALYZE
			and self._can_analyze_mode()
		):
			self._analyze_branch_position("evaluation")

	def _navigate_analysis_branch(self, action: str, argument: str | None = None) -> None:
		if not self._guard_analysis_mode():
			return
		branch = self.analysis_modes.active_branch
		if branch is None:
			self._announce("Enter Analyze mode first.")
			return
		try:
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self._leave_variation()
			if action == "analysis_branch" or action == "analysis_redo" and argument:
				children = branch.current_children
				index = int(argument or "1") - 1
				if not 0 <= index < len(children):
					raise ValueError("That branch choice is unavailable")
				node = branch.select_node(children[index].node_id)
			else:
				node = {
					"analysis_parent": branch.parent,
					"analysis_root": branch.root,
					"analysis_undo": branch.undo,
					"analysis_redo": branch.redo,
				}[action]()
		except ValueError as error:
			self._announce(str(error))
			return
		if node is None:
			self._announce("No branch move is available in that direction.")
			return
		self.analysis_modes.clear_exploration_lines()
		self._analysis_move_origin = None
		self._analysis_square = node.uci[2:4] if node.uci else self.controller.focused_square
		self._render_all()
		self._branch_position_changed()
		self._announce(node.san or "Analysis branch root.")

	def _announce_opponent(self) -> None:
		snapshot = self._game_session.snapshot if self._game_session is not None else None
		if snapshot is None:
			self._announce("Opponent information is unavailable outside an online game.")
			return
		self._announce(f"Opponent: {snapshot.opponent}. Rating is unavailable.")

	def _announce_pieces(self, prefix: str) -> None:
		color = "white" if prefix.isupper() else "black"
		all_pieces = prefix.lower() == "a"
		piece_symbol = None if all_pieces else prefix.lower()
		board = self._display_board
		squares = []
		for coordinate in board.ordered_squares(self.controller.white_at_bottom):
			piece = board.board.piece_at(chess.parse_square(coordinate))
			if piece is None or piece.color != (color == "white"):
				continue
			if piece_symbol and piece.symbol().lower() != piece_symbol:
				continue
			squares.append(coordinate)
		label = "all pieces" if all_pieces else f"{prefix} pieces"
		self._announce(f"{color.capitalize()} {label}: " + (", ".join(squares) if squares else "none"))

	def _new_activity_page(self, label: str) -> wx.ScrolledWindow:
		page = wx.ScrolledWindow(self.activity_notebook, style=wx.VSCROLL)
		page.SetName(f"{label} controls")
		page.SetScrollRate(0, 12)
		self.activity_notebook.AddPage(page, label)
		return page

	def _announce_rank_or_file(self, value: str) -> None:
		board = self._display_board
		value = value.lower()
		if value.isdigit():
			squares = [s for s in board.ordered_squares(self.controller.white_at_bottom) if s[1] == value]
			label = f"Rank {value}"
		else:
			squares = [s for s in board.ordered_squares(self.controller.white_at_bottom) if s[0] == value]
			label = f"File {value}"
		items = [
			f"{square}, {board.describe_square(square).piece or 'empty'}"
			for square in squares
		]
		self._announce(f"{label}: " + "; ".join(items))

	def _build_game_controls(self, parent: wx.Window, layout: wx.BoxSizer) -> None:
		section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Offline chess")
		box = section.GetStaticBox()
		buttons = wx.FlexGridSizer(rows=0, cols=3, vgap=4, hgap=4)
		for label, name, handler in (
			("New game…", "Start a new offline game", self._new_game),
			("Pause / resume", "Pause or resume the game", self._toggle_pause),
			("Retry engine", "Retry the engine opponent move", self._retry_engine),
			("Undo turn", "Undo the last move or turn", self._undo_game),
			("Resign", "Resign the current game", self._resign_game),
			("Restart", "Restart the current game", self._restart_game),
			("Claim draw", "Claim a valid draw", self._claim_draw),
			("Save PGN…", "Save the current game as PGN", self._save_game),
			("Read status", "Read game status", self._read_game_status),
			("Read clock", "Read remaining clock time", self._read_clock),
			("Read last move", "Read the last game move", self._announce_last_move),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, callback=handler: callback())
			buttons.Add(button, 0, wx.EXPAND)
			if label == "Pause / resume":
				self.pause_button = button
			elif label == "Retry engine":
				self.retry_engine_button = button
			elif label == "Resign":
				self.resign_button = button
			elif label == "Undo turn":
				self.undo_button = button
			elif label == "Claim draw":
				self.claim_button = button
		section.Add(buttons, 0, wx.ALL | wx.EXPAND, 5)
		self.game_status = wx.StaticText(box, label="White to move. Game active.")
		self.game_status.SetName("Offline game status")
		section.Add(self.game_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		self.clock_status = wx.StaticText(box, label="Clock off")
		self.clock_status.SetName("Remaining game clock")
		section.Add(self.clock_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		layout.Add(section, 0, wx.ALL | wx.EXPAND, 8)

	def _update_game_controls(self) -> None:
		snapshot = self.session.snapshot
		analysis_only = self.session.settings.analysis_only
		self.pause_button.SetLabel("Resume" if snapshot.status.value == "paused" else "Pause")
		self.pause_button.Enable(snapshot.status.value in ("active", "paused"))
		self.retry_engine_button.Enable(snapshot.status.value == "engineError")
		self.resign_button.Enable(not analysis_only)
		self.undo_button.Enable("undo" in {action.value for action in snapshot.actions})
		self.claim_button.Enable(not analysis_only and "claimDraw" in {action.value for action in snapshot.actions})
		self.return_button.Enable(self.controller.mode is AppMode.PGN_REVIEW)
		result = snapshot.result.result if snapshot.result is not None else None
		self.game_status.SetLabel(format_game_status(
			side_to_move=snapshot.turn,
			status="analysis board" if analysis_only else snapshot.status.value,
			result=result,
		))
		if snapshot.clock is None:
			self.clock_status.SetLabel("Clock off")
		else:
			side = snapshot.clock.active_side or snapshot.turn
			remaining = snapshot.clock.white_seconds if side == "white" else snapshot.clock.black_seconds
			self.clock_status.SetLabel(format_clock_announcement(side, remaining))

	def _on_game_position_change(self) -> None:
		if self._engine_shutdown:
			return
		snapshot = self.session.snapshot
		moves = snapshot.move_uci
		if moves != self._last_announced_moves:
			common = 0
			while (
				common < min(len(moves), len(self._last_announced_moves))
				and moves[common] == self._last_announced_moves[common]
			):
				common += 1
			if len(moves) > common:
				announcement_board = BoardState(snapshot.initial_fen)
				for index, uci in enumerate(moves):
					move = announcement_board.push_uci(uci)
					if index >= common:
						self._announce(format_move_announcement(move, announcement_board))
			self._last_announced_moves = moves
			self._dirty = True
		if snapshot.result != self._last_announced_result and snapshot.result is not None:
			self._dirty = True
			self._announce(format_game_status(
				side_to_move=snapshot.turn,
				status=snapshot.status.value,
				result=snapshot.result.result,
			))
		self._last_announced_result = snapshot.result
		if snapshot.status != self._last_announced_status:
			self._dirty = True
			if snapshot.status.value == "engineError":
				self._announce("The engine could not make a move. The game is paused. Choose Retry engine to try again.")
			self._last_announced_status = snapshot.status
		self._apply_auto_orientation(snapshot)
		self._render_all()
		self._update_game_controls()

	def _on_move_rejected(self, event: MoveRejected) -> None:
		if not self._engine_shutdown and event.session_id == self.session.snapshot.session_id:
			self._announce(event.reason)

	def _apply_auto_orientation(self, snapshot) -> None:
		if not self.session.settings.auto_flip:
			return
		white_at_bottom = snapshot.turn == "white"
		if self.controller.white_at_bottom != white_at_bottom:
			self.controller.set_orientation(white_at_bottom)
			self.view.reorder_squares(self.controller.ordered_squares())

	def _on_clock_timer(self, _event: wx.TimerEvent) -> None:
		if self._engine_shutdown:
			return
		self.session.poll_clock()
		snapshot = self.session.snapshot
		if snapshot.clock is not None and not snapshot.clock.paused:
			side = snapshot.clock.active_side or snapshot.turn
			seconds = snapshot.clock.white_seconds if side == "white" else snapshot.clock.black_seconds
			warning = self._clock_warnings.warning(side, seconds)
			if warning:
				self._announce(warning)
		self._update_game_controls()

	def _toggle_pause(self) -> None:
		snapshot = self.session.snapshot
		if snapshot.status.value == "active":
			self.game_controller.perform_action("pause")
		elif snapshot.status.value == "paused":
			self.game_controller.perform_action("resume")

	def _retry_engine(self) -> None:
		if self.engine_opponent_controller is not None:
			self.engine_opponent_controller.retry()

	def _undo_game(self) -> None:
		snapshot = self.session.snapshot
		if "undo" not in {action.value for action in snapshot.actions}:
			return
		move = snapshot.move_history[-1] if snapshot.move_history else None
		self.game_controller.perform_action("undo")
		if move is not None:
			self._announce(format_move_announcement(move, self.session.snapshot.to_board_state(), action="undone"))

	def _resign_game(self) -> None:
		if self.session.settings.analysis_only:
			return
		if wx.MessageBox("Resign this game?", "ChessBeacon", wx.YES_NO | wx.ICON_QUESTION, self) != wx.YES:
			return
		self.game_controller.perform_action("resign")

	def _restart_game(self) -> None:
		if wx.MessageBox("Restart this game?", "ChessBeacon", wx.YES_NO | wx.ICON_QUESTION, self) == wx.YES:
			self.game_controller.perform_action("restart")
			self._dirty = True
			self._last_announced_moves = ()
			self._clock_warnings.reset()

	def _claim_draw(self) -> None:
		if self.session.settings.analysis_only:
			return
		if "claimDraw" not in {action.value for action in self.session.snapshot.actions}:
			self._announce("A draw cannot be claimed in this position.")
			return
		self.game_controller.perform_action("claimDraw")

	def _read_game_status(self) -> None:
		snapshot = self.session.snapshot
		self._announce(format_game_status(
			side_to_move=snapshot.turn,
			status="analysis board" if self.session.settings.analysis_only else snapshot.status.value,
			result=snapshot.result.result if snapshot.result else None,
		))

	def _read_clock(self) -> None:
		clock = self.session.snapshot.clock
		if clock is None:
			self._announce("No game clock is set.")
			return
		side = clock.active_side or self.session.snapshot.turn
		seconds = clock.white_seconds if side == "white" else clock.black_seconds
		self._announce(format_clock_announcement(side, seconds))

	def _new_game(self) -> None:
		settings = self._collect_game_settings()
		if settings is not None:
			self._confirm_replace(lambda: self._install_session(OfflineGameSession(settings), dirty=True))

	def _collect_game_settings(self, *, title: str = "New offline game") -> GameSettings | None:
		defaults = config.conf[_GAME_CONFIG_SECTION]
		dialog = wx.Dialog(self, title=title, size=(520, 500))
		panel = wx.Panel(dialog)
		layout = wx.BoxSizer(wx.VERTICAL)
		fields = wx.FlexGridSizer(rows=0, cols=2, vgap=8, hgap=8)
		opponent = wx.Choice(panel, choices=["Freeform analysis board", "Two local players", "Play against engine"])
		opponent.SetName("Opponent")
		opponent.SetSelection({"analysis": 0, "human": 1, "engine": 2}.get(defaults["opponent"], 0))
		color = wx.Choice(panel, choices=["White", "Black", "Random"])
		color.SetName("Your color")
		color.SetSelection({"white": 0, "black": 1, "random": 2}.get(defaults["playerColor"], 0))
		difficulty = wx.Choice(panel, choices=["Beginner", "Easy", "Medium", "Hard", "Maximum"])
		difficulty.SetName("Engine strength")
		difficulty.SetSelection({"beginner": 0, "easy": 1, "medium": 2, "hard": 3, "maximum": 4}.get(defaults["engineDifficulty"], 2))
		engine_path = wx.TextCtrl(panel, value=self.engine_path.GetValue())
		engine_path.SetName("Engine executable")
		white_name = wx.TextCtrl(panel, value=defaults["whiteName"])
		white_name.SetName("White player name")
		black_name = wx.TextCtrl(panel, value=defaults["blackName"])
		black_name.SetName("Black player name")
		clock_minutes = wx.SpinCtrl(panel, min=0, max=240, initial=defaults["clockMinutes"])
		clock_minutes.SetName("Clock minutes, zero disables the clock")
		increment = wx.SpinCtrl(panel, min=0, max=120, initial=defaults["incrementSeconds"])
		increment.SetName("Clock increment seconds")
		auto_flip = wx.CheckBox(panel, label="Flip board automatically after each turn")
		auto_flip.SetValue(defaults["autoFlip"])
		named_accessibles: list[wx.Accessible] = []
		for label, control in (
			("Opponent", opponent),
			("Your color", color),
			("Engine strength", difficulty),
			("Engine executable", engine_path),
			("White name", white_name),
			("Black name", black_name),
			("Clock minutes (0 = off)", clock_minutes),
			("Increment seconds", increment),
		):
			accessible = _NamedAccessible(control, label)
			control.SetAccessible(accessible)
			named_accessibles.append(accessible)
			fields.Add(wx.StaticText(panel, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
			fields.Add(control, 1, wx.EXPAND)
		fields.AddGrowableCol(1, 1)
		layout.Add(fields, 1, wx.ALL | wx.EXPAND, 12)
		layout.Add(auto_flip, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
		browse = wx.Button(panel, label="Browse for engine…")
		browse.SetName("Browse for game engine executable")
		browse.Bind(wx.EVT_BUTTON, lambda _event: self._browse_game_engine(dialog, engine_path))
		layout.Add(browse, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

		def update_game_mode(_event=None) -> None:
			analysis_mode = opponent.GetSelection() == 0
			engine_mode = opponent.GetSelection() == 2
			difficulty.Enable(engine_mode)
			engine_path.Enable(engine_mode)
			browse.Enable(engine_mode)
			clock_minutes.Enable(not analysis_mode)
			increment.Enable(not analysis_mode)
		opponent.Bind(wx.EVT_CHOICE, update_game_mode)
		update_game_mode()
		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		buttons = dialog.CreateButtonSizer(wx.OK | wx.CANCEL)
		outer.Add(buttons, 0, wx.ALL | wx.EXPAND, 8)
		dialog.SetSizer(outer)
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return None
			analysis_only = opponent.GetSelection() == 0
			is_engine = opponent.GetSelection() == 2
			path = engine_path.GetValue().strip()
			if is_engine and not path:
				self._announce("Choose an installed UCI engine executable first.")
				return None
			self.engine_path.SetValue(path)
			engine_options = self._engine_options() if is_engine else None
			if engine_options is not None:
				engine_options = replace(engine_options, path=path)
				self._save_engine_options(engine_options)
			color_value = (PlayerColor.WHITE, PlayerColor.BLACK, PlayerColor.RANDOM)[color.GetSelection()]
			difficulty_value = ("beginner", "easy", "medium", "hard", "maximum")[difficulty.GetSelection()]
			clock_preference = clock_minutes.GetValue()
			increment_preference = increment.GetValue()
			minutes = 0 if analysis_only else clock_preference
			seconds = float(minutes * 60) if minutes else None
			inc = float(increment_preference) if minutes else 0.0
			settings = GameSettings(
				OpponentKind.ENGINE if is_engine else OpponentKind.HUMAN,
				color_value,
				engine_options=engine_options,
				engine_difficulty=difficulty_value,
				initial_seconds=seconds,
				increment_seconds=inc,
				auto_flip=auto_flip.GetValue(),
				white_name=white_name.GetValue().strip(),
				black_name=black_name.GetValue().strip(),
				analysis_only=analysis_only,
			)
			save_game_preferences(
				config.conf[_GAME_CONFIG_SECTION],
				settings,
				clock_minutes=clock_preference,
				increment_seconds=increment_preference,
			)
			return settings
		except ValueError as error:
			self._announce(str(error))
			return None
		finally:
			dialog.Destroy()

	@staticmethod
	def _browse_game_engine(parent: wx.Window, path_control: wx.TextCtrl) -> None:
		dialog = wx.FileDialog(parent, message="Choose an installed UCI chess engine", wildcard="Executable files (*.exe)|*.exe|All files (*.*)|*.*", style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST)
		try:
			if dialog.ShowModal() == wx.ID_OK:
				path_control.SetValue(dialog.GetPath())
		finally:
			dialog.Destroy()

	def _install_session(self, session: OfflineGameSession, *, dirty: bool = False) -> None:
		if self._engine_shutdown:
			return
		engine_controller = EngineOpponentController(session, self.engine_service) if session.settings.opponent is OpponentKind.ENGINE else None
		self.game_controller.replace_session(session, engine_controller)
		self.session = session
		self.engine_opponent_controller = engine_controller
		self._dirty = dirty
		self._last_announced_moves = session.snapshot.move_uci
		self._last_announced_result = session.snapshot.result
		self._last_announced_status = session.snapshot.status
		self._clock_warnings.reset()
		self._apply_auto_orientation(session.snapshot)
		self._render_all()
		self._update_game_controls()
		self.focus_selected_square()
		if engine_controller is not None:
			engine_controller.start_if_engine_turn()

	def _authorize_engine_opponent(self) -> None:
		if (
			self.controller.mode is AppMode.ONLINE_GAME
			or self.session.settings.opponent is not OpponentKind.ENGINE
			or self.session.snapshot.status is not SessionStatus.ACTIVE
		):
			raise PolicyError("Engine opponent access is limited to an active offline computer game")

	def _confirm_replace(self, on_ready: Callable[[], None]) -> None:
		if not self._dirty:
			on_ready()
			return
		answer = wx.MessageBox(
			"Save the current game before replacing it? Yes saves, No discards, Cancel keeps the game.",
			"Unsaved offline game",
			wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION,
			self,
		)
		if answer == wx.NO:
			on_ready()
		elif answer == wx.YES:
			self._save_session_async(self.session, lambda success: on_ready() if success else None)

	def _save_game(self) -> None:
		self._save_session_async(self.session, lambda success: setattr(self, "_dirty", not success))

	def _save_session_async(self, session: OfflineGameSession, on_complete: Callable[[bool], None]) -> None:
		dialog = wx.FileDialog(
			self,
			message="Save ChessBeacon game",
			wildcard="Portable Game Notation (*.pgn)|*.pgn",
			style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
		)
		try:
			if dialog.ShowModal() != wx.ID_OK:
				on_complete(False)
				return
			path = dialog.GetPath()
		finally:
			dialog.Destroy()
		revision = session.snapshot.position_revision

		def finish(success: bool, error_message: str | None = None) -> None:
			if self._engine_shutdown:
				return
			still_current = session is not self.session or session.snapshot.position_revision == revision
			if success and still_current and session is self.session:
				self._dirty = False
			if error_message:
				self._announce(error_message)
			elif success and not still_current:
				self._announce("The game changed while it was being saved. Save again before replacing it.")
			on_complete(success and still_current)

		def worker() -> None:
			try:
				pgn = serialize_session(session)
				with open(path, "w", encoding="utf-8", newline="\n") as pgn_file:
					pgn_file.write(pgn)
				wx.CallAfter(finish, True)
			except (OSError, ValueError) as error:
				log.warning("Could not save offline game: %s", error)
				wx.CallAfter(finish, False, "Unable to save the PGN file.")

		threading.Thread(target=worker, name="ChessBeaconPgnSave", daemon=True).start()
		self._last_saved_revision = revision

	def _open_pgn_collection(self, action: Literal["review", "resume"]) -> None:
		dialog = wx.FileDialog(
			self,
			message="Open a PGN collection",
			wildcard="Portable Game Notation (*.pgn)|*.pgn|All files (*.*)|*.*",
			style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
		)
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			path = dialog.GetPath()
		finally:
			dialog.Destroy()

		def worker() -> None:
			try:
				with open(path, encoding="utf-8-sig") as pgn_file:
					games = parse_pgn_collection(pgn_file.read())
				wx.CallAfter(self._show_pgn_collection, games, action)
			except (OSError, UnicodeError, ValueError) as error:
				log.warning("Unable to load PGN collection: %s", error)
				wx.CallAfter(self._announce_if_open, "Unable to load that PGN file.")

		threading.Thread(target=worker, name="ChessBeaconPgnLoad", daemon=True).start()

	def _review_pgn(self) -> None:
		self._open_pgn_collection("review")

	def _resume_pgn(self) -> None:
		self._open_pgn_collection("resume")

	def _show_pgn_collection(self, games: tuple[LoadedGame, ...], action: Literal["review", "resume"]) -> None:
		if self._engine_shutdown:
			return
		labels = []
		for game in games:
			if game.error:
				labels.append(f"Invalid PGN: {game.error[:100]}")
			else:
				labels.append(f"{game.headers.get('Event', 'Game')} — {game.headers.get('White', 'White')} vs {game.headers.get('Black', 'Black')} — {game.result}")
		dialog = wx.SingleChoiceDialog(self, "Choose a game", "PGN collection", labels)
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			game = games[dialog.GetSelection()]
		finally:
			dialog.Destroy()
		if game.error:
			self._announce("That PGN entry is invalid. Other games in the collection remain available.")
			return
		if action == "review":
			if game.review is None:
				return
			try:
				self.controller.load_review(game.review)
			except (PolicyError, ValueError) as error:
				self._announce(f"Could not open PGN review. {error}")
				return
			self._render_all()
			self._update_game_controls()
			self.focus_selected_square()
			self._announce("PGN review opened. Use Shift+D for the next move, then Return to game.")
			return
		if not game.resumable:
			self._announce(game.resume_error or "This game cannot be resumed.")
			return
		try:
			opponent = OpponentKind(game.headers.get("ChessBeaconOpponent", "human"))
			color = PlayerColor(game.headers.get("ChessBeaconPlayerColor", "white"))
			settings = GameSettings(
				opponent,
				color,
				engine_options=self._engine_options() if opponent is OpponentKind.ENGINE else None,
				engine_difficulty=game.headers.get("ChessBeaconEngineDifficulty", "medium"),
				white_name=game.headers.get("White", "White"),
				black_name=game.headers.get("Black", "Black"),
			)
			self._confirm_replace(lambda: self._install_session(resume_game(game, settings)))
		except (ValueError, PolicyError) as error:
			self._announce(str(error))

	def _return_to_game(self) -> None:
		self._variation_navigator = None
		try:
			self.controller.set_position_snapshot(self.session.snapshot, context=self.game_controller.context)
		except PolicyError as error:
			self._announce(str(error))
			return
		self._render_all()
		self._update_game_controls()
		self.focus_selected_square()
		self._announce("Returned to the current game.")

	def _open_pgn(self) -> None:
		self._review_pgn()

	def _navigate_pgn(self, *, forward: bool) -> None:
		if self._variation_navigator is not None:
			self._announce("Leave engine variation mode before navigating the game.")
			return
		move = self.controller.next_move() if forward else self.controller.previous_move()
		if move is None:
			if self.controller.has_online_history:
				self._announce(
					"At the end of online game history." if forward else "At the start of online game history.",

				)
				return
			self._announce(format_pgn_boundary(forward=forward, has_pgn=self.controller.mode is AppMode.PGN_REVIEW))
			return
		self._reset_ray_cycle()
		self._render_move(move)
		self.focus_selected_square()
		move_number = self.controller.board.board.fullmove_number - (1 if forward and move.color == "black" else 0)
		self._announce(format_history_move(move_number, move))

	def _build_engine_controls(self, parent: wx.Window, layout: wx.BoxSizer) -> None:
		section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Engine analysis")
		box = section.GetStaticBox()
		settings = config.conf[_ENGINE_CONFIG_SECTION]
		path_row = wx.BoxSizer(wx.HORIZONTAL)
		path_row.Add(wx.StaticText(box, label="UCI executable"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		self.engine_path = wx.TextCtrl(box, value=settings["path"])
		self.engine_path.SetName("UCI engine executable path")
		path_row.Add(self.engine_path, 1, wx.RIGHT, 6)
		self.engine_browse = wx.Button(box, label="Browse…")
		self.engine_browse.SetName("Browse for UCI engine executable")
		self.engine_browse.Bind(wx.EVT_BUTTON, self._browse_engine)
		path_row.Add(self.engine_browse, 0)
		section.Add(path_row, 0, wx.ALL | wx.EXPAND, 5)
		self.engine_threads = self._add_spin(box, "Engine threads", settings["threads"], 1, 128)
		self.engine_hash = self._add_spin(box, "Engine hash memory in MB", settings["hashMb"], 1, 65536)
		self.engine_multipv = self._add_spin(box, "Number of candidate moves", settings["multipv"], 1, 128)
		self.engine_time = self._add_spin(box, "Analysis time in seconds", int(settings["timeLimit"]), 1, 600)
		self.engine_depth = self._add_spin(box, "Analysis depth; zero uses time only", settings["depthLimit"], 0, 256)
		self.engine_pv_length = self._add_spin(box, "Principal variation move limit", settings["pvLength"], 1, 256)
		settings_row = wx.FlexGridSizer(rows=3, cols=5, vgap=3, hgap=8)
		for label, control in (
			("Threads", self.engine_threads),
			("Hash MB", self.engine_hash),
			("Candidate lines", self.engine_multipv),
			("Time seconds", self.engine_time),
			("Depth, 0 = time", self.engine_depth),
			("PV moves", self.engine_pv_length),
		):
			settings_row.Add(wx.StaticText(box, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
			settings_row.Add(control, 0)
		self.engine_verbosity = wx.Choice(box, choices=["Minimal", "Standard", "Detailed"])
		self.engine_verbosity.SetName("Analysis speech verbosity")
		self.engine_verbosity.SetSelection({"minimal": 0, "standard": 1, "detailed": 2}.get(settings["verbosity"], 1))
		settings_row.Add(wx.StaticText(box, label="Speech verbosity"), 0, wx.ALIGN_CENTER_VERTICAL)
		settings_row.Add(self.engine_verbosity, 0)
		section.Add(settings_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Analyze current position", "Enable automatic engine analysis", self._start_engine_analysis),
			("Stop analysis", "Disable automatic engine analysis", self._stop_engine_analysis),
			("Read status", "Read engine analysis status", self._read_engine_status),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, handler)
			buttons.Add(button, 0, wx.RIGHT, 6)
		self.engine_toggle_button = wx.Button(box, label="Toggle local engine (Z)")
		self.engine_toggle_button.SetName("Toggle automatic local engine analysis")
		self.engine_toggle_button.Bind(wx.EVT_BUTTON, lambda _event: self._toggle_engine_analysis())
		buttons.Add(self.engine_toggle_button, 0, wx.RIGHT, 6)
		section.Add(buttons, 0, wx.ALL, 5)
		self.engine_status = wx.StaticText(box, label="Engine not configured")
		self.engine_status.SetName("Engine analysis status")
		section.Add(self.engine_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		self.engine_results = wx.ListBox(box, name="Engine candidate moves")
		self.engine_results.SetName("Engine candidate moves")
		self.engine_results.Bind(wx.EVT_LISTBOX, self._select_engine_variation)
		section.Add(self.engine_results, 0, wx.ALL | wx.EXPAND, 5)
		variation_row = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Previous PV move", "Previous principal variation move", self._step_variation_backward),
			("Next PV move", "Next principal variation move", self._step_variation_forward),
			("Return to game position", "Return from temporary variation board", self._leave_variation),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=handler: action())
			variation_row.Add(button, 0, wx.RIGHT, 6)
		section.Add(variation_row, 0, wx.ALL, 5)
		layout.Add(section, 0, wx.ALL | wx.EXPAND, 8)

	def _build_review_controls(self, parent: wx.Window, layout: wx.BoxSizer) -> None:
		section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Game review")
		box = section.GetStaticBox()
		buttons = wx.FlexGridSizer(rows=0, cols=2, vgap=5, hgap=5)
		for label, name, handler in (
			("Open PGN collection…", "Open a PGN collection for review", self._review_pgn),
			("Resume saved game…", "Resume an unfinished saved offline game", self._resume_pgn),
			("Return to game", "Return from PGN review to the current game", self._return_to_game),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, callback=handler: callback())
			buttons.Add(button, 0, wx.EXPAND)
			if label == "Return to game":
				self.return_button = button
		section.Add(buttons, 0, wx.ALL | wx.EXPAND, 5)
		layout.Add(section, 0, wx.ALL | wx.EXPAND, 8)

	def _build_settings_controls(self, parent: wx.Window, layout: wx.BoxSizer) -> None:
		game_section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Offline game defaults")
		game_box = game_section.GetStaticBox()
		game_section.Add(
			wx.StaticText(game_box, label="Choose the default opponent, color, clock, increment, and board orientation."),
			0,
			wx.ALL | wx.EXPAND,
			5,
		)
		self.edit_game_preferences_button = wx.Button(game_box, label="Edit offline game defaults…")
		self.edit_game_preferences_button.SetName("Edit default offline game preferences")
		self.edit_game_preferences_button.Bind(wx.EVT_BUTTON, lambda _event: self._edit_game_defaults())
		game_section.Add(self.edit_game_preferences_button, 0, wx.ALL, 5)
		layout.Add(game_section, 0, wx.ALL | wx.EXPAND, 8)

		engine_section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Engine preferences")
		engine_box = engine_section.GetStaticBox()
		engine_section.Add(
			wx.StaticText(engine_box, label="Engine options are shared with eligible Review & Analyze work."),
			0,
			wx.ALL | wx.EXPAND,
			5,
		)
		save_engine = wx.Button(engine_box, label="Save current engine settings")
		save_engine.SetName("Save engine analysis preferences")
		save_engine.Bind(wx.EVT_BUTTON, lambda _event: self._save_engine_preferences())
		engine_section.Add(save_engine, 0, wx.ALL, 5)
		edit_engine = wx.Button(engine_box, label="Edit engine analysis options")
		edit_engine.SetName("Open engine analysis options")
		edit_engine.Bind(wx.EVT_BUTTON, lambda _event: self._open_engine_settings())
		engine_section.Add(edit_engine, 0, wx.ALL, 5)
		layout.Add(engine_section, 0, wx.ALL | wx.EXPAND, 8)

	def _edit_game_defaults(self) -> None:
		settings = self._collect_game_settings(title="Offline game defaults")
		if settings is not None:
			self._announce("Offline game defaults saved.")

	def _save_engine_preferences(self) -> None:
		try:
			self._save_engine_options(self._engine_options())
		except ValueError:
			self._announce("Engine settings could not be saved. Check the option values.")
		else:
			self._announce("Engine settings saved.")

	def _open_engine_settings(self) -> None:
		self.activity_notebook.SetSelection(2)
		self.engine_path.SetFocus()

	def _build_online_controls(self, parent: wx.Window, layout: wx.BoxSizer) -> None:
		section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Lichess online play")
		box = section.GetStaticBox()
		self.online_status = wx.StaticText(box, label="Not connected")
		self.online_status.SetName("Lichess account and game connection status")
		section.Add(self.online_status, 0, wx.ALL | wx.EXPAND, 5)
		connection_buttons = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Connect account", "Connect ChessBeacon to Lichess using browser sign-in", self._connect_lichess),
			("Disconnect and log out", "Disconnect and revoke Lichess access", self._disconnect_lichess),
			("Refresh games", "Refresh pending challenges and ongoing games", self._refresh_lichess_lists),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=handler: action())
			if label == "Connect account":
				self.connect_account_button = button
			elif label == "Disconnect and log out":
				self.disconnect_lichess_button = button
			elif label == "Refresh games":
				self.refresh_lichess_button = button
			connection_buttons.Add(button, 0, wx.RIGHT, 5)
		self._update_account_controls()
		section.Add(connection_buttons, 0, wx.ALL, 5)

		section.Add(wx.StaticText(box, label="Challenge a Lichess username"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
		self.challenge_username = wx.TextCtrl(box)
		self.challenge_username.SetName("Username to challenge")
		self.challenge_username.SetHint("Lichess username")
		section.Add(self.challenge_username, 0, wx.ALL | wx.EXPAND, 5)
		challenge_settings = wx.BoxSizer(wx.HORIZONTAL)
		self.challenge_minutes = wx.SpinCtrl(box, min=1, max=180, initial=5)
		self.challenge_minutes.SetName("Challenge initial clock in minutes")
		self.challenge_increment = wx.SpinCtrl(box, min=0, max=60, initial=0)
		self.challenge_increment.SetName("Challenge clock increment in seconds")
		self.challenge_rated = wx.CheckBox(box, label="Rated")
		self.challenge_rated.SetName("Rated challenge")
		self.challenge_color = wx.Choice(box, choices=["Random color", "White", "Black"])
		self.challenge_color.SetName("Challenge color")
		self.challenge_color.SetSelection(0)
		for label, control in (
			("Minutes", self.challenge_minutes),
			("Increment", self.challenge_increment),
			("Color", self.challenge_color),
		):
			challenge_settings.Add(wx.StaticText(box, label=label), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
			challenge_settings.Add(control, 0, wx.RIGHT, 8)
		challenge_settings.Add(self.challenge_rated, 0, wx.ALIGN_CENTER_VERTICAL)
		section.Add(challenge_settings, 0, wx.ALL | wx.EXPAND, 5)
		create_challenge = wx.Button(box, label="Send challenge")
		create_challenge.SetName("Send Lichess challenge")
		create_challenge.Bind(wx.EVT_BUTTON, lambda _event: self._create_challenge())
		section.Add(create_challenge, 0, wx.ALL, 5)

		section.Add(wx.StaticText(box, label="Pending challenges"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
		self.challenge_list = wx.ListBox(box, name="Pending Lichess challenges", size=(-1, 80))
		self.challenge_list.SetName("Pending Lichess challenges")
		section.Add(self.challenge_list, 0, wx.ALL | wx.EXPAND, 5)
		challenge_actions = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Accept", "Accept selected incoming challenge", self._accept_challenge),
			("Decline", "Decline selected incoming challenge", self._decline_challenge),
			("Cancel outgoing", "Cancel selected outgoing challenge", self._cancel_challenge),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=handler: action())
			challenge_actions.Add(button, 0, wx.RIGHT, 5)
		section.Add(challenge_actions, 0, wx.ALL, 5)

		section.Add(wx.StaticText(box, label="Your ongoing games"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
		self.ongoing_games = wx.ListBox(box, name="Ongoing Lichess games", size=(-1, 70))
		self.ongoing_games.SetName("Ongoing Lichess games")
		section.Add(self.ongoing_games, 0, wx.ALL | wx.EXPAND, 5)
		resume_game = wx.Button(box, label="Open selected game")
		resume_game.SetName("Open selected ongoing Lichess game")
		resume_game.Bind(wx.EVT_BUTTON, lambda _event: self._resume_selected_game())
		section.Add(resume_game, 0, wx.ALL, 5)
		self.online_clock = wx.StaticText(box, label="Clock: unavailable")
		self.online_clock.SetName("Online game clock")
		section.Add(self.online_clock, 0, wx.ALL, 5)
		action_row = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Read clock", "Read online game clocks", self._read_online_clock),
			("Offer draw", "Offer or accept an online draw", self._offer_draw),
			("Accept draw", "Accept opponent draw offer", self._accept_draw),
			("Decline draw", "Decline opponent draw offer", self._decline_draw),
			("Resign…", "Resign from online game with confirmation", self._resign_online_game),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=handler: action())
			action_row.Add(button, 0, wx.RIGHT, 5)
		section.Add(action_row, 0, wx.ALL, 5)
		section.Add(wx.StaticText(box, label="Import a completed game by ID"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
		self.history_game_id = wx.TextCtrl(box)
		self.history_game_id.SetName("Completed Lichess game ID")
		self.history_game_id.SetHint("Eight character game ID")
		section.Add(self.history_game_id, 0, wx.ALL | wx.EXPAND, 5)
		history_buttons = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Open for review", "Import completed game into offline PGN review", self._import_history_game),
			("Save PGN…", "Save completed Lichess game as PGN", self._save_history_game),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=handler: action())
			history_buttons.Add(button, 0, wx.RIGHT, 5)
		section.Add(history_buttons, 0, wx.ALL, 5)
		layout.Add(section, 0, wx.ALL | wx.EXPAND, 8)

	def _connect_lichess(self) -> None:
		if self._online_closed:
			return
		if self._account_events is not None:
			self._refresh_lichess_lists()
			return
		if not self._online_connect_lock.acquire(blocking=False):
			self._announce("A Lichess connection is already in progress.")
			return
		self.online_status.SetLabel("Connecting to Lichess…")
		self._update_account_controls()
		self._online_cancel = threading.Event()

		def connect() -> None:
			try:
				oauth = LichessOAuth("chessbeacon-nvda")
				try:
					try:
						account = oauth.current_account()
					except OAuthError:
						account = oauth.authorize(cancel_event=self._online_cancel)
					if self._online_cancel.is_set():
						oauth.logout()
						return
					api = oauth.authenticated_client()
				except (LichessAPIError, OAuthError, OSError, ValueError) as error:
					wx.CallAfter(self._online_connection_failed, str(error))
					return
				wx.CallAfter(self._online_connected, oauth, account, api)
			finally:
				self._online_connect_lock.release()

		if not self._start_online_worker(connect, "ChessBeaconLichessConnect"):
			self._online_connect_lock.release()

	def _online_connected(
		self,
		oauth: LichessOAuth,
		account: LichessAccount,
		api: AuthenticatedLichessClient,
	) -> None:
		if self._online_closed:
			threading.Thread(target=oauth.logout, name="ChessBeaconLichessLateLogout", daemon=True).start()
			return
		self._online_oauth = oauth
		self._online_account = account
		self._online_api = api
		self._challenges = LichessChallenges(api)
		self._games = LichessGames(api)
		self._history = LichessGameHistory(api, self.controller)
		self._account_events = AccountEventService(api, on_publish=self._note_account_activity)
		self._account_events.start()
		self.online_status.SetLabel(f"Connected as {account.username}")
		self._update_account_controls()
		self._announce(f"Connected to Lichess as {account.username}.")
		self._refresh_lichess_lists()

	def _online_connection_failed(self, message: str) -> None:
		if self._online_closed:
			return
		self._logout_pending = False
		self.online_status.SetLabel("Lichess connection failed")
		self._update_account_controls()
		self._announce(f"Could not connect to Lichess. {message}")

	def _refresh_lichess_lists(self) -> None:
		challenges, games = self._challenges, self._games
		if challenges is None or games is None:
			self._announce("Connect to Lichess before refreshing challenges and games.")
			return

		refresh_token = self._account_refresh_fence.begin()

		def refresh() -> None:
			try:
				challenge_lists = challenges.list_challenges()
				ongoing_games = games.list_ongoing(limit=50)
			except (LichessAPIError, ValueError) as error:
				wx.CallAfter(self._online_list_refresh_failed, str(error))
				return
			wx.CallAfter(self._online_lists_refreshed, refresh_token, challenge_lists, ongoing_games)

		self._start_online_worker(refresh, "ChessBeaconLichessRefresh")

	def _note_account_activity(self, event: AccountEvent) -> None:
		if event.kind in {AccountEventKind.GAME_START, AccountEventKind.GAME_FINISH}:
			self._account_refresh_fence.note_activity()

	def _online_list_refresh_failed(self, message: str) -> None:
		if not self._online_closed:
			self._announce(f"Could not refresh Lichess games. {message}")

	def _online_lists_refreshed(
		self,
		refresh_token,
		challenge_lists: ChallengeLists,
		games: tuple[OngoingGame, ...],
	) -> None:
		if self._online_closed or not self._account_refresh_fence.accepts(refresh_token):
			return
		self.challenge_list.Clear()
		self._challenge_ids = []
		self._outgoing_challenge_ids = {challenge.id for challenge in challenge_lists.outgoing}
		for label, items in (("Incoming", challenge_lists.incoming), ("Outgoing", challenge_lists.outgoing)):
			for challenge in items:
				self.challenge_list.Append(f"{label}: {challenge.opponent}, {challenge.status}, {'rated' if challenge.rated else 'casual'}")
				self._challenge_ids.append(challenge.id)
		self.ongoing_games.Clear()
		self._ongoing_games = list(games)
		for game in games:
			self.ongoing_games.Append(
				format_ongoing_game_label(
					OngoingGameSummary(
						game.game_id,
						game.opponent,
						game.color,
						game.variant,
						game.rated,
						game.is_my_turn,
					)
				)
			)
		removed_ids = self.controller.reconcile_active_competitive_games(game.game_id for game in games)
		if self._current_game_id in removed_ids:
			if self._game_stream is not None:
				service, self._game_stream = self._game_stream, None
				threading.Thread(target=service.close, name="ChessBeaconReconciledGameClose", daemon=True).start()
			self._game_session = None
			self._current_game_id = None
		self._guarded_game_ids = set(self.controller.active_competitive_game_ids)
		self._persist_active_game_marker()
		if games and self._current_game_id is None:
			game = next((item for item in games if item.variant == "standard"), games[0])
			if game.variant != "standard":
				self._announce(
					f"An ongoing {game.variant} game is not supported. Engine analysis stays disabled while it is active.",

				)
			self._start_online_game(game.game_id, announce="Reconnecting to your ongoing Lichess game.")
		elif not games and self._guarded_game_ids:
			if self._game_stream is not None:
				service, self._game_stream = self._game_stream, None
				threading.Thread(target=service.close, name="ChessBeaconStaleGameClose", daemon=True).start()
			self._game_session = None
			self._current_game_id = None
			self.controller.reconcile_active_competitive_games(())
			self._guarded_game_ids.clear()
			self._clear_active_game_marker()
			self._announce("Lichess reports no active game. Offline engine analysis is available again.")
		self._announce(
			f"Found {len(challenge_lists.incoming)} incoming challenges, {len(challenge_lists.outgoing)} outgoing challenges, and {len(games)} ongoing games.",

		)

	def _create_challenge(self) -> None:
		challenges = self._challenges
		username = self.challenge_username.GetValue().strip()
		if challenges is None:
			self._announce("Connect to Lichess before creating a challenge.")
			return
		if not username:
			self._announce("Enter a Lichess username to challenge.")
			self.challenge_username.SetFocus()
			return
		color = ["random", "white", "black"][self.challenge_color.GetSelection()]
		rated = self.challenge_rated.GetValue()
		initial_seconds = self.challenge_minutes.GetValue() * 60
		increment_seconds = self.challenge_increment.GetValue()
		self._announce(f"Sending challenge to {username}.")

		def keep_alive() -> None:
			try:
				stream = challenges.create(
					username,
					rated=rated,
					initial_seconds=initial_seconds,
					increment_seconds=increment_seconds,
					color=color,
				)
			except (LichessAPIError, ValueError) as error:
				wx.CallAfter(self._announce_online_action, f"Could not create challenge. {error}")
				return
			if self._online_cancel.is_set() or self._online_closed:
				stream.close()
				return
			with self._challenge_streams_lock:
				self._challenge_streams.append(stream)
			wx.CallAfter(self._announce_online_action, f"Challenge sent to {username}; waiting for a response.")
			try:
				for _event in stream.iter_events(self._online_cancel):
					if self._online_cancel.is_set():
						return
			finally:
				stream.close()
				with self._challenge_streams_lock:
					if stream in self._challenge_streams:
						self._challenge_streams.remove(stream)

		self._start_online_worker(keep_alive, "ChessBeaconChallengeKeepAlive")

	def _submit_online_move(self, uci: str, command_text: str | None = None) -> bool:
		if not self.controller.is_live_online_position:
			self._announce("Moves cannot be submitted from a historical online position.")
			return False
		session = self._game_session
		if session is None:
			self._announce("There is no active online game.")
			return False
		if session.state.value != "playing":
			self._announce("The online game is not accepting moves.")
			return False
		snapshot = session.snapshot
		board = BoardState(snapshot.fen).board
		turn = "white" if board.turn else "black"
		if turn != snapshot.player_color:
			self._announce("It is not your turn.")
			return False
		if session.pending_move is not None and session.pending_move.state in {
			MoveSubmissionState.SUBMITTING, MoveSubmissionState.PENDING_CONFIRMATION
		}:
			self._announce("A move is already awaiting server confirmation.")
			return False
		if command_text is not None:
			self._pending_command_move = (None, command_text)
		started = self._run_online_action(lambda: session.submit_move(uci), None)
		if not started and command_text is not None:
			self._pending_command_move = None
		return started

	def _persist_active_game_marker(self) -> None:
		game_ids = set(self.controller.active_competitive_game_ids)
		self._guarded_game_ids = game_ids
		if not game_ids:
			self._clear_active_game_marker()
			return
		try:
			self._active_game_guard.save(",".join(sorted(game_ids)))
			self._active_game_guard_saved = True
		except OSError:
			self._active_game_guard_saved = False
			self._announce("Could not save the protected active-game list. Keep ChessBeacon open until it can be reconciled.")

	def _clear_active_game_marker(self) -> None:
		try:
			self._active_game_guard.clear()
			self._active_game_guard_saved = not self._guarded_game_ids
		except OSError:
			self._active_game_guard_saved = True
			self._announce("Could not clear the protected game marker; Lichess status will be checked again.")

	def _selected_challenge_id(self) -> str | None:
		selection = self.challenge_list.GetSelection()
		if selection == wx.NOT_FOUND or not 0 <= selection < len(self._challenge_ids):
			self._announce("Select a challenge first.")
			return None
		return self._challenge_ids[selection]

	def _accept_challenge(self) -> None:
		challenge_id = self._selected_challenge_id()
		if challenge_id is None or self._challenges is None:
			return
		self._run_online_action(lambda: self._challenges.accept(challenge_id), "Challenge accepted.")

	def _decline_challenge(self) -> None:
		challenge_id = self._selected_challenge_id()
		if challenge_id is None or self._challenges is None:
			return
		self._run_online_action(lambda: self._challenges.decline(challenge_id), "Challenge declined.")

	def _cancel_challenge(self) -> None:
		selection = self.challenge_list.GetSelection()
		if selection == wx.NOT_FOUND or not 0 <= selection < len(self._challenge_ids):
			self._announce("Select an outgoing challenge first.")
			return
		challenge_id = self._challenge_ids[selection]
		if challenge_id not in self._outgoing_challenge_ids or self._challenges is None:
			self._announce("Select one of your outgoing challenges.")
			return
		self._run_online_action(lambda: self._challenges.cancel(challenge_id), "Challenge canceled.")

	def _resume_selected_game(self) -> None:
		selection = self.ongoing_games.GetSelection()
		if selection == wx.NOT_FOUND or not 0 <= selection < len(self._ongoing_games):
			self._announce("Select an ongoing game first.")
			return
		game = self._ongoing_games[selection]
		self.continue_online_game(game.game_id)

	def continue_online_game(self, game_id: str) -> None:
		game = next((item for item in self._ongoing_games if item.game_id == game_id), None)
		if game is not None:
			if game.variant != "standard":
				self._announce(
					f"This game uses the unsupported {game.variant} variant. Engine analysis stays disabled while it is active.",

				)
			announce = f"Reconnecting to your game with {game.opponent}."
		else:
			announce = "Reconnecting to your Lichess game."
		self._start_online_game(game_id, announce=announce)

	def _history_id(self) -> str | None:
		game_id = self.history_game_id.GetValue().strip()
		if len(game_id) != 8 or not game_id.isalnum():
			self._announce("Enter the eight character ID of a completed Lichess game.")
			self.history_game_id.SetFocus()
			return None
		return game_id

	def _import_history_game(self) -> None:
		game_id = self._history_id()
		if game_id is None or self._history is None:
			return
		history = self._history
		self._announce("Importing completed game.")

		def fetch() -> None:
			try:
				pgn = history.fetch_game(game_id)
			except (LichessAPIError, OSError, ValueError) as error:
				wx.CallAfter(self._announce_online_action, f"Could not import game. {error}")
				return
			wx.CallAfter(self._load_history_pgn, pgn)

		self._start_online_worker(fetch, "ChessBeaconHistoryImport")

	def _load_history_pgn(self, pgn: str) -> None:
		if self._online_closed:
			return
		try:
			self.controller.load_pgn(pgn)
		except ValueError as error:
			self._announce(f"Could not open imported game. {error}")
			return
		self._render_all()
		self._announce("Completed game imported for offline review.")

	def _save_history_game(self) -> None:
		game_id = self._history_id()
		if game_id is None or self._history is None:
			return
		dialog = wx.FileDialog(
			self,
			message="Save Lichess game as PGN",
			defaultFile=f"{game_id}.pgn",
			wildcard="Portable Game Notation (*.pgn)|*.pgn",
			style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
		)
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			path = dialog.GetPath()
		finally:
			dialog.Destroy()
		history = self._history
		self._run_online_action(lambda: history.save_game(game_id, path), "PGN saved.")

	def _start_online_game(self, game_id: str, *, announce: str | None = None) -> None:
		if self._online_api is None or self._online_account is None:
			return
		if self._current_game_id == game_id and self._game_stream is not None:
			return
		if self._current_game_id is not None and self._current_game_id != game_id:
			self._announce("Another online game session is still active.")
			return
		if self.engine_opponent_controller is not None:
			self.engine_opponent_controller.cancel()
		self.engine_controller.stop_analysis()
		try:
			self.controller.begin_online_game(game_id)
		except ValueError as error:
			self._announce(str(error))
			return
		try:
			self._persist_active_game_marker()
		except OSError:
			self._active_game_guard_saved = False
		self._current_game_id = game_id
		self._last_online_snapshot = None
		self._game_session = OnlineGameSession(self._online_api, self._online_account.id, self.controller)
		self._game_stream = OnlineGameStreamService(self._online_api, self._game_session, game_id)
		self._game_stream.start()
		self.online_status.SetLabel(f"Connected to game {game_id}")
		if announce:
			self._announce(announce)

	def _poll_online(self, _event: wx.TimerEvent) -> None:
		if self._online_closed:
			return
		if self._account_events is not None:
			account_state = self._account_events.state
			if account_state is not self._last_account_connection:
				self._online_event_revision += 1
			if account_state is AccountConnectionState.RECONNECTING and self._last_account_connection is not account_state:
				self._announce(
					"Lichess account stream disconnected. Reconnecting.",
					category=AnnouncementCategory.APPLICATION_STATE,
					event_id="account-connection",
					revision=self._online_event_revision,
				)
			elif account_state is AccountConnectionState.CONNECTED and self._last_account_connection is AccountConnectionState.RECONNECTING:
				self._announce(
					"Lichess account stream reconnected.",
					category=AnnouncementCategory.APPLICATION_STATE,
					event_id="account-connection",
					revision=self._online_event_revision,
				)
			elif account_state is AccountConnectionState.FAILED and self._last_account_connection is not account_state:
				self._announce(
					"Lichess account stream could not reconnect. Refresh challenges and games manually.",
					category=AnnouncementCategory.APPLICATION_STATE,
					event_id="account-connection",
					revision=self._online_event_revision,
				)
			self._last_account_connection = account_state
		if self._game_session is not None:
			game_state = self._game_session.state
			if game_state is not self._last_game_connection:
				self._online_event_revision += 1
			if game_state is OnlineSessionState.RECONNECTING and self._last_game_connection is not game_state:
				self._announce(
					"Game connection lost. Waiting to reconnect; the server position is preserved.",
					category=AnnouncementCategory.APPLICATION_STATE,
					event_id="game-connection",
					revision=self._online_event_revision,
				)
			elif game_state is OnlineSessionState.PLAYING and self._last_game_connection is OnlineSessionState.RECONNECTING:
				self._announce(
					"Game connection restored.",
					category=AnnouncementCategory.APPLICATION_STATE,
					event_id="game-connection",
					revision=self._online_event_revision,
				)
			elif game_state is OnlineSessionState.ERROR and self._last_game_connection is not game_state:
				self._announce(
					"Could not reconnect to the Lichess game stream. Refresh games to retry.",
					category=AnnouncementCategory.APPLICATION_STATE,
					event_id="game-connection",
					revision=self._online_event_revision,
				)
			self._last_game_connection = game_state
			pending = self._game_session.pending_move
			if pending is not None:
				self._announce_pending_move(pending)
		for _ in range(16):
			event = self._account_events.get_event(timeout=0) if self._account_events is not None else None
			if event is None:
				break
			self._handle_account_event(event)
		if self._game_stream is None:
			return
		for _ in range(16):
			snapshot = self._game_stream.get_snapshot(timeout=0)
			if snapshot is None:
				break
			if not self.controller.apply_online_snapshot(snapshot):
				continue
			previous = self._last_online_snapshot
			self._last_online_snapshot = snapshot
			self._render_all()
			self.online_clock.SetLabel(self._format_online_clock())
			if previous is not None and snapshot.moves != previous.moves:
				self._announce_online_moves(previous, snapshot)
			if (
				previous is not None
				and snapshot.draw_offered_by is not None
				and snapshot.draw_offered_by != previous.draw_offered_by
				and snapshot.draw_offered_by != snapshot.player_color
			):
				self._announce(
					"Your opponent offered a draw. Choose Accept draw or Decline draw.",
					event_id=f"draw-offer:{snapshot.game_id}",
					revision=snapshot.revision,
				)
			if snapshot.status != "started":
				self.controller.finish_online_game(snapshot.game_id, snapshot.status)
				self._persist_active_game_marker()
				finished_text = format_online_result(snapshot.status, snapshot.winner)
				self._announce(
					finished_text,
					priority=AnnouncementPriority.CRITICAL,
					event_id=f"game-finished:{snapshot.game_id}",
					revision=snapshot.revision,
				)
				self.online_status.SetLabel(finished_text)
				service, self._game_stream = self._game_stream, None
				threading.Thread(target=service.close, name="ChessBeaconGameClose", daemon=True).start()
				self._current_game_id = None
				break

	def _handle_account_event(self, event: AccountEvent) -> None:
		if event.kind is AccountEventKind.CHALLENGE:
			self._announce("You received a Lichess challenge.")
			self._refresh_lichess_lists()
		elif event.kind in {AccountEventKind.CHALLENGE_CANCELED, AccountEventKind.CHALLENGE_DECLINED}:
			self._announce("A Lichess challenge was canceled or declined.")
			self._refresh_lichess_lists()
		elif event.kind is AccountEventKind.GAME_START:
			self.controller.register_active_competitive_game(event.entity_id)
			self._persist_active_game_marker()
			game = event.payload.get("game", {})
			opponent = game.get("opponent", {}).get("username", "opponent") if isinstance(game, dict) else "opponent"
			self._start_online_game(event.entity_id, announce=f"Game started against {opponent}.")
			self._refresh_lichess_lists()
		elif event.kind is AccountEventKind.GAME_FINISH:
			self._announce("A Lichess game has finished; synchronizing its final position.")
			self._refresh_lichess_lists()

	def _announce_online_moves(self, previous: OnlineGameSnapshot, current: OnlineGameSnapshot) -> None:
		try:
			board = chess.Board(previous.fen)
			for uci in current.moves[len(previous.moves):]:
				move = chess.Move.from_uci(uci)
				actor = "white" if board.turn else "black"
				san = board.san(move)
				board.push(move)
				if actor != current.player_color:
					detail = " Checkmate." if board.is_checkmate() else " Check." if board.is_check() else ""
				self._announce(
					f"Opponent moved {san}.{detail}",
					event_id=f"opponent-move:{current.game_id}:{uci}",
					revision=current.revision,
				)
		except ValueError:
			self._announce("The server position changed. The board is synchronized.")

	def _format_online_clock(self) -> str:
		if self._game_session is None:
			return "Clock: unavailable"
		white, black = self._game_session.clock.remaining_white, self._game_session.clock.remaining_black
		if white is None or black is None:
			return "Clock: waiting for server"
		return f"White {self._format_seconds(white)}, Black {self._format_seconds(black)}"

	@staticmethod
	def _format_seconds(seconds: float) -> str:
		whole_seconds = max(0, int(seconds))
		return f"{whole_seconds // 60}:{whole_seconds % 60:02d}"

	def _read_online_clock(self) -> None:
		self._announce(
			self._format_online_clock(),
			category=AnnouncementCategory.USER_REQUESTED,
			priority=AnnouncementPriority.USER_REQUESTED,
		)

	def _offer_draw(self) -> None:
		if self._game_session is None:
			self._announce("There is no active online game.")
			return
		self._run_online_action(self._game_session.offer_draw, "Draw offer sent.")

	def _accept_draw(self) -> None:
		if self._game_session is None:
			self._announce("There is no active online game.")
			return
		self._run_online_action(self._game_session.accept_draw, "Draw accepted.")

	def _decline_draw(self) -> None:
		if self._game_session is None:
			self._announce("There is no active online game.")
			return
		self._run_online_action(self._game_session.decline_draw, "Draw offer declined.")

	def _resign_online_game(self) -> None:
		if self._game_session is None:
			self._announce("There is no active online game.")
			return
		dialog = wx.MessageDialog(self, "Resign this Lichess game?", "Confirm resignation", wx.YES_NO | wx.ICON_WARNING)
		try:
			if dialog.ShowModal() != wx.ID_YES:
				return
		finally:
			dialog.Destroy()
		self._run_online_action(lambda: self._game_session.resign(confirm=True), "Resignation sent to Lichess.")

	def _run_online_action(self, action: Callable[[], object], success_message: str | None) -> bool:
		if not self._online_action_lock.acquire(blocking=False):
			self._announce("An online action is still in progress. Wait for it to finish.")
			return False
		if self._online_closed:
			self._online_action_lock.release()
			return False

		def run() -> None:
			try:
				result = action()
			except (LichessAPIError, OSError, PolicyError, ValueError) as error:
				pending = self._game_session.pending_move if self._game_session is not None else None
				if pending is not None and pending.state in {
					MoveSubmissionState.PENDING_CONFIRMATION, MoveSubmissionState.REJECTED
				}:
					wx.CallAfter(self._announce_pending_move, pending)
				else:
					wx.CallAfter(self._announce_online_action, f"Online action failed. {error}")
					wx.CallAfter(self._clear_pending_command_move)
			else:
				if isinstance(result, PendingMove):
					wx.CallAfter(self._announce_pending_move, result)
				elif success_message is not None:
					wx.CallAfter(self._announce_online_action, success_message)
			finally:
				self._online_action_lock.release()

		started = self._start_online_worker(run, "ChessBeaconOnlineAction")
		if not started:
			self._online_action_lock.release()
		return started

	def _announce_pending_move(self, pending: PendingMove) -> None:
		if self._online_closed or not pending.request_id:
			return
		previous = self._announced_move_states.get(pending.request_id)
		progress = {
			MoveSubmissionState.SUBMITTING: 0,
			MoveSubmissionState.PENDING_CONFIRMATION: 1,
			MoveSubmissionState.CONFIRMED: 2,
			MoveSubmissionState.REJECTED: 2,
		}
		if previous is not None and progress[previous] >= progress[pending.state]:
			return
		self._announced_move_states[pending.request_id] = pending.state
		if len(self._announced_move_states) > 128:
			self._announced_move_states.pop(next(iter(self._announced_move_states)))
		if pending.state is MoveSubmissionState.CONFIRMED:
			self._announce(
				self._confirmed_move_announcement(pending),
				event_id=f"move:{pending.request_id}:confirmed",
			)
			if self._pending_command_move is not None:
				request_id, command_text = self._pending_command_move
				if request_id in (None, pending.request_id):
					self._pending_command_move = None
					if self.command_input.GetValue() == command_text:
						self.command_input.SetValue("")
						self.focus_selected_square()
		elif pending.state is MoveSubmissionState.REJECTED:
			self._announce(
				"Lichess did not accept your move.",
				priority=AnnouncementPriority.CRITICAL,
				event_id=f"move:{pending.request_id}:rejected",
			)
			if self._pending_command_move is not None:
				request_id, _command_text = self._pending_command_move
				if request_id in (None, pending.request_id):
					self._pending_command_move = None
		elif pending.state is MoveSubmissionState.PENDING_CONFIRMATION:
			if self._pending_command_move is not None and self._pending_command_move[0] is None:
				self._pending_command_move = (pending.request_id, self._pending_command_move[1])
			self._announce(
				"Move sent. Waiting for Lichess to confirm it.",
				category=AnnouncementCategory.BACKGROUND,
				priority=AnnouncementPriority.BACKGROUND,
				event_id=f"move:{pending.request_id}:pending",
			)

	def _confirmed_move_announcement(self, pending: PendingMove) -> str:
		snapshot = self._game_session.snapshot if self._game_session is not None else None
		if snapshot is None or pending.uci not in snapshot.moves:
			return "Your move was confirmed by Lichess."
		try:
			board = chess.Board(snapshot.initial_fen or chess.STARTING_FEN)
			for uci in snapshot.moves:
				move = chess.Move.from_uci(uci)
				san = board.san(move)
				board.push(move)
				if uci == pending.uci:
					return f"Move confirmed: {speak_san_move(san)}."
		except ValueError:
			return "Your move was confirmed by Lichess."
		return "Your move was confirmed by Lichess."

	def _clear_pending_command_move(self) -> None:
		self._pending_command_move = None

	def _start_online_worker(self, target: Callable[[], None], name: str) -> bool:
		if self._online_closed:
			return False
		if not self._online_worker_slots.acquire(blocking=False):
			self._announce("Online requests are busy. Wait for one to finish, then retry.")
			return False

		def run() -> None:
			try:
				target()
			finally:
				current = threading.current_thread()
				with self._online_workers_lock:
					self._online_workers.discard(current)
				self._online_worker_slots.release()

		worker = threading.Thread(target=run, name=name, daemon=True)
		with self._online_workers_lock:
			self._online_workers.add(worker)
		try:
			worker.start()
		except RuntimeError:
			with self._online_workers_lock:
				self._online_workers.discard(worker)
			self._online_worker_slots.release()
			raise
		return True

	def _announce_online_action(self, message: str) -> None:
		if not self._online_closed:
			self._announce(message)

	def _disconnect_lichess(self) -> None:
		if self._game_session is not None and self._game_session.state.value == "playing":
			self._announce("Finish or resign from the active game before disconnecting.")
			return
		oauth = self._online_oauth
		self._logout_pending = oauth is not None
		self._close_online_connections()
		if oauth is None:
			self.online_status.SetLabel("Not connected")
			self._update_account_controls()
			self._announce("Disconnected from Lichess.")
			return
		self.online_status.SetLabel("Disconnecting from Lichess…")
		self._update_account_controls()

		def logout() -> None:
			try:
				oauth.logout()
			except (LichessAPIError, OAuthError, OSError) as error:
				wx.CallAfter(self._online_connection_failed, str(error))
			else:
				wx.CallAfter(self._online_logged_out)

		self._start_online_worker(logout, "ChessBeaconLichessLogout")

	def _close_online_connections(self) -> None:
		self._online_cancel.set()
		account, self._account_events = self._account_events, None
		game, self._game_stream = self._game_stream, None
		with self._challenge_streams_lock:
			streams, self._challenge_streams = self._challenge_streams, []
		self._online_api = None
		self._online_account = None
		self._challenges = None
		self._games = None
		self._game_session = None
		self._online_oauth = None

		def close_streams() -> None:
			if account is not None:
				account.close()
			if game is not None:
				game.close()
			for stream in streams:
				stream.close()

		threading.Thread(target=close_streams, name="ChessBeaconOnlineShutdown", daemon=True).start()

	def _online_logged_out(self) -> None:
		if self._online_closed:
			return
		self._logout_pending = False
		self.online_status.SetLabel("Not connected")
		self._update_account_controls()
		self.challenge_list.Clear()
		self.ongoing_games.Clear()
		self._challenge_ids.clear()
		self._ongoing_games.clear()
		self._announce("Disconnected from Lichess and revoked the access token.")

	def _update_account_controls(self) -> None:
		connected = self._online_account is not None
		busy = self._online_connect_lock.locked() or self._logout_pending
		self.connect_account_button.Enable(not connected and not busy)
		self.disconnect_lichess_button.Enable((connected or self._online_oauth is not None) and not busy)
		self.refresh_lichess_button.Enable(connected and not busy)

	@staticmethod
	def _add_spin(parent: wx.Window, name: str, value: int, minimum: int, maximum: int) -> wx.SpinCtrl:
		control = wx.SpinCtrl(parent, min=minimum, max=maximum, initial=value)
		control.SetName(name)
		return control

	def _browse_engine(self, _event: wx.CommandEvent) -> None:
		dialog = wx.FileDialog(
			self,
			message="Choose an installed UCI chess engine",
			wildcard="Executable files (*.exe)|*.exe|All files (*.*)|*.*",
			style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
		)
		try:
			if dialog.ShowModal() == wx.ID_OK:
				self.engine_path.SetValue(dialog.GetPath())
		finally:
			dialog.Destroy()

	def _engine_options(self) -> EngineOptions:
		depth_limit = self.engine_depth.GetValue() or None
		verbosity = ("minimal", "standard", "detailed")[self.engine_verbosity.GetSelection()]
		return EngineOptions(
			path=self.engine_path.GetValue().strip() or None,
			threads=self.engine_threads.GetValue(),
			hash_mb=self.engine_hash.GetValue(),
			multipv=self.engine_multipv.GetValue(),
			time_limit=self.engine_time.GetValue(),
			depth_limit=depth_limit,
			pv_length=self.engine_pv_length.GetValue(),
			verbosity=verbosity,
		)

	@staticmethod
	def _save_engine_options(options: EngineOptions) -> None:
		save_engine_options(config.conf[_ENGINE_CONFIG_SECTION], options)

	def _start_engine_analysis(self, _event: wx.CommandEvent | None = None) -> None:
		try:
			options = self._engine_options()
			if options.path is None:
				self._announce("Choose an installed UCI engine executable first.")
				return
			self._save_engine_options(options)
			self.engine_results.Clear()
			self._analysis_result = None
			if self._variation_navigator is not None:
				self._leave_variation()
			self.engine_status.SetLabel("Starting engine analysis")
			self._pending_engine_action = None
			self.engine_controller.enable_auto_analysis(
				options,
				callback=lambda result: wx.CallAfter(self._on_engine_result, result, options.verbosity),
			)
			self.engine_status.SetLabel("Automatic analysis enabled")
		except PolicyError:
			self._announce("Engine analysis is disabled during an active competitive game.")
		except (OSError, RuntimeError, ValueError):
			log.exception("Could not start engine analysis")
			self._announce("Unable to start engine analysis. Check the engine path and settings.")

	def _toggle_engine_analysis(self) -> None:
		if self.controller.interaction_mode is InteractionMode.ANALYZE:
			if self._branch_analysis_auto:
				self._branch_analysis_auto = False
				self._stop_branch_analysis()
				self._announce("Stopped analysis of the current branch position.")
			else:
				if not self._guard_analysis_mode():
					return
				self._branch_analysis_auto = True
				self._analyze_branch_position("evaluation")
				if self._branch_analysis_search_id is None:
					self._branch_analysis_auto = False
					return
				self._announce("Automatic analysis enabled for the current analysis branch.")
			return
		if self.engine_controller.auto_analysis_enabled:
			self._stop_engine_analysis(None)
		else:
			self._start_engine_analysis(None)

	def _stop_engine_analysis(self, _event: wx.CommandEvent) -> None:
		stopped = self.engine_controller.stop_analysis()
		self._pending_engine_action = None
		self.engine_status.SetLabel("Stopping analysis" if stopped else "No analysis is running")
		self._announce("Stopping engine analysis." if stopped else "No engine analysis is running.")

	def _read_engine_status(self, _event: wx.CommandEvent) -> None:
		status = self.engine_service.get_analysis_status().value.replace("_", " ")
		self._announce(f"Engine analysis status: {status}.")

	def _current_engine_result(
		self,
		*,
		require_base_position: bool = True,
		pending_action: str | None = None,
	) -> AnalysisResult | None:
		if self.controller.interaction_mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
			if not self._guard_analysis_mode():
				return None
			result = self._analysis_branch.current_node.evaluation
			if result is None or result.status is not AnalysisStatus.COMPLETE:
				self._announce("No current engine analysis is available for this analysis branch.")
				return None
			return result
		try:
			self.controller.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		except PolicyError:
			self._announce("Engine information is disabled during an active competitive game.")
			return None
		result = self._analysis_result
		if (
			result is None
			or result.status is not AnalysisStatus.COMPLETE
			or not self.engine_controller.is_result_current(result)
		):
			if pending_action and self.engine_controller.auto_analysis_enabled:
				self._pending_engine_action = pending_action
				self._announce("Engine analysis is running. Your request will be announced when it finishes.")
			else:
				self._announce("No current engine analysis is available.")
			return None
		if require_base_position and self._variation_navigator is not None and self._variation_navigator.current_ply:
			self._announce("No engine evaluation is available for this inspected variation position.")
			return None
		return result

	def _announce_current_evaluation(self) -> None:
		result = self._current_engine_result(pending_action="evaluation")
		if result is None:
			return
		if not result.variations:
			self._announce("Evaluation unavailable.")
			return
		self._announce(
			format_evaluation(result.variations[0]),
			category=AnnouncementCategory.USER_REQUESTED,
			priority=AnnouncementPriority.USER_REQUESTED,
		)

	def _announce_best_move(self, rank: int = 1) -> None:
		result = self._current_engine_result(pending_action=f"best_move:{rank}")
		if result is None:
			return
		if not result.variations:
			self._announce("No best move is available from the current analysis.")
			return
		variation = variation_by_rank(result.variations, rank)
		if variation is None:
			self._announce(f"Only {len(result.variations)} candidate moves are available for this position; best {rank} is unavailable.")
			return
		if not variation.san_moves:
			self._announce(f"Candidate move {rank} is unavailable.")
			return
		self._announce(
			f"Best move {rank}: {speak_san_move(variation.san_moves[0])}. {format_evaluation(variation)}",
			category=AnnouncementCategory.USER_REQUESTED,
			priority=AnnouncementPriority.USER_REQUESTED,
		)

	def _play_best_move(self) -> None:
		if self.controller.interaction_mode is InteractionMode.ANALYZE:
			self._analyze_branch_position("play_best")
			return
		if self.controller.interaction_mode is InteractionMode.VIEW:
			self._announce("Switch to Analyze or Play mode before applying an engine move.")
			return
		if self.controller.mode is AppMode.PGN_REVIEW:
			self._announce("Playing the best move is unavailable in an archived game. Start an analysis branch first.")
			return
		if self.controller.interaction_mode is not InteractionMode.PLAY:
			self._announce("Switch to Analyze or Play mode before applying an engine move.")
			return
		result = self._current_engine_result(pending_action="play_best_move")
		if result is None:
			return
		if not result.variations or not result.variations[0].uci_moves:
			self._announce("No best move is available from the current analysis.")
			return
		if self._variation_navigator is not None:
			if self._variation_navigator.current_ply:
				self._announce("The best move is unavailable at this inspected variation position.")
				return
			self._step_variation_forward()
			return
		uci = result.variations[0].uci_moves[0]
		if self.controller.mode is AppMode.ONLINE_GAME:
			self._submit_online_move(uci)
			return
		try:
			snapshot = self.game_controller.session.snapshot
			if snapshot.status.value != "active":
				self._announce("The offline game is not active.")
				return
			current_player = snapshot.white if snapshot.turn == "white" else snapshot.black
			if current_player.kind.value != "human":
				self._announce("It is the engine's turn.")
				return
			self.game_controller.request_move(uci)
			self._announce(f"Submitted best move {result.variations[0].san_moves[0]}.")
		except (PolicyError, ValueError):
			self._announce("Playing the best move is unavailable in this position.")

	def _cycle_analysis_line(self, *, forward: bool) -> None:
		if self.controller.interaction_mode is InteractionMode.ANALYZE and not self._guard_analysis_mode():
			return
		if (
			self.controller.interaction_mode is InteractionMode.ANALYZE
			and self.analysis_modes.selected_line is not None
			and self.analysis_modes.active_branch is not None
		):
			move = (
				self.analysis_modes.next_line_move()
				if forward else self.analysis_modes.previous_line_move()
			)
			if move is None:
				self._announce("End of this engine line." if forward else "At the start of this engine line.")
				return
			self._analysis_square = self.analysis_modes.active_branch.current_node.uci[2:4]
			self._render_all()
			self._branch_position_changed()
			self._announce(move)
			return
		result = self._current_engine_result(require_base_position=False)
		if result is None:
			return
		if len(result.variations) < 2:
			self._announce("Only one engine variation is available.")
			return
		selection = self.engine_results.GetSelection()
		if selection == wx.NOT_FOUND:
			selection = 0
		selection = (selection + (1 if forward else -1)) % len(result.variations)
		self.engine_results.SetSelection(selection)
		self._select_engine_variation(None)

	def _on_engine_result(self, result: AnalysisResult, verbosity: str) -> None:
		if self._engine_shutdown or not self.engine_controller.is_result_current(result):
			return
		self.engine_status.SetLabel(result.status.value.replace("_", " ").capitalize())
		if result.status is AnalysisStatus.ERROR:
			self._pending_engine_action = None
			self._announce(format_engine_error(result.error.code) if result.error else "Engine analysis failed.")
			return
		if result.status is AnalysisStatus.CANCELLED:
			self._pending_engine_action = None
			self._announce("Engine analysis cancelled.")
			return
		self._analysis_result = result
		self.engine_results.Set([format_variation(variation, "standard") for variation in result.variations])
		if not result.variations:
			self._announce("Analysis complete, but the engine returned no candidate line.")
			return
		depth = result.depth if result.depth is not None else "unavailable"
		pending_action = self._pending_engine_action
		self._pending_engine_action = None
		if pending_action == "evaluation":
			self._announce_current_evaluation()
			return
		if pending_action and pending_action.startswith("best_move:"):
			self._announce_best_move(int(pending_action.split(":", 1)[1]))
			return
		if pending_action == "play_best_move":
			self._play_best_move()
			return
		self._announce(
			f"Analysis complete. Depth {depth}. {len(result.variations)} candidate moves. "
			f"{format_variation(result.variations[0], verbosity)}",

		)

	def _select_engine_variation(self, _event: wx.CommandEvent) -> None:
		result = self._analysis_result
		branch_result = (
			self.controller.interaction_mode is InteractionMode.ANALYZE
			and self._analysis_branch is not None
			and result is self._analysis_branch.current_node.evaluation
			and self._guard_analysis_mode()
		)
		if result is None or (not branch_result and not self.engine_controller.is_result_current(result)):
			return
		selection = self.engine_results.GetSelection()
		if selection == wx.NOT_FOUND:
			return
		try:
			self._variation_navigator = VariationNavigator(result.fen, result.variations, result.position_id)
			variation = self._variation_navigator.select_variation(result.variations[selection].rank)
			self._selection_before_variation = self._display_square
			self._variation_square = self._selection_before_variation
			self._render_all()
			self._announce(format_variation(variation, "detailed"))
		except StaleVariationError:
			self._announce("This engine variation is no longer available.")
		except ValueError:
			log.exception("Could not select the engine variation")
			self._announce("Unable to open this engine variation.")

	def _step_variation_forward(self) -> None:
		if self._variation_navigator is None:
			self._announce("Select an engine candidate first.")
			return
		try:
			self._variation_navigator.assert_current(
				self._analysis_branch.position_id
				if self.controller.interaction_mode is InteractionMode.ANALYZE and self._analysis_branch is not None
				else self.controller.position_id
			)
			move = self._variation_navigator.move_forward()
			if move is None:
				self._announce("End of this principal variation.")
				return
			self._render_all()
			self._announce(f"Variation move: {move}.")
		except StaleVariationError:
			self._variation_navigator = None
			self._render_all()
			self._announce("The board changed. This variation is no longer available.")

	def _step_variation_backward(self) -> None:
		if self._variation_navigator is None:
			self._announce("Select an engine candidate first.")
			return
		try:
			self._variation_navigator.assert_current(
				self._analysis_branch.position_id
				if self.controller.interaction_mode is InteractionMode.ANALYZE and self._analysis_branch is not None
				else self.controller.position_id
			)
			move = self._variation_navigator.move_backward()
			if move is None:
				self._announce("At the start of this principal variation.")
				return
			self._render_all()
			self._announce(f"Back one move: {move}.")
		except StaleVariationError:
			self._variation_navigator = None
			self._render_all()
			self._announce("The board changed. This variation is no longer available.")

	def _leave_variation(self) -> None:
		if self._variation_navigator is None:
			return
		self._variation_navigator = None
		if self.controller.interaction_mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
			self._analysis_square = self._selection_before_variation
		else:
			self.controller.select_square(self._selection_before_variation)
		self._render_all()
		self._announce("Returned to the game position.")

	def _shutdown_engine(self) -> None:
		if self._engine_shutdown:
			return
		self._engine_shutdown = True
		self._speech.invalidate_session(self._speech_session_id)
		if self._clock_timer.IsRunning():
			self._clock_timer.Stop()
		for unsubscribe in self._game_unsubscribe:
			unsubscribe()
		self.game_controller.close()
		self.engine_exploration.cancel()
		self._stop_branch_analysis()
		self.engine_controller.stop_analysis()
		def shutdown_engine() -> None:
			try:
				self.engine_controller.shutdown()
			except Exception:
				log.exception("Could not shut down the chess engine")

		self._engine_shutdown_thread = threading.Thread(
			target=shutdown_engine,
			name="ChessBeaconEngineShutdown",
			daemon=True,
		)
		self._engine_shutdown_thread.start()
		self._shutdown_online()

	def _shutdown_online(self) -> None:
		if self._online_closed:
			return
		self._online_closed = True
		self._online_timer.Stop()
		self._close_online_connections()

	def _on_close(self, event: wx.CloseEvent) -> None:
		if not event.CanVeto():
			self._shutdown_engine()
			self._on_destroy(self)
			self.Destroy()
			return
		if self.controller.active_competitive_game_ids and not self._active_game_guard_saved:
			event.Veto()
			self._announce(
				"Keep ChessBeacon open until this online game finishes because its protected active-game marker could not be saved.",

			)
			return
		try:
			if self._dirty:
				answer = wx.MessageBox(
					"Save the current game before closing? Yes saves, No discards, Cancel keeps the board open.",
					"Unsaved offline game",
					wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION,
					self,
				)
				if answer == wx.CANCEL:
					event.Veto()
					return
				if answer == wx.YES:
					event.Veto()
					self._save_session_async(self.session, lambda success: self.Close() if success else None)
					return
			self._shutdown_engine()
			self._on_destroy(self)
			self.Destroy()
		except Exception:
			log.exception("Could not close the chess dialog")
			event.Veto()


class WatchLiveDialog(wx.Dialog):
	"""Browse live Arena tournaments and open one of their ongoing games."""

	def __init__(
		self,
		parent: wx.Window,
		account_guard: ChessController,
		engine_service: EngineService,
		engine_options: EngineOptions,
		speech: SpeechCoordinator | None = None,
	):
		super().__init__(parent, title="ChessBeacon — Watch Live", size=(760, 640))
		self._account_guard = account_guard
		self._engine_service = engine_service
		self._engine_options = engine_options
		self._speech = speech or SpeechCoordinator()
		self._service = TournamentDiscoveryService(LichessTournamentClient())
		self._tournaments = []
		self._games: list[TournamentGame] = []
		self._game_ids: list[str] = []
		self._watcher: WatchGameDialog | None = None
		self._closing = False
		layout = wx.BoxSizer(wx.VERTICAL)
		heading = wx.StaticText(self, label="Choose a live tournament, then choose a game in progress")
		heading.SetName("Watch Live tournament instructions")
		layout.Add(heading, 0, wx.ALL | wx.EXPAND, 10)
		self.status = wx.StaticText(self, label="Loading current tournaments…")
		self.status.SetName("Live tournament and game loading status")
		layout.Add(self.status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
		columns = wx.BoxSizer(wx.HORIZONTAL)
		tournament_column = wx.BoxSizer(wx.VERTICAL)
		tournament_column.Add(wx.StaticText(self, label="Tournaments in progress"), 0, wx.BOTTOM, 4)
		self.tournament_list = wx.ListBox(self, choices=[])
		self.tournament_list.SetName("Currently running Lichess Arena tournaments")
		self.tournament_list.Bind(wx.EVT_LISTBOX, self._on_tournament_selected)
		tournament_column.Add(self.tournament_list, 1, wx.EXPAND)
		refresh_tournaments = wx.Button(self, label="Refresh tournaments")
		refresh_tournaments.SetName("Refresh the list of live tournaments")
		refresh_tournaments.Bind(wx.EVT_BUTTON, self._refresh_tournaments)
		tournament_column.Add(refresh_tournaments, 0, wx.TOP, 6)
		columns.Add(tournament_column, 1, wx.ALL | wx.EXPAND, 8)
		game_column = wx.BoxSizer(wx.VERTICAL)
		game_column.Add(wx.StaticText(self, label="Games currently in progress"), 0, wx.BOTTOM, 4)
		self.game_list = wx.ListBox(self, choices=[])
		self.game_list.SetName("Games currently being played in the selected tournament")
		self.game_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _event: self._watch_selected_game())
		game_column.Add(self.game_list, 1, wx.EXPAND)
		self.refresh_games_button = wx.Button(self, label="Load games")
		self.refresh_games_button.SetName("List current games in the selected tournament")
		self.refresh_games_button.Bind(wx.EVT_BUTTON, self._refresh_games)
		self.refresh_games_button.Disable()
		game_column.Add(self.refresh_games_button, 0, wx.TOP, 6)
		columns.Add(game_column, 1, wx.ALL | wx.EXPAND, 8)
		layout.Add(columns, 1, wx.EXPAND)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		self.watch_button = wx.Button(self, label="Watch selected game")
		self.watch_button.SetName("Open the selected live game in the read-only spectator board")
		self.watch_button.Bind(wx.EVT_BUTTON, lambda _event: self._watch_selected_game())
		self.watch_button.Disable()
		buttons.Add(self.watch_button, 0, wx.RIGHT, 8)
		back_button = wx.Button(self, label="Main menu")
		back_button.SetName("Return from Watch Live to the ChessBeacon main menu")
		back_button.Bind(wx.EVT_BUTTON, lambda _event: self._dismiss())
		buttons.Add(back_button)
		layout.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, 10)
		self.SetSizer(layout)
		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)
		self._timer = wx.Timer(self)
		self.Bind(wx.EVT_TIMER, self._poll_service, self._timer)
		self._timer.Start(100)
		self._refresh_tournaments()
		wx.CallAfter(self.tournament_list.SetFocus)

	def _refresh_tournaments(self, _event: wx.CommandEvent | None = None) -> None:
		self.status.SetLabel("Loading current tournaments from Lichess…")
		try:
			self._service.refresh_tournaments()
		except RuntimeError:
			self.status.SetLabel("Wait for the current tournament request to finish before refreshing.")

	def _refresh_games(self, _event: wx.CommandEvent | None = None) -> None:
		index = self.tournament_list.GetSelection()
		if index == wx.NOT_FOUND or index >= len(self._tournaments):
			self.status.SetLabel("Choose a tournament first.")
			return
		tournament = self._tournaments[index]
		self._games.clear()
		self._game_ids.clear()
		self.game_list.Clear()
		self.watch_button.Disable()
		self.status.SetLabel(f"Loading games for {tournament.name}. Lichess streams the tournament list in the background…")
		try:
			self._service.refresh_games(tournament.id)
		except RuntimeError:
			self.status.SetLabel("Wait for the current tournament request to finish before loading games.")

	def _on_tournament_selected(self, _event: wx.CommandEvent) -> None:
		index = self.tournament_list.GetSelection()
		self.refresh_games_button.Enable(index != wx.NOT_FOUND)

	def _poll_service(self, _event: wx.TimerEvent) -> None:
		for event in self._service.drain_events():
			if self._closing:
				return
			if event.kind == "tournaments":
				self._show_tournaments(event.tournaments)
			elif event.kind == "game" and event.game is not None:
				self._games.append(event.game)
				self._render_games()
				self.status.SetLabel(f"Found {len(self._games)} games in progress; scanning tournament…")
			elif event.kind == "progress":
				self.status.SetLabel(
					f"Scanned {event.processed_games} tournament games; {len(self._games)} are in progress…"
				)
			elif event.kind == "games_complete":
				self.status.SetLabel(
					f"Found {len(self._games)} games currently in progress in the selected tournament."
				)
			elif event.kind == "error":
				self.status.SetLabel(f"Tournament request failed: {event.error or 'Lichess returned an error.'}")
				self.refresh_games_button.Enable(self.tournament_list.GetSelection() != wx.NOT_FOUND)

	def _show_tournaments(self, tournaments) -> None:
		selected = self._selected_tournament_id()
		self._tournaments = list(tournaments)
		self.tournament_list.Set([tournament.label for tournament in self._tournaments])
		if selected is not None:
			index = next(
				(index for index, tournament in enumerate(self._tournaments) if tournament.id == selected),
				wx.NOT_FOUND,
			)
			if index != wx.NOT_FOUND:
				self.tournament_list.SetSelection(index)
		self.refresh_games_button.Enable(self.tournament_list.GetSelection() != wx.NOT_FOUND)
		if not self._tournaments:
			self.status.SetLabel("No Arena tournaments are currently in progress. Refresh to check again.")
		else:
			self.status.SetLabel(f"Found {len(self._tournaments)} Arena tournaments in progress. Choose one and load its games.")

	def _render_games(self) -> None:
		selected_id = self._selected_game_id()
		self._game_ids = [game.game_id for game in self._games]
		self.game_list.Set([f"{game.label}, game {game.game_id}" for game in self._games])
		if selected_id in self._game_ids:
			self.game_list.SetSelection(self._game_ids.index(selected_id))
		self.watch_button.Enable(self.game_list.GetSelection() != wx.NOT_FOUND)

	def _selected_tournament_id(self) -> str | None:
		index = self.tournament_list.GetSelection()
		if index == wx.NOT_FOUND or index >= len(self._tournaments):
			return None
		return self._tournaments[index].id

	def _selected_game_id(self) -> str | None:
		index = self.game_list.GetSelection()
		if index == wx.NOT_FOUND or index >= len(self._game_ids):
			return None
		return self._game_ids[index]

	def _watch_selected_game(self) -> None:
		game_id = self._selected_game_id()
		if game_id is None:
			self.status.SetLabel("Choose a game that is currently in progress.")
			return
		game = next((item for item in self._games if item.game_id == game_id), None)
		if game is not None and game.variant and game.variant.casefold() not in {
			"standard",
			"chess",
			"fromposition",
		}:
			self.status.SetLabel(
				f"This {game.variant} game is listed, but only standard chess games can be opened in Watch Live."
			)
			return
		initiating_control = wx.Window.FindFocus()
		watcher = WatchGameDialog(
			self,
			game_id,
			self._account_guard,
			self._engine_service,
			self._engine_options,
			self._speech,
		)
		self._watcher = watcher
		try:
			watcher.ShowModal()
		finally:
			watcher.Destroy()
			self._watcher = None
		if not self._closing:
			self.Raise()
			window = initiating_control
			while window is not None and window is not self:
				window = window.GetParent()
			if (
				window is self
				and initiating_control is not None
				and not initiating_control.IsBeingDeleted()
				and initiating_control.IsEnabled()
				and initiating_control.IsShown()
			):
				initiating_control.SetFocus()
			else:
				self.game_list.SetFocus()

	def _on_key(self, event: wx.KeyEvent) -> None:
		if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
			if self.FindFocus() is self.tournament_list:
				self._refresh_games()
			elif self.FindFocus() is self.game_list:
				self._watch_selected_game()
		elif event.GetKeyCode() == wx.WXK_ESCAPE:
			self._dismiss()
		else:
			event.Skip()

	def _dismiss(self) -> None:
		self._begin_close()
		dismiss_dialog(self, wx.ID_CANCEL)

	def _begin_close(self) -> None:
		if not self._closing:
			self._closing = True
			self._timer.Stop()
			threading.Thread(target=self._service.close, name="ChessBeaconTournamentShutdown", daemon=True).start()

	def _on_close(self, event: wx.CloseEvent) -> None:
		self._begin_close()
		if self.IsModal():
			self.EndModal(wx.ID_CANCEL)
		else:
			event.Skip()

	def close_for_shutdown(self) -> None:
		if self._watcher is not None:
			self._watcher.Close()
		self._dismiss()


class OfficialBroadcastsDialog(wx.Dialog):
	"""Discover official Lichess broadcasts and follow one round's live PGN updates."""

	def __init__(self, parent, workspace: ChessDialog, speech: SpeechCoordinator):
		super().__init__(parent, title="ChessBeacon — Official broadcasts", size=(980, 680))
		self._workspace = workspace
		self._speech = speech
		self._public_client = LichessClient()
		self._tournaments_client = LichessBroadcastClient(self._public_client)
		self._all_tournaments: tuple[BroadcastTournament, ...] = ()
		self._tournaments: tuple[BroadcastTournament, ...] = ()
		self._rounds: tuple[BroadcastRound, ...] = ()
		self._games: dict[str, BroadcastGame] = {}
		self._search_page = 1
		self._list_accessibility: list[wx.Accessible] = []
		self._round_service: BroadcastRoundStreamService | None = None
		self._watcher: WatchGameDialog | None = None
		self._loading = False
		self._closing = False
		self._list_cancel = threading.Event()
		root = wx.BoxSizer(wx.VERTICAL)
		heading = wx.StaticText(self, label="Browse official Lichess broadcasts, then choose a round and game")
		heading.SetName("Official broadcasts instructions")
		root.Add(heading, 0, wx.ALL | wx.EXPAND, 10)
		self.status = wx.StaticText(self, label="Loading the public official broadcast list…")
		self.status.SetName("Official broadcast loading and authorization status")
		root.Add(self.status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
		search_row = wx.BoxSizer(wx.HORIZONTAL)
		self.search_input = wx.TextCtrl(self, style=wx.TE_PROCESS_ENTER)
		self.search_input.SetName("Filter or search official Lichess broadcasts")
		self.search_input.SetHint("Search, for example: World Chess Championship")
		self._search_accessibility = _NamedAccessible(self.search_input, "Tournament name for official broadcast search")
		self.search_input.SetAccessible(self._search_accessibility)
		search_label = wx.StaticText(self, label="Tournament name:")
		search_label.SetName("Official broadcast search label")
		self.search_input.Bind(wx.EVT_TEXT, self._on_local_filter)
		self.search_input.Bind(wx.EVT_TEXT_ENTER, self._search_all)
		search_row.Add(search_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		search_row.Add(self.search_input, 1, wx.RIGHT, 6)
		search_button = wx.Button(self, label="Search all broadcasts")
		search_button.SetName("Search recent official broadcasts on Lichess using study:read")
		search_button.Bind(wx.EVT_BUTTON, self._search_all)
		search_row.Add(search_button, 0, wx.RIGHT, 6)
		refresh_button = wx.Button(self, label="Refresh official list")
		refresh_button.SetName("Refresh the public official broadcasts list")
		refresh_button.Bind(wx.EVT_BUTTON, lambda _event: self._load_official())
		search_row.Add(refresh_button)
		root.Add(search_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
		page_row = wx.BoxSizer(wx.HORIZONTAL)
		self.previous_page_button = wx.Button(self, label="Previous search results")
		self.previous_page_button.SetName("Show the previous page of remote broadcast search results")
		self.previous_page_button.Disable()
		self.previous_page_button.Bind(wx.EVT_BUTTON, lambda _event: self._search_page_by(-1))
		page_row.Add(self.previous_page_button, 0, wx.RIGHT, 6)
		self.next_page_button = wx.Button(self, label="Next search results")
		self.next_page_button.SetName("Show the next page of remote broadcast search results")
		self.next_page_button.Disable()
		self.next_page_button.Bind(wx.EVT_BUTTON, lambda _event: self._search_page_by(1))
		page_row.Add(self.next_page_button)
		root.Add(page_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		columns = wx.BoxSizer(wx.HORIZONTAL)
		self.tournament_list = wx.ListBox(self, choices=[])
		self.tournament_list.SetName("Official Lichess broadcast tournaments")
		self.tournament_list.Bind(wx.EVT_LISTBOX, self._on_tournament_selected)
		columns.Add(self._labeled_column("Official tournaments", self.tournament_list), 2, wx.ALL | wx.EXPAND, 6)
		self.round_list = wx.ListBox(self, choices=[])
		self.round_list.SetName("Rounds in the selected official broadcast")
		self.round_list.Bind(wx.EVT_LISTBOX, self._on_round_selected)
		columns.Add(self._labeled_column("Rounds", self.round_list), 1, wx.ALL | wx.EXPAND, 6)
		self.game_list = wx.ListBox(self, choices=[])
		self.game_list.SetName("Games in the selected broadcast round")
		self.game_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _event: self._watch_selected_game())
		self.game_list.Bind(wx.EVT_LISTBOX, self._on_game_selected)
		columns.Add(self._labeled_column("Live games", self.game_list), 2, wx.ALL | wx.EXPAND, 6)
		root.Add(columns, 1, wx.EXPAND)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		self.connect_button = wx.Button(self, label="Connect Lichess")
		self.connect_button.SetName("Connect to Lichess and authorize broadcast read access")
		self.connect_button.Bind(wx.EVT_BUTTON, lambda _event: self._workspace._connect_lichess())
		buttons.Add(self.connect_button, 0, wx.RIGHT, 8)
		self.load_round_button = wx.Button(self, label="Load selected round games")
		self.load_round_button.SetName("Open the authenticated live PGN stream for the selected round")
		self.load_round_button.Disable()
		self.load_round_button.Bind(wx.EVT_BUTTON, lambda _event: self._load_selected_round())
		buttons.Add(self.load_round_button, 0, wx.RIGHT, 8)
		self.watch_button = wx.Button(self, label="Watch selected game")
		self.watch_button.SetName("Open the selected broadcast game in a read-only chess board")
		self.watch_button.Disable()
		self.watch_button.Bind(wx.EVT_BUTTON, lambda _event: self._watch_selected_game())
		buttons.Add(self.watch_button, 0, wx.RIGHT, 8)
		back_button = wx.Button(self, label="Main menu")
		back_button.SetName("Return from official broadcasts to the ChessBeacon main menu")
		back_button.Bind(wx.EVT_BUTTON, lambda _event: self._dismiss())
		buttons.Add(back_button)
		root.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, 10)
		self.SetSizer(root)
		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)
		self._timer = wx.Timer(self)
		self.Bind(wx.EVT_TIMER, self._poll_round_stream, self._timer)
		self._timer.Start(100)
		self._load_official()
		wx.CallAfter(self.tournament_list.SetFocus)

	def _labeled_column(self, label: str, control: wx.Window) -> wx.BoxSizer:
		column = wx.BoxSizer(wx.VERTICAL)
		heading = wx.StaticText(control.GetParent(), label=label)
		heading.SetName(f"{label} list")
		accessible = _NamedAccessible(control, label)
		control.SetAccessible(accessible)
		self._list_accessibility.append(accessible)
		column.Add(heading, 0, wx.BOTTOM, 4)
		column.Add(control, 1, wx.EXPAND)
		return column

	def _auth_client(self) -> AuthenticatedLichessClient | None:
		oauth = self._workspace._online_oauth
		if oauth is None or self._workspace._online_account is None:
			return None
		try:
			return oauth.authenticated_client()
		except OAuthError:
			return None

	def _load_official(self) -> None:
		if self._closing or self._loading:
			return
		self._loading = True
		self.status.SetLabel("Loading official Lichess broadcasts in the background…")
		def load() -> None:
			try:
				tournaments = self._tournaments_client.list_official(self._list_cancel)
				error = None
			except (LichessAPIError, OSError, TimeoutError, ValueError) as caught:
				tournaments = ()
				error = str(caught)
			wx.CallAfter(self._official_loaded, tournaments, error)
		threading.Thread(target=load, name="ChessBeaconBroadcastIndex", daemon=True).start()

	def _official_loaded(self, tournaments: tuple[BroadcastTournament, ...], error: str | None) -> None:
		self._loading = False
		if self._closing:
			return
		if error:
			self.status.SetLabel(f"Could not load official broadcasts: {error}")
			return
		self._search_page = 1
		self.previous_page_button.Disable()
		self.next_page_button.Disable()
		self._all_tournaments = tournaments
		self._apply_local_filter()
		self.status.SetLabel(
			f"Found {len(tournaments)} official broadcasts. Local filtering works while signed out; remote search and live rounds require study:read."
		)

	def _on_local_filter(self, _event: wx.CommandEvent) -> None:
		self._apply_local_filter()

	def _apply_local_filter(self) -> None:
		query = self.search_input.GetValue().strip().casefold()
		self._tournaments = tuple(
			tournament
			for tournament in self._all_tournaments
			if not query
			or query in tournament.name.casefold()
			or (tournament.description is not None and query in tournament.description.casefold())
		)
		self.tournament_list.Set([tournament.label for tournament in self._tournaments])
		self.round_list.Clear()
		self.game_list.Clear()
		self._rounds = ()
		self._games.clear()
		self.load_round_button.Disable()
		self.watch_button.Disable()
		if not self._tournaments:
			self.status.SetLabel("No official broadcasts match this filter. Search all broadcasts when connected, or refresh the public list.")

	def _search_all(self, _event: wx.CommandEvent) -> None:
		query = self.search_input.GetValue().strip()
		if not query:
			self.status.SetLabel("Enter a tournament name to search recent official broadcasts.")
			return
		self._search_page = 1
		self._request_search(query, self._search_page)

	def _search_page_by(self, increment: int) -> None:
		query = self.search_input.GetValue().strip()
		page = self._search_page + increment
		if not query or page < 1 or page > 20:
			return
		self._request_search(query, page)

	def _request_search(self, query: str, page: int) -> None:
		client = self._auth_client()
		if client is None:
			self.status.SetLabel("Remote search requires a Lichess account with study:read. Connect, then search again.")
			self._workspace._connect_lichess()
			return
		if self._loading:
			self.status.SetLabel("Wait for the current broadcast request to finish.")
			return
		self._loading = True
		self.status.SetLabel("Searching recent official broadcasts in the background…")
		def search() -> None:
			try:
				items = LichessBroadcastClient(self._public_client, client).search(query, page=page)
				error = None
			except (LichessAPIError, OSError, TimeoutError, ValueError, PermissionError) as caught:
				items = ()
				error = str(caught)
			wx.CallAfter(self._search_complete, items, error, page)
		threading.Thread(target=search, name="ChessBeaconBroadcastSearch", daemon=True).start()

	def _search_complete(
		self,
		items: tuple[BroadcastTournament, ...],
		error: str | None,
		page: int,
	) -> None:
		self._loading = False
		if self._closing:
			return
		if error:
			self.status.SetLabel(f"Broadcast search failed: {error}")
			return
		self._search_page = page
		self.previous_page_button.Enable(page > 1)
		self.next_page_button.Enable(page < 20 and bool(items))
		self._all_tournaments = items
		self._apply_local_filter()
		self.status.SetLabel(f"Search page {page} returned {len(items)} official broadcasts.")

	def _on_tournament_selected(self, _event: wx.CommandEvent) -> None:
		index = self.tournament_list.GetSelection()
		self._rounds = self._tournaments[index].rounds if 0 <= index < len(self._tournaments) else ()
		self.round_list.Set([round_item.label for round_item in self._rounds])
		self.game_list.Clear()
		self._games.clear()
		self.load_round_button.Disable()
		self.watch_button.Disable()
		if not self._rounds:
			self.status.SetLabel("The selected broadcast does not include round details. Search for it again or choose another event.")

	def _on_round_selected(self, _event: wx.CommandEvent) -> None:
		self.load_round_button.Enable(self.round_list.GetSelection() != wx.NOT_FOUND)

	def _on_game_selected(self, _event: wx.CommandEvent) -> None:
		self.watch_button.Enable(self.game_list.GetSelection() != wx.NOT_FOUND)

	def _load_selected_round(self) -> None:
		index = self.round_list.GetSelection()
		if index == wx.NOT_FOUND or index >= len(self._rounds):
			self.status.SetLabel("Choose a broadcast round first.")
			return
		client = self._auth_client()
		if client is None:
			self.status.SetLabel("Live broadcast games require a Lichess account with study:read. Connect, then load the round again.")
			self._workspace._connect_lichess()
			return
		if self._round_service is not None:
			previous, self._round_service = self._round_service, None
			threading.Thread(
				target=previous.close,
				name="ChessBeaconBroadcastRoundSwitch",
				daemon=True,
			).start()
		round_item = self._rounds[index]
		self._games.clear()
		self.game_list.Clear()
		self.watch_button.Disable()
		self._round_service = BroadcastRoundStreamService(client, round_item.id)
		try:
			self._round_service.start()
		except RuntimeError as error:
			self.status.SetLabel(str(error))
			return
		self.status.SetLabel(f"Following live PGN updates for {round_item.name}…")

	def _poll_round_stream(self, _event: wx.TimerEvent) -> None:
		if self._workspace._online_account is not None:
			self.connect_button.SetLabel(f"Connected as {self._workspace._online_account.username}")
		if self._round_service is None:
			return
		for event in self._round_service.drain_events():
			if self._closing:
				return
			if event.kind == "game" and event.game is not None:
				self._games[event.game.game_id] = event.game
				selected = self.game_list.GetSelection()
				selected_id = self._game_id_at(selected)
				self.game_list.Set([game.label for game in self._games.values()])
				if selected_id in self._games:
					self.game_list.SetSelection(list(self._games).index(selected_id))
				elif self.game_list.GetCount() == 1:
					self.game_list.SetSelection(0)
				self.watch_button.Enable(self.game_list.GetSelection() != wx.NOT_FOUND)
				if self._watcher is not None:
					self._watcher.apply_broadcast_game(event.game)
				self.status.SetLabel(f"Received live update for {event.game.white} versus {event.game.black}.")
			elif event.kind == "error":
				self.status.SetLabel(f"Broadcast stream failed: {event.message or 'Lichess returned an error.'}")
			elif event.kind == "complete":
				self.status.SetLabel("Broadcast round stream ended. Refresh or select another round to reconnect.")

	def _game_id_at(self, index: int) -> str | None:
		ids = tuple(self._games)
		return ids[index] if 0 <= index < len(ids) else None

	def _watch_selected_game(self) -> None:
		game_id = self._game_id_at(self.game_list.GetSelection())
		game = self._games.get(game_id) if game_id is not None else None
		if game is None:
			self.status.SetLabel("Choose a game from the selected broadcast round.")
			return
		initiating_control = wx.Window.FindFocus()
		watcher = WatchGameDialog(
			self,
			game.game_id,
			self._workspace.controller,
			self._workspace.engine_service,
			self._workspace._engine_options(),
			self._speech,
			broadcast_game=game,
		)
		self._watcher = watcher
		try:
			watcher.ShowModal()
		finally:
			watcher.Destroy()
			self._watcher = None
		if not self._closing and initiating_control is not None and not initiating_control.IsBeingDeleted():
			initiating_control.SetFocus()

	def _begin_close(self) -> None:
		if self._closing:
			return
		self._closing = True
		self._list_cancel.set()
		self._timer.Stop()
		if self._watcher is not None:
			self._watcher.Close()
		if self._round_service is not None:
			service, self._round_service = self._round_service, None
			threading.Thread(target=service.close, name="ChessBeaconBroadcastShutdown", daemon=True).start()

	def _dismiss(self) -> None:
		self._begin_close()
		dismiss_dialog(self, wx.ID_CANCEL)

	def _on_key(self, event: wx.KeyEvent) -> None:
		if event.GetKeyCode() == wx.WXK_ESCAPE:
			self._dismiss()
		else:
			event.Skip()

	def _on_close(self, event: wx.CloseEvent) -> None:
		self._begin_close()
		if self.IsModal():
			self.EndModal(wx.ID_CANCEL)
		else:
			event.Skip()

	def close_for_shutdown(self) -> None:
		self._dismiss()


class WatchGameDialog(wx.Dialog):
	"""Read-only viewer for the public Lichess game stream."""

	def __init__(
		self,
		parent,
		game_id: str,
		account_guard: ChessController,
		engine_service: EngineService,
		engine_options: EngineOptions,
		speech: SpeechCoordinator | None = None,
		broadcast_game: BroadcastGame | None = None,
	):
		title = "Watch Official Broadcast Game" if broadcast_game is not None else "Watch Lichess Game"
		super().__init__(parent, title=title, size=(1120, 760), style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
		self._account_guard = account_guard
		self._engine_service = engine_service
		self._engine_options = engine_options
		self._speech = speech or SpeechCoordinator()
		self._broadcast_mode = broadcast_game is not None
		self._speech_session_id = f"spectator-{game_id}-{uuid4().hex}"
		self._client = None if self._broadcast_mode else LichessSpectator()
		self.session = SpectatorSession(game_id)
		self.cursor = SpectatorCursor(game_id)
		self.stream = (
			None
			if self._broadcast_mode
			else SpectatorStreamService(self._client, self.session, game_id)
		)
		self.analysis_source = SpectatorAnalysisPositionSource(self.cursor, account_guard)
		self.engine_controller = EngineAnalysisController(self.analysis_source, engine_service)
		self.engine_exploration = EngineExplorationService(engine_service)
		self._analysis_branch: AnalysisBranch | None = None
		self._analysis_square = self._focused_square
		self._analysis_move_origin: str | None = None
		self._view_snapshot_override: ViewSnapshot | None = None
		self._branch_analysis_search_id: str | None = None
		self._branch_analysis_auto = False
		self._analysis_mode_state = InteractionModeState(InteractionMode.VIEW)
		self._unsubscribe_cursor = self.cursor.subscribe_position_changes(self._on_view_position_changed)
		self._analysis_result: AnalysisResult | None = None
		self._pending_engine_action: str | None = None
		self._variation_navigator: VariationNavigator | None = None
		self._variation_from_branch = False
		self._pgn_text: str | None = None
		self._spectator_history: SpectatorHistory | None = None
		self._time_control: str | None = None
		self._last_snapshot: SpectatorSnapshot | None = None
		self._last_connection: SpectatorConnectionState | None = None
		self._save_revision = 0
		self._connection_revision = 0
		self._closing = False
		self._white_at_bottom = True
		self._focused_square = "e4"
		root = wx.BoxSizer(wx.VERTICAL)
		self.game_info = wx.StaticText(self, label=f"Official broadcast game {game_id}" if self._broadcast_mode else f"Lichess game {game_id}")
		self.game_info.SetName("Watched game and player information")
		root.Add(self.game_info, 0, wx.ALL | wx.EXPAND, 8)
		self.connection_info = wx.StaticText(
			self,
			label="Waiting for official broadcast PGN updates" if self._broadcast_mode else "Connecting to public spectator stream",
		)
		self.connection_info.SetName("Spectator connection state")
		root.Add(self.connection_info, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
		self.position_info = wx.StaticText(self, label="Waiting for the first spectator position")
		self.position_info.SetName("Currently viewed game position and live review state")
		root.Add(self.position_info, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
		columns = wx.BoxSizer(wx.HORIZONTAL)
		board_panel = wx.Panel(self)
		board_layout = wx.BoxSizer(wx.VERTICAL)
		feed_instruction = (
			"Official broadcast PGN updates are supplied by Lichess."
			if self._broadcast_mode
			else "The public Lichess spectator feed is delayed by three plies."
		)
		board_instructions = wx.StaticText(
			board_panel,
			label=(
				"Arrows: navigate. O: square. L: last move. C: last capture. M: legal moves. F: flip. "
			"Shift+A/D and Page Up/Down: previous/next move. Home: return to the latest available live position. "
			"End: return to the latest confirmed PGN position. "
			"T: clocks. Ctrl+F: FEN. Ctrl+O passes through. Z: toggle analysis. V/G: evaluation/best move. "
			"Alt+Shift+A/D: candidates or selected line. In Analyze, Shift+G applies only to the branch. "
			"I: commands. Escape: close. "
				+ feed_instruction
			),
		)
		board_instructions.Wrap(650)
		board_layout.Add(board_instructions, 0, wx.ALL | wx.EXPAND, 5)
		self.board_panel = wx.Panel(board_panel)
		self.board_grid = wx.GridSizer(rows=8, cols=8, vgap=1, hgap=1)
		self.square_buttons: dict[str, wx.Button] = {}
		self._square_accessibility: dict[str, _NamedAccessible] = {}
		self._display_board = BoardState()
		for coordinate in self._display_board.ordered_squares():
			button = wx.Button(self.board_panel, label=coordinate.upper(), style=wx.BU_EXACTFIT)
			name = square_accessible_name(self._display_board, coordinate)
			button.SetName(name)
			if hasattr(button, "SetAccessibleName"):
				button.SetAccessibleName(name)
			else:
				accessible = _NamedAccessible(button, name)
				button.SetAccessible(accessible)
				self._square_accessibility[coordinate] = accessible
			button.SetMinSize((60, 36))
			button.Bind(wx.EVT_BUTTON, lambda _event, square=coordinate: self._focus_square(square))
			self.square_buttons[coordinate] = button
			self.board_grid.Add(button, 1, wx.EXPAND)
		self.board_panel.SetSizer(self.board_grid)
		board_layout.Add(self.board_panel, 1, wx.ALL | wx.EXPAND, 5)
		self.command_input = wx.TextCtrl(board_panel, style=wx.TE_PROCESS_ENTER)
		self.command_input.SetName("Spectator command input")
		self.command_input.SetHint("Commands: view, analyze, line 1(4), lines 3(6), selectline 1, readline, prev, next, live")
		self.command_input.Bind(wx.EVT_TEXT_ENTER, self._on_command)
		board_layout.Add(self.command_input, 0, wx.ALL | wx.EXPAND, 5)
		board_panel.SetSizer(board_layout)
		columns.Add(board_panel, 3, wx.ALL | wx.EXPAND, 8)
		controls = wx.ScrolledWindow(self, style=wx.VSCROLL)
		controls.SetScrollRate(0, 12)
		control_layout = wx.BoxSizer(wx.VERTICAL)
		navigation = wx.StaticBoxSizer(wx.VERTICAL, controls, label="Game navigation")
		navigation_row = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, callback in (
			("First position", "Go to the first available game position", self._first_position),
			("Previous move", "Review the previous game move", self._previous_move),
			("Next move", "Review the next game move", self._next_move),
			("Latest history", "Go to the latest position in available history", self._latest_position),
			("Return to Live", "Follow the latest available spectator position", self._return_live),
		):
			button = wx.Button(navigation.GetStaticBox(), label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=callback: action())
			navigation_row.Add(button, 0, wx.RIGHT | wx.BOTTOM, 4)
		navigation.Add(navigation_row, 0, wx.ALL | wx.EXPAND, 5)
		control_layout.Add(navigation, 0, wx.ALL | wx.EXPAND, 5)
		self.status_info = wx.StaticText(controls, label="History export is loading")
		self.status_info.SetName("Spectator history availability")
		control_layout.Add(self.status_info, 0, wx.ALL | wx.EXPAND, 5)
		analysis = wx.StaticBoxSizer(wx.VERTICAL, controls, label="Engine analysis of viewed position")
		analysis_buttons = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, callback in (
			("Analyze current position", "Enable automatic analysis of the viewed position", self._start_analysis),
			("Stop analysis", "Disable automatic analysis of the viewed position", self._stop_analysis),
		):
			button = wx.Button(analysis.GetStaticBox(), label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=callback: action())
			analysis_buttons.Add(button, 0, wx.RIGHT | wx.BOTTOM, 4)
		self.engine_toggle_button = wx.Button(analysis.GetStaticBox(), label="Toggle local engine (Z)")
		self.engine_toggle_button.SetName("Toggle automatic local engine analysis")
		self.engine_toggle_button.Bind(wx.EVT_BUTTON, lambda _event: self._toggle_analysis())
		analysis_buttons.Add(self.engine_toggle_button, 0, wx.RIGHT | wx.BOTTOM, 4)
		analysis.Add(analysis_buttons, 0, wx.ALL, 5)
		self.analysis_status = wx.StaticText(analysis.GetStaticBox(), label="Engine analysis is not running")
		self.analysis_status.SetName("Spectator engine analysis status")
		analysis.Add(self.analysis_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 5)
		self.engine_results = wx.ListBox(analysis.GetStaticBox(), name="Spectator engine candidate moves")
		self.engine_results.SetName("Spectator engine candidate moves")
		self.engine_results.Bind(wx.EVT_LISTBOX, self._select_variation)
		analysis.Add(self.engine_results, 0, wx.ALL | wx.EXPAND, 5)
		pv_row = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, callback in (
			("Previous PV move", "Previous spectator analysis variation move", self._step_variation_backward),
			("Next PV move", "Next spectator analysis variation move", self._step_variation_forward),
			("Return to viewed position", "Leave the temporary engine variation board", self._leave_variation),
		):
			button = wx.Button(analysis.GetStaticBox(), label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=callback: action())
			pv_row.Add(button, 0, wx.RIGHT | wx.BOTTOM, 4)
		analysis.Add(pv_row, 0, wx.ALL | wx.EXPAND, 5)
		control_layout.Add(analysis, 0, wx.ALL | wx.EXPAND, 5)
		save_button = wx.Button(controls, label="Save available PGN…")
		save_button.SetName("Save the observed Lichess game as PGN when export is available")
		save_button.Bind(wx.EVT_BUTTON, self._save_pgn)
		control_layout.Add(save_button, 0, wx.ALL, 5)
		close_button = wx.Button(controls, label="Close viewer")
		close_button.SetName("Close spectator workspace without affecting the Lichess game")
		close_button.Bind(wx.EVT_BUTTON, lambda _event: self.Close())
		control_layout.Add(close_button, 0, wx.ALL, 5)
		controls.SetSizer(control_layout)
		controls.FitInside()
		columns.Add(controls, 2, wx.ALL | wx.EXPAND, 8)
		root.Add(columns, 1, wx.EXPAND)
		self.SetSizer(root)
		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)
		self._timer = wx.Timer(self)
		self.Bind(wx.EVT_TIMER, self._poll_stream, self._timer)
		if self.stream is not None:
			self.stream.start()
		self._speech.set_foreground_session(self._speech_session_id)
		self.analysis_modes = AnalysisModeCoordinator(
			self._speech_session_id,
			self._analysis_mode_state,
			get_source_position=self._mode_source_position,
			get_view_snapshot=self._capture_view_snapshot,
			restore_view=self._restore_view_snapshot,
			show_branch=self._show_analysis_branch,
			can_analyze=self._can_analyze_mode,
			can_play=lambda: False,
			announce=lambda message: self._announce(message, category=AnnouncementCategory.APPLICATION_STATE),
		)
		self._timer.Start(100)
		if self._broadcast_mode:
			self.session.mark_connecting()
			self.session.mark_connected()
			if broadcast_game is not None:
				self.apply_broadcast_game(broadcast_game)
		else:
			threading.Thread(target=self._load_export, name="ChessBeaconSpectatorExport", daemon=True).start()
		wx.CallAfter(self.square_buttons[self._focused_square].SetFocus)

	def _load_export(self) -> None:
		try:
			pgn = self._client.export_pgn(self.session.game_id)
			history = parse_spectator_history(pgn)
		except (LichessAPIError, OSError, ValueError) as error:
			wx.CallAfter(self._export_failed, str(error))
			return
		wx.CallAfter(self._export_loaded, pgn, history)

	def _export_failed(self, _message: str) -> None:
		if not self._closing:
			self.status_info.SetLabel("Full PGN history is unavailable. Only confirmed positions can be reviewed.")

	def _export_loaded(self, pgn: str, history: SpectatorHistory) -> None:
		if self._closing:
			return
		self._pgn_text = pgn
		self._spectator_history = history
		self._time_control = history.time_control
		self._reconcile_export_history()

	def apply_broadcast_game(self, game: BroadcastGame) -> None:
		if not self._broadcast_mode or self._closing or game.game_id != self.session.game_id:
			return
		if self._last_snapshot is not None and game.revision <= self._last_snapshot.revision:
			return
		snapshot = broadcast_game_snapshot(game)
		previous = self._last_snapshot
		followed_live = previous is None or self.cursor.view.following_live
		self.cursor.update_live(snapshot)
		history = SpectatorHistory(game.fens, game.uci_moves, None)
		self.cursor.load_history(history, expected_fen=game.fen)
		self._spectator_history = history
		self._pgn_text = game.pgn
		self._last_snapshot = snapshot
		self._render_position()
		self.game_info.SetLabel(f"{game.white} versus {game.black}, official broadcast game {game.game_id}")
		self.connection_info.SetLabel("Broadcast connection: connected")
		self.status_info.SetLabel("Validated live broadcast PGN history is available through the latest update.")
		if previous is None:
			self._announce(
				f"Official broadcast game loaded. {game.white} versus {game.black}. Latest available position: move "
				f"{snapshot.move_number}.",
				category=AnnouncementCategory.APPLICATION_STATE,
				event_id=f"broadcast-game-loaded:{game.game_id}",
				revision=game.revision,
			)
		elif followed_live and snapshot.turns > previous.turns and game.last_move_san:
			color = "White" if snapshot.turns % 2 else "Black"
			self._announce(
				f"{color} played {game.last_move_san}.",
				event_id=f"broadcast-move:{game.game_id}:{game.revision}",
				revision=game.revision,
			)

	def _reconcile_export_history(self) -> None:
		if self._spectator_history is None or self._last_snapshot is None or self.cursor.view.history_available:
			return
		if not self.cursor.load_history(self._spectator_history, expected_fen=self._last_snapshot.fen):
			self.status_info.SetLabel("PGN does not contain the latest confirmed position. History remains unavailable.")
			return
		self.status_info.SetLabel("Validated PGN history is available through the latest confirmed position.")
		self._render_position()

	def _poll_stream(self, _event: wx.TimerEvent) -> None:
		while self.stream is not None and (snapshot := self.stream.get_snapshot(timeout=0)) is not None:
			previous = self._last_snapshot
			followed_live = (
				(self._last_snapshot is None or self.cursor.view.following_live)
				and self._variation_navigator is None
			)
			self.cursor.update_live(snapshot)
			self._last_snapshot = snapshot
			self._reconcile_export_history()
			self._render_position()
			if previous is None:
				self._announce(
					f"Game loaded. {self._player_label(snapshot.white, 'White')} versus "
					f"{self._player_label(snapshot.black, 'Black')}. Latest available position: move "
					f"{snapshot.move_number}.",
					category=AnnouncementCategory.APPLICATION_STATE,
					event_id="spectator-game-loaded",
					revision=snapshot.revision,
				)
			elif followed_live and snapshot.turns > previous.turns and snapshot.last_move:
				color = "White" if snapshot.turns % 2 else "Black"
				move = self.cursor.last_move_record
				move_text = speak_san_move(move.san) if move is not None else snapshot.last_move
				self._announce(
					f"{color} played {move_text}.",
					event_id=f"spectator-move:{snapshot.game_id}:{snapshot.last_move}",
					revision=snapshot.revision,
				)
		connection = self.session.connection_state
		if connection is not self._last_connection:
			self._connection_revision += 1
			if connection is SpectatorConnectionState.RECONNECTING:
				self._announce(
					"Connection lost. Reconnecting.",
					category=AnnouncementCategory.APPLICATION_STATE,
					event_id="spectator-connection-transition",
					revision=self._connection_revision,
				)
			elif connection is SpectatorConnectionState.CONNECTED and self._last_connection is SpectatorConnectionState.RECONNECTING:
				self._announce(
					"Connected. Game position synchronized.",
					category=AnnouncementCategory.APPLICATION_STATE,
					event_id="spectator-connection-transition",
					revision=self._connection_revision,
				)
			elif connection is SpectatorConnectionState.ENDED:
				self._announce(
					"Game finished. The spectator stream has ended.",
					priority=AnnouncementPriority.CRITICAL,
					event_id="spectator-game-finished",
					revision=self._connection_revision,
				)
			elif connection is SpectatorConnectionState.FAILED:
				self._announce(
					"Could not reconnect. The last confirmed position is preserved.",
					category=AnnouncementCategory.APPLICATION_STATE,
					priority=AnnouncementPriority.CRITICAL,
					event_id="spectator-connection-transition",
					revision=self._connection_revision,
				)
			self._last_connection = connection
		self.connection_info.SetLabel(f"Spectator connection: {connection.value.replace('_', ' ')}")

	@staticmethod
	def _player_label(player, color: str) -> str:
		name = player.name or player.username or color
		return f"{color} {name}" + (f", rating {player.rating}" if player.rating is not None else "")

	def _render_position(self) -> None:
		try:
			view = self.cursor.view
		except RuntimeError:
			return
		if self._analysis_branch is not None and self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			self._display_board = BoardState(self._analysis_branch.board)
			board = self._display_board.board
			view_text = (
				f"Analyze branch, move {board.fullmove_number}, "
				f"{'white' if board.turn else 'black'} to move."
			)
		elif self._variation_navigator is not None:
			self._display_board = BoardState(self._variation_navigator.board)
			view_text = f"Temporary engine variation, ply {self._variation_navigator.current_ply}. "
		elif self._view_snapshot_override is not None:
			self._display_board = BoardState(self._view_snapshot_override.fen)
			view_text = "Restored viewed source position."
		elif self.analysis_source.position_id != self.cursor.position_id:
			self._display_board = BoardState(self.analysis_source.fen)
			board = self._display_board.board
			view_text = f"Engine analysis position, move {board.fullmove_number}, {'white' if board.turn else 'black'} to move."
		else:
			self._display_board = BoardState(view.fen)
			move = self.cursor.last_move_record
			if move is not None:
				move_number = self._position_move_number(view.fen)
				view_text = format_history_move(move_number, move)
			elif view.history_available:
				view_text = "Starting position."
			else:
				view_text = (
					f"Following latest available position, move {view.full_move_number}, {view.side_to_move} to move."
			)
		snapshot = self._last_snapshot
		if snapshot is not None:
			clock_text = self._clock_text(snapshot)
			self.game_info.SetLabel(
				f"{self._player_label(snapshot.white, 'White')} versus {self._player_label(snapshot.black, 'Black')}"
				f" | {self._time_control or snapshot.speed or 'Time control unavailable'}"
				f" | {snapshot.status or 'Status unavailable'}{clock_text}"
			)
		for square, button in self.square_buttons.items():
			name = square_accessible_name(self._display_board, square)
			button.SetName(name)
			if hasattr(button, "SetAccessibleName"):
				button.SetAccessibleName(name)
			elif square in self._square_accessibility:
				self._square_accessibility[square].name = name
		self.position_info.SetLabel(view_text)

	def _mode_source_position(self) -> tuple[str, str]:
		if self._variation_navigator is not None and self._variation_root_fen and self._variation_root_position_id:
			return self._variation_root_fen, self._variation_root_position_id
		if self._view_snapshot_override is not None:
			return self._view_snapshot_override.fen, self._view_snapshot_override.position_id
		view = self.cursor.view
		return view.fen, view.position_id

	def _capture_view_snapshot(self) -> ViewSnapshot:
		fen, position_id = self._mode_source_position()
		return ViewSnapshot(
			self._speech_session_id, position_id, fen, self._focused_square, self._white_at_bottom,
		)

	def _restore_view_snapshot(self, snapshot: ViewSnapshot) -> None:
		self._analysis_branch = None
		self._variation_navigator = None
		self._variation_root_fen = None
		self._variation_root_position_id = None
		self._focused_square = snapshot.selected_square
		self._white_at_bottom = snapshot.white_at_bottom
		self._view_snapshot_override = snapshot
		self.analysis_source.set_analysis_position(None, None)
		self._render_position()

	def _show_analysis_branch(self, branch: AnalysisBranch) -> None:
		self._analysis_branch = branch
		self._analysis_square = self._focused_square
		self._variation_navigator = None
		self._render_position()

	def _can_analyze_mode(self) -> bool:
		try:
			self.analysis_source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
			return True
		except PolicyError:
			return False

	@staticmethod
	def _clock_text(snapshot: SpectatorSnapshot) -> str:
		if snapshot.white_centiseconds is None or snapshot.black_centiseconds is None:
			return ""
		return (
			f" | White {WatchGameDialog._format_clock(snapshot.white_centiseconds)}"
			f" | Black {WatchGameDialog._format_clock(snapshot.black_centiseconds)}"
		)

	@staticmethod
	def _format_clock(centiseconds: int) -> str:
		seconds = centiseconds // 100
		minutes, seconds = divmod(seconds, 60)
		return f"{minutes}:{seconds:02d}"

	def _on_view_position_changed(self) -> None:
		if self._closing or not hasattr(self, "engine_results"):
			return
		self._analysis_result = None
		if self._analysis_mode_state.mode is not InteractionMode.ANALYZE:
			self._view_snapshot_override = None
		self._pending_engine_action = None
		self._variation_navigator = None
		self._variation_from_branch = False
		self._variation_root_fen = None
		self._variation_root_position_id = None
		self.engine_results.Clear()
		self.analysis_status.SetLabel(
			"Analyzing the new position" if self.engine_controller.auto_analysis_enabled
			else "Position changed. Start analysis to inspect this position."
		)
		self._render_position()

	def _on_square_button(self, coordinate: str) -> None:
		self._focus_square(coordinate)
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			if self._variation_navigator is not None:
				self._announce("Engine variations are read only. Return to the branch position before making a move.")
				return
			if not self._guard_analysis_mode():
				return
			self._activate_analysis_square()
			return
		self._announce(
			format_square(self._display_board, coordinate),
			category=AnnouncementCategory.USER_REQUESTED,
			priority=AnnouncementPriority.USER_REQUESTED,
		)

	def _activate_analysis_square(self) -> None:
		if self._variation_navigator is not None:
			self._announce("Engine variations are read only. Return to the branch position before making a move.")
			return
		if not self._guard_analysis_mode():
			return
		branch = self._analysis_branch
		if branch is None:
			return
		board = branch.board
		coordinate = self._analysis_square
		if self._analysis_move_origin is None:
			piece = board.piece_at(chess.parse_square(coordinate))
			if piece is None or piece.color != board.turn:
				self._announce(f"No legal moves from {coordinate}.")
				return
			self._analysis_move_origin = coordinate
			self._announce(f"Selected {piece.symbol()} on {coordinate}. Choose a destination.")
			return
		origin = self._analysis_move_origin
		moves = [move for move in board.legal_moves if move.from_square == chess.parse_square(origin)
			and move.to_square == chess.parse_square(coordinate)]
		if not moves:
			self._announce(f"Illegal move from {origin} to {coordinate}.")
			return
		move = moves[0]
		if len(moves) > 1:
			choices = [("Queen", "q"), ("Rook", "r"), ("Bishop", "b"), ("Knight", "n")]
			dialog = wx.SingleChoiceDialog(self, "Promote pawn to:", "Pawn promotion", [label for label, _ in choices])
			try:
				if dialog.ShowModal() != wx.ID_OK:
					return
				piece_type = chess.Piece.from_symbol(choices[dialog.GetSelection()][1]).piece_type
				move = next(candidate for candidate in moves if candidate.promotion == piece_type)
			finally:
				dialog.Destroy()
		san = board.san(move)
		try:
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			branch.push_notation(move.uci(), source="user")
			self.analysis_modes.clear_exploration_lines()
		except ValueError as error:
			self._announce(str(error))
			return
		self._analysis_move_origin = None
		self._analysis_square = move.uci()[2:4]
		self._focused_square = self._analysis_square
		self._render_position()
		self._branch_position_changed()
		self._announce(san, category=AnnouncementCategory.USER_REQUESTED)

	def _focus_square(self, coordinate: str) -> None:
		self._focused_square = coordinate
		if self._analysis_branch is not None and self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			self._analysis_square = coordinate
		self.square_buttons[coordinate].SetFocus()

	def _on_key(self, event: wx.KeyEvent) -> None:
		if self.FindFocus() is self.command_input:
			if event.GetKeyCode() == wx.WXK_ESCAPE:
				self.command_input.SetValue("")
				self._focus_square(self._focused_square)
			else:
				event.Skip()
			return
		if isinstance(self.FindFocus(), wx.TextCtrl):
			event.Skip()
			return
		if event.GetKeyCode() == wx.WXK_ESCAPE:
			self.Close()
			return
		board_focused = self.FindFocus() in self.square_buttons.values()
		engine_controls_focused = self.FindFocus() in {
			getattr(self, "engine_toggle_button", None),
			getattr(self, "engine_results", None),
			getattr(self, "analysis_status", None),
		}
		action = map_board_gesture(
			ChessDialog._gesture_from_event(event),
			board_focused=board_focused,
			command_focused=False,
			spectator_mode=True,
			engine_controls_focused=engine_controls_focused,
		)
		if action is None:
			event.Skip()
			return
		if action.name == "escape":
			self.Close()
		elif action.name == "move_focus":
			deltas = {"up": (0, 1), "down": (0, -1), "left": (-1, 0), "right": (1, 0)}
			file_delta, rank_delta = deltas[action.argument]
			if not self._white_at_bottom:
				file_delta, rank_delta = -file_delta, -rank_delta
			previous_square = self._focused_square
			file_index = min(7, max(0, ord(self._focused_square[0]) - 97 + file_delta))
			rank_index = min(7, max(0, int(self._focused_square[1]) - 1 + rank_delta))
			target = f"{chr(97 + file_index)}{rank_index + 1}"
			self._focus_square(target)
			if target == previous_square:
				self._announce(f"Board edge. {square_accessible_name(self._display_board, target)}")
		elif action.name == "command_input":
			self.command_input.SetFocus()
			self.command_input.SetSelection(-1, -1)
		elif action.name == "activate":
			self._on_square_button(self._focused_square)
		elif action.name == "announce_square":
			self._announce(
				format_square(self._display_board, self._focused_square),
				category=AnnouncementCategory.USER_REQUESTED,
				priority=AnnouncementPriority.USER_REQUESTED,
			)
		elif action.name == "announce_last_move":
			self._announce_last_move()
		elif action.name == "announce_capture":
			self._announce_capture()
		elif action.name in {"announce_legal_moves", "announce_legal_captures"}:
			self._announce_legal_moves(captures_only=action.name == "announce_legal_captures")
		elif action.name == "flip":
			self._flip_board()
		elif action.name == "announce_fen":
			self._announce(f"FEN: {self._display_board.fen}")
		elif action.name == "announce_clock":
			self._announce_clock()
		elif action.name in {"previous_move", "previous_pgn"}:
			self._previous_move()
		elif action.name in {"next_move", "next_pgn"}:
			self._next_move()
		elif action.name in {
			"analysis_eval", "analysis_best", "analysis_play_best", "analysis_prev_line", "analysis_next_line",
			"return_live", "latest_position", "toggle_engine_analysis",
		}:
			self._execute_semantic_action(action.name)
		elif action.name == "cycle_piece":
			self._cycle_piece(action.argument, reverse=False)
		elif action.name == "cycle_piece_reverse":
			self._cycle_piece(action.argument, reverse=True)
		elif action.name == "navigate_rank":
			previous = self._focused_square
			target = self._focused_square[0] + action.argument
			self._focus_square(target)
			if target == previous:
				self._announce(format_square(self._display_board, target))
		elif action.name == "navigate_file":
			previous = self._focused_square
			target = action.argument + self._focused_square[1]
			self._focus_square(target)
			if target == previous:
				self._announce(format_square(self._display_board, target))

	def _on_command(self, _event: wx.CommandEvent) -> None:
		result = execute_board_command(self.command_input.GetValue(), self._execute_command)
		if result.error:
			self._announce(result.error)
		if result.succeeded:
			self.command_input.SetValue("")

	def _execute_command(self, command: BoardCommand) -> None:
		if command.name in {
			"previous_move", "next_move", "return_live", "analysis_stop", "analysis_eval", "analysis_best",
			"analysis_prev_line", "analysis_next_line", "mode_view", "mode_analyze", "mode_play",
			"analysis_line", "analysis_lines", "analysis_nextline", "analysis_select_line",
			"analysis_read_line", "analysis_branch", "analysis_parent", "analysis_root", "analysis_back",
			"analysis_undo", "analysis_redo",
		}:
			self._execute_semantic_action(command.name, command.argument)
			return True
		elif command.name == "help":
			self._announce("Commands: view, analyze, line, lines, nextline, selectline, readline, branch, parent, root, back, undo, redo, prev, next, live, eval, best, or stop.")
			return True
		elif command.name == "move":
			if self._analysis_mode_state.mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
				if not self._guard_analysis_mode():
					return False
				if self._variation_navigator is not None:
					self._announce("Engine variations are read only. Return to the branch position before making a move.")
					return False
				self.engine_exploration.cancel()
				self._stop_branch_analysis()
				self._analysis_branch.push_notation(command.argument, source="user")
				self.analysis_modes.clear_exploration_lines()
				self._analysis_move_origin = None
				self._analysis_square = self._focused_square
				self._render_position()
				self._branch_position_changed()
				self._announce(self._analysis_branch.current_node.san, category=AnnouncementCategory.USER_REQUESTED)
				return True
			raise ValueError("Moves cannot be submitted from Watch Game. Switch to Analyze mode for hypothetical moves.")
		else:
			raise ValueError("That command is unavailable in the read-only spectator workspace.")
		return False

	def _execute_semantic_action(self, name: str, argument: str | None = None) -> None:
		if name in ("mode_view", "mode_analyze", "mode_play"):
			mode = {"mode_view": InteractionMode.VIEW, "mode_analyze": InteractionMode.ANALYZE,
				"mode_play": InteractionMode.PLAY}[name]
			try:
				if mode is not InteractionMode.ANALYZE:
					self._branch_analysis_auto = False
				self.engine_controller.stop_analysis()
				if mode is not InteractionMode.ANALYZE:
					self.engine_exploration.cancel()
					self._stop_branch_analysis()
				self.analysis_modes.set_mode(mode)
			except (PolicyError, RuntimeError) as error:
				self._announce(str(error))
		elif name in ("analysis_line", "analysis_nextline", "analysis_lines"):
			self._start_branch_exploration(name, argument)
		elif name == "analysis_select_line":
			try:
				line = self.analysis_modes.select_line(int(argument))
				self._focused_square = self._analysis_square
				self._render_position()
				self._branch_position_changed()
				self._announce_line_summary(line)
			except ValueError as error:
				self._announce(str(error))
		elif name == "analysis_read_line":
			line = self.analysis_modes.selected_line
			self._announce("No engine line is selected." if line is None else " ".join(line.san_moves))
		elif name == "analysis_branch":
			branch = self.analysis_modes.active_branch
			if branch is None or not branch.current_node.child_ids:
				self._announce("No saved branches at this position.")
			elif argument is not None:
				self._navigate_analysis_branch(name, argument)
			else:
				choices = [child.san for child in branch.current_children]
				self._announce("Branch choices: " + ", ".join(choices))
		elif name in ("analysis_parent", "analysis_root", "analysis_undo", "analysis_redo"):
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self._navigate_analysis_branch(name, argument)
		elif name == "analysis_back":
			self._branch_analysis_auto = False
			self.engine_exploration.cancel()
			self.analysis_modes.set_mode(InteractionMode.VIEW)
			self._render_position()
		elif name == "previous_move":
			self._previous_move()
		elif name == "next_move":
			self._next_move()
		elif name == "return_live":
			self._return_live()
		elif name == "latest_position":
			self._latest_position()
		elif name == "analysis_stop":
			was_auto_running = self._branch_analysis_auto
			self._branch_analysis_auto = False
			exploration_stopped = self.engine_exploration.cancel()
			if self._analysis_mode_state.mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
				was_running = was_auto_running or exploration_stopped or self._branch_analysis_search_id is not None
				was_running = self.engine_controller.stop_analysis() or was_running
				self._stop_branch_analysis()
				self._announce(
					"Stopped analysis of the current branch."
					if was_running
					else "No analysis is running for the current branch."
				)
				return
			self._stop_branch_analysis()
			self._stop_analysis()
		elif name == "analysis_eval":
			if self._analysis_branch is not None and self._analysis_mode_state.mode is InteractionMode.ANALYZE:
				self._analyze_branch_position("evaluation")
			else:
				self._announce_evaluation()
		elif name == "analysis_best":
			if self._analysis_branch is not None and self._analysis_mode_state.mode is InteractionMode.ANALYZE:
				self._analyze_branch_position("best", int(argument) if argument else 1)
			else:
				self._announce_best_move(int(argument) if argument else 1)
		elif name == "analysis_play_best":
			if self._analysis_mode_state.mode is InteractionMode.ANALYZE:
				self._analyze_branch_position("play_best")
			else:
				self._announce("Watched game positions are read only. Switch to Analyze to apply a hypothetical engine move.")
		elif name == "toggle_engine_analysis":
			self._toggle_analysis()
		elif name == "analysis_prev_line":
			self._cycle_variation(forward=False)
		elif name == "analysis_next_line":
			self._cycle_variation(forward=True)

	def _start_branch_exploration(self, name: str, argument: str | None) -> None:
		try:
			if self._analysis_mode_state.mode is not InteractionMode.ANALYZE:
				self.analysis_modes.set_mode(InteractionMode.ANALYZE)
			if not self._guard_analysis_mode():
				return
			branch = self.analysis_modes.active_branch
			if branch is None:
				raise ValueError("Analysis branch is unavailable")
			path_text, length_text = (argument or "").split("|", 1)
			plies = int(length_text)
			self.analysis_modes.clear_exploration_lines()
			self.engine_controller.stop_analysis()
			is_current = lambda position_id: (
				self.analysis_modes.active_branch is branch and branch.position_id == position_id
				and self._analysis_mode_state.mode is InteractionMode.ANALYZE and self._can_analyze_mode()
			)
			callback = lambda result: wx.CallAfter(self._apply_exploration_result, branch, result)
			if name == "analysis_lines":
				count = int(path_text)
				request_speech = format_exploration_request((), plies, line_count=count)
				self.engine_exploration.explore_lines(
					branch.current_fen, branch.position_id, count, plies, self._engine_options(),
					authorize=self._can_analyze_mode, is_current=is_current, callback=callback,
				)
			else:
				rank_path = tuple(int(rank) for rank in path_text.split(">"))
				request_speech = format_exploration_request(rank_path, plies)
				self.engine_exploration.explore_line(
					branch.current_fen, branch.position_id, rank_path,
					plies, self._engine_options(), authorize=self._can_analyze_mode,
					is_current=is_current, callback=callback,
				)
			self._announce(request_speech, category=AnnouncementCategory.APPLICATION_STATE)
		except (PolicyError, ValueError, RuntimeError) as error:
			self._announce(str(error))

	def _analyze_branch_position(self, action: str, rank: int = 1) -> None:
		branch = self._analysis_branch
		if branch is None:
			self._announce("Analysis is not allowed for this source position.")
			return
		if not self._guard_analysis_mode():
			return
		self.engine_exploration.cancel()
		self.engine_controller.stop_analysis()
		self._stop_branch_analysis()
		position_id = branch.position_id
		try:
			self._branch_analysis_search_id = self._engine_service.start_analysis(
				branch.current_fen, self._engine_options, position_id=position_id,
				callback=lambda result: wx.CallAfter(
					self._apply_branch_analysis, branch, position_id, action, rank, result
				),
			)
		except (PolicyError, ValueError, RuntimeError) as error:
			self._announce(str(error))

	def _stop_branch_analysis(self) -> None:
		search_id = self._branch_analysis_search_id
		self._branch_analysis_search_id = None
		if search_id is not None:
			self._engine_service.stop_analysis(search_id)

	def _apply_branch_analysis(self, branch, position_id, action, rank, result: AnalysisResult) -> None:
		if self._branch_analysis_search_id == result.search_id:
			self._branch_analysis_search_id = None
		if (
			self._analysis_branch is not branch or branch.position_id != position_id
			or self._analysis_mode_state.mode is not InteractionMode.ANALYZE
		):
			return
		if not self._guard_analysis_mode():
			return
		if result.status is AnalysisStatus.CANCELLED:
			return
		if result.status is not AnalysisStatus.COMPLETE:
			self._announce(format_engine_error(result.error.code) if result.error else "Engine analysis failed.")
			return
		branch.associate_engine_result(result)
		self._analysis_result = result
		self.engine_results.Set([format_variation(variation, "standard") for variation in result.variations])
		if result.variations:
			self.engine_results.SetSelection(0)
		if action == "play_best":
			if not result.variations or not result.variations[0].uci_moves:
				self._announce("No best move is available from the current analysis.")
				return
			move = branch.push_notation(result.variations[0].uci_moves[0], source="engine")
			self.analysis_modes.clear_exploration_lines()
			self._analysis_move_origin = None
			self._analysis_square = move.uci[2:4]
			self._focused_square = self._analysis_square
			self._render_position()
			self._branch_position_changed()
			self._announce(f"Applied {move.san} to the analysis branch.")
			return
		if action == "evaluation":
			self._announce(format_evaluation(result.variations[0]) if result.variations else "Evaluation unavailable.")
		else:
			variation = variation_by_rank(result.variations, rank)
			self._announce(format_variation(variation) if variation else f"Engine candidate {rank} is unavailable.")

	def _apply_exploration_result(self, branch: AnalysisBranch, result: ExplorationResult) -> None:
		if (
			self._closing or self.analysis_modes.active_branch is not branch
			or branch.position_id != result.source_position_id
			or self._analysis_mode_state.mode is not InteractionMode.ANALYZE or not self._can_analyze_mode()
		):
			return
		if result.error:
			self._announce(format_exploration_summary(result))
			return
		self.analysis_modes.set_exploration_lines(result)
		self._announce(format_exploration_summary(result))

	def _announce_line_summary(self, line) -> None:
		self._announce(format_exploration_line(line))

	def _guard_analysis_mode(self) -> bool:
		try:
			self.analysis_modes.require_analyze()
		except PolicyError as error:
			self._branch_analysis_auto = False
			self.engine_controller.stop_analysis()
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self._render_position()
			self._announce(str(error))
			return False
		return True

	def _branch_position_changed(self) -> None:
		branch = self.analysis_modes.active_branch
		result = branch.current_node.evaluation if branch is not None else None
		self._analysis_result = result
		if result is None:
			self.engine_results.Clear()
		else:
			self.engine_results.Set([format_variation(variation, "standard") for variation in result.variations])
			if result.variations:
				self.engine_results.SetSelection(0)
		if (
			self._branch_analysis_auto
			and self._analysis_mode_state.mode is InteractionMode.ANALYZE
			and self._can_analyze_mode()
		):
			self._analyze_branch_position("evaluation")

	def _navigate_analysis_branch(self, action: str, argument: str | None = None) -> None:
		if not self._guard_analysis_mode():
			return
		branch = self.analysis_modes.active_branch
		if branch is None:
			self._announce("Enter Analyze mode first.")
			return
		try:
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self._leave_variation()
			if action == "analysis_branch" or action == "analysis_redo" and argument:
				children = branch.current_children
				index = int(argument or "1") - 1
				if not 0 <= index < len(children):
					raise ValueError("That branch choice is unavailable")
				node = branch.select_node(children[index].node_id)
			else:
				node = {"analysis_parent": branch.parent, "analysis_root": branch.root,
					"analysis_undo": branch.undo, "analysis_redo": branch.redo}[action]()
		except ValueError as error:
			self._announce(str(error))
			return
		if node is None:
			self._announce("No branch move is available in that direction.")
			return
		self.analysis_modes.clear_exploration_lines()
		self._analysis_square = node.uci[2:4] if node.uci else self._focused_square
		self._focused_square = self._analysis_square
		self._render_position()
		self._branch_position_changed()
		self._announce(node.san or "Analysis branch root.")

	def _announce(
		self,
		message: str,
		*,
		category: AnnouncementCategory = AnnouncementCategory.GAME_EVENT,
		priority: AnnouncementPriority = AnnouncementPriority.NORMAL,
		event_id: str | None = None,
		revision: int | str | None = None,
	) -> None:
		self._speech.announce(
			SpeechEvent(
				text=message,
				category=category,
				priority=priority,
				source="spectator-workspace",
				session_id=self._speech_session_id,
				revision=revision,
				event_id=event_id,
			),
			lambda message: _deliver_speech_message(message, priority),
		)

	def _previous_move(self) -> None:
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			self._branch_analysis_auto = False
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self.analysis_modes.set_mode(InteractionMode.VIEW)
		self._view_snapshot_override = None
		if not self.cursor.previous_move():
			self._announce("Earlier game history is unavailable.")
			return
		self._leave_variation()
		self._render_position()
		self._announce_view()

	def _next_move(self) -> None:
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			self._branch_analysis_auto = False
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self.analysis_modes.set_mode(InteractionMode.VIEW)
		self._view_snapshot_override = None
		if not self.cursor.next_move():
			self._announce("No later position is available in the exported game history.")
			return
		self._leave_variation()
		self._render_position()
		self._announce_view()

	def _first_position(self) -> None:
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			self._branch_analysis_auto = False
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self.analysis_modes.set_mode(InteractionMode.VIEW)
		self._view_snapshot_override = None
		if self.cursor.first_position():
			self._leave_variation()
			self._render_position()
			self._announce_view()
		else:
			self._announce("Full move history is unavailable.")

	def _latest_position(self) -> None:
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			self._branch_analysis_auto = False
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self.analysis_modes.set_mode(InteractionMode.VIEW)
		self._view_snapshot_override = None
		if self.cursor.latest_position():
			self._leave_variation()
			self._render_position()
			self._announce_view()
		else:
			self._announce("Full move history is unavailable.")

	def _return_live(self) -> None:
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			self._branch_analysis_auto = False
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self.analysis_modes.set_mode(InteractionMode.VIEW)
		self._view_snapshot_override = None
		was_reviewing = not self.cursor.view.following_live
		if self.cursor.return_to_live():
			self._leave_variation()
			self._render_position()
			self._announce("Returned to live position." if was_reviewing else "Following the latest available position.")

	def _announce_view(self) -> None:
		view = self.cursor.view
		move = self.cursor.last_move_record
		if move is not None:
			self._announce(format_history_move(self._position_move_number(view.fen), move))
		elif view.history_available:
			self._announce("Starting position.")
		elif view.following_live:
			self._announce(f"Latest available position: move {view.full_move_number}, {view.side_to_move} to move.")
		else:
			self._announce("Move details are unavailable for this position.")

	@staticmethod
	def _position_move_number(fen: str) -> int:
		board = BoardState(fen).board
		return board.fullmove_number - (1 if board.turn == chess.WHITE else 0)

	def _announce_last_move(self) -> None:
		move = self.cursor.last_move_record
		if move is not None:
			self._announce(format_move_announcement(move, self._display_board))
		elif self.cursor.view.following_live and self._last_snapshot and self._last_snapshot.last_move:
			self._announce(format_coordinate_move(self._last_snapshot.last_move))
		else:
			self._announce("Last move details are unavailable for this position.")

	def _announce_capture(self) -> None:
		move = self.cursor.last_move_record
		if move is not None and move.captured_piece:
			self._announce(f"Captured {move.captured_piece}.")
		elif move is not None:
			self._announce("No piece was captured on the last move.")
		elif self.cursor.view.following_live and self._last_snapshot is not None:
			if self._last_snapshot.last_move_capture is True:
				self._announce("A piece was captured on the last move.")
			elif self._last_snapshot.last_move_capture is False:
				self._announce("No piece was captured on the last move.")
			else:
				self._announce("Capture details are unavailable for the last move.")
		else:
			self._announce("Capture details are unavailable for the last move.")

	def _announce_legal_moves(self, *, captures_only: bool) -> None:
		moves = legal_variation_moves(self._display_board.board, self._focused_square, captures_only=captures_only)
		if moves:
			label = "Legal captures" if captures_only else "Legal moves"
			self._announce(f"{label} from {self._focused_square}: " + ", ".join(moves))
		else:
			self._announce("No legal captures." if captures_only else "No legal moves from this square.")

	def _flip_board(self) -> None:
		self._white_at_bottom = not self._white_at_bottom
		self.board_grid.Clear(False)
		for square in self._display_board.ordered_squares(self._white_at_bottom):
			self.board_grid.Add(self.square_buttons[square], 1, wx.EXPAND)
		self.board_grid.Layout()
		self._focus_square(self._focused_square)
		self._announce("Board flipped. White at bottom." if self._white_at_bottom else "Board flipped. Black at bottom.")

	def _announce_clock(self) -> None:
		snapshot = self._last_snapshot
		if snapshot is None or snapshot.white_centiseconds is None or snapshot.black_centiseconds is None:
			self._announce("Clock information is unavailable for this position.")
			return
		self._announce(
			f"White {self._format_clock(snapshot.white_centiseconds)}. "
			f"Black {self._format_clock(snapshot.black_centiseconds)}."
		)

	def _cycle_piece(self, symbol: str, *, reverse: bool) -> None:
		board = self._display_board.board
		files = "abcdefgh" if self._white_at_bottom else "hgfedcba"
		ranks = "87654321" if self._white_at_bottom else "12345678"
		squares = [file + rank for rank in ranks for file in files]
		start = squares.index(self._focused_square)
		step = -1 if reverse else 1
		for offset in range(1, 65):
			square = squares[(start + step * offset) % 64]
			piece = board.piece_at(chess.parse_square(square))
			if piece is not None and piece.symbol().lower() == symbol:
				self._focus_square(square)
				self._announce(
					square_accessible_name(self._display_board, square),
					category=AnnouncementCategory.USER_REQUESTED,
					priority=AnnouncementPriority.USER_REQUESTED,
				)
				return
		self._announce(f"No {symbol} piece is on the board.")

	def _start_analysis(self, _event: wx.CommandEvent | None = None) -> None:
		try:
			self._analysis_result = None
			self._pending_engine_action = None
			self.engine_results.Clear()
			self._leave_variation()
			self.analysis_status.SetLabel("Automatic analysis enabled")
			position_board = chess.Board(self.analysis_source.fen)
			self.engine_controller.enable_auto_analysis(
				self._engine_options,
				callback=lambda result: wx.CallAfter(self._on_engine_result, result),
			)
			self._announce(
				f"Analyzing viewed position, move {position_board.fullmove_number}."
			)
		except PolicyError:
			self._announce("Engine analysis is disabled while your account has an active competitive game.")
		except (OSError, RuntimeError, ValueError):
			log.exception("Could not start spectator engine analysis")
			self._announce("Unable to start engine analysis. Check the engine path and settings.")

	def _toggle_analysis(self) -> None:
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			if self._branch_analysis_auto:
				self._branch_analysis_auto = False
				self._stop_branch_analysis()
				self._announce("Stopped analysis of the current branch position.")
			else:
				if not self._guard_analysis_mode():
					return
				self._branch_analysis_auto = True
				self._analyze_branch_position("evaluation")
				if self._branch_analysis_search_id is None:
					self._branch_analysis_auto = False
					return
				self._announce("Automatic analysis enabled for the current analysis branch.")
			return
		if self.engine_controller.auto_analysis_enabled:
			self._stop_analysis()
		else:
			self._start_analysis()

	def _stop_analysis(self, _event: wx.CommandEvent | None = None) -> None:
		stopped = self.engine_controller.stop_analysis()
		self._pending_engine_action = None
		self.analysis_status.SetLabel("Stopping analysis" if stopped else "No analysis is running")
		self._announce("Stopping engine analysis." if stopped else "No engine analysis is running.")

	def _current_result(self, *, pending_action: str | None = None) -> AnalysisResult | None:
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
			if not self._guard_analysis_mode():
				return None
			result = self._analysis_branch.current_node.evaluation
			if result is None or result.status is not AnalysisStatus.COMPLETE:
				self._announce("No current engine analysis is available for this analysis branch.")
				return None
			return result
		result = self._analysis_result
		if result is None or result.status is not AnalysisStatus.COMPLETE or not self.engine_controller.is_result_current(result):
			if pending_action and self.engine_controller.auto_analysis_enabled:
				self._pending_engine_action = pending_action
				self._announce("Engine analysis is running. Your request will be announced when it finishes.")
			else:
				self._announce("No current engine analysis is available for this viewed position.")
			return None
		return result

	def _announce_evaluation(self) -> None:
		result = self._current_result(pending_action="evaluation")
		if result and result.variations:
			self._announce(
				f"Viewed position evaluation: {format_evaluation(result.variations[0])}",
				category=AnnouncementCategory.USER_REQUESTED,
				priority=AnnouncementPriority.USER_REQUESTED,
			)

	def _announce_best_move(self, rank: int = 1) -> None:
		result = self._current_result(pending_action=f"best_move:{rank}")
		if result and result.variations:
			variation = variation_by_rank(result.variations, rank)
			if variation is None:
				self._announce(
					f"Only {len(result.variations)} candidate moves are available for this position; best {rank} is unavailable."
				)
				return
			if not variation.san_moves:
				self._announce(f"Candidate move {rank} is unavailable.")
				return
			self._announce(
				f"Best move {rank}: {speak_san_move(variation.san_moves[0])}. {format_evaluation(variation)}",
				category=AnnouncementCategory.USER_REQUESTED,
				priority=AnnouncementPriority.USER_REQUESTED,
			)

	def _on_engine_result(self, result: AnalysisResult) -> None:
		if self._closing or not self.engine_controller.is_result_current(result):
			return
		self.analysis_status.SetLabel(result.status.value.replace("_", " ").capitalize())
		if result.status is AnalysisStatus.ERROR:
			self._pending_engine_action = None
			self._announce(format_engine_error(result.error.code) if result.error else "Engine analysis failed.")
		elif result.status is AnalysisStatus.CANCELLED:
			self._pending_engine_action = None
			self._announce("Engine analysis cancelled.")
		elif result.variations:
			self._analysis_result = result
			self.engine_results.Set([format_variation(line) for line in result.variations])
			pending_action = self._pending_engine_action
			self._pending_engine_action = None
			if pending_action == "evaluation":
				self._announce_evaluation()
				return
			if pending_action and pending_action.startswith("best_move:"):
				self._announce_best_move(int(pending_action.split(":", 1)[1]))
				return
			self._announce(f"Spectator-position analysis complete. {format_variation(result.variations[0])}")
		else:
			self._announce("Engine analysis returned no candidate lines.")

	def _select_variation(self, _event: wx.CommandEvent) -> None:
		result = self._current_result()
		selection = self.engine_results.GetSelection()
		if result is None or selection == wx.NOT_FOUND:
			return
		branch_result = (
			self._analysis_mode_state.mode is InteractionMode.ANALYZE
			and self._analysis_branch is not None
			and result is self._analysis_branch.current_node.evaluation
		)
		self._variation_navigator = VariationNavigator(result.fen, result.variations, result.position_id)
		self._variation_navigator.select_variation(result.variations[selection].rank)
		self._variation_root_fen = result.fen
		self._variation_root_position_id = result.position_id
		self._variation_from_branch = branch_result
		if not branch_result:
			self._sync_variation_analysis_position()
		self._render_position()
		self._announce(format_variation(result.variations[selection], "detailed"))

	def _step_variation_forward(self) -> None:
		if self._variation_navigator is None:
			self._announce("Select an engine candidate first.")
			return
		move = self._variation_navigator.move_forward()
		if move is None:
			self._announce("End of this principal variation.")
		else:
			self._sync_variation_analysis_position(clear_results=True)
			self._render_position()
			self._announce(f"Exploratory engine move: {speak_san_move(move)}.")

	def _step_variation_backward(self) -> None:
		if self._variation_navigator is None:
			self._announce("Select an engine candidate first.")
			return
		move = self._variation_navigator.move_backward()
		if move is None:
			self._announce("At the start of this principal variation.")
		else:
			self._sync_variation_analysis_position(clear_results=True)
			self._render_position()
			self._announce(f"Back one exploratory move: {speak_san_move(move)}.")

	def _sync_variation_analysis_position(self, *, clear_results: bool = False) -> None:
		navigator = self._variation_navigator
		if (
			navigator is None or self._variation_from_branch
			or self._variation_root_fen is None or self._variation_root_position_id is None
		):
			return
		if navigator.current_ply == 0:
			self.analysis_source.set_analysis_position(
				self._variation_root_fen, self._variation_root_position_id
			)
		else:
			fen = navigator.board.fen()
			position_id = (
				f"{self._variation_root_position_id}:pv:{navigator.selected_variation.rank}:"
				f"{navigator.current_ply}:{fen}"
			)
			self.analysis_source.set_analysis_position(fen, position_id)
		if clear_results:
			self._analysis_result = None
			self.engine_results.Clear()
			self.analysis_status.SetLabel("Variation position changed. Analyze this position to inspect it.")

	def _leave_variation(self) -> None:
		if self._variation_navigator is not None:
			variation_from_branch = self._variation_from_branch
			self._variation_navigator = None
			if variation_from_branch:
				self._variation_from_branch = False
			elif self._variation_root_position_id == self.cursor.position_id:
				self.analysis_source.set_analysis_position(None, None)
			elif self._variation_root_fen is not None and self._variation_root_position_id is not None:
				self.analysis_source.set_analysis_position(
					self._variation_root_fen, self._variation_root_position_id
				)
			self._variation_root_fen = None
			self._variation_root_position_id = None
			self._render_position()

	def _cycle_variation(self, *, forward: bool) -> None:
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE and not self._guard_analysis_mode():
			return
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE and self.analysis_modes.selected_line is not None:
			branch = self.analysis_modes.active_branch
			if branch is None:
				self._announce("Analysis branch is unavailable.")
				return
			move = (
				self.analysis_modes.next_line_move()
				if forward else self.analysis_modes.previous_line_move()
			)
			if move is None:
				self._announce("End of this engine line." if forward else "At the start of this engine line.")
				return
			self._analysis_square = branch.current_node.uci[2:4]
			self._focused_square = self._analysis_square
			self._render_position()
			self._branch_position_changed()
			self._announce(move)
			return
		result = self._current_result()
		if result is None or len(result.variations) < 2:
			self._announce("Only one engine variation is available.")
			return
		selection = self.engine_results.GetSelection()
		if selection == wx.NOT_FOUND:
			selection = 0
		selection = (selection + (1 if forward else -1)) % len(result.variations)
		self.engine_results.SetSelection(selection)
		self._select_variation(None)

	def _save_pgn(self, _event: wx.CommandEvent) -> None:
		if self._pgn_text is None:
			self._announce("PGN export is not available yet.")
			return
		dialog = wx.FileDialog(self, message="Save observed Lichess game as PGN", wildcard="PGN files (*.pgn)|*.pgn", style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT)
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			path = Path(dialog.GetPath())
			pgn = self._pgn_text
			self._save_revision += 1
			revision = self._save_revision
			threading.Thread(
				target=lambda: self._write_pgn(path, pgn, revision),
				name="ChessBeaconSpectatorSavePGN",
				daemon=True,
			).start()
		finally:
			dialog.Destroy()

	def _write_pgn(self, path: Path, pgn: str, revision: int) -> None:
		try:
			path.write_text(pgn, encoding="utf-8")
		except OSError:
			log.exception("Could not save spectator PGN")
			wx.CallAfter(
				self._announce,
				"Unable to save the PGN file.",
				category=AnnouncementCategory.APPLICATION_STATE,
				priority=AnnouncementPriority.NORMAL,
				event_id="pgn-save-failed",
				revision=revision,
			)
		else:
			wx.CallAfter(
				self._announce,
				"PGN saved.",
				category=AnnouncementCategory.APPLICATION_STATE,
				priority=AnnouncementPriority.NORMAL,
				event_id="pgn-save-complete",
				revision=revision,
			)

	def _on_close(self, event: wx.CloseEvent) -> None:
		if not self._closing:
			self._closing = True
			self._speech.invalidate_session(self._speech_session_id)
			if self._speech.foreground_session == self._speech_session_id:
				self._speech.set_foreground_session(None)
			self._timer.Stop()
			self._unsubscribe_cursor()
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self.engine_controller.release()
			self.analysis_source.close()
			if self.stream is not None:
				threading.Thread(target=self.stream.close, name="ChessBeaconSpectatorShutdown", daemon=True).start()
		if self.IsModal():
			self.EndModal(wx.ID_CANCEL)
		else:
			event.Skip()


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	"""Register the ChessBeacon main menu and retain one workspace across navigation."""

	def __init__(self):
		super().__init__()
		_register_engine_config()
		self._dialog: ChessDialog | None = None
		self._menu: MainMenuDialog | None = None
		self._watch_live_window: WatchLiveDialog | None = None
		self._broadcast_window: OfficialBroadcastsDialog | None = None
		self._navigation = NavigationModel()
		self._speech = SpeechCoordinator()
		self._coordinator: ApplicationCoordinator | None = None
		self._terminated = False

	@script(description="Open the ChessBeacon main menu", gesture="kb:NVDA+alt+c")
	def script_openChessBoard(self, gesture) -> None:
		if self._terminated:
			return
		try:
			wx.CallAfter(self._show_main_menu)
		except Exception:
			log.exception("Could not schedule the ChessBeacon main menu")
			self._announce_application("Unable to open the ChessBeacon main menu.")

	def _show_main_menu(self) -> None:
		if self._terminated:
			return
		try:
			if self._menu is None:
				self._menu = MainMenuDialog(
					gui.mainFrame,
					self._activate_menu_item,
					self._return_from_menu,
					self._on_menu_destroy,
				)
				self._coordinator = ApplicationCoordinator(self._navigation, self._menu, self._dialog)
			if self._menu.IsShown():
				self._menu.Raise()
				self._menu.focus()
				return
			if self._dialog is not None:
				self._navigation.remember_square(self._dialog.controller.focused_square)
			self._menu.set_account_status(self._dialog.account_username if self._dialog is not None else None)
			self._coordinator.show_menu()
		except Exception:
			log.exception("Could not create the ChessBeacon main menu")
			self._announce_application("Unable to open the ChessBeacon main menu.")

	def _return_from_menu(self) -> None:
		if self._menu is None or self._coordinator is None:
			return
		if not self._navigation.can_return_to_previous_activity:
			self._menu.hide()
			return
		activity = self._coordinator.return_to_previous_activity()
		if activity is not Activity.MAIN_MENU and self._dialog is not None:
			self._navigation.remember_square(self._dialog.controller.focused_square)

	def _activate_menu_item(self, activity: Activity) -> None:
		if activity is Activity.CONTINUE_GAME:
			self._continue_game()
		elif activity is Activity.WATCH_LIVE:
			self._watch_live()
		elif activity is Activity.OFFICIAL_BROADCASTS:
			self._browse_official_broadcasts()
		elif activity is Activity.HELP:
			self._show_context_help(Activity.MAIN_MENU)
		else:
			self._show_workspace(activity)

	def _watch_live(self) -> None:
		if self._terminated or self._menu is None:
			return
		try:
			if self._dialog is None:
				self._dialog = ChessDialog(
					gui.mainFrame,
					self._on_dialog_destroy,
					self._show_main_menu,
					self._show_context_help,
					self._speech,
				)
			if self._coordinator is not None:
				self._coordinator.set_workspace(self._dialog)
			self._navigation.open(Activity.WATCH_LIVE)
			self._menu.hide()
			browser = WatchLiveDialog(
				gui.mainFrame,
				self._dialog.controller,
				self._dialog.engine_service,
				self._dialog._engine_options(),
				self._speech,
			)
			self._watch_live_window = browser
			try:
				browser.ShowModal()
			finally:
				browser.Destroy()
				self._watch_live_window = None
		except Exception:
			log.exception("Could not open the Watch Live tournament browser")
			self._announce_application("Unable to open Watch Live.")
		finally:
			if self._navigation.current_activity is Activity.WATCH_LIVE:
				self._navigation.close_current_dialog()
			if self._menu is not None and not self._terminated:
				self._menu.set_account_status(self._dialog.account_username if self._dialog is not None else None)
				self._menu.show()
				self._menu.focus()

	def _browse_official_broadcasts(self) -> None:
		if self._terminated or self._menu is None:
			return
		try:
			if self._dialog is None:
				self._dialog = ChessDialog(
					gui.mainFrame,
					self._on_dialog_destroy,
					self._show_main_menu,
					self._show_context_help,
					self._speech,
				)
			if self._coordinator is not None:
				self._coordinator.set_workspace(self._dialog)
			self._navigation.open(Activity.OFFICIAL_BROADCASTS)
			self._menu.hide()
			browser = OfficialBroadcastsDialog(gui.mainFrame, self._dialog, self._speech)
			self._broadcast_window = browser
			try:
				browser.ShowModal()
			finally:
				browser.Destroy()
				self._broadcast_window = None
		except Exception:
			log.exception("Could not open the official broadcasts browser")
			self._announce_application("Unable to open official broadcasts.")
		finally:
			if self._navigation.current_activity is Activity.OFFICIAL_BROADCASTS:
				self._navigation.close_current_dialog()
			if self._menu is not None and not self._terminated:
				self._menu.set_account_status(self._dialog.account_username if self._dialog is not None else None)
				self._menu.show()
				self._menu.focus()

	def _show_workspace(self, activity: Activity) -> None:
		if self._terminated:
			return
		try:
			if self._dialog is None:
				self._dialog = ChessDialog(
					gui.mainFrame,
					self._on_dialog_destroy,
					self._show_main_menu,
					self._show_context_help,
					self._speech,
				)
			if self._coordinator is None:
				if self._menu is None:
					self._show_main_menu()
				if self._menu is None:
					return
				self._coordinator = ApplicationCoordinator(self._navigation, self._menu, self._dialog)
			else:
				self._coordinator.set_workspace(self._dialog)
			self._dialog.controller.select_square(self._navigation.remembered_square)
			self._coordinator.open_activity(activity)
		except Exception:
			log.exception("Could not open ChessBeacon activity %s", activity.value)
			self._announce_application("Unable to open that ChessBeacon activity.")

	def _show_context_help(self, activity: Activity) -> None:
		wx.MessageBox(context_help_text(activity), "ChessBeacon Help", wx.OK | wx.ICON_INFORMATION, self._menu)
		if self._menu is not None and self._menu.IsShown():
			wx.CallAfter(self._menu.focus)

	def _announce_application(self, text: str) -> None:
		self._speech.announce(
			SpeechEvent(
				text,
				AnnouncementCategory.APPLICATION_STATE,
				AnnouncementPriority.NORMAL,
				"application",
			),
			lambda message: _deliver_speech_message(message, AnnouncementPriority.NORMAL),
		)

	def _continue_game(self) -> None:
		dialog = self._dialog
		offline_session_available = False
		active_online_game_id = None
		account_connected = False
		online_games: tuple[OngoingGameSummary, ...] = ()
		if dialog is not None:
			account_connected = dialog._online_account is not None
			snapshot = dialog.session.snapshot
			offline_session_available = (
				not dialog.session.settings.analysis_only
				and snapshot.status.value in ("active", "paused", "engineError")
			)
			if (
				dialog._current_game_id is not None
				and dialog._game_session is not None
				and dialog._game_session.snapshot is not None
			):
				active_online_game_id = dialog._current_game_id
			online_games = tuple(
				OngoingGameSummary(
					game.game_id,
					game.opponent,
					game.color,
					game.variant,
					game.rated,
					game.is_my_turn,
				)
				for game in dialog._ongoing_games
			)
		choices = continue_game_choices(
			offline_session_available=offline_session_available,
			active_online_game_id=active_online_game_id,
			ongoing_games=online_games,
			account_connected=account_connected,
		)
		if len(choices) > 1:
			selection = wx.SingleChoiceDialog(
				self._menu,
				"Choose a game to continue:",
				"Continue Game",
				[choice.label for choice in choices],
			)
			try:
				if selection.ShowModal() != wx.ID_OK:
					return
				choice = choices[selection.GetSelection()]
			finally:
				selection.Destroy()
		else:
			choice = choices[0]
		activity = (
			Activity.ONLINE
			if choice.source in (ContinueSource.ONLINE_GAME, ContinueSource.CONNECT_ACCOUNT)
			else Activity.OFFLINE
		)
		self._show_workspace(activity)
		if choice.source is ContinueSource.ONLINE_GAME and choice.game_id is not None and self._dialog is not None:
			self._dialog.continue_online_game(choice.game_id)
		elif choice.source is ContinueSource.SAVED_PGN and self._dialog is not None:
			self._dialog._resume_pgn()
	def _on_dialog_destroy(self, dialog: ChessDialog) -> None:
		if self._dialog is dialog:
			self._dialog = None
			if self._coordinator is not None:
				self._coordinator.set_workspace(None)

	def _on_menu_destroy(self, menu: wx.Window) -> None:
		if self._menu is menu:
			self._menu = None
			self._coordinator = None

	def terminate(self) -> None:
		self._terminated = True
		self._navigation.close_chessbeacon()
		if self._watch_live_window is not None:
			watch_live, self._watch_live_window = self._watch_live_window, None
			wx.CallAfter(watch_live.close_for_shutdown)
		if self._broadcast_window is not None:
			broadcast_window, self._broadcast_window = self._broadcast_window, None
			wx.CallAfter(broadcast_window.close_for_shutdown)
		if self._menu is not None:
			menu, self._menu = self._menu, None
			wx.CallAfter(menu.Destroy)
		if self._dialog is not None:
			dialog = self._dialog
			try:
				dialog._shutdown_engine()
			except Exception:
				log.exception("Could not stop the chess engine during add-on termination")
			wx.CallAfter(self._destroy_dialog, dialog)
			self._dialog = None
		super().terminate()

	@staticmethod
	def _destroy_dialog(dialog: ChessDialog) -> None:
		try:
			dialog._shutdown_engine()
			dialog.Destroy()
		except Exception:
			log.exception("Could not close the chess dialog during plugin termination")
