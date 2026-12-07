from __future__ import annotations

import dataclasses
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol
from uuid import uuid4

import chess
import logHandler
import wx

from ..application.analysis_jobs import (
	AnalysisJobManager,
)
from ..application.analysis_modes import AnalysisModeCoordinator, ViewSnapshot
from ..application.analysis_orchestrator import AnalysisOrchestrator, AnalysisResultDisposition
from ..application.board_workspace import BoardWorkspaceSession
from ..application.commands import BoardCommand, CommandCategory, CommandKind, CommandResult
from ..application.engine_line_viewer import EngineLineViewer, PreviewCursor
from ..application.exploration_dsl import ExplorationRequest
from ..application.exploration_origin import resolve_exploration_origin
from ..application.interaction_mode import InteractionMode, InteractionModeState
from ..application.line_document import LineHistory, branch_line_history
from ..application.position_sources import (
	HistoryState,
	OfficialBroadcastPositionSource,
	SpectatorPositionSource,
)
from ..application.workspace import (
	DisplayKind,
	DisplayPosition,
	PositionRef,
	SourceIdentity,
	WorkspaceOperation,
	WorkspaceSnapshot,
	WorkspaceSourceBinding,
)
from ..chess_core.board import BoardState
from ..controller.controller import ChessController
from ..controller.keyboard import map_board_gesture
from ..engine.branch import AnalysisBranch, AnalysisNode
from ..engine.controller import EngineAnalysisController
from ..engine.exploration import EngineExplorationService
from ..engine.models import AnalysisResult, AnalysisStatus, ExplorationResult
from ..engine.service import EngineService
from ..engine.settings import EngineSettingsStore
from ..engine.variation import VariationNavigator, legal_variation_moves
from ..lichess.broadcast_stream import BroadcastRoundStreamService
from ..lichess.broadcasts import (
	BroadcastGame,
	BroadcastRound,
	BroadcastTournament,
	LichessBroadcastClient,
	broadcast_game_snapshot,
	classify_broadcast_update,
	confirm_broadcast_correction,
)
from ..lichess.cache import LichessDataCache
from ..lichess.client import AuthenticatedLichessClient, LichessAPIError, LichessClient
from ..lichess.spectator import LichessSpectator
from ..lichess.spectator_stream import (
	SpectatorConnectionState,
	SpectatorSession,
	SpectatorSnapshot,
	SpectatorStreamService,
)
from ..lichess.tournament_watch import LichessTournamentClient, TournamentDiscoveryService, TournamentGame
from ..offline.persistence import write_pgn_atomically
from ..policies.capabilities import Capability, GameContext, PolicyAction, PolicyError, PolicyReasonCode
from ..policies.service import PolicyRequest
from ..presentation.announcements import (
	format_coordinate_move,
	format_move_announcement,
	format_square,
	square_accessible_name,
)
from ..presentation.board_view import BoardViewDriver, apply_display_projection
from ..presentation.command_feedback import describe_branch_choices, format_command_result
from ..presentation.command_help import format_command_help
from ..presentation.connection_status import (
	plan_pgn_export_message,
	plan_spectator_connection_announcement,
)
from ..presentation.engine_analysis_controls import project_engine_analysis_controls
from ..presentation.engine_feedback import (
	EngineFeedbackPresenter,
	describe_engine_error,
	describe_feedback_error,
	variation_by_rank,
)
from ..presentation.engine_line_controls import project_engine_line_controls
from ..presentation.history_controls import project_history_controls
from ..presentation.inspection import describe_inspection
from ..presentation.move_speech import Verbosity, describe_move, format_history_move
from ..presentation.position_subject import last_move_of_display
from ..presentation.spectator_live import plan_spectator_live_announcement
from ..presentation.speech import (
	AnnouncementCategory,
	AnnouncementPriority,
	FeedbackKind,
	SpeechCoordinator,
	SpeechEvent,
	feedback_level,
	format_interaction_mode,
)
from ..sessions.spectator import (
	SpectatorAnalysisPositionSource,
	SpectatorCursor,
	SpectatorHistory,
	parse_spectator_history,
)
from ..ui.account_control_state import AccountControlState, account_control_presentation
from ..ui.account_controls import LichessAccountControls
from ..ui.dialog_lifecycle import dismiss_dialog
from ..ui.spectator_view_state import SpectatorBoardViewState, TournamentGameListState
from .accessibility import NamedAccessible as _NamedAccessible
from .command_field import CommandField
from .keyboard_adapter import key_gesture_from_event, wx_special_key_map
from .line_document_view import present_move_document
from .nvda_speech import deliver_speech_message as _deliver_speech_message

log = logHandler.log


def _announce_browser_status(speech: SpeechCoordinator, text: str, *, source: str) -> None:
	speech.announce(
		SpeechEvent(
			text,
			AnnouncementCategory.APPLICATION_STATE,
			AnnouncementPriority.NORMAL,
			source,
			event_id=uuid4().hex,
		),
		lambda message: _deliver_speech_message(message, AnnouncementPriority.NORMAL),
	)


def _restore_modal_focus(owner: wx.Window, initiating: wx.Window | None, fallback: wx.Window) -> None:
	window = initiating
	while window is not None and window is not owner:
		window = window.GetParent()
	if (
		window is owner
		and initiating is not None
		and not initiating.IsBeingDeleted()
		and initiating.IsEnabled()
		and initiating.IsShown()
	):
		initiating.SetFocus()
	elif not fallback.IsBeingDeleted() and fallback.IsEnabled() and fallback.IsShown():
		fallback.SetFocus()


class OfficialBroadcastWorkspace(Protocol):
	controller: ChessController
	analysis_job_manager: AnalysisJobManager
	account_control_state: AccountControlState
	account_id: str | None
	lichess_data_cache: LichessDataCache
	engine_settings: EngineSettingsStore

	def authenticated_client(self) -> AuthenticatedLichessClient | None: ...

	def connect_account(self) -> None: ...

	def disconnect_account(self) -> None: ...


class WatchLiveDialog(wx.Dialog):
	"""Browse live Arena tournaments and open one of their ongoing games."""

	def __init__(
		self,
		parent: wx.Window,
		account_guard: ChessController,
		engine_settings: EngineSettingsStore,
		speech: SpeechCoordinator | None = None,
		analysis_job_manager: AnalysisJobManager | None = None,
		cache: LichessDataCache | None = None,
	):
		super().__init__(parent, title="ChessBeacon — Watch Live", size=(760, 640))
		self._account_guard = account_guard
		self._engine_settings = engine_settings
		self._speech = speech or SpeechCoordinator()
		self._analysis_job_manager = analysis_job_manager or AnalysisJobManager()
		self._service = TournamentDiscoveryService(LichessTournamentClient(cache=cache))
		self._tournaments = []
		self._games: list[TournamentGame] = []
		self._game_ids: list[str] = []
		self._game_list_state = TournamentGameListState()
		self._tournament_request_id: int | None = None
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
		refresh_tournaments.Bind(
			wx.EVT_BUTTON,
			lambda _event: self._refresh_tournaments(force_refresh=True),
		)
		tournament_column.Add(refresh_tournaments, 0, wx.TOP, 6)
		columns.Add(tournament_column, 1, wx.ALL | wx.EXPAND, 8)
		game_column = wx.BoxSizer(wx.VERTICAL)
		game_column.Add(wx.StaticText(self, label="Games currently in progress"), 0, wx.BOTTOM, 4)
		self.game_list = wx.ListBox(self, choices=[])
		self.game_list.SetName("Games currently being played in the selected tournament")
		self.game_list.Bind(wx.EVT_LISTBOX, self._on_game_selected)
		self.game_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _event: self._watch_selected_game())
		game_column.Add(self.game_list, 1, wx.EXPAND)
		self.refresh_games_button = wx.Button(self, label="Load games in selected tournament")
		self.refresh_games_button.SetName("Load games in the selected Arena tournament")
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

	def _refresh_tournaments(
		self,
		_event: wx.CommandEvent | None = None,
		*,
		force_refresh: bool = False,
	) -> None:
		self._set_status("Loading current tournaments from Lichess…", announce=_event is not None)
		try:
			self._tournament_request_id = self._service.refresh_tournaments(force_refresh=force_refresh)
		except RuntimeError as error:
			self._set_status(
				f"Wait for the current tournament request to finish before refreshing. {error}",
				announce=True,
			)

	def _set_status(self, text: str, *, announce: bool = False) -> None:
		self.status.SetLabel(text)
		if announce:
			_announce_browser_status(self._speech, text, source="watch-live-browser")

	def _refresh_games(self, _event: wx.CommandEvent | None = None) -> None:
		index = self.tournament_list.GetSelection()
		if index == wx.NOT_FOUND or index >= len(self._tournaments):
			self._set_status("Choose a tournament first.", announce=True)
			return
		tournament = self._tournaments[index]
		self._game_list_state = self._game_list_state.select_tournament(tournament.id)
		self._clear_game_list()
		self._set_status(
			f"Loading games for {tournament.name}. Lichess streams the tournament list in the background…",
			announce=True,
		)
		try:
			request_id = self._service.refresh_games(tournament.id)
			self._game_list_state = self._game_list_state.begin_request(request_id)
		except RuntimeError as error:
			self._set_status(
				f"Wait for the current tournament request to finish before loading games. {error}",
				announce=True,
			)

	def _on_tournament_selected(self, _event: wx.CommandEvent) -> None:
		tournament_id = self._selected_tournament_id()
		if tournament_id != self._game_list_state.selected_tournament_id:
			self._game_list_state = self._game_list_state.select_tournament(tournament_id)
			self._service.cancel_games()
			self._clear_game_list()
		self.refresh_games_button.Enable(tournament_id is not None)

	def _clear_game_list(self) -> None:
		self._games.clear()
		self._game_ids.clear()
		self.game_list.Clear()
		self.watch_button.Disable()

	def _on_game_selected(self, _event: wx.CommandEvent) -> None:
		self.watch_button.Enable(self._selected_game_id() is not None)

	def _poll_service(self, _event: wx.TimerEvent) -> None:
		for event in self._service.drain_events():
			if self._closing:
				return
			if event.kind == "tournaments" and event.request_id == self._tournament_request_id:
				self._show_tournaments(event.tournaments)
			elif event.kind == "game" and self._game_list_state.accepts(event):
				self._game_list_state = self._game_list_state.add_event(event)
				self._games = list(self._game_list_state.games)
				self._render_games()
				self.status.SetLabel(f"Found {len(self._games)} games in progress; scanning tournament…")
			elif event.kind == "progress" and self._game_list_state.accepts(event):
				self.status.SetLabel(
					f"Scanned {event.processed_games} tournament games; {len(self._games)} are in progress…"
				)
			elif event.kind == "games_complete" and self._game_list_state.accepts(event):
				count = len(self._games)
				message = (
					"No games are currently in progress in the selected tournament."
					if count == 0
					else f"Found {count} games currently in progress in the selected tournament."
				)
				self._set_status(message, announce=True)
			elif event.kind == "error" and (
				(event.tournament_id is not None and self._game_list_state.accepts(event))
				or (event.tournament_id is None and event.request_id == self._tournament_request_id)
			):
				self._set_status(
					f"Tournament request failed: {event.error or 'Lichess returned an error.'} Refresh to try again.",
					announce=True,
				)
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
		selected_after_refresh = self._selected_tournament_id()
		if selected_after_refresh != self._game_list_state.selected_tournament_id:
			self._game_list_state = self._game_list_state.select_tournament(selected_after_refresh)
			self._service.cancel_games()
			self._clear_game_list()
		self.refresh_games_button.Enable(self.tournament_list.GetSelection() != wx.NOT_FOUND)
		if not self._tournaments:
			message = "No Arena tournaments are currently in progress. Refresh to check again."
		else:
			message = (
				f"Found {len(self._tournaments)} Arena tournaments in progress. "
				"Choose one, then load its games."
			)
		self._set_status(message, announce=True)

	def _render_games(self) -> None:
		selected_id = self._selected_game_id()
		self._game_ids = [game.game_id for game in self._games]
		self.game_list.Set([f"{game.label}, game {game.game_id}" for game in self._games])
		if selected_id in self._game_ids:
			self.game_list.SetSelection(self._game_ids.index(selected_id))
		self.watch_button.Enable(self._selected_game_id() is not None)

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
			self._set_status("Choose a game that is currently in progress.", announce=True)
			return
		game = next((item for item in self._games if item.game_id == game_id), None)
		if game is not None and game.variant and game.variant.casefold() not in {
			"standard",
			"chess",
			"fromposition",
		}:
			self._set_status(
				f"This {game.variant} game is listed, but only standard chess games can be opened in Watch Live.",
				announce=True,
			)
			return
		initiating_control = wx.Window.FindFocus()
		watcher = WatchGameDialog(
			self,
			game_id,
			self._account_guard,
			self._engine_settings,
			self._speech,
			analysis_job_manager=self._analysis_job_manager,
		)
		self._watcher = watcher
		try:
			watcher.ShowModal()
		finally:
			watcher.Destroy()
			self._watcher = None
		if not self._closing:
			self.Raise()
			_restore_modal_focus(self, initiating_control, self.game_list)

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

	def __init__(self, parent, workspace: OfficialBroadcastWorkspace, speech: SpeechCoordinator):
		super().__init__(parent, title="ChessBeacon — Official broadcasts", size=(980, 680))
		self._workspace = workspace
		self._speech = speech
		self._public_client = LichessClient()
		self._tournaments_client = LichessBroadcastClient(
			self._public_client,
			cache=workspace.lichess_data_cache,
		)
		self._all_tournaments: tuple[BroadcastTournament, ...] = ()
		self._tournaments: tuple[BroadcastTournament, ...] = ()
		self._rounds: tuple[BroadcastRound, ...] = ()
		self._games: dict[str, BroadcastGame] = {}
		self._search_page = 1
		self._list_accessibility: list[wx.Accessible] = []
		self._round_service: BroadcastRoundStreamService | None = None
		self._round_client: AuthenticatedLichessClient | None = None
		self._active_round_id: str | None = None
		self._broadcast_game_revision = 0
		self._round_generation = 0
		self._resync_in_flight: set[str] = set()
		self._pending_resync: dict[str, BroadcastGame] = {}
		self._last_resync_at: dict[str, float] = {}
		self._round_connection_status = "Waiting for live updates."
		self._round_retry_available = False
		self._round_retry_connecting = False
		self._watcher: WatchGameDialog | None = None
		self._loading = False
		self._closing = False
		self._list_cancel = threading.Event()
		self._result_source = "public list"
		self._filter_announcement_timer: wx.CallLater | None = None
		self._last_account_control_state = workspace.account_control_state
		root = wx.BoxSizer(wx.VERTICAL)
		heading = wx.StaticText(self, label="Browse official Lichess broadcasts, then choose a round and game")
		heading.SetName("Official broadcasts instructions")
		root.Add(heading, 0, wx.ALL | wx.EXPAND, 10)
		steps = wx.StaticText(
			self,
			label=(
				"Steps: choose an event, choose a round, then load its games. Typing filters the events already "
				"shown; Search all broadcasts searches Lichess. Remote search and live rounds require sign-in."
			),
		)
		steps.SetName("Official broadcast steps and local-versus-remote search guidance")
		root.Add(steps, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
		self.status = wx.StaticText(self, label="Loading the public official broadcast list…")
		self.status.SetName("Official broadcast loading and authorization status")
		root.Add(self.status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
		self.account_controls = LichessAccountControls(
			self,
			workspace.connect_account,
			workspace.disconnect_account,
		)
		self.account_controls.update(workspace.account_control_state)
		root.Add(self.account_controls.status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
		root.Add(self.account_controls.buttons, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		search_row = wx.BoxSizer(wx.HORIZONTAL)
		self.search_input = wx.TextCtrl(self, style=wx.TE_PROCESS_ENTER)
		self.search_input.SetName("Filter loaded events or enter a remote Lichess broadcast search")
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
		refresh_button.Bind(wx.EVT_BUTTON, lambda _event: self._load_official(force_refresh=True))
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
		columns.Add(self._labeled_column("Step 1: Events", self.tournament_list), 2, wx.ALL | wx.EXPAND, 6)
		self.round_list = wx.ListBox(self, choices=[])
		self.round_list.SetName("Rounds in the selected official broadcast")
		self.round_list.Bind(wx.EVT_LISTBOX, self._on_round_selected)
		columns.Add(self._labeled_column("Step 2: Rounds", self.round_list), 1, wx.ALL | wx.EXPAND, 6)
		self.game_list = wx.ListBox(self, choices=[])
		self.game_list.SetName("Games in the selected broadcast round")
		self.game_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _event: self._watch_selected_game())
		self.game_list.Bind(wx.EVT_LISTBOX, self._on_game_selected)
		columns.Add(self._labeled_column("Step 3: Games", self.game_list), 2, wx.ALL | wx.EXPAND, 6)
		root.Add(columns, 1, wx.EXPAND)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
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
		return self._workspace.authenticated_client()

	def _load_official(self, *, force_refresh: bool = False) -> None:
		if self._closing or self._loading:
			return
		self._cancel_filter_announcement()
		self._loading = True
		self.status.SetLabel("Loading official Lichess broadcasts in the background…")
		def load() -> None:
			try:
				tournaments = self._tournaments_client.list_official(
					self._list_cancel,
					force_refresh=force_refresh,
				)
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
		self._cancel_filter_announcement()
		if error:
			self._set_status(f"Could not load official broadcasts: {error} Refresh the public list to try again.", announce=True)
			return
		self._search_page = 1
		self._result_source = "public list"
		self.previous_page_button.Disable()
		self.next_page_button.Disable()
		self._all_tournaments = tournaments
		message = self._apply_local_filter()
		self._set_status(message, announce=True)

	def _on_local_filter(self, _event: wx.CommandEvent) -> None:
		self._cancel_filter_announcement()
		message = self._apply_local_filter()
		self._filter_announcement_timer = wx.CallLater(
			500,
			self._announce_filter_status,
			message,
		)

	def _apply_local_filter(self) -> str:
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
		self._rounds = ()
		self.load_round_button.Disable()
		self._retire_round_stream(clear_active_round=True)
		if not self._all_tournaments:
			if self._result_source == "public list":
				message = "The public list contains no official broadcasts. Refresh the public list or search all broadcasts."
			else:
				message = "Lichess returned no broadcasts for this search. Try another event name or search page."
		elif not self._tournaments:
			message = (
				f"No events in the {self._result_source} match the filter. "
				"Clear the filter to show the loaded events or search all broadcasts on Lichess."
			)
		else:
			visible = len(self._tournaments)
			total = len(self._all_tournaments)
			count = f"Showing {visible} of {total}" if visible != total else f"Showing {total}"
			message = (
				f"{count} events from the {self._result_source}. "
				"Typing filters loaded events; Search all broadcasts searches Lichess."
			)
		self.status.SetLabel(message)
		return message

	def _announce_filter_status(self, message: str) -> None:
		self._filter_announcement_timer = None
		if not self._closing and self.status.GetLabel() == message:
			_announce_browser_status(self._speech, message, source="official-broadcast-filter")

	def _cancel_filter_announcement(self) -> None:
		if self._filter_announcement_timer is not None:
			self._filter_announcement_timer.Stop()
			self._filter_announcement_timer = None

	def _set_status(self, text: str, *, announce: bool = False) -> None:
		self._cancel_filter_announcement()
		self.status.SetLabel(text)
		if announce:
			_announce_browser_status(self._speech, text, source="official-broadcast-browser")

	def _search_all(self, _event: wx.CommandEvent) -> None:
		query = self.search_input.GetValue().strip()
		if not query:
			self._set_status("Enter an event name to search recent official broadcasts.", announce=True)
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
			self._set_status(
				"Remote search requires a connected Lichess account with study:read. Starting sign-in; "
				"search again after connecting.",
				announce=True,
			)
			self._workspace.connect_account()
			return
		if self._loading:
			self._set_status("Wait for the current broadcast request to finish.", announce=True)
			return
		self._cancel_filter_announcement()
		self._loading = True
		self._set_status("Searching recent official broadcasts in the background…", announce=True)
		def search() -> None:
			try:
				items = LichessBroadcastClient(
					self._public_client,
					client,
					cache=self._workspace.lichess_data_cache,
					account_id=self._workspace.account_id,
				).search(query, page=page)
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
		self._cancel_filter_announcement()
		if error:
			self._set_status(f"Broadcast search failed: {error} Search again to retry.", announce=True)
			return
		self._search_page = page
		self._result_source = f"Lichess search results page {page}"
		self.previous_page_button.Enable(page > 1)
		self.next_page_button.Enable(page < 20 and bool(items))
		self._all_tournaments = items
		message = self._apply_local_filter()
		self._set_status(message, announce=True)

	def _on_tournament_selected(self, _event: wx.CommandEvent) -> None:
		self._cancel_filter_announcement()
		index = self.tournament_list.GetSelection()
		self._rounds = self._tournaments[index].rounds if 0 <= index < len(self._tournaments) else ()
		self.round_list.Set([round_item.label for round_item in self._rounds])
		self.load_round_button.Disable()
		self._retire_round_stream(clear_active_round=True)
		if self._rounds:
			self._set_status(f"Selected {self._tournaments[index].name}. Choose a round, then load its games.")
		else:
			self._set_status(
				"The selected broadcast has no round details. Search again or choose another event.",
				announce=True,
			)

	def _on_round_selected(self, _event: wx.CommandEvent) -> None:
		self._cancel_filter_announcement()
		self._retire_round_stream(clear_active_round=True)
		self.load_round_button.Enable(self.round_list.GetSelection() != wx.NOT_FOUND)

	def _on_game_selected(self, _event: wx.CommandEvent) -> None:
		self._cancel_filter_announcement()
		self.watch_button.Enable(self.game_list.GetSelection() != wx.NOT_FOUND)

	def _load_selected_round(self) -> None:
		index = self.round_list.GetSelection()
		if index == wx.NOT_FOUND or index >= len(self._rounds):
			self._set_status("Choose a broadcast round first.", announce=True)
			return
		client = self._auth_client()
		if client is None:
			self._set_status(
				"Loading live round games requires a connected Lichess account with study:read. "
				"Starting sign-in; load the round again after connecting.",
				announce=True,
			)
			self._workspace.connect_account()
			return
		round_item = self._rounds[index]
		self._games.clear()
		self.game_list.Clear()
		self.watch_button.Disable()
		if not self._start_round_stream(client, round_item.id):
			return
		self._set_status(f"Following live PGN updates for {round_item.name}…", announce=True)

	def _retire_round_stream(
		self,
		*,
		clear_active_round: bool = False,
		thread_name: str = "ChessBeaconBroadcastRoundClose",
	) -> None:
		service = self._round_service
		if service is not None:
			self._round_service = None
			threading.Thread(
				target=service.close,
				name=thread_name,
				daemon=True,
			).start()
		self._round_client = None
		self._resync_in_flight.clear()
		self._pending_resync.clear()
		if clear_active_round:
			self._active_round_id = None
			self._games.clear()
			self.game_list.Clear()
			self.watch_button.Disable()
			self._set_round_connection_status(
				"Waiting for live updates.",
				retry_available=False,
				retry_connecting=False,
			)

	def _start_round_stream(self, client: AuthenticatedLichessClient, round_id: str) -> bool:
		self._retire_round_stream(
			clear_active_round=False,
			thread_name="ChessBeaconBroadcastRoundSwitch",
		)
		self._active_round_id = round_id
		self._round_client = client
		self._round_generation += 1
		self._round_service = BroadcastRoundStreamService(client, round_id)
		self._set_round_connection_status(
			"Waiting for live updates.",
			retry_available=False,
			retry_connecting=True,
		)
		try:
			self._round_service.start()
		except RuntimeError as error:
			self._set_round_connection_status(
				"Could not start the broadcast stream.",
				retry_available=True,
				retry_connecting=False,
			)
			self._set_status(str(error), announce=True)
			return False
		return True

	def _retry_round_stream(self) -> None:
		if self._closing or self._active_round_id is None or not self._round_retry_available:
			return
		client = self._auth_client()
		if client is None:
			self._set_round_connection_status(
				"Sign-in required to retry the broadcast stream.",
				retry_available=True,
				retry_connecting=False,
			)
			self._set_status(
				"Retrying the broadcast stream requires a connected Lichess account with study:read.",
				announce=True,
			)
			self._workspace.connect_account()
			return
		if not self._start_round_stream(client, self._active_round_id):
			return
		self._set_status("Reconnecting to the official broadcast round stream…", announce=True)

	def _poll_round_stream(self, _event: wx.TimerEvent) -> None:
		state = self._workspace.account_control_state
		if state != self._last_account_control_state:
			self._cancel_filter_announcement()
			self._last_account_control_state = state
			self.account_controls.update(state)
			_announce_browser_status(
				self._speech,
				f"Lichess account: {account_control_presentation(state).status}.",
				source="official-broadcast-account",
			)
		service = self._round_service
		if service is None:
			return
		for event in service.drain_events():
			if self._closing or self._round_service is not service:
				return
			if event.kind == "game" and event.game is not None:
				existing = self._games.get(event.game.game_id)
				classification = classify_broadcast_update(existing, event.game)
				if classification == "ambiguous":
					self._schedule_broadcast_resync(service, event.game)
					continue
				self._apply_confirmed_broadcast_game(event.game, authoritative_correction=False)
			elif event.kind == "reconnected":
				self._set_round_connection_status(
					"Connected.",
					retry_available=False,
					retry_connecting=False,
				)
				self._set_status(
					event.message or "Reconnected to broadcast stream.",
				)
			elif event.kind == "reconnecting":
				self._set_round_connection_status(
					"Reconnecting. Last confirmed position is available.",
					retry_available=False,
					retry_connecting=True,
				)
				self._set_status(
					event.message or "Reconnecting to broadcast stream...",
				)
			elif event.kind == "error":
				self._set_round_connection_status(
					"Disconnected. Last confirmed position is available.",
					retry_available=True,
					retry_connecting=False,
				)
				retry_hint = (
					"Use Retry broadcast to reconnect."
					if self._watcher is not None
					else "Load the selected round again to retry."
				)
				self._set_status(
					f"Broadcast stream failed: {event.message or 'Lichess returned an error.'} {retry_hint}",
					announce=True,
				)
			elif event.kind == "complete":
				self._set_round_connection_status(
					"Stream ended. Last confirmed position is available.",
					retry_available=True,
					retry_connecting=False,
				)
				retry_hint = (
					"Use Retry broadcast to reconnect."
					if self._watcher is not None
					else "Load the selected round again to reconnect."
				)
				self._set_status(
					f"Broadcast round stream ended. {retry_hint}",
					announce=True,
				)

	def _apply_confirmed_broadcast_game(
		self,
		incoming: BroadcastGame,
		*,
		authoritative_correction: bool,
	) -> None:
		self._broadcast_game_revision += 1
		game = dataclasses.replace(incoming, revision=self._broadcast_game_revision)
		self._games[game.game_id] = game
		selected = self.game_list.GetSelection()
		selected_id = self._game_id_at(selected)
		self.game_list.Set([g.label for g in self._games.values()])
		if selected_id in self._games:
			self.game_list.SetSelection(list(self._games).index(selected_id))
		elif self.game_list.GetCount() == 1:
			self.game_list.SetSelection(0)
		self.watch_button.Enable(self.game_list.GetSelection() != wx.NOT_FOUND)
		if self._watcher is not None:
			self._watcher.apply_broadcast_game(
				game,
				authoritative_correction=authoritative_correction,
			)
		self._set_round_connection_status(
			"Connected.",
			retry_available=False,
			retry_connecting=False,
		)
		self._set_status(f"Received live update for {game.white} versus {game.black}.")

	def _schedule_broadcast_resync(
		self,
		service: BroadcastRoundStreamService,
		candidate: BroadcastGame,
	) -> None:
		client = self._round_client
		round_id = self._active_round_id
		if client is None or not round_id:
			return
		game_id = candidate.game_id
		if game_id in self._resync_in_flight:
			self._pending_resync[game_id] = candidate
			return
		now = time.monotonic()
		last_at = self._last_resync_at.get(game_id)
		if last_at is not None and (now - last_at) < 2.0:
			self._pending_resync[game_id] = candidate
			return
		self._resync_in_flight.add(game_id)
		self._last_resync_at[game_id] = now
		generation = self._round_generation

		def _worker() -> None:
			confirmed: BroadcastGame | None = None
			try:
				round_pgn = client.get_text(
					f"/api/broadcast/round/{round_id}.pgn",
					accept="application/x-chess-pgn",
				)
				confirmed = confirm_broadcast_correction(round_pgn, candidate)
			except (LichessAPIError, OSError, ValueError):
				confirmed = None
			except Exception:  # noqa: BLE001 - a background worker must never leak into NVDA
				log.warning("Broadcast resync request failed")
				confirmed = None
			wx.CallAfter(
				self._on_broadcast_resync_complete,
				service,
				round_id,
				generation,
				game_id,
				confirmed,
			)

		threading.Thread(
			target=_worker,
			name=f"ChessBeaconBroadcastResync-{game_id}",
			daemon=True,
		).start()

	def _on_broadcast_resync_complete(
		self,
		service: BroadcastRoundStreamService,
		round_id: str,
		generation: int,
		game_id: str,
		confirmed_game: BroadcastGame | None,
	) -> None:
		if (
			self._closing
			or self._round_service is not service
			or self._active_round_id != round_id
			or self._round_generation != generation
		):
			return
		self._resync_in_flight.discard(game_id)
		if confirmed_game is not None:
			self._apply_confirmed_broadcast_game(confirmed_game, authoritative_correction=True)
		pending = self._pending_resync.pop(game_id, None)
		if pending is not None:
			existing = self._games.get(game_id)
			if classify_broadcast_update(existing, pending) == "ambiguous":
				self._schedule_broadcast_resync(service, pending)

	def _set_round_connection_status(
		self,
		status: str,
		*,
		retry_available: bool | None = None,
		retry_connecting: bool | None = None,
	) -> None:
		changed = self._round_connection_status != status
		if retry_available is not None and self._round_retry_available != retry_available:
			self._round_retry_available = retry_available
			changed = True
		if retry_connecting is not None and self._round_retry_connecting != retry_connecting:
			self._round_retry_connecting = retry_connecting
			changed = True
		if changed:
			self._round_connection_status = status
			if self._watcher is not None:
				self._watcher.set_broadcast_connection_status(
					status,
					retry_available=self._round_retry_available,
					retry_connecting=self._round_retry_connecting,
				)

	def _game_id_at(self, index: int) -> str | None:
		ids = tuple(self._games)
		return ids[index] if 0 <= index < len(ids) else None

	def _watch_selected_game(self) -> None:
		game_id = self._game_id_at(self.game_list.GetSelection())
		game = self._games.get(game_id) if game_id is not None else None
		if game is None:
			self._set_status("Choose a game from the selected broadcast round.", announce=True)
			return
		initiating_control = wx.Window.FindFocus()
		watcher = WatchGameDialog(
			self,
			game.game_id,
			self._workspace.controller,
			self._workspace.engine_settings,
			self._speech,
			broadcast_game=game,
			analysis_job_manager=self._workspace.analysis_job_manager,
			on_retry_broadcast=self._retry_round_stream,
		)
		self._watcher = watcher
		watcher.set_broadcast_connection_status(
			self._round_connection_status,
			retry_available=self._round_retry_available,
			retry_connecting=self._round_retry_connecting,
		)
		try:
			watcher.ShowModal()
		finally:
			watcher.Destroy()
			self._watcher = None
		if not self._closing:
			_restore_modal_focus(self, initiating_control, self.game_list)

	def _begin_close(self) -> None:
		if self._closing:
			return
		self._closing = True
		self._list_cancel.set()
		self._timer.Stop()
		self._cancel_filter_announcement()
		if self._watcher is not None:
			self._watcher.Close()
		self._retire_round_stream(
			clear_active_round=False,
			thread_name="ChessBeaconBroadcastShutdown",
		)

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
		engine_settings: EngineSettingsStore,
		speech: SpeechCoordinator | None = None,
		broadcast_game: BroadcastGame | None = None,
		analysis_job_manager: AnalysisJobManager | None = None,
		on_retry_broadcast: Callable[[], None] | None = None,
	):
		title = "Watch Official Broadcast Game" if broadcast_game is not None else "Watch Lichess Game"
		super().__init__(parent, title=title, size=(1120, 760), style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
		self._account_guard = account_guard
		self._engine_settings = engine_settings
		self._engine_presenter = EngineFeedbackPresenter(
			lambda: Verbosity(self._engine_settings.current().options.verbosity),
		)
		self._speech = speech or SpeechCoordinator()
		self._broadcast_mode = broadcast_game is not None
		self._on_retry_broadcast = on_retry_broadcast
		self._speech_session_id = f"spectator-{game_id}-{uuid4().hex}"
		self._analysis_job_workspace_id = self._speech_session_id
		self.analysis_job_manager = analysis_job_manager or AnalysisJobManager()
		self._client = None if self._broadcast_mode else LichessSpectator()
		self.session = SpectatorSession(game_id)
		self.cursor = SpectatorCursor(game_id)
		self.position_source: SpectatorPositionSource | None = None
		self._analysis_denial_announced = False
		self.stream = (
			None
			if self._broadcast_mode
			else SpectatorStreamService(self._client, self.session, game_id)
		)
		self.analysis_source = SpectatorAnalysisPositionSource(self.cursor, account_guard)
		self._engine_service = EngineService(
			authorize=lambda: self.analysis_source.require_capability(Capability.ENGINE_RECOMMENDATIONS),
		)
		self.engine_controller = EngineAnalysisController(
			self.analysis_source,
			self._engine_service,
			job_manager=self.analysis_job_manager,
			workspace_id=self._analysis_job_workspace_id,
			source_identity=self.analysis_source.source_identity,
		)
		self.engine_exploration = EngineExplorationService(
			self._engine_service,
			job_manager=self.analysis_job_manager,
			workspace_id=self._analysis_job_workspace_id,
		)
		self.analysis_orchestrator = AnalysisOrchestrator(
			self.analysis_job_manager,
			self._analysis_job_workspace_id,
			self._engine_service,
			self.engine_exploration,
		)
		initial_view = SpectatorBoardViewState()
		self._focused_square = initial_view.focused_square
		self._white_at_bottom = initial_view.white_at_bottom
		self._analysis_branch: AnalysisBranch | None = None
		self._analysis_square = initial_view.analysis_square
		self._analysis_move_origin: str | None = None
		self._view_snapshot_override: ViewSnapshot | None = None
		self._branch_analysis_auto = False
		self._analysis_mode_state = InteractionModeState(InteractionMode.VIEW)
		self._unsubscribe_policy_revision = self._account_guard.policy_service.subscribe_revision_changes(
			self._on_policy_revision_changed
		)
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
		self.retry_broadcast_button: wx.Button | None = None
		if self._broadcast_mode:
			self.retry_broadcast_button = wx.Button(self, label="Retry broadcast")
			self.retry_broadcast_button.SetName("Retry official broadcast round stream")
			self.retry_broadcast_button.Bind(wx.EVT_BUTTON, self._on_retry_broadcast_clicked)
			self.retry_broadcast_button.Hide()
			root.Add(self.retry_broadcast_button, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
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
		self._command_field = CommandField(
			self.command_input, self._execute_command, lambda: self._focus_square(self._focused_square),
			self._present_command_result,
		)
		board_layout.Add(self.command_input, 0, wx.ALL | wx.EXPAND, 5)
		board_panel.SetSizer(board_layout)
		columns.Add(board_panel, 3, wx.ALL | wx.EXPAND, 8)
		controls = wx.ScrolledWindow(self, style=wx.VSCROLL)
		controls.SetScrollRate(0, 12)
		control_layout = wx.BoxSizer(wx.VERTICAL)
		navigation = wx.StaticBoxSizer(wx.VERTICAL, controls, label="Game navigation")
		navigation_row = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, callback in (
			("First position", "Go to the first available game position", "first_position"),
			("Previous game move", "Previous game move", "previous_move"),
			("Next game move", "Next game move", "next_move"),
			("Latest history", "Go to the latest position in available history", "latest_position"),
			("Return to Live", "Follow the latest available spectator position", "return_live"),
		):
			button = wx.Button(navigation.GetStaticBox(), label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=callback: self._execute_semantic_action(action))
			navigation_row.Add(button, 0, wx.RIGHT | wx.BOTTOM, 4)
			if callback == "first_position":
				self.first_position_button = button
			elif callback == "previous_move":
				self.previous_move_button = button
			elif callback == "next_move":
				self.next_move_button = button
			elif callback == "latest_position":
				self.latest_position_button = button
			else:
				self.return_live_button = button
		navigation.Add(navigation_row, 0, wx.ALL | wx.EXPAND, 5)
		control_layout.Add(navigation, 0, wx.ALL | wx.EXPAND, 5)
		self.status_info = wx.StaticText(controls, label="History export is loading")
		self.status_info.SetName("Spectator history availability")
		control_layout.Add(self.status_info, 0, wx.ALL | wx.EXPAND, 5)
		analysis = wx.StaticBoxSizer(wx.VERTICAL, controls, label="Engine analysis of viewed position")
		analysis_buttons = wx.BoxSizer(wx.HORIZONTAL)
		self._engine_analysis_controls = []
		self._engine_analysis_control_names = {}
		for label, name, callback in (
			("Analyze current position", "Enable automatic analysis of the viewed position", "analysis_start"),
			("Stop analysis", "Disable automatic analysis of the viewed position", "analysis_stop"),
		):
			button = wx.Button(analysis.GetStaticBox(), label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=callback: self._execute_semantic_action(action))
			if callback == "analysis_start":
				self._engine_analysis_controls.append(button)
				self._engine_analysis_control_names[button] = name
			elif callback == "analysis_stop":
				self.stop_analysis_button = button
			analysis_buttons.Add(button, 0, wx.RIGHT | wx.BOTTOM, 4)
		analysis.Add(analysis_buttons, 0, wx.ALL, 5)
		self.analysis_status = wx.StaticText(analysis.GetStaticBox(), label="Engine analysis is not running")
		self.analysis_status.SetName("Spectator engine analysis status")
		analysis.Add(self.analysis_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 5)
		candidates_label = "Spectator engine candidate lines"
		analysis.Add(wx.StaticText(analysis.GetStaticBox(), label=candidates_label), 0, wx.LEFT | wx.RIGHT, 5)
		self.engine_results = wx.ListBox(analysis.GetStaticBox(), name=candidates_label)
		self.engine_results.Bind(wx.EVT_LISTBOX, self._select_variation)
		analysis.Add(self.engine_results, 0, wx.ALL | wx.EXPAND, 5)
		pv_row = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, callback in (
			("Previous engine move", "Previous engine move", "analysis_prev_line"),
			("Next engine move", "Next engine move", "analysis_next_line"),
			("Return to starting position", "Return to the position where the line began", "analysis_return_line"),
		):
			button = wx.Button(analysis.GetStaticBox(), label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=callback: self._execute_semantic_action(action))
			pv_row.Add(button, 0, wx.RIGHT | wx.BOTTOM, 4)
			if label == "Previous engine move":
				self.previous_engine_move_button = button
			elif label == "Next engine move":
				self.next_engine_move_button = button
			else:
				self.return_engine_line_button = button
		analysis.Add(pv_row, 0, wx.ALL | wx.EXPAND, 5)
		control_layout.Add(analysis, 0, wx.ALL | wx.EXPAND, 5)
		save_button = wx.Button(controls, label="Save available PGN…")
		save_button.SetName("Save the observed Lichess game as PGN when export is available")
		save_button.Bind(wx.EVT_BUTTON, self._save_pgn)
		self.save_pgn_button = save_button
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
			show_engine_line=self._show_engine_line,
			can_analyze=self._can_edit_hypothetical,
			can_use_engine=self._can_analyze_mode,
			analyze_denial=lambda: self._source_capability_denial(
				Capability.HYPOTHETICAL_BRANCH_EDITING
			),
			engine_denial=lambda: self._source_capability_denial(Capability.ENGINE_RECOMMENDATIONS),
			can_play=lambda: False,
			get_source_session_id=lambda: (
				self.position_source.source_identity.source_id
				if self.position_source is not None
				else self._speech_session_id
			),
			announce_mode=lambda mode: self._announce(
				format_interaction_mode(mode), category=AnnouncementCategory.APPLICATION_STATE
			),
		)
		self.workspace_session = BoardWorkspaceSession(
			self._speech_session_id,
			self.analysis_modes,
			snapshot_provider=self._workspace_snapshot,
			before_mode_change=self._before_workspace_mode_change,
			before_branch_change=self._before_workspace_branch_change,
			on_branch_position_changed=self._on_workspace_branch_position_changed,
			start_exploration=self._start_branch_exploration,
			request_branch_analysis=self._analyze_branch_position,
			cycle_engine_variation=self._cycle_engine_variation,
			stop_analysis=self._stop_workspace_analysis,
			leave_line_preview=self._return_from_line_preview,
			format_line_summary=self._describe_line_summary,
			format_inspection=describe_inspection,
			format_line_details=self._describe_line_details,
			format_branch_choices=describe_branch_choices,
			fallback=self._execute_source_semantic_action,
			policy_revision=lambda: self.analysis_source.policy_service.revision,
			diagnostic_sink=self.analysis_job_manager.diagnostic_sink,
			line_history=self._line_history,
		)
		self._timer.Start(100)
		self._update_workspace_availability_controls()
		if self._broadcast_mode:
			self.session.mark_connecting()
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

	def apply_broadcast_game(
		self,
		game: BroadcastGame,
		*,
		authoritative_correction: bool = False,
	) -> None:
		if not self._broadcast_mode or self._closing or game.game_id != self.session.game_id:
			return
		if self._last_snapshot is not None and game.revision <= self._last_snapshot.revision:
			return
		snapshot = broadcast_game_snapshot(game)
		previous = self._last_snapshot
		was_displaying_live = previous is not None and self._is_displaying_live_source()
		history = SpectatorHistory(game.fens, game.uci_moves, None)
		installed = (
			self.cursor.replace_snapshot_with_history(snapshot, history)
			if authoritative_correction
			else self.cursor.install_snapshot_with_history(snapshot, history)
		)
		if not installed:
			return
		self.session.mark_connected()
		self.session.mark_synchronized()
		self._ensure_position_source()
		self._spectator_history = history
		self._pgn_text = game.pgn
		self._last_snapshot = snapshot
		self._render_position()
		self.game_info.SetLabel(f"{game.white} versus {game.black}, official broadcast game {game.game_id}")
		self.status_info.SetLabel("Validated live broadcast PGN history is available through the latest update.")
		if previous is None:
			self._announce(
				f"Official broadcast game loaded. {game.white} versus {game.black}. Latest available position: move "
				f"{snapshot.move_number}.",
				category=AnnouncementCategory.APPLICATION_STATE,
				event_id=f"broadcast-game-loaded:{game.game_id}",
				revision=game.revision,
			)
		else:
			announcement = plan_spectator_live_announcement(
				game_id=game.game_id,
				revision=game.revision,
				previous_turns=previous.turns,
				previous_fen=previous.fen,
				current_turns=snapshot.turns,
				current_fen=snapshot.fen,
				current_move_number=snapshot.move_number,
				following_live=was_displaying_live and self._is_displaying_live_source(),
				move_text=game.last_move_san or None,
				source_prefix="broadcast",
			)
			if announcement is not None:
				self._announce(
					announcement.text,
					category=announcement.category,
					event_id=announcement.event_id,
					revision=game.revision,
				)

	def _on_retry_broadcast_clicked(self, _event: wx.CommandEvent) -> None:
		if self._closing or self._on_retry_broadcast is None:
			return
		self._on_retry_broadcast()

	def set_broadcast_connection_status(
		self,
		status: str,
		*,
		retry_available: bool = False,
		retry_connecting: bool = False,
	) -> None:
		if self._broadcast_mode and not self._closing:
			self.connection_info.SetLabel(f"Broadcast connection: {status}")
			if self.retry_broadcast_button is not None:
				show_retry = retry_available or retry_connecting
				enable_retry = retry_available and not retry_connecting
				if (not show_retry or not enable_retry) and wx.Window.FindFocus() is self.retry_broadcast_button:
					self.square_buttons[self._focused_square].SetFocus()
				self.retry_broadcast_button.Show(show_retry)
				self.retry_broadcast_button.Enable(enable_retry)
				self.Layout()

	def _reconcile_export_history(self) -> None:
		if self._spectator_history is None or self._last_snapshot is None or self.cursor.view.history_available:
			return
		if not self.cursor.load_history(self._spectator_history, expected_fen=self._last_snapshot.fen):
			self.status_info.SetLabel("PGN does not contain the latest confirmed position. History remains unavailable.")
			return
		self.status_info.SetLabel("Validated PGN history is available through the latest confirmed position.")
		self._render_position()

	def _poll_stream(self, _event: wx.TimerEvent) -> None:
		connection = self.session.connection_state
		reconnected = (
			self._last_connection is SpectatorConnectionState.RECONNECTING
			and connection is SpectatorConnectionState.CONNECTED
		)
		announced_sync = False
		while self.stream is not None and (snapshot := self.stream.get_snapshot(timeout=0)) is not None:
			previous = self._last_snapshot
			was_displaying_live = previous is not None and self._is_displaying_live_source()
			self.cursor.update_live(snapshot)
			self._ensure_position_source()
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
			else:
				move = self._display_last_move()
				move_text = describe_move(move) if move is not None else (snapshot.last_move or None)
				announcement = plan_spectator_live_announcement(
					game_id=snapshot.game_id,
					revision=snapshot.revision,
					previous_turns=previous.turns,
					previous_fen=previous.fen,
					current_turns=snapshot.turns,
					current_fen=snapshot.fen,
					current_move_number=snapshot.move_number,
					following_live=was_displaying_live and self._is_displaying_live_source(),
					reconnected=reconnected,
					move_text=move_text,
					source_prefix="spectator",
				)
				if announcement is not None:
					if reconnected:
						announced_sync = True
					self._announce(
						announcement.text,
						category=announcement.category,
						event_id=announcement.event_id,
						revision=snapshot.revision,
					)
		connection = self.session.connection_state
		if connection is not self._last_connection:
			self._connection_revision += 1
			reason = self.stream.terminal_reason if self.stream is not None else None
			announcement = plan_spectator_connection_announcement(
				self._last_connection.value if self._last_connection is not None else None,
				connection.value,
				synchronized=self.session.synchronized,
				terminal_reason=reason.value if reason is not None else None,
				announced_sync=announced_sync,
			)
			if announcement is not None:
				self._announce(
					announcement.text,
					category=announcement.category,
					priority=announcement.priority,
					event_id=announcement.event_id,
					revision=self._connection_revision,
				)
			self._last_connection = connection
		status = connection.value.replace("_", " ")
		if connection is SpectatorConnectionState.CONNECTED:
			status += " and synchronized" if self.session.synchronized else " and awaiting the first confirmed position"
		self.connection_info.SetLabel(f"Spectator connection: {status}")

	@staticmethod
	def _player_label(player, color: str) -> str:
		name = player.name or player.username or color
		return f"{color} {name}" + (f", rating {player.rating}" if player.rating is not None else "")

	def _ensure_position_source(self) -> None:
		if self.position_source is not None:
			return
		source_type = OfficialBroadcastPositionSource if self._broadcast_mode else SpectatorPositionSource
		self.position_source = source_type(self.cursor)
		self.workspace_session.set_position_source(
			WorkspaceSourceBinding(
				self.position_source,
				history_navigator=self.position_source,
				default_mode_intent=self.position_source.default_mode_intent,
				play_ready=self.position_source.play_ready,
			),
			on_position_changed=self._on_workspace_source_position_changed,
		)
		analysis_allowed = self._analysis_mode_state.mode is InteractionMode.ANALYZE
		if not analysis_allowed and not self._analysis_denial_announced:
			self._analysis_denial_announced = True
			try:
				self.analysis_source.require_capability(Capability.HYPOTHETICAL_BRANCH_EDITING)
			except PolicyError as error:
				if error.reason_code is PolicyReasonCode.ACCOUNT_ACTIVE_COMPETITIVE_GAME:
					message = "Analyze mode is unavailable while your account has an active competitive game. View mode."
				elif error.reason_code is PolicyReasonCode.ACCOUNT_ACTIVITY_UNKNOWN:
					message = "Analyze mode is unavailable until Lichess account activity is confirmed. View mode."
				else:
					message = f"Analyze mode is unavailable for this spectator source. View mode. {error}"
				self.status_info.SetLabel(message)
				self._announce(
					message,
					category=AnnouncementCategory.APPLICATION_STATE,
					event_id="spectator-analysis-unavailable",
				)

	def _focused_button_coordinate(self) -> str | None:
		focused = wx.Window.FindFocus()
		return next((square for square, button in self.square_buttons.items() if button is focused), None)

	def _focus_square_button(self, coordinate: str) -> None:
		self.square_buttons[coordinate].SetFocus()

	def _set_square_accessible_name(self, coordinate: str, name: str) -> None:
		button = self.square_buttons[coordinate]
		button.SetName(name)
		if hasattr(button, "SetAccessibleName"):
			button.SetAccessibleName(name)
		elif coordinate in self._square_accessibility:
			self._square_accessibility[coordinate].name = name

	def _board_view(self) -> BoardViewDriver:
		view = getattr(self, "_view", None)
		if view is None:
			view = BoardViewDriver(
				self._focused_button_coordinate,
				self._focus_square_button,
				self._set_square_accessible_name,
				lambda text: self.position_info.SetLabel(text),
			)
			self._view = view
		return view

	def _derive_display_position(self) -> DisplayPosition:
		source_id = SourceIdentity(
			self.position_source.source_identity.source_id
			if self.position_source is not None
			else self._speech_session_id
		)
		if self._variation_navigator is not None:
			variation = self._variation_navigator.selected_variation
			display_cursor = f"{self._variation_root_position_id}:pv:{variation.rank}:{self._variation_navigator.current_ply}"
			display_kind = DisplayKind.ENGINE_PREVIEW
			fen = BoardState(self._variation_navigator.board).fen
		elif self._analysis_branch is not None and self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			display_cursor = self._analysis_branch.current_node.position_id
			display_kind = DisplayKind.ANALYSIS_BRANCH
			fen = BoardState(self._analysis_branch.board).fen
		elif self._view_snapshot_override is not None:
			display_cursor = self._view_snapshot_override.position_id
			display_kind = DisplayKind.SOURCE
			fen = self._view_snapshot_override.fen
		elif self.analysis_source.position_id != self.cursor.position_id:
			display_cursor = self.analysis_source.position_id
			display_kind = DisplayKind.SOURCE
			fen = self.analysis_source.fen
		else:
			view = self.cursor.view
			display_cursor = view.position_id
			display_kind = DisplayKind.SOURCE
			fen = view.fen
		return DisplayPosition(
			PositionRef(source_id, display_cursor, fen),
			self._focused_square,
			self._white_at_bottom,
			display_kind,
		)

	def _derive_display_board(self) -> BoardState:
		"""Keep the move stack when the displayed subject has one, so last-move speech matches."""
		if self._variation_navigator is not None:
			return BoardState(self._variation_navigator.board)
		if self._analysis_branch is not None and self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			return BoardState(self._analysis_branch.board)
		return BoardState(self._derive_display_position().position.fen)

	def _display_last_move(self):
		"""The move before the displayed position, from that position's own subject."""
		return last_move_of_display(
			self._display_board,
			kind=self._derive_display_position().kind,
			cursor_move=self.cursor.last_move_record,
		)

	def _analysis_root_fen(self) -> str | None:
		result = self._analysis_result
		return result.fen if result is not None else None

	def _describe_line_summary(self, line) -> str:
		return self._engine_presenter.exploration_line(line, self._analysis_root_fen())

	def _describe_line_details(self, line) -> str:
		return self._engine_presenter.line_details(line, self._analysis_root_fen())

	def _is_displaying_live_source(self) -> bool:
		if not self.cursor.position_available:
			return False
		if self._analysis_mode_state.mode is not InteractionMode.VIEW:
			return False
		if not self.cursor.view.following_live:
			return False
		if self._variation_navigator is not None:
			return False
		if self._view_snapshot_override is not None:
			return False
		return self.analysis_source.position_id == self.cursor.position_id

	def _render_position(self, *, focus_board: bool = False) -> None:
		try:
			view = self.cursor.view
		except RuntimeError:
			return
		display = self._derive_display_position()
		self._display_board = self._derive_display_board()
		if self._variation_navigator is not None:
			view_text = f"Temporary engine variation, ply {self._variation_navigator.current_ply}. "
		elif self._analysis_branch is not None and self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			board = self._display_board.board
			view_text = (
				f"Analyze branch, move {board.fullmove_number}, "
				f"{'white' if board.turn else 'black'} to move."
			)
		elif self._view_snapshot_override is not None:
			view_text = "Restored viewed source position."
		elif self.analysis_source.position_id != self.cursor.position_id:
			board = self._display_board.board
			view_text = f"Engine analysis position, move {board.fullmove_number}, {'white' if board.turn else 'black'} to move."
		else:
			move = self._display_last_move()
			if move is not None:
				view_text = format_history_move(move)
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
		apply_display_projection(
			self._board_view(),
			display,
			board=self._display_board,
			squares=self.square_buttons,
			focus_board=focus_board,
		)
		self._board_view().update_summary(view_text)
		self._update_workspace_availability_controls()
		self._update_engine_line_controls()
		self._update_history_controls()
		self._update_engine_analysis_controls()
		self.save_pgn_button.Enable(self._spectator_history is not None)

	def _update_engine_analysis_controls(self) -> None:
		if not hasattr(self, "stop_analysis_button"):
			return
		controls = project_engine_analysis_controls(
			automatic_enabled=self.engine_controller.auto_analysis_enabled,
			branch_auto_enabled=self._branch_analysis_auto,
			branch_search_active=self._branch_analysis_search_id is not None,
			exploration_active=self.engine_exploration.has_active_job,
			search_status=self.engine_service.get_analysis_status(),
		)
		self.stop_analysis_button.Enable(controls.stop_enabled)

	def _update_engine_line_controls(self) -> None:
		if not hasattr(self, "previous_engine_move_button"):
			return
		controls = project_engine_line_controls(self._variation_navigator)
		changed = False
		for button, visible, enabled in (
			(self.previous_engine_move_button, controls.visible, controls.previous_enabled),
			(self.next_engine_move_button, controls.visible, controls.next_enabled),
			(self.return_engine_line_button, controls.visible, controls.return_enabled),
		):
			changed = self._set_control_visibility(button, visible, self.engine_results) or changed
			button.Enable(enabled)
		if changed:
			self.previous_engine_move_button.GetParent().Layout()

	def _set_control_visibility(self, control: wx.Window, visible: bool, fallback: wx.Window) -> bool:
		if control.IsShown() == visible:
			return False
		if not visible and control.HasFocus():
			fallback.SetFocus()
		control.Show(visible)
		return True

	def _update_history_controls(self) -> None:
		if not hasattr(self, "first_position_button"):
			return
		try:
			view = self.cursor.view
		except RuntimeError:
			return
		state = HistoryState(
			current_index=view.ply,
			last_index=view.ply + view.plies_behind_live,
			following_live=view.following_live,
			available=view.history_available,
			live_available=True,
		)
		controls = project_history_controls(state)
		self.first_position_button.Enable(controls.first_enabled)
		self.previous_move_button.Enable(controls.previous_enabled)
		self.next_move_button.Enable(controls.next_enabled)
		self.latest_position_button.Enable(controls.latest_enabled)
		self.return_live_button.Enable(controls.live_enabled)

	def _update_workspace_availability_controls(self) -> None:
		if not hasattr(self, "workspace_session"):
			return
		if not self.cursor.position_available:
			allowed = False
			reason = "waitingForPosition"
		else:
			availability = self.workspace_session.availability()
			allowed = availability.is_enabled(WorkspaceOperation.ENGINE_ANALYSIS)
			reason = availability.denial_reason(WorkspaceOperation.ENGINE_ANALYSIS)
		for control in getattr(self, "_engine_analysis_controls", ()):
			control.Enable(allowed)
			name = self._engine_analysis_control_names[control]
			control.SetName(name if allowed else f"{name}; unavailable: {reason or 'policyRestricted'}")
		if hasattr(self, "engine_results"):
			self.engine_results.Enable(allowed)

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

	def _workspace_snapshot(self, revision: int) -> WorkspaceSnapshot:
		source_fen, source_cursor = self._mode_source_position()
		source_id = SourceIdentity(
			self.position_source.source_identity.source_id
			if self.position_source is not None
			else self._speech_session_id
		)
		source = PositionRef(source_id, source_cursor, source_fen)
		return WorkspaceSnapshot(
			self._speech_session_id,
			revision,
			source,
			self._derive_display_position(),
			self._analysis_mode_state.mode,
		)

	def _before_workspace_mode_change(self, mode: InteractionMode) -> None:
		self.engine_controller.stop_analysis()
		if mode is not InteractionMode.ANALYZE:
			self._branch_analysis_auto = False
			self.engine_exploration.cancel()
			self._stop_branch_analysis()

	def _before_workspace_branch_change(self) -> None:
		self.engine_exploration.cancel()
		self._stop_branch_analysis()
		self._leave_variation()

	def _on_workspace_branch_position_changed(self, node: AnalysisNode) -> None:
		self._analysis_move_origin = None
		self._analysis_square = node.destination_square or self._analysis_square
		self._focused_square = self._analysis_square
		self._render_position()
		self._branch_position_changed()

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
		self._branch_position_changed()

	def _show_engine_line(self, viewer: EngineLineViewer) -> None:
		if not self._can_analyze_mode():
			self.analysis_modes.clear_exploration_lines()
			self._variation_navigator = None
			self._render_position()
			return
		if self._variation_navigator is None:
			self._selection_before_variation = self._focused_square
		self._variation_navigator = viewer
		self._variation_root_fen = viewer.root_fen
		self._variation_root_position_id = viewer.source_position_id
		self._variation_from_branch = self.analysis_modes.engine_line_origin_branch is not None
		if not self._variation_from_branch:
			self._sync_variation_analysis_position(clear_results=viewer.current_ply > 0)
		self._render_position()

	def _can_analyze_mode(self) -> bool:
		try:
			self.analysis_source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
			return True
		except PolicyError:
			return False

	def _can_edit_hypothetical(self) -> bool:
		try:
			self.analysis_source.require_capability(Capability.HYPOTHETICAL_BRANCH_EDITING)
			return True
		except PolicyError:
			return False

	def _source_capability_denial(self, capability: Capability) -> PolicyError:
		try:
			self.analysis_source.require_capability(capability)
		except PolicyError as error:
			return error
		return PolicyError(f"{capability.value} is not available for this source.")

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

	@property
	def _branch_analysis_search_id(self) -> str | None:
		return self.analysis_orchestrator.active_search_id

	def _on_view_position_changed(self) -> None:
		if self._closing or not hasattr(self, "engine_results"):
			return
		if hasattr(self, "analysis_modes"):
			self.analysis_modes.clear_exploration_lines()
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
			if not self._guard_hypothetical_mode():
				return
			self._activate_analysis_square()
			return
		self._announce(
			format_square(self._display_board, coordinate),
			kind=FeedbackKind.USER_QUERY,
		)

	def _activate_analysis_square(self) -> None:
		if self._variation_navigator is not None:
			self._announce("Engine variations are read only. Return to the branch position before making a move.")
			return
		if not self._guard_hypothetical_mode():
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
		result = self.workspace_session.dispatch(BoardCommand("move", move.uci()))
		if result.message:
			self._announce(result.message, category=AnnouncementCategory.USER_REQUESTED)

	def _focus_square(self, coordinate: str) -> None:
		button = self.square_buttons[coordinate]
		self._focused_square = coordinate
		if self._analysis_branch is not None and self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			self._analysis_square = coordinate
		button.SetFocus()

	def _on_key(self, event: wx.KeyEvent) -> None:
		if self.FindFocus() is self.command_input:
			self._command_field.on_key(event)
			return
		if isinstance(self.FindFocus(), wx.TextCtrl):
			event.Skip()
			return
		if event.GetKeyCode() == wx.WXK_ESCAPE and self.FindFocus() not in self.square_buttons.values():
			if self._variation_navigator is not None:
				self._execute_semantic_action("analysis_return_line")
			else:
				self.Close()
			return
		board_focused = self.FindFocus() in self.square_buttons.values()
		engine_controls_focused = self.FindFocus() in {
			getattr(self, "engine_toggle_button", None),
			getattr(self, "engine_results", None),
			getattr(self, "analysis_status", None),
		}
		action = map_board_gesture(
			key_gesture_from_event(event, wx_special_key_map(wx)),
			board_focused=board_focused,
			command_focused=False,
			spectator_mode=True,
			engine_controls_focused=engine_controls_focused,
			line_preview_open=self._variation_navigator is not None,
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
				kind=FeedbackKind.USER_QUERY,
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
		elif (command := action.workspace_command) is not None:
			self._run_workspace_command(command)
		elif action.name == "cycle_piece":
			self._cycle_piece(action.argument, reverse=False)
		elif action.name == "cycle_piece_reverse":
			self._cycle_piece(action.argument, reverse=True)
		elif action.name in {"navigate_rank", "navigate_file"}:
			previous = self._focused_square
			target = action.rank_or_file_target(previous)
			self._focus_square(target)
			if target == previous:
				self._announce(format_square(self._display_board, target))

	def _execute_command(self, command: BoardCommand) -> bool | CommandResult:
		if command.kind is CommandKind.BOARD:
			if command.argument is not None:
				if command.argument not in self.square_buttons:
					raise ValueError("Board square must be a1 through h8")
				self._focused_square = command.argument
				if self._analysis_branch is not None and self._analysis_mode_state.mode is InteractionMode.ANALYZE:
					self._analysis_square = command.argument
			return CommandResult(True, True, focus_target="board")
		if command.kind is CommandKind.HELP:
			self._announce(format_command_help(command.argument, available_topics=frozenset({
				"board", "navigation", "modes", "analysis", "exploration",
				"results", "branches", "inspection", "game", "help",
			})))
			return True
		if (
			command.category is not None
			and command.category is not CommandCategory.GAME_INFORMATION
			and command.kind not in {CommandKind.BOARD, CommandKind.PIECES, CommandKind.SCAN}
		):
			return self.workspace_session.dispatch(command)
		raise ValueError("That command is unavailable in the read-only spectator workspace.")

	def _execute_semantic_action(self, name: str, argument: str | None = None) -> bool:
		return self._run_workspace_command(BoardCommand(name, argument))

	def _run_workspace_command(self, command: BoardCommand) -> bool:
		result = self.workspace_session.dispatch(command)
		self._present_command_result(result)
		return result.accepted

	def _present_command_result(self, result: CommandResult) -> None:
		"""Open a move list when the command produced one, otherwise speak its message."""
		if result.document is not None:
			present_move_document(result.document, self._announce)
			return
		message = format_command_result(result)
		if message:
			self._announce(message)

	def _line_history(self) -> LineHistory:
		"""Moves already played before the selected line, from the exported spectator history."""
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			branch = self.analysis_modes.active_branch
			if branch is not None:
				return branch_line_history(branch)
		history = self._spectator_history
		if history is None or not history.fens:
			return LineHistory()
		ply = min(self.cursor.view.ply, len(history.moves))
		return LineHistory.from_uci(history.fens[0], history.moves[:ply])

	def _execute_source_semantic_action(self, command: BoardCommand) -> bool | CommandResult:
		name, argument = command.name, command.argument
		if name == "move":
			raise ValueError("Moves cannot be submitted from Watch Game. Switch to Analyze mode for hypothetical moves.")
		if name == "first_position":
			return self._first_position()
		if name == "previous_move":
			return self._previous_move()
		if name == "next_move":
			return self._next_move()
		if name == "latest_position":
			return self._latest_position()
		if name == "return_live":
			return self._return_live()
		if name == "analysis_eval":
			return self._announce_evaluation()
		if name == "analysis_best":
			return self._announce_best_move(int(argument) if argument else 1)
		if name == "analysis_play_best":
			self._announce("Watched game positions are read only. Switch to Analyze to apply a hypothetical engine move.")
			return False
		if name == "analysis_start":
			if self.engine_controller.auto_analysis_enabled or self._branch_analysis_auto:
				self._announce("Automatic analysis is already enabled.")
			else:
				self._start_analysis()
			return True
		if name == "toggle_engine_analysis":
			self._toggle_analysis()
			return True
		return False

	def _on_workspace_source_position_changed(
		self, command: BoardCommand, _position: PositionRef, was_following_live: bool
	) -> None:
		self._view_snapshot_override = None
		self._leave_variation()
		if command.name == "return_live":
			self.analysis_source.set_analysis_position(None, None)
		focus_board = command.name == "return_live" and self._focused_button_coordinate() is not None
		self._render_position(focus_board=focus_board)
		if command.name == "return_live":
			self._announce(
				"Following the latest available position."
				if was_following_live
				else "Returned to live position."
			)
		else:
			self._announce_view()

	def _start_branch_exploration(self, name: str, request: ExplorationRequest) -> bool:
		try:
			if self._analysis_mode_state.mode not in {InteractionMode.VIEW, InteractionMode.ANALYZE}:
				raise ValueError("Engine lines can be inspected in View or Analyze mode")
			if not self._guard_analysis_mode():
				return False
			viewer = self._variation_navigator
			branch = (
				self.analysis_modes.active_branch
				if self._analysis_mode_state.mode is InteractionMode.ANALYZE
				else None
			)
			if self._analysis_mode_state.mode is InteractionMode.ANALYZE and branch is None:
				raise ValueError("Analysis branch is unavailable")
			if branch is not None and not self._can_edit_hypothetical():
				raise self._source_capability_denial(Capability.HYPOTHETICAL_BRANCH_EDITING)
			source_fen, source_position_id = self._mode_source_position()
			origin = resolve_exploration_origin(
				viewer=viewer,
				branch=branch,
				source_board=chess.Board(source_fen),
				source_position_id=source_position_id,
			)
			if origin.preview is None:
				self._leave_variation()
				self.analysis_modes.clear_exploration_lines()
			preview = origin.preview
			root_board = origin.board
			root_fen = origin.root_fen
			position_id = origin.position_id
			base_node_id = origin.base_node_id
			source_identity = branch.source_session_id if branch is not None else self.analysis_source.source_identity
			authorization_context = self.analysis_source.context
			policy_revision = self._account_guard.policy_service.engine_authorization_revision(
				authorization_context
			)
			plies = request.plies
			self.engine_controller.stop_analysis()
			is_current = lambda searched_position_id: (
				self.analysis_source.context is authorization_context
				and self._account_guard.policy_service.engine_authorization_revision(authorization_context)
				== policy_revision
				and (
					branch.source_session_id == source_identity
					if branch is not None
					else self.analysis_source.source_identity == source_identity
				)
				and (preview is None or preview.is_current(self._variation_navigator))
				and self._exploration_origin_is_current(
					branch, root_fen, position_id, searched_position_id
				)
			)
			callback = lambda result: wx.CallAfter(
				self._apply_exploration_result,
				root_fen,
				position_id,
				branch,
				base_node_id,
				policy_revision,
				source_identity,
				authorization_context,
				result,
				preview,
			)
			if request.line_count is not None:
				count = request.line_count
				snapshot = self._engine_settings.current()
				request_speech = self._engine_presenter.exploration_request(
					(), plies, line_count=count, continued_from_ply=origin.continued_from_ply
				)
				self.analysis_orchestrator.start_exploration(
					root_board,
					position_id,
					snapshot.options,
					source_identity=source_identity,
					authorization_context=authorization_context,
					policy_revision=policy_revision,
					requested_plies=plies,
					budgets=snapshot.exploration_budgets,
					line_count=count,
					authorize=self._can_analyze_mode,
					is_current=is_current,
					callback=callback,
				)
			else:
				rank_path = request.rank_path
				snapshot = self._engine_settings.current()
				request_speech = self._engine_presenter.exploration_request(
					rank_path, plies, continued_from_ply=origin.continued_from_ply
				)
				self.analysis_orchestrator.start_exploration(
					root_board,
					position_id,
					snapshot.options,
					source_identity=source_identity,
					authorization_context=authorization_context,
					policy_revision=policy_revision,
					requested_plies=plies,
					budgets=snapshot.exploration_budgets,
					rank_path=rank_path,
					authorize=self._can_analyze_mode,
					is_current=is_current,
					callback=callback,
				)
			self._announce(request_speech, category=AnnouncementCategory.APPLICATION_STATE)
			return True
		except (PolicyError, ValueError, RuntimeError) as error:
			self._announce(describe_feedback_error(error))
			return False

	def _analyze_branch_position(self, action: str, rank: int = 1) -> bool:
		if self._closing:
			return False
		branch = self._analysis_branch
		if branch is None:
			self._announce("Analysis is not allowed for this source position.")
			return False
		if not self._guard_analysis_mode():
			return False
		if not self._can_edit_hypothetical():
			self._announce(str(self._source_capability_denial(Capability.HYPOTHETICAL_BRANCH_EDITING)))
			return False
		self.engine_exploration.cancel()
		self.engine_controller.stop_analysis()
		self._stop_branch_analysis()
		position_id = branch.position_id
		root_fen = branch.current_fen
		authorization_context = self.analysis_source.context
		policy_revision = self._account_guard.policy_service.engine_authorization_revision(authorization_context)
		source_identity = branch.source_session_id
		try:
			self.analysis_orchestrator.start_branch_analysis(
				root_fen,
				position_id,
				self._engine_settings.current().options,
				source_identity=source_identity,
				authorization_context=authorization_context,
				policy_revision=policy_revision,
				deliver=lambda ticket, result: wx.CallAfter(
					self._apply_branch_analysis,
					ticket,
					branch,
					position_id,
					root_fen,
					action,
					rank,
					policy_revision,
					result,
				),
			)
			return True
		except (PolicyError, ValueError, RuntimeError) as error:
			self._announce(describe_feedback_error(error))
			return False

	def _stop_branch_analysis(self) -> None:
		self.analysis_orchestrator.cancel()

	def _on_policy_revision_changed(self, _revision: int) -> None:
		if not self._closing:
			wx.CallAfter(self._cancel_policy_bound_searches)

	def _cancel_policy_bound_searches(self) -> None:
		if self._closing:
			return
		was_analyzing = self._analysis_mode_state.mode is InteractionMode.ANALYZE
		authorization = self.analysis_modes.reconcile_authorizations()
		engine_allowed = authorization.engine_recommendations_allowed
		analyze_allowed = authorization.hypothetical_editing_allowed
		if not engine_allowed or (was_analyzing and not analyze_allowed):
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
		if not engine_allowed:
			self._analysis_result = None
			self.engine_results.Clear()
			self._leave_variation()
			try:
				self.analysis_source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
			except PolicyError as error:
				self.analysis_status.SetLabel(str(error))
		if was_analyzing and not analyze_allowed:
			self._announce(
				str(self._source_capability_denial(Capability.HYPOTHETICAL_BRANCH_EDITING)),
				category=AnnouncementCategory.APPLICATION_STATE,
				event_id="spectator-analysis-policy-revoked",
				revision=self._account_guard.policy_service.revision,
			)
		self._update_workspace_availability_controls()

	def _apply_branch_analysis(
		self, ticket, branch, position_id, root_fen, action, rank, policy_revision, result: AnalysisResult
	) -> None:
		source_current = (
			self._analysis_branch is branch
			and branch.position_id == position_id
			and branch.current_fen == root_fen
			and branch.source_session_id == ticket.source_identity
			and self._analysis_mode_state.mode is InteractionMode.ANALYZE
		)
		decision = self._account_guard.policy_service.evaluate(
			PolicyRequest(
				action=PolicyAction.ENGINE_RESULT_PRESENTATION,
				context=self.analysis_source.context,
				source_capabilities=frozenset({Capability.ENGINE_RECOMMENDATIONS}),
			)
		)
		engine_policy_revision = self._account_guard.policy_service.engine_authorization_revision(
			self.analysis_source.context
		)
		authorized = (
			decision.allowed
			and self._account_guard.policy_service.is_engine_decision_current(
				decision, self.analysis_source.context
			)
			and engine_policy_revision == policy_revision == ticket.policy_revision
			and ticket.authorization_context == self.analysis_source.context.value
		)
		disposition = self.analysis_orchestrator.accepts_result(
			ticket,
			result,
			expected_fen=root_fen,
			expected_position_id=position_id,
			current_source_identity=branch.source_session_id,
			authorization_context=self.analysis_source.context,
			policy_revision=engine_policy_revision,
			authorized=authorized,
			source_current=source_current,
		)
		if disposition is AnalysisResultDisposition.REJECTED:
			return
		if (
			self._closing or self._analysis_branch is not branch or branch.position_id != position_id
			or self._analysis_mode_state.mode is not InteractionMode.ANALYZE
			or self._account_guard.policy_service.engine_authorization_revision(self.analysis_source.context)
			!= policy_revision
			or not self._can_edit_hypothetical()
		):
			return
		if not self._guard_analysis_mode():
			return
		if disposition is AnalysisResultDisposition.CANCELLED:
			return
		if result.status is not AnalysisStatus.COMPLETE:
			self._announce(describe_engine_error(result.error.code) if result.error else "Engine analysis failed.")
			return
		self.analysis_modes.analysis_workspace.attach_evaluation(branch, result)
		self._analysis_result = result
		self.engine_results.Set([self._engine_presenter.variation(variation, result.fen) for variation in result.variations])
		if result.variations:
			self.engine_results.SetSelection(0)
		if action == "play_best":
			if not result.variations or not result.variations[0].uci_moves:
				self._announce("No best move is available from the current analysis.")
				return
			move_result = self.workspace_session.dispatch(
				BoardCommand("analysis_engine_move", result.variations[0].uci_moves[0])
			)
			if not move_result.accepted:
				self._announce(move_result.message or "Could not apply the engine move to the analysis branch.")
				return
			self._announce(f"{describe_move(move_result.move)}." if move_result.move is not None else "The engine move was added to the analysis branch.")
			return
		if action == "evaluation":
			self._announce(
				self._engine_presenter.evaluation(result.variations[0], explicit=True)
				if result.variations
				else "Evaluation unavailable."
			)
		else:
			variation = variation_by_rank(result.variations, rank)
			self._announce(
				self._engine_presenter.variation(variation, result.fen)
				if variation
				else f"Choice {rank} is unavailable for this position."
			)

	def _apply_exploration_result(
		self,
		root_fen: str,
		position_id: str,
		branch: AnalysisBranch | None,
		base_node_id: str | None,
		policy_revision: int,
		source_identity: str,
		authorization_context: GameContext,
		result: ExplorationResult,
		preview: PreviewCursor | None = None,
	) -> None:
		source_identity_is_current = (
			branch.source_session_id == source_identity
			if branch is not None
			else self.analysis_source.source_identity == source_identity
		)
		job_is_current = self.analysis_orchestrator.exploration_job_is_current(
			result.job_id,
			source_identity=source_identity,
			position_id=position_id,
			authorization_context=authorization_context,
			policy_revision=policy_revision,
			current=source_identity_is_current,
		)
		if (
			self._closing or not job_is_current or not source_identity_is_current
			or preview is not None and not preview.is_current(self._variation_navigator)
			or result.source_position_id != position_id
			or self.analysis_source.context is not authorization_context
			or self._account_guard.policy_service.engine_authorization_revision(authorization_context)
			!= policy_revision
			or not self._exploration_origin_is_current(branch, root_fen, position_id, result.source_position_id)
			or not self._can_analyze_mode()
			or branch is not None and not self._can_edit_hypothetical()
		):
			return
		if result.error:
			self._announce(self._engine_presenter.exploration_summary(result))
			return
		if preview is not None:
			result = preview.attach_continuation(result)
			self._leave_variation()
			self.analysis_modes.clear_exploration_lines()
		self.analysis_modes.set_exploration_lines(
			result,
			root_fen=root_fen,
			position_id=position_id,
			origin_branch=branch,
			base_node_id=base_node_id,
		)
		self._announce(self._engine_presenter.exploration_summary(result))

	def _exploration_origin_is_current(
		self,
		branch: AnalysisBranch | None,
		root_fen: str,
		position_id: str,
		searched_position_id: str,
	) -> bool:
		if searched_position_id != position_id or not self._can_analyze_mode():
			return False
		if branch is None:
			return (
				self._analysis_mode_state.mode is InteractionMode.VIEW
				and self._mode_source_position() == (root_fen, position_id)
			)
		return (
			self._analysis_mode_state.mode is InteractionMode.ANALYZE
			and self.analysis_modes.active_branch is branch
			and branch.position_id == position_id
			and branch.current_fen == root_fen
		)

	def _guard_analysis_mode(self) -> bool:
		try:
			self.analysis_modes.require_engine_access()
		except PolicyError as error:
			self._branch_analysis_auto = False
			self.engine_controller.stop_analysis()
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self._variation_navigator = None
			self._variation_from_branch = False
			self._variation_root_fen = None
			self._variation_root_position_id = None
			self.analysis_source.set_analysis_position(None, None)
			self._render_position()
			self._announce(describe_feedback_error(error))
			return False
		return True

	def _guard_hypothetical_mode(self) -> bool:
		try:
			self.analysis_modes.require_analyze()
		except PolicyError as error:
			self._branch_analysis_auto = False
			self.engine_controller.stop_analysis()
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self._variation_navigator = None
			self._variation_from_branch = False
			self._variation_root_fen = None
			self._variation_root_position_id = None
			self.analysis_source.set_analysis_position(None, None)
			self._render_position()
			self._announce(describe_feedback_error(error))
			return False
		return True

	def _branch_position_changed(self) -> None:
		branch = self.analysis_modes.active_branch
		result = branch.current_node.evaluation if branch is not None and self._can_analyze_mode() else None
		self._analysis_result = result
		if result is None:
			self.engine_results.Clear()
		else:
			self.engine_results.Set([self._engine_presenter.variation(variation, result.fen) for variation in result.variations])
			if result.variations:
				self.engine_results.SetSelection(0)
		if (
			self._branch_analysis_auto
			and self._analysis_mode_state.mode is InteractionMode.ANALYZE
			and self._can_analyze_mode()
		):
			self._analyze_branch_position("evaluation")

	def _announce(
		self,
		message: str,
		*,
		category: AnnouncementCategory | None = None,
		priority: AnnouncementPriority | None = None,
		kind: FeedbackKind | None = None,
		event_id: str | None = None,
		revision: int | str | None = None,
	) -> None:
		if kind is not None:
			kind_category, kind_priority = feedback_level(kind)
			category = kind_category if category is None else category
			priority = kind_priority if priority is None else priority
		category = AnnouncementCategory.GAME_EVENT if category is None else category
		priority = AnnouncementPriority.NORMAL if priority is None else priority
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

	def _previous_move(self) -> bool:
		self._view_snapshot_override = None
		if not self.cursor.previous_move():
			self._announce("Earlier game history is unavailable.")
			return False
		self._leave_variation()
		self._render_position()
		self._announce_view()
		return True

	def _next_move(self) -> bool:
		self._view_snapshot_override = None
		if not self.cursor.next_move():
			self._announce("No later position is available in the exported game history.")
			return False
		self._leave_variation()
		self._render_position()
		self._announce_view()
		return True

	def _first_position(self) -> bool:
		self._view_snapshot_override = None
		if self.cursor.first_position():
			self._leave_variation()
			self._render_position()
			self._announce_view()
			return True
		else:
			self._announce("Full move history is unavailable.")
			return False

	def _latest_position(self) -> bool:
		self._view_snapshot_override = None
		if self.cursor.latest_position():
			self._leave_variation()
			self._render_position()
			self._announce_view()
			return True
		else:
			self._announce("Full move history is unavailable.")
			return False

	def _return_live(self) -> bool:
		self._view_snapshot_override = None
		was_reviewing = not self.cursor.view.following_live
		if self.cursor.return_to_live():
			self._leave_variation()
			self._render_position(focus_board=self._focused_button_coordinate() is not None)
			self._announce("Returned to live position." if was_reviewing else "Following the latest available position.")
			return True
		self._announce("Live position is unavailable.")
		return False

	def _announce_view(self) -> None:
		view = self.cursor.view
		move = self._display_last_move()
		if move is not None:
			self._announce(format_history_move(move), kind=FeedbackKind.USER_QUERY)
		elif view.history_available:
			self._announce("Starting position.", kind=FeedbackKind.USER_QUERY)
		elif view.following_live:
			self._announce(
				f"Latest available position: move {view.full_move_number}, {view.side_to_move} to move.",
				kind=FeedbackKind.USER_QUERY,
			)
		else:
			self._announce("Move details are unavailable for this position.", kind=FeedbackKind.USER_QUERY)

	def _announce_last_move(self) -> None:
		move = self._display_last_move()
		if move is not None:
			self._announce(format_move_announcement(move, self._display_board), kind=FeedbackKind.USER_QUERY)
		elif self._last_snapshot is not None and self._last_snapshot.fen == self._display_board.fen and self._last_snapshot.last_move:
			self._announce(format_coordinate_move(self._last_snapshot.last_move), kind=FeedbackKind.USER_QUERY)
		else:
			self._announce("Last move details are unavailable for this position.", kind=FeedbackKind.USER_QUERY)

	def _announce_capture(self) -> None:
		move = self._display_last_move()
		if move is not None and move.captured_piece:
			self._announce(f"Captured {move.captured_piece}.", kind=FeedbackKind.USER_QUERY)
		elif move is not None:
			self._announce("No piece was captured on the last move.", kind=FeedbackKind.USER_QUERY)
		elif self._last_snapshot is not None and self._last_snapshot.fen == self._display_board.fen:
			if self._last_snapshot.last_move_capture is True:
				self._announce("A piece was captured on the last move.", kind=FeedbackKind.USER_QUERY)
			elif self._last_snapshot.last_move_capture is False:
				self._announce("No piece was captured on the last move.", kind=FeedbackKind.USER_QUERY)
			else:
				self._announce("Capture details are unavailable for the last move.", kind=FeedbackKind.USER_QUERY)
		else:
			self._announce("Capture details are unavailable for the last move.", kind=FeedbackKind.USER_QUERY)

	def _announce_legal_moves(self, *, captures_only: bool) -> None:
		moves = legal_variation_moves(self._display_board.board, self._focused_square, captures_only=captures_only)
		if moves:
			label = "Legal captures" if captures_only else "Legal moves"
			self._announce(f"{label} from {self._focused_square}: " + ", ".join(moves), kind=FeedbackKind.USER_QUERY)
		else:
			self._announce(
				"No legal captures." if captures_only else "No legal moves from this square.",
				kind=FeedbackKind.USER_QUERY,
			)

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
			self._announce("Clock information is unavailable for this position.", kind=FeedbackKind.USER_QUERY)
			return
		self._announce(
			f"White {self._format_clock(snapshot.white_centiseconds)}. "
			f"Black {self._format_clock(snapshot.black_centiseconds)}.",
			kind=FeedbackKind.USER_QUERY,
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
					kind=FeedbackKind.USER_QUERY,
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
			self._update_engine_analysis_controls()
			position_board = chess.Board(self.analysis_source.fen)
			self.engine_controller.enable_auto_analysis(
				lambda: self._engine_settings.current().options,
				callback=lambda result: wx.CallAfter(self._on_engine_result, result),
			)
			self._announce(
				f"Analyzing viewed position, move {position_board.fullmove_number}."
			)
		except PolicyError as error:
			self._announce(describe_feedback_error(error))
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

	def _stop_workspace_analysis(self) -> bool:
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
			return True
		self._stop_branch_analysis()
		self._stop_analysis(exploration_stopped=exploration_stopped)
		return True

	def _stop_analysis(self, _event: wx.CommandEvent | None = None, *, exploration_stopped: bool = False) -> None:
		stopped = self.engine_controller.stop_analysis() or exploration_stopped
		self._pending_engine_action = None
		self.analysis_status.SetLabel("Stopping analysis" if stopped else "No analysis is running")
		self._announce("Stopping engine analysis." if stopped else "No engine analysis is running.")
		self._update_engine_analysis_controls()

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
				self._announce(
					"Engine analysis is running. Your request will be announced when it finishes.",
					kind=FeedbackKind.BACKGROUND_PROGRESS,
				)
			else:
				self._announce("No current engine analysis is available for this viewed position.")
			return None
		return result

	def _announce_evaluation(self) -> bool:
		result = self._current_result(pending_action="evaluation")
		if result and result.variations:
			self._announce(
				self._engine_presenter.evaluation(result.variations[0], explicit=True),
				kind=FeedbackKind.USER_QUERY,
			)
			return True
		return self._pending_engine_action == "evaluation"

	def _announce_best_move(self, rank: int = 1) -> bool:
		result = self._current_result(pending_action=f"best_move:{rank}")
		if result is None:
			return self._pending_engine_action == f"best_move:{rank}"
		if not result.variations:
			self._announce("No best move is available for this viewed position.")
			return False
		variation = variation_by_rank(result.variations, rank)
		if variation is None:
			self._announce(
				f"Only {len(result.variations)} candidate moves are available for this position; choice {rank} is unavailable."
			)
			return False
		if not variation.san_moves:
			self._announce(f"Choice {rank} is unavailable.")
			return False
		self._announce(
			self._engine_presenter.best_move(variation, result.fen),
			kind=FeedbackKind.USER_QUERY,
		)
		return True

	def _on_engine_result(self, result: AnalysisResult) -> None:
		if self._closing or not self.engine_controller.is_result_current(result):
			return
		self._update_engine_analysis_controls()
		self.analysis_status.SetLabel(result.status.value.replace("_", " ").capitalize())
		if result.status is AnalysisStatus.ERROR:
			self._pending_engine_action = None
			self._announce(describe_engine_error(result.error.code) if result.error else "Engine analysis failed.")
		elif result.status is AnalysisStatus.CANCELLED:
			self._pending_engine_action = None
			self._announce("Analysis stopped.")
		elif result.variations:
			self._analysis_result = result
			self.engine_results.Set([self._engine_presenter.variation(line, result.fen) for line in result.variations])
			pending_action = self._pending_engine_action
			self._pending_engine_action = None
			if pending_action == "evaluation":
				self._announce_evaluation()
				return
			if pending_action and pending_action.startswith("best_move:"):
				self._announce_best_move(int(pending_action.split(":", 1)[1]))
				return
			self._announce(f"Analysis complete. {self._engine_presenter.variation(result.variations[0], result.fen)}")
		else:
			self._announce("Engine analysis returned no candidate lines.")

	def _select_variation(self, _event: wx.CommandEvent) -> None:
		if not self._guard_analysis_mode():
			return
		result = self._current_result()
		selection = self.engine_results.GetSelection()
		if result is None or selection == wx.NOT_FOUND:
			return
		branch_result = (
			self._analysis_mode_state.mode is InteractionMode.ANALYZE
			and self._analysis_branch is not None
			and result is self._analysis_branch.current_node.evaluation
		)
		try:
			viewer = EngineLineViewer(result.fen, result.variations, result.position_id)
			variation = viewer.select_line(result.variations[selection].rank)
			self.analysis_modes.set_engine_line_viewer(
				viewer,
				origin_branch=self._analysis_branch if branch_result else None,
				base_node_id=self._analysis_branch.current_node_id if branch_result else None,
			)
			self._show_engine_line(viewer)
			self._announce(self._engine_presenter.variation(variation, result.fen))
		except ValueError:
			log.exception("Could not select the engine variation")
			self._announce("Unable to open this engine variation.")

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

	def _return_from_line_preview(self) -> bool:
		viewer = self._variation_navigator
		if viewer is None:
			return False
		viewer.return_to_root()
		self._leave_variation()
		self._focus_square(self._focused_square)
		self._announce("Returned to the position where the line began.")
		return True

	def _leave_variation(self) -> None:
		if self._variation_navigator is not None:
			variation_from_branch = self._variation_from_branch
			self._variation_navigator = None
			self._focused_square = self._selection_before_variation
			if variation_from_branch:
				self._analysis_square = self._focused_square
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

	def _cycle_engine_variation(self, forward: bool) -> bool:
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE and not self._guard_analysis_mode():
			return False
		result = self._current_result()
		if result is None or len(result.variations) < 2:
			self._announce("Only one engine variation is available.")
			return False
		selection = self.engine_results.GetSelection()
		if selection == wx.NOT_FOUND:
			selection = 0
		selection = (selection + (1 if forward else -1)) % len(result.variations)
		self.engine_results.SetSelection(selection)
		self._select_variation(None)
		return True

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
			write_pgn_atomically(path, pgn)
		except OSError:
			log.exception("Could not save spectator PGN")
			wx.CallAfter(
				self._announce,
				plan_pgn_export_message(saved=False),
				category=AnnouncementCategory.APPLICATION_STATE,
				priority=AnnouncementPriority.NORMAL,
				event_id="pgn-save-failed",
				revision=revision,
			)
		else:
			wx.CallAfter(
				self._announce,
				plan_pgn_export_message(saved=True),
				category=AnnouncementCategory.APPLICATION_STATE,
				priority=AnnouncementPriority.NORMAL,
				event_id="pgn-save-complete",
				revision=revision,
			)

	def _on_close(self, event: wx.CloseEvent) -> None:
		if not self._closing:
			self.workspace_session.close()
			self.analysis_job_manager.cancel_workspace(self._analysis_job_workspace_id)
			self._closing = True
			self.analysis_orchestrator.close()
			self._unsubscribe_policy_revision()
			self._speech.invalidate_session(self._speech_session_id)
			if self._speech.foreground_session == self._speech_session_id:
				self._speech.set_foreground_session(None)
			self._timer.Stop()
			self._unsubscribe_cursor()
			if self.position_source is not None:
				self.position_source.close()
			self.engine_exploration.close()
			self._stop_branch_analysis()
			self.engine_controller.release()
			threading.Thread(
				target=self._engine_service.shutdown, name="ChessBeaconSpectatorEngineShutdown", daemon=True,
			).start()
			self.analysis_source.close()
			if self.stream is not None:
				threading.Thread(target=self.stream.close, name="ChessBeaconSpectatorShutdown", daemon=True).start()
		if self.IsModal():
			self.EndModal(wx.ID_CANCEL)
		else:
			event.Skip()
