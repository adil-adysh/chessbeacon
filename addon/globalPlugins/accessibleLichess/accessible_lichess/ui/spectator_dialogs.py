from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from uuid import uuid4

import chess
import logHandler
import wx

from ..application.analysis_jobs import (
	AnalysisCancellationReason,
	AnalysisJobManager,
)
from ..application.analysis_modes import AnalysisModeCoordinator, ViewSnapshot
from ..application.analysis_orchestrator import AnalysisOrchestrator, AnalysisResultDisposition
from ..application.board_workspace import BoardWorkspaceSession
from ..application.capability_probe import CapabilityProbe
from ..application.clock_models import ClockFreshness, ClockReading, ClockSource, ClockState
from ..application.commands import BoardCommand, CommandCategory, CommandKind, CommandResult
from ..application.displayed_position import (
	DisplayBranch,
	DisplayOverride,
	DisplayPreview,
	resolve_display_position,
)
from ..application.engine_line_viewer import EngineLineViewer, PreviewCursor
from ..application.escape_behavior import EscapeAction, resolve_escape_action
from ..application.exploration_dsl import ExplorationRequest
from ..application.exploration_origin import resolve_exploration_origin
from ..application.interaction_mode import InteractionMode, InteractionModeState
from ..application.line_document import LineHistory, branch_line_history
from ..application.position_sources import (
	HistoryState,
	OfficialBroadcastPositionSource,
	SpectatorPositionSource,
)
from ..application.sound_events import (
	spectator_result_cue,
)
from ..application.square_inspection import SquareInspectionRepeat, square_inspection_command
from ..application.workspace import (
	DisplayKind,
	DisplayPosition,
	PositionReadiness,
	PositionRef,
	SourceIdentity,
	WorkspaceOperation,
	WorkspaceSnapshot,
	WorkspaceSourceBinding,
)
from ..chess_core.board import BoardState, MoveRecord
from ..chess_core.time_control import parse_pgn_time_control
from ..controller.controller import ChessController
from ..controller.keyboard import map_board_gesture
from ..engine.branch import AnalysisBranch, AnalysisNode
from ..engine.controller import EngineAnalysisController
from ..engine.exploration import EngineExplorationService
from ..engine.models import (
	AnalysisRequestOrigin,
	AnalysisRequestType,
	AnalysisResult,
	AnalysisStatus,
	EngineOptions,
	EngineRole,
	ExplorationResult,
)
from ..engine.selection import EngineSelectionService
from ..engine.service import EngineService
from ..engine.settings import EngineSettingsStore, resolve_candidate_search
from ..engine.variation import VariationNavigator
from ..lichess.broadcasts import (
	BroadcastGame,
	broadcast_game_snapshot,
)
from ..lichess.cache import LichessDataCache
from ..lichess.client import LichessAPIError, LichessHTTPError, LichessRateLimitError
from ..lichess.repositories import ArenaRepository, GameExportRepository
from ..lichess.spectator import LichessSpectator
from ..lichess.spectator_stream import (
	SpectatorConnectionState,
	SpectatorSession,
	SpectatorSnapshot,
	SpectatorStreamService,
)
from ..lichess.streaming.rate_limit import rate_limit_cooldown
from ..lichess.tournament_watch import (
	LichessTournamentClient,
	TournamentDiscoveryPort,
	TournamentDiscoveryService,
	TournamentGame,
)
from ..offline.persistence import write_pgn_atomically
from ..policies.capabilities import Capability, GameContext, PolicyAction, PolicyError, PolicyReasonCode
from ..policies.service import PolicyRequest
from ..presentation.analysis_context import format_analysis_context
from ..presentation.announcements import (
	format_coordinate_move,
	format_legal_move_list,
	format_move_announcement,
	format_online_result,
	format_square,
	square_accessible_name,
)
from ..presentation.board_view import BoardViewDriver, apply_display_projection
from ..presentation.command_feedback import describe_branch_choices
from ..presentation.command_help import resolve_command_help
from ..presentation.connection_status import (
	plan_pgn_export_message,
	plan_spectator_connection_announcement,
)
from ..presentation.engine_analysis_controls import (
	EngineToggleHandlers,
	execute_engine_toggle,
	project_engine_analysis_control_state,
	project_engine_analysis_controls,
)
from ..presentation.engine_announcements import (
	EngineAnnouncementPlanner,
	ExplicitQuerySpeechSession,
	describe_announcement_policy,
)
from ..presentation.engine_feedback import (
	EngineFeedbackPresenter,
	describe_engine_error,
	describe_feedback_error,
	variation_by_rank,
)
from ..presentation.game_clock import format_time_control, project_clock_reading
from ..presentation.history_controls import project_history_controls
from ..presentation.inspection import inspect_position
from ..presentation.move_speech import (
	describe_move,
	format_history_move,
	format_navigation_move,
)
from ..presentation.position_subject import describe_position_without_move, last_move_of_display
from ..presentation.sound_feedback_service import SoundFeedbackService
from ..presentation.spectator_live import SpectatorLiveView, plan_spectator_live_announcement
from ..presentation.speech import (
	AnnouncementCategory,
	AnnouncementPriority,
	FeedbackKind,
	SpeechCoordinator,
	announce_speech_text,
	format_interaction_mode,
	resolve_board_feedback_levels,
)
from ..presentation.workspace_feedback import (
	present_board_edge_feedback,
	present_history_boundary,
	present_history_step,
	present_hypothetical_move_sound,
	present_navigation_result,
)
from ..sessions.broadcast_round import BroadcastRoundSession, BroadcastRoundSnapshot
from ..sessions.spectator import (
	SpectatorAnalysisPositionSource,
	SpectatorCursor,
	SpectatorHistory,
	parse_spectator_history,
	serialize_spectator_history,
	spectator_history_from_broadcast,
)
from ..ui.dialog_lifecycle import dismiss_dialog
from ..ui.spectator_view_state import SpectatorBoardViewState, TournamentGameListState
from .board_grid import BoardGrid
from .command_field import CommandField
from .command_result_presenter import announce_user_query, present_command_result
from .control_visibility import set_control_visibility
from .engine_line_control_view import EngineLineControlView
from .focus import focus_if_available, focus_is_within
from .key_event_policy import should_process_board_key_action
from .keyboard_adapter import is_unmodified_f1, key_gesture_from_event, wx_special_key_map
from .line_document_view import present_move_document, present_text_document
from .navigation import Activity, broadcast_watcher_help_report, context_help_report
from .nvda_speech import current_speech_verbosity
from .nvda_speech import deliver_speech_message as _deliver_speech_message

log = logHandler.log

_SPECTATOR_HELP_TOPICS = frozenset({
	"board", "navigation", "modes", "analysis", "exploration",
	"results", "branches", "inspection", "game", "help",
})


def _announce_browser_status(
	speech: SpeechCoordinator,
	text: str,
	*,
	source: str,
	session_id: str | None = None,
) -> None:
	event_id = hashlib.sha256(f"{source}\0{text}".encode()).hexdigest()[:24]
	announce_speech_text(
		speech,
		text,
		lambda message: _deliver_speech_message(message, AnnouncementPriority.NORMAL),
		source=source,
		category=AnnouncementCategory.APPLICATION_STATE,
		priority=AnnouncementPriority.NORMAL,
		session_id=session_id,
		event_id=event_id,
	)


def _move_sound_event_id(
	source: str, game_id: str, ply: int, starting_fen: str, move: MoveRecord
) -> str:
	position_id = hashlib.sha256(BoardState(starting_fen).fen.encode("utf-8")).hexdigest()[:16]
	return f"{source}:{game_id}:ply:{ply}:{move.uci}:{position_id}"


def _move_sound_event_ids(
	source: str, game_id: str, starting_ply: int, starting_fen: str, moves: tuple[MoveRecord, ...]
) -> tuple[str, ...]:
	board = BoardState(starting_fen)
	event_ids = []
	for index, move in enumerate(moves, start=1):
		event_ids.append(_move_sound_event_id(source, game_id, starting_ply + index, board.fen, move))
		board.push_uci(move.uci)
	return tuple(event_ids)


def _public_spectator_move_updates(
	previous: SpectatorSnapshot, accepted: tuple[SpectatorSnapshot, ...]
) -> tuple[tuple[MoveRecord, int, str, str], ...]:
	latest = accepted[-1]
	history_start_ply = latest.turns - len(latest.history_moves)
	history_offset = previous.turns - history_start_ply
	history_is_complete = (
		len(latest.history_fens) == len(latest.history_moves) + 1
		and 0 <= history_offset < len(latest.history_fens)
	)
	if history_is_complete and BoardState(latest.history_fens[history_offset]).fen == BoardState(previous.fen).fen:
		new_moves = latest.history_moves[history_offset:]
		if new_moves:
			board = BoardState(previous.fen)
			try:
				updates = []
				for index, uci in enumerate(new_moves, start=1):
					fen_before = board.fen
					updates.append((board.push_uci(uci), previous.turns + index, fen_before, board.fen))
					if board.fen != BoardState(latest.history_fens[history_offset + index]).fen:
						updates = []
						break
			except ValueError:
				updates = []
			if updates and board.fen == BoardState(latest.fen).fen:
				return tuple(updates)

	updates = []
	position = previous
	for snapshot in accepted:
		if BoardState(snapshot.fen).fen == BoardState(position.fen).fen:
			# Metadata may report a newer turn count before its position event arrives.
			# Keep the last actual board revision as the predecessor for move validation.
			continue
		if snapshot.turns == position.turns + 1 and snapshot.last_move:
			board = BoardState(position.fen)
			try:
				record = board.push_uci(snapshot.last_move)
			except ValueError:
				record = None
			if record is not None and board.fen == BoardState(snapshot.fen).fen:
				updates.append((record, snapshot.turns, position.fen, board.fen))
			else:
				updates.clear()
		else:
			updates.clear()
		position = snapshot
	return tuple(updates)


def _restore_modal_focus(owner: wx.Window, initiating: wx.Window | None, fallback: wx.Window) -> None:
	if initiating is not None and focus_is_within(initiating, owner):
		focus_if_available(initiating)
	else:
		focus_if_available(fallback)




class _EngineOptionsSource:
	"""Engine-option lookup shared by the dialogs that analyse a spectator position.

	Both dialogs hold ``_engine_settings`` and an optional ``_engine_selection``;
	keeping the lookup in one place stops one dialog from drifting away from the
	other, which is how ``WatchGameDialog`` ended up calling a helper that only
	``WatchLiveDialog`` defined.
	"""

	def _current_engine_options(self) -> EngineOptions:
		if self._engine_selection is not None:
			return self._engine_selection.resolve_options(EngineRole.ANALYSIS)
		return self._engine_settings.current().options


class WatchLiveDialog(_EngineOptionsSource, wx.Dialog):
	"""Browse live Arena tournaments and open one of their ongoing games."""

	def __init__(
		self,
		parent: wx.Window,
		account_guard: ChessController,
		engine_settings: EngineSettingsStore,
		speech: SpeechCoordinator | None = None,
		analysis_job_manager: AnalysisJobManager | None = None,
		cache: LichessDataCache | None = None,
		sound_feedback: SoundFeedbackService | None = None,
		arena_repository: ArenaRepository | None = None,
		game_exports: GameExportRepository | None = None,
		spectator_stream_factory: Callable[[object, str], object] | None = None,
		tournament_discovery: Callable[[], TournamentDiscoveryPort] | None = None,
		engine_selection: EngineSelectionService | None = None,
		on_manage_engines: Callable[[wx.Window], None] | None = None,
	):
		super().__init__(parent, title="ChessBeacon — Watch Live", size=(760, 640))
		self._account_guard = account_guard
		self._engine_settings = engine_settings
		self._engine_selection = engine_selection
		self._on_manage_engines = on_manage_engines
		self._speech = speech or SpeechCoordinator()
		self._analysis_job_manager = analysis_job_manager or AnalysisJobManager()
		self._sound_feedback = sound_feedback
		self._arena_repository = arena_repository
		self._game_exports = game_exports
		self._spectator_stream_factory = spectator_stream_factory
		if tournament_discovery is not None:
			# The composition root knows whether discovery runs as runtime tasks or
			# on worker threads; the dialog only consumes the port.
			self._service: TournamentDiscoveryPort = tournament_discovery()
		else:
			client = (
				arena_repository.client
				if arena_repository is not None
				else LichessTournamentClient(cache=cache)
			)
			self._service = TournamentDiscoveryService(client)
		self._tournaments = []
		self._games: list[TournamentGame] = []
		self._game_ids: list[str] = []
		self._game_list_state = TournamentGameListState()
		self._tournament_request_id: int | None = None
		self._auto_load_timer: wx.CallLater | None = None
		self._watcher: WatchGameDialog | None = None
		self._closing = False
		self._defer_live_render = False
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
		self.refresh_games_button = wx.Button(self, label="Refresh games")
		self.refresh_games_button.SetName("Refresh running games in the selected Arena tournament")
		self.refresh_games_button.Bind(wx.EVT_BUTTON, self._refresh_games)
		self._update_games_refresh_control()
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
		cached_snap = arena_repository.snapshot() if arena_repository is not None else None
		if cached_snap is not None and cached_snap.has_value and cached_snap.items:
			self._show_tournaments(cached_snap.items)
			self._refresh_tournaments(force_refresh=False)
		else:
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
			self._update_games_refresh_control()
		except RuntimeError as error:
			self._update_games_refresh_control()
			self._set_status(
				f"Wait for the current tournament request to finish before refreshing games. {error}",
				announce=True,
			)

	def _on_tournament_selected(self, _event: wx.CommandEvent) -> None:
		tournament_id = self._selected_tournament_id()
		if tournament_id != self._game_list_state.selected_tournament_id:
			self._game_list_state = self._game_list_state.select_tournament(tournament_id)
			self._service.cancel_games()
			self._clear_game_list()
			if self._auto_load_timer is not None:
				self._auto_load_timer.Stop()
				self._auto_load_timer = None
			if tournament_id is not None:
				self._auto_load_timer = wx.CallLater(300, self._auto_load_selected_tournament, tournament_id)
		self._update_games_refresh_control()

	def _auto_load_selected_tournament(self, expected_id: str) -> None:
		self._auto_load_timer = None
		if self._closing or self._selected_tournament_id() != expected_id:
			return
		self._refresh_games()

	def _clear_game_list(self) -> None:
		self._games.clear()
		self._game_ids.clear()
		self.game_list.Clear()
		self.watch_button.Disable()

	def _update_games_refresh_control(self) -> None:
		loading = self._game_list_state.active_request_id is not None
		self.refresh_games_button.SetLabel("Loading games…" if loading else "Refresh games")
		self.refresh_games_button.Enable(self._selected_tournament_id() is not None and not loading)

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
				self._game_list_state = self._game_list_state.finish_request(event)
				self._update_games_refresh_control()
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
				if event.tournament_id is not None:
					self._game_list_state = self._game_list_state.finish_request(event)
					self._update_games_refresh_control()
				self._set_status(
					f"Tournament request failed: {event.error or 'Lichess returned an error.'} Refresh to try again.",
					announce=True,
				)
				self._update_games_refresh_control()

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
		if self.tournament_list.GetSelection() == wx.NOT_FOUND and self._tournaments:
			self.tournament_list.SetSelection(0)
		selected_after_refresh = self._selected_tournament_id()
		selection_changed = selected_after_refresh != self._game_list_state.selected_tournament_id
		if selection_changed:
			self._game_list_state = self._game_list_state.select_tournament(selected_after_refresh)
			self._service.cancel_games()
			self._clear_game_list()
		self._update_games_refresh_control()
		if not self._tournaments:
			message = "No Arena tournaments are currently in progress. Refresh to check again."
			self._set_status(message, announce=True)
		elif selected_after_refresh is not None and (
			selection_changed
			or (
				not self._games
				and self._game_list_state.active_request_id is None
			)
		):
			self._refresh_games()
		else:
			message = (
				f"Found {len(self._tournaments)} Arena tournaments in progress. "
				"Choose a tournament to load its running games. Selecting one loads games automatically."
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
			sound_feedback=self._sound_feedback,
			spectator_stream_factory=self._spectator_stream_factory,
			engine_selection=self._engine_selection,
			on_manage_engines=self._on_manage_engines,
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
		elif is_unmodified_f1(event, wx):
			present_text_document(
				context_help_report(Activity.WATCH_LIVE),
				lambda text: _announce_browser_status(
					self._speech, text, source="watch-live", session_id=self._speech_session_id
				),
				parent=self,
			)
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
			if self._auto_load_timer is not None:
				self._auto_load_timer.Stop()
				self._auto_load_timer = None
			self._timer.Stop()
			service = self._service
			if service.nonblocking_close:
				# Cancelling runtime tasks returns immediately; the owning coroutines
				# close their HTTP responses, so no close thread is needed.
				service.close()
			else:
				threading.Thread(
					target=service.close,
					name="ChessBeaconTournamentShutdown",
					daemon=True,
				).start()

	def _on_close(self, event: wx.CloseEvent) -> None:
		self._begin_close()
		if self.IsModal():
			self.EndModal(wx.ID_CANCEL)
		else:
			event.Skip()

	def prepare_for_shutdown(self) -> None:
		"""Stop timers, streams and the nested viewer's work; NVDA ends the modal."""
		self._begin_close()
		watcher = self._watcher
		prepare = getattr(watcher, "prepare_for_shutdown", None)
		if prepare is not None:
			prepare()

	def close_for_shutdown(self) -> None:
		if self._watcher is not None:
			self._watcher.Close()
		self._dismiss()


class WatchGameDialog(_EngineOptionsSource, wx.Dialog):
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
		broadcast_session: BroadcastRoundSession | None = None,
		sound_feedback: SoundFeedbackService | None = None,
		spectator_stream_factory: Callable[[object, str], object] | None = None,
		engine_selection: EngineSelectionService | None = None,
		on_manage_engines: Callable[[wx.Window], None] | None = None,
	):
		title = "Watch Official Broadcast Game" if broadcast_game is not None else "Watch Lichess Game"
		super().__init__(parent, title=title, size=(1120, 760), style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
		self._account_guard = account_guard
		self._engine_settings = engine_settings
		self._engine_selection = engine_selection
		self._on_manage_engines = on_manage_engines
		self._engine_presenter = EngineFeedbackPresenter(
			lambda: current_speech_verbosity(self),
		)
		self._engine_announcements = EngineAnnouncementPlanner()
		self._explicit_query_session: ExplicitQuerySpeechSession | None = None
		# Set while a search asks for more candidate lines than the saved MultiPV.
		self._speech = speech or SpeechCoordinator()
		self._broadcast_mode = broadcast_game is not None
		self._sound_feedback = sound_feedback
		self._broadcast_session = broadcast_session
		self._broadcast_connection_status = "Waiting for official broadcast PGN updates."
		self._unsubscribe_broadcast_session: Callable[[], None] = lambda: None
		self._on_retry_broadcast = on_retry_broadcast
		self._speech_session_id = f"spectator-{game_id}-{uuid4().hex}"
		self._spectator_stream_factory = spectator_stream_factory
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
			else self._create_spectator_stream(game_id)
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
			position_controller=self.engine_controller,
		)
		self._unsubscribe_engine_settings = self._engine_settings.subscribe(
			lambda: wx.CallAfter(self._on_engine_settings_changed)
		)
		self._unsubscribe_engine_selection = (
			self._engine_selection.subscribe(lambda: wx.CallAfter(self._on_engine_settings_changed))
			if self._engine_selection is not None
			else None
		)
		initial_view = SpectatorBoardViewState()
		self._focused_square = initial_view.focused_square
		self._white_at_bottom = initial_view.white_at_bottom
		self._analysis_branch: AnalysisBranch | None = None
		self._analysis_square = initial_view.analysis_square
		self._analysis_move_origin: str | None = None
		self._view_snapshot_override: ViewSnapshot | None = None
		self.analysis_orchestrator.set_branch_analysis_auto_enabled(False)
		self._branch_analysis_request: tuple | None = None
		self._branch_result_options: dict[tuple[int, str], EngineOptions] = {}
		self._defer_live_render = False
		self._analysis_mode_state = InteractionModeState(InteractionMode.VIEW)
		self._unsubscribe_policy_revision = self._account_guard.policy_service.subscribe_revision_changes(
			self._on_policy_revision_changed
		)
		self._unsubscribe_cursor = self.cursor.subscribe_position_changes(self._on_view_position_changed)
		self._analysis_result: AnalysisResult | None = None
		self._preview_analysis_result: AnalysisResult | None = None
		self._preliminary_analysis_result: AnalysisResult | None = None
		self._variation_navigator: VariationNavigator | None = None
		self._variation_from_branch = False
		self._preview_stack: list[tuple] = []
		self._pgn_text: str | None = None
		self._spectator_history: SpectatorHistory | None = None
		self._time_control: str | None = None
		self._last_snapshot: SpectatorSnapshot | None = None
		self._last_connection: SpectatorConnectionState | None = None
		self._last_clock_render_at = float("-inf")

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
			"Arrows: navigate. O: square. Shift+O: tactical square facts; repeat for details. "
			"L: last move. C: last capture. M: legal moves. F: flip. "
			"Shift+A/D and Page Up/Down: previous/next move. Home: return to the latest available live position. "
			"End: return to the latest confirmed PGN position. "
			"T: clocks. Ctrl+F: FEN. Ctrl+O passes through. Z: toggle analysis. V/G: evaluation/best move. "
			"Alt+Shift+A/D: candidates or selected line. Shift+G applies one best move to an eligible "
			"hypothetical branch from View, Analyze, or preview. "
			"I: commands. Escape: return from a line or Analyze branch, or close the viewer. "
				+ feed_instruction
			),
		)
		board_instructions.Wrap(650)
		board_layout.Add(board_instructions, 0, wx.ALL | wx.EXPAND, 5)
		self._display_board = BoardState()
		board_grid = BoardGrid(
			board_panel,
			self._display_board.ordered_squares(),
			name_for_square=lambda coordinate: square_accessible_name(self._display_board, coordinate),
			on_square=self._focus_square,
			min_size=(60, 36),
		)
		self.board_panel = board_grid.panel
		self.board_grid = board_grid.grid
		self.square_buttons = board_grid.buttons
		self._square_accessibility = board_grid.accessibility
		self._board_grid_view = board_grid
		board_layout.Add(self.board_panel, 1, wx.ALL | wx.EXPAND, 5)
		board_layout.Add(wx.StaticText(board_panel, label="Command input"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
		self.command_input = wx.TextCtrl(board_panel, style=wx.TE_PROCESS_ENTER)
		self._command_field = CommandField(
			self.command_input, self._execute_command_field, lambda: self._focus_square(self._focused_square),
			self._present_command_result,
		)
		board_layout.Add(self.command_input, 0, wx.ALL | wx.EXPAND, 5)
		command_help_button = wx.Button(board_panel, label="Command help")
		command_help_button.SetName("Read command help topics available in Watch Game")
		command_help_button.Bind(wx.EVT_BUTTON, lambda _event: self._read_command_help())
		board_layout.Add(command_help_button, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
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
		self.engine_analysis_toggle_button = wx.Button(analysis.GetStaticBox(), label="Analyze current position")
		self.engine_analysis_toggle_button.SetName("Start engine analysis of the current position")
		self.engine_analysis_toggle_button.Bind(wx.EVT_BUTTON, self._toggle_engine_analysis_button)
		self._engine_analysis_controls.append(self.engine_analysis_toggle_button)
		self._engine_analysis_control_names[self.engine_analysis_toggle_button] = (
			"Start engine analysis of the current position"
		)
		analysis_buttons.Add(self.engine_analysis_toggle_button, 0, wx.RIGHT | wx.BOTTOM, 4)
		for label, name, handler in (
			("Read status", "Read engine analysis status", self._read_engine_status),
			("Read settings", "Read effective engine settings", self._read_engine_settings),
		):
			button = wx.Button(analysis.GetStaticBox(), label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, handler)
			analysis_buttons.Add(button, 0, wx.RIGHT | wx.BOTTOM, 4)
		analysis.Add(analysis_buttons, 0, wx.ALL, 5)
		manage_engines = wx.Button(analysis.GetStaticBox(), label="Manage chess engines…")
		manage_engines.SetName("Open shared chess engine and analysis preferences")
		manage_engines.Bind(wx.EVT_BUTTON, self._open_engine_manager)
		analysis.Add(manage_engines, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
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
		self._engine_line_control_view = EngineLineControlView(
			self.previous_engine_move_button,
			self.next_engine_move_button,
			self.return_engine_line_button,
			self.engine_results,
			lambda: self.previous_engine_move_button.GetParent().Layout(),
		)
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
			format_inspection=inspect_position,
			format_line_details=self._describe_line_details,
			format_branch_choices=lambda moves: describe_branch_choices(moves, current_speech_verbosity(self)),
			fallback=self._execute_source_semantic_action,
			policy_revision=lambda: self.analysis_source.policy_service.revision,
			diagnostic_sink=self.analysis_job_manager.diagnostic_sink,
			line_history=self._line_history,
			position_readiness=self._spectator_position_readiness,
		)
		self._timer.Start(100)
		self._update_workspace_availability_controls()
		if self._broadcast_mode:
			self.session.mark_connecting()
			if self._broadcast_session is not None:
				self._unsubscribe_broadcast_session = self._broadcast_session.subscribe(
					self._on_broadcast_round_snapshot
				)
			if broadcast_game is not None:
				self.apply_broadcast_game(broadcast_game)
		else:
			self._request_history_reconciliation()
		wx.CallAfter(self.square_buttons[self._focused_square].SetFocus)

	def _create_spectator_stream(self, game_id: str):
		"""Create the spectator stream through the injected factory when present.

		The factory comes from the Lichess platform, which knows whether to run the
		stream as a coroutine task or on a worker thread. Without it the dialog
		falls back to the thread implementation.
		"""
		if self._spectator_stream_factory is not None:
			return self._spectator_stream_factory(self.session, game_id)
		return SpectatorStreamService(self._client, self.session, game_id)

	def _spectator_position_readiness(self) -> PositionReadiness:
		"""Report waiting, ready or failed without reading a missing position."""
		if self.cursor.position_available:
			return PositionReadiness.READY
		if (
			not self._broadcast_mode
			and self.session.connection_state is SpectatorConnectionState.FAILED
		):
			return PositionReadiness.FAILED
		return PositionReadiness.WAITING

	def _on_broadcast_round_snapshot(self, snapshot: BroadcastRoundSnapshot) -> None:
		game = snapshot.games.get(self.session.game_id)
		if not isinstance(game, BroadcastGame):
			return
		wx.CallAfter(
			self._apply_broadcast_round_snapshot,
			snapshot.generation,
			game,
			snapshot.correction_games.get(game.game_id),
			snapshot.correction_revisions.get(game.game_id),
		)

	def _apply_broadcast_round_snapshot(
		self,
		generation: int,
		game: BroadcastGame,
		correction_game: BroadcastGame | None = None,
		correction_revision: int | None = None,
	) -> None:
		if self._closing or self._broadcast_session is None:
			return
		if generation != self._broadcast_session.snapshot().generation:
			return
		previous = self._last_snapshot
		if (
			previous is not None
			and correction_game is not None
			and correction_revision is not None
			and previous.revision < correction_revision
		):
			if correction_game.revision <= game.revision:
				self.apply_broadcast_game(correction_game, authoritative_correction=True)
			if game.revision > correction_game.revision:
				self.apply_broadcast_game(game)
			return
		self.apply_broadcast_game(
			game,
			authoritative_correction=(
				correction_revision is not None
				and (previous is None or previous.revision < correction_revision)
			),
		)

	def _reconcile_broadcast_snapshot(self) -> None:
		"""Apply the round session's latest game when the push was missed.

		Broadcast moves arrive as pushed snapshots, marshalled to this dialog with
		``wx.CallAfter``. A dropped or rejected push used to leave the board frozen
		until the next move; this runs on the timer and compares the session's
		authoritative game with what is displayed, so the board always converges.
		"""
		session = self._broadcast_session
		if session is None or self._closing:
			return
		snapshot_provider = getattr(session, "snapshot", None)
		if not callable(snapshot_provider):
			return
		snapshot = snapshot_provider()
		game = snapshot.games.get(self.session.game_id)
		if not isinstance(game, BroadcastGame):
			return
		applied = self._last_snapshot
		if applied is not None and game.revision <= applied.revision:
			return
		self._apply_broadcast_round_snapshot(
			snapshot.generation,
			game,
			snapshot.correction_games.get(game.game_id),
			snapshot.correction_revisions.get(game.game_id),
		)

	def _load_export(self, generation: int) -> None:
		try:
			pgn = self._client.export_pgn(self.session.game_id)
			history = parse_spectator_history(pgn)
		except (LichessAPIError, OSError, ValueError) as error:
			retry_after = (
				rate_limit_cooldown(error.retry_after, floor=1.0)
				if isinstance(error, LichessRateLimitError)
				else None
			)
			terminal = (
				isinstance(error, LichessHTTPError)
				and error.status_code < 500
				and error.status_code != 429
			)
			self.cursor.history_reconciliation.fail(
				generation,
				now=monotonic(),
				retry_after_seconds=retry_after,
				terminal=terminal,
			)
			wx.CallAfter(self._export_failed, str(error), generation)
			return
		wx.CallAfter(self._export_loaded, pgn, history, generation)

	def _export_failed(self, _message: str, _generation: int) -> None:
		if self._closing or not self.cursor.history_reconciliation.is_current(_generation):
			return
		if self.cursor.history_reconciliation.state.value == "terminally_unavailable":
			self.status_info.SetLabel("Full PGN history is unavailable. Only confirmed positions can be reviewed.")
		else:
			self.status_info.SetLabel("Full PGN history could not be refreshed. A retry is scheduled.")

	def _export_loaded(self, pgn: str, history: SpectatorHistory, generation: int) -> None:
		if self._closing or not self.cursor.history_reconciliation.is_fetching(generation):
			return
		self._pgn_text = pgn
		self._spectator_history = history
		self._time_control = history.time_control
		if self._reconcile_export_history():
			self.cursor.history_reconciliation.complete(generation)
		else:
			self.cursor.history_reconciliation.fail(generation, now=monotonic())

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
		feedback_view = self._live_feedback_view(previous is not None and self._is_displaying_live_source())
		try:
			displayed_before = self.cursor.view.position_id
		except RuntimeError:
			displayed_before = None
		history = spectator_history_from_broadcast(game)
		installed = (
			self.cursor.replace_snapshot_with_history(snapshot, history)
			if authoritative_correction
			else self.cursor.install_snapshot_with_history(snapshot, history)
		)
		adopted_stream_position = False
		if not installed:
			if authoritative_correction:
				log.warning(
					"Broadcast correction could not be applied: game=%s revision=%s plies=%s",
					game.game_id,
					game.revision,
					len(game.uci_moves),
				)
				return
			# The round PGN stream is the authority for a watched broadcast. If the
			# local history can no longer extend into the new snapshot (a
			# server-side correction the session has not classified yet, or a
			# rejected push), adopt the stream position instead of freezing the
			# board until another update happens to fit.
			installed = self.cursor.replace_snapshot_with_history(snapshot, history)
			if not installed:
				log.warning(
					"Broadcast snapshot could not be applied: game=%s revision=%s plies=%s",
					game.game_id,
					game.revision,
					len(game.uci_moves),
				)
				return
			authoritative_correction = True
			adopted_stream_position = True
			log.warning(
				"Broadcast snapshot adopted over the local history: game=%s revision=%s plies=%s",
				game.game_id,
				game.revision,
				len(game.uci_moves),
			)
		if not installed:
			return
		self.session.mark_connected()
		self.session.mark_synchronized()
		self._ensure_position_source()
		self._spectator_history = history
		self._time_control = history.time_control
		self._pgn_text = game.pgn
		self._last_snapshot = snapshot
		records: tuple[MoveRecord, ...] = ()
		if (
			previous is not None
			and not authoritative_correction
			and feedback_view is not SpectatorLiveView.HISTORY
			and game.uci_moves[: len(previous.history_moves)] == previous.history_moves
		):
			moves = game.uci_moves[len(previous.history_moves):]
			if moves:
				board = BoardState(previous.fen)
				records = tuple(board.push_uci(uci) for uci in moves)
			origin = feedback_view.sound_origin(len(records))
			if origin is not None and self._sound_feedback is not None:
				self._sound_feedback.moves(
					self._speech_session_id,
					records,
					origin=origin,
					move_ids=_move_sound_event_ids(
						"broadcast", game.game_id, previous.turns, previous.fen, records
					),
				)
		if displayed_before != self.cursor.view.position_id:
			self._render_position()
		else:
			self._update_game_info(snapshot)
			self._update_history_controls()
		self.status_info.SetLabel("Validated live broadcast PGN history is available through the latest update.")
		if (
			previous is not None
			and previous.status in (None, "started", "created")
			and snapshot.status not in (None, "started", "created")
			and self._sound_feedback is not None
		):
			self._sound_feedback.cue(
				self._speech_session_id,
				spectator_result_cue(snapshot.status, snapshot.winner, result=game.result),
				event_id=f"result:{game.game_id}:{game.result}:{snapshot.status}:{snapshot.winner}",
			)
		if previous is None:
			self._announce(
				f"Official broadcast game loaded. {game.white} versus {game.black}. Latest available position: move "
				f"{snapshot.move_number}.",
				category=AnnouncementCategory.APPLICATION_STATE,
				event_id=f"broadcast-game-loaded:{game.game_id}",
				revision=game.revision,
			)
		elif not authoritative_correction:
			self._announce_live_update(
				previous, snapshot, feedback_view, records,
				source_prefix="broadcast",
			)
		if adopted_stream_position:
			self._announce(
				"The broadcast stream corrected this game. "
				f"The board is at move {snapshot.move_number}.",
				category=AnnouncementCategory.APPLICATION_STATE,
				event_id=f"broadcast-correction:{game.game_id}:{game.revision}",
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
			self._broadcast_connection_status = status
			self.connection_info.SetLabel(f"Broadcast connection: {status}")
			if self.retry_broadcast_button is not None:
				show_retry = retry_available or retry_connecting
				enable_retry = retry_available and not retry_connecting
				if (not show_retry or not enable_retry) and wx.Window.FindFocus() is self.retry_broadcast_button:
					self.square_buttons[self._focused_square].SetFocus()
				self.retry_broadcast_button.Show(show_retry)
				self.retry_broadcast_button.Enable(enable_retry)
				self.Layout()

	def _reconcile_export_history(self) -> bool:
		if self._spectator_history is None or self._last_snapshot is None:
			return True
		view = self.cursor.view
		if view.history_complete:
			return True
		if view.history_available:
			installed = self.cursor.replace_snapshot_with_history(self._last_snapshot, self._spectator_history)
		else:
			installed = self.cursor.load_history(self._spectator_history, expected_fen=self._last_snapshot.fen)
		if not installed:
			self.status_info.SetLabel("PGN does not contain the latest confirmed position. History remains unavailable.")
			return False
		if not self.cursor.view.history_complete:
			self.status_info.SetLabel("Validated PGN history ends before the latest confirmed position. A retry is scheduled.")
			return False
		self.status_info.SetLabel("Validated PGN history is available through the latest confirmed position.")
		if not getattr(self, "_defer_live_render", False):
			self._render_position()
		return True

	def _request_history_reconciliation(self) -> None:
		if (
			self._closing
			or self._broadcast_mode
			or (
				self.cursor.position_available
				and not self.cursor.view.history_reconciliation_required
			)
		):
			return
		generation = self.cursor.history_reconciliation.begin(monotonic())
		if generation is None:
			return
		threading.Thread(
			target=self._load_export,
			args=(generation,),
			name="ChessBeaconSpectatorHistoryResync",
			daemon=True,
		).start()

	def _poll_stream(self, _event: wx.TimerEvent) -> None:
		if self._closing:
			return
		if self._broadcast_mode and getattr(self, "_broadcast_session", None) is not None:
			# Broadcast moves are pushed from the round session; reconcile first so
			# a lost push cannot leave the board behind, then keep projecting state.
			self._reconcile_broadcast_snapshot()
		connection = self.session.connection_state
		reconnected = (
			self._last_connection is SpectatorConnectionState.RECONNECTING
			and connection is SpectatorConnectionState.CONNECTED
		)
		announced_sync = False
		batch: list[SpectatorSnapshot] = []
		while self.stream is not None and len(batch) < 512:
			snapshot = self.stream.get_snapshot(timeout=0)
			if snapshot is None:
				break
			batch.append(snapshot)
		if batch:
			previous = self._last_snapshot
			was_displaying_live = previous is not None and self._is_displaying_live_source()
			try:
				displayed_before = self.cursor.view.position_id
			except RuntimeError:
				displayed_before = None
			self._defer_live_render = True
			accepted_batch = self.cursor.update_live_batch(tuple(batch))
			self._defer_live_render = False
			if not accepted_batch:
				batch = []
			else:
				self._ensure_position_source()
				latest = accepted_batch[-1]
				self._last_snapshot = latest
				if latest.status in (None, "started", "created"):
					self._saw_live_spectator_active = True
		if batch:
			feedback_view = self._live_feedback_view(was_displaying_live)
			updates = _public_spectator_move_updates(previous, accepted_batch) if previous is not None else ()
			if (
				not updates
				or updates[-1][1] != latest.turns
				or updates[-1][3] != BoardState(latest.fen).fen
			):
				updates = ()
			records = tuple(update[0] for update in updates)
			origin = feedback_view.sound_origin(len(records), reconnected=reconnected)
			if self._sound_feedback is not None and origin is not None:
				self._sound_feedback.moves(
					self._speech_session_id,
					records,
					origin=origin,
					move_ids=tuple(
						_move_sound_event_id("spectator", latest.game_id, ply, fen_before, move)
						for move, ply, fen_before, _fen_after in updates
					),
				)
			self._defer_live_render = True
			if (
				latest.history_fens
				and len(latest.history_fens) == len(latest.history_moves) + 1
				and not self.cursor.view.history_complete
			):
				stream_history = SpectatorHistory(
					latest.history_fens, latest.history_moves, self._time_control
				)
				if self.cursor.replace_snapshot_with_history(latest, stream_history):
					self.status_info.SetLabel(
						"Validated stream move history is available through the latest confirmed position."
					)
			self._reconcile_export_history()
			self._defer_live_render = False
			if displayed_before != self.cursor.view.position_id:
				self._render_position()
			else:
				self._update_game_info(latest)
				self._update_history_controls()
			if previous is None:
				self._announce(
					f"Game loaded. {self._player_label(latest.white, 'White')} versus "
					f"{self._player_label(latest.black, 'Black')}. Latest available position: move "
					f"{latest.move_number}.",
					category=AnnouncementCategory.APPLICATION_STATE,
					event_id="spectator-game-loaded",
					revision=latest.revision,
				)
			else:
				announced_move = self._announce_live_update(
					previous, latest, feedback_view, records,
					reconnected=reconnected,
					describe_moves=feedback_view is SpectatorLiveView.LIVE_BOARD and len(records) == 1,
				)
				announced_sync = reconnected and announced_move
			if (
				previous is not None
				and previous.status in (None, "started", "created")
				and latest.status not in (None, "started", "created")
				and self._sound_feedback is not None
			):
				self._sound_feedback.cue(
					self._speech_session_id,
					spectator_result_cue(latest.status, latest.winner),
					event_id=f"result:{latest.game_id}:{latest.status}:{latest.winner}",
				)
		connection = self.session.connection_state
		if connection is not self._last_connection:
			self._connection_revision += 1
			reason = self.stream.terminal_reason if self.stream is not None else None
			result_text = None
			if (
				connection is SpectatorConnectionState.ENDED
				and self._last_snapshot is not None
				and self._last_snapshot.status not in (None, "started", "created")
			):
				result_text = format_online_result(
					self._last_snapshot.status, self._last_snapshot.winner
				)
				if self._sound_feedback is not None and getattr(
					self, "_saw_live_spectator_active", False
				):
					self._sound_feedback.cue(
						self._speech_session_id,
						spectator_result_cue(
							self._last_snapshot.status, self._last_snapshot.winner
						),
						event_id=(
							f"result:{self._last_snapshot.game_id}:"
							f"{self._last_snapshot.status}:{self._last_snapshot.winner}"
						),
					)
			announcement = plan_spectator_connection_announcement(
				self._last_connection.value if self._last_connection is not None else None,
				connection.value,
				synchronized=self.session.synchronized,
				terminal_reason=reason.value if reason is not None else None,
				announced_sync=announced_sync,
				result_text=result_text,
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
		if self._broadcast_mode:
			self.connection_info.SetLabel(f"Broadcast connection: {self._broadcast_connection_status}")
		else:
			status = connection.value.replace("_", " ")
			if connection is SpectatorConnectionState.CONNECTED:
				status += " and synchronized" if self.session.synchronized else " and awaiting the first confirmed position"
			self.connection_info.SetLabel(f"Spectator connection: {status}")
		self._refresh_clock_presentation()
		if not self._broadcast_mode and (
			not self.cursor.position_available or self.cursor.view.history_reconciliation_required
		):
			self._request_history_reconciliation()

	def _refresh_clock_presentation(self) -> None:
		"""Refresh a running clock label without rebuilding the board or changing source state."""
		snapshot = self._last_snapshot
		if snapshot is None:
			return
		now = monotonic()
		if now - self._last_clock_render_at < 1.0:
			return
		self._last_clock_render_at = now
		self._update_game_info(snapshot)

	@staticmethod
	def _player_label(player, color: str) -> str:
		name = player.name or player.username or color
		title = f"{player.title} " if getattr(player, "title", None) else ""
		return f"{color} {title}{name}" + (f", rating {player.rating}" if player.rating is not None else "")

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
		preview = None
		if self._variation_navigator is not None:
			variation = self._variation_navigator.selected_variation
			preview = DisplayPreview(
				self._variation_root_position_id or self._variation_navigator.source_position_id,
				variation.rank,
				self._variation_navigator.current_ply,
				BoardState(self._variation_navigator.board).fen,
			)
		branch = (
			DisplayBranch(
				self._analysis_branch.current_node.position_id,
				BoardState(self._analysis_branch.board).fen,
			)
			if self._analysis_branch is not None
			else None
		)
		override = None
		if self._view_snapshot_override is not None:
			override = DisplayOverride(
				self._view_snapshot_override.position_id,
				self._view_snapshot_override.fen,
			)
		elif self.analysis_source.position_id != self.cursor.position_id:
			override = DisplayOverride(self.analysis_source.position_id, self.analysis_source.fen)
		view = self.cursor.view
		return resolve_display_position(
			source_id=source_id,
			source_cursor_id=view.position_id,
			source_fen=view.fen,
			focused_square=self._focused_square,
			white_at_bottom=self._white_at_bottom,
			mode=self._analysis_mode_state.mode,
			preview=preview,
			branch=branch,
			override=override,
		)

	def _derive_display_board(self) -> BoardState:
		"""Keep the move stack when the displayed subject has one, so last-move speech matches."""
		display = self._derive_display_position()
		if display.kind is DisplayKind.ENGINE_PREVIEW:
			return BoardState(self._variation_navigator.board)
		if display.kind is DisplayKind.ANALYSIS_BRANCH:
			return BoardState(self._analysis_branch.board)
		return BoardState(display.position.fen)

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

	def _live_feedback_view(self, was_displaying_live: bool) -> SpectatorLiveView:
		if getattr(self, "_variation_navigator", None) is not None:
			return SpectatorLiveView.ENGINE_PREVIEW
		if getattr(getattr(self, "_analysis_mode_state", None), "mode", None) is InteractionMode.ANALYZE:
			return SpectatorLiveView.ANALYSIS
		return SpectatorLiveView.LIVE_BOARD if was_displaying_live else SpectatorLiveView.HISTORY

	def _announce_live_update(
		self,
		previous: SpectatorSnapshot,
		current: SpectatorSnapshot,
		view: SpectatorLiveView,
		moves: tuple[MoveRecord, ...],
		*,
		source_prefix: str = "spectator",
		reconnected: bool = False,
		describe_moves: bool = False,
	) -> bool:
		if current.turns <= previous.turns or current.fen == previous.fen:
			return False
		if view is SpectatorLiveView.LIVE_BOARD and not self._is_displaying_live_source():
			view = SpectatorLiveView.HISTORY
		announcement = plan_spectator_live_announcement(
			game_id=current.game_id,
			revision=current.revision,
			view=view,
			moves=moves,
			latest_move_number=current.move_number,
			reconnected=reconnected,
			describe_moves=describe_moves,
			source_prefix=source_prefix,
			verbosity=current_speech_verbosity(self),
		)
		if announcement is None:
			return False
		self._announce(
			announcement.text,
			category=announcement.category,
			event_id=announcement.event_id,
			revision=current.revision,
		)
		return True

	def _is_displaying_live_source(self) -> bool:
		if not self.cursor.position_available:
			return False
		if self._analysis_mode_state.mode is not InteractionMode.VIEW:
			return False
		if not self.cursor.view.following_live:
			return False
		if getattr(self, "_variation_navigator", None) is not None:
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
		if getattr(self, "_variation_navigator", None) is not None:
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
				view_text = format_history_move(move, current_speech_verbosity(self))
			else:
				view_text = describe_position_without_move(
					ply=view.ply,
					side_to_move=view.side_to_move,
					following_live=view.following_live,
					history_available=view.history_available,
					history_complete=view.history_complete,
				)
		snapshot = self._last_snapshot
		if snapshot is not None:
			self._update_game_info(snapshot)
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

	def _update_game_info(self, snapshot: SpectatorSnapshot) -> None:
		clock_text = self._clock_text(snapshot)
		if snapshot.status in (None, "started", "created"):
			status_label = "In progress"
		elif snapshot.status == "finished":
			status_label = "Finished"
		else:
			status_label = format_online_result(snapshot.status, snapshot.winner)
		time_control = getattr(self, "_time_control", None)
		timing = format_time_control(time_control) or (time_control if time_control != "?" else None)
		if self._broadcast_mode:
			tc_label = f"Official broadcast game {snapshot.game_id}"
			if timing:
				tc_label += f" | {timing}"
		else:
			tc_label = timing or snapshot.speed or "Time control unavailable"
		self.game_info.SetLabel(
			f"{self._player_label(snapshot.white, 'White')} versus {self._player_label(snapshot.black, 'Black')}"
			f" | {tc_label}"
			f" | {status_label}{clock_text}"
		)

	def _update_engine_analysis_controls(self) -> None:
		if not hasattr(self, "engine_analysis_toggle_button"):
			return
		controls = project_engine_analysis_controls(
			automatic_enabled=self.engine_controller.auto_analysis_enabled,
			branch_auto_enabled=self.analysis_orchestrator.branch_analysis_auto_enabled,
			branch_search_active=self._branch_analysis_search_id is not None,
			exploration_active=self.engine_exploration.has_active_job,
			search_status=self._engine_service.get_analysis_status(),
		)
		availability = self.workspace_session.availability()
		allowed = availability.is_enabled(WorkspaceOperation.ENGINE_ANALYSIS)
		state = project_engine_analysis_control_state(
			controls,
			allowed=allowed,
			denial_reason=availability.denial_reason(WorkspaceOperation.ENGINE_ANALYSIS),
		)
		self.engine_analysis_toggle_button.SetLabel(state.label)
		self.engine_analysis_toggle_button.Enable(state.enabled)
		self.engine_analysis_toggle_button.SetName(state.accessible_name)

	def _toggle_engine_analysis_button(self, event: wx.CommandEvent) -> None:
		self._toggle_analysis()

	def _toggle_analysis(self) -> None:
		controls = project_engine_analysis_controls(
			automatic_enabled=self.engine_controller.auto_analysis_enabled,
			branch_auto_enabled=self.analysis_orchestrator.branch_analysis_auto_enabled,
			branch_search_active=self._branch_analysis_search_id is not None,
			exploration_active=self.engine_exploration.has_active_job,
			search_status=self._engine_service.get_analysis_status(),
		)
		execute_engine_toggle(
			controls,
			analyze_mode=self._analysis_mode_state.mode is InteractionMode.ANALYZE,
			handlers=EngineToggleHandlers(
				stop=self._stop_workspace_analysis,
				guard_analyze=self._guard_analysis_mode,
				set_branch_auto=self.analysis_orchestrator.set_branch_analysis_auto_enabled,
				request_branch_evaluation=lambda: self._analyze_branch_position(
					"evaluation", request_origin=AnalysisRequestOrigin.AUTOMATIC,
				),
				start_position=self._start_analysis,
				announce=self._announce,
				update_controls=self._update_engine_analysis_controls,
			),
		)

	def _update_engine_line_controls(self) -> None:
		if not hasattr(self, "_engine_line_control_view"):
			return
		self._engine_line_control_view.update(self._variation_navigator)

	def _set_control_visibility(self, control: wx.Window, visible: bool, fallback: wx.Window) -> bool:
		return set_control_visibility(control, visible, fallback)

	def _update_history_controls(self) -> None:
		if not hasattr(self, "first_position_button"):
			return
		try:
			view = self.cursor.view
		except RuntimeError:
			return
		state = (
			self.position_source.history_state
			if self.position_source is not None
			else HistoryState(
				current_index=view.ply,
				last_index=view.latest_history_ply if view.latest_history_ply is not None else view.ply,
				following_live=view.following_live,
				available=view.history_available,
				live_available=True,
				complete=view.history_complete,
				live_index=view.ply + view.plies_behind_live,
				reconciliation_required=view.history_reconciliation_required,
				displayed_detached=not view.following_live,
			)
		)
		controls = project_history_controls(
			state,
			displayed_position_detached=not self._is_displaying_live_source(),
			position_available=self.cursor.position_available,
		)
		self.first_position_button.Enable(controls.first_enabled)
		self.previous_move_button.Enable(controls.previous_enabled)
		self.next_move_button.Enable(controls.next_enabled)
		self.latest_position_button.Enable(controls.latest_enabled)
		self.return_live_button.Enable(controls.live_enabled)

	def _update_workspace_availability_controls(self) -> None:
		if not hasattr(self, "workspace_session"):
			return
		availability = self.workspace_session.availability()
		allowed = availability.is_enabled(WorkspaceOperation.ENGINE_ANALYSIS)
		reason = availability.denial_reason(WorkspaceOperation.ENGINE_ANALYSIS)
		for control in getattr(self, "_engine_analysis_controls", ()):
			if control is getattr(self, "engine_analysis_toggle_button", None):
				continue
			control.Enable(allowed)
			name = self._engine_analysis_control_names[control]
			control.SetName(name if allowed else f"{name}; unavailable: {reason or 'policyRestricted'}")
		if hasattr(self, "engine_results"):
			self.engine_results.Enable(allowed)
		self._update_engine_analysis_controls()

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
			following_live=self.cursor.view.following_live and self._view_snapshot_override is None,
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
		if mode is not InteractionMode.ANALYZE:
			self.analysis_orchestrator.set_branch_analysis_auto_enabled(False)
			self.engine_exploration.cancel(reason=AnalysisCancellationReason.SOURCE_REPLACED)
			self._stop_branch_analysis(AnalysisCancellationReason.SOURCE_REPLACED)

	def _before_workspace_branch_change(self) -> None:
		self.engine_exploration.cancel(reason=AnalysisCancellationReason.POSITION_CHANGED)
		self._stop_branch_analysis(AnalysisCancellationReason.POSITION_CHANGED)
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
		if snapshot.following_live and self.cursor.return_to_live():
			self._view_snapshot_override = None
		self.analysis_source.set_analysis_position(None, None)
		self._render_position()

	def _show_analysis_branch(self, branch: AnalysisBranch) -> None:
		self._analysis_branch = branch
		self._analysis_move_origin = None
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
		analysis_result = getattr(self, "_analysis_result", None)
		self._preview_analysis_result = (
			analysis_result
			if isinstance(analysis_result, AnalysisResult)
			and analysis_result.fen == viewer.root_fen
			and analysis_result.position_id == viewer.source_position_id
			else None
		)
		self._sync_variation_analysis_position(clear_results=viewer.current_ply > 0)
		self._render_position()

	@property
	def _capability_probe(self) -> CapabilityProbe:
		return CapabilityProbe(self.analysis_source.require_capability)

	def _can_analyze_mode(self) -> bool:
		return self._capability_probe.allows(Capability.ENGINE_RECOMMENDATIONS)

	def _can_edit_hypothetical(self) -> bool:
		return self._capability_probe.allows(Capability.HYPOTHETICAL_BRANCH_EDITING)

	def _source_capability_denial(self, capability: Capability) -> PolicyError:
		return self._capability_probe.denial(capability)

	def _clock_text(self, snapshot: SpectatorSnapshot) -> str:
		# The clock belongs to the game position, not to a temporary engine board:
		# a line preview or analysis branch has no clock of its own, so the label
		# keeps showing the source position's confirmed or live reading.
		try:
			view = self.cursor.view
		except RuntimeError:
			view = None
		at_latest_confirmed = (
			view is not None
			and getattr(snapshot, "turns", None) is not None
			and view.ply == snapshot.turns
			and view.fen == snapshot.fen
		)
		if view is not None and not at_latest_confirmed:
			reading = self._historical_clock_reading(snapshot.game_id, view.ply, view.fen)
			if reading is None:
				return f" | No clock recorded at ply {view.ply}"
			projection = project_clock_reading(reading, historical_move=reading.history_ply)
		else:
			reading = self._clock_reading(snapshot)
			projection = project_clock_reading(reading)
		return "" if projection.display_text == "Clock unavailable" else f" | {projection.display_text}"

	def _historical_clock_reading(self, game_id: str, ply: int, fen: str) -> ClockReading | None:
		entry = self.cursor.clock_at(ply)
		if entry is None or (entry.white_ms is None and entry.black_ms is None):
			return None
		board = chess.Board(fen)
		return ClockReading(
			game_id=game_id,
			white_ms=entry.white_ms,
			black_ms=entry.black_ms,
			active_color=None,
			state=ClockState.PAUSED,
			freshness=ClockFreshness.HISTORICAL,
			source=ClockSource.OFFICIAL_BROADCAST if self._broadcast_mode else ClockSource.PUBLIC_SPECTATOR,
			measurement_id=f"history:{game_id}:{entry.ply}",
			received_at=0,
			precision_ms=10,
			history_ply=entry.ply,
			move_number=board.fullmove_number - int(board.turn) if ply else None,
			move_color=("black" if board.turn else "white") if ply else None,
		)

	def _clock_reading(self, snapshot: SpectatorSnapshot | None = None) -> ClockReading | None:
		current = snapshot or self._last_snapshot
		if current is None:
			return None
		if self._broadcast_mode and self._broadcast_session is not None:
			return self._broadcast_session.clock_reading(current.game_id)
		return self.session.clock_reading

	@property
	def _branch_analysis_search_id(self) -> str | None:
		return self.analysis_orchestrator.active_search_id

	def _on_view_position_changed(self) -> None:
		if self._closing or not hasattr(self, "engine_results"):
			return
		if getattr(self, "_variation_navigator", None) is not None or getattr(
			self, "_view_snapshot_override", None
		) is not None:
			# The cursor notification describes the live source, which may advance while
			# the user is inspecting a pinned variation or a restored historical position.
			# Those explicit previews remain independent of automatic live following.
			return
		self._clear_explicit_query()
		analyzing_live = self._analysis_mode_state.mode is InteractionMode.ANALYZE
		if analyzing_live:
			if not self.cursor.view.following_live:
				return
			self._before_workspace_branch_change()
			self._analysis_move_origin = None
		if hasattr(self, "analysis_modes"):
			self.analysis_modes.clear_exploration_lines()
		self._analysis_result = None
		if self._analysis_mode_state.mode is not InteractionMode.ANALYZE:
			self._view_snapshot_override = None
		self.analysis_orchestrator.set_pending_engine_action(None)
		self._variation_navigator = None
		self._variation_from_branch = False
		self._variation_root_fen = None
		self._variation_root_position_id = None
		self.engine_results.Clear()
		self.analysis_status.SetLabel(
			"Analyzing the new position" if self.engine_controller.auto_analysis_enabled
			else "Position changed. Start analysis to inspect this position."
		)
		if analyzing_live:
			try:
				self._analysis_branch = self.analysis_modes.activate_source_position()
			except PolicyError:
				# Authorization may change before its queued UI callback runs. Reconcile
				# to the newest read-only source position without aborting stream polling.
				self._analysis_branch = None
				self._view_snapshot_override = None
				self.analysis_source.set_analysis_position(None, None)
				if not getattr(self, "_defer_live_render", False):
					self._render_position()
			return
		if not getattr(self, "_defer_live_render", False):
			self._render_position()

	def _on_square_button(self, coordinate: str) -> None:
		self._focus_square(coordinate)
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			if getattr(self, "_variation_navigator", None) is not None:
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
		if getattr(self, "_variation_navigator", None) is not None:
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
		move_command = BoardCommand("move", move.uci())
		result = self.workspace_session.dispatch(move_command)
		present_hypothetical_move_sound(
			move_command,
			result,
			workspace_id=self._speech_session_id,
			sound_feedback=self._sound_feedback,
			event_id=f"branch:{branch.source_position_id}:{branch.current_node_id}",
		)
		if result.message:
			self._announce(result.message, category=AnnouncementCategory.USER_REQUESTED)

	def _focus_square(self, coordinate: str) -> None:
		button = self.square_buttons[coordinate]
		self._focused_square = coordinate
		if self._analysis_branch is not None and self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			self._analysis_square = coordinate
		button.SetFocus()

	def _on_key(self, event: wx.KeyEvent) -> None:
		if is_unmodified_f1(event, wx):
			self._open_context_help()
			return
		if self.FindFocus() is self.command_input:
			self._command_field.on_key(event)
			return
		if isinstance(self.FindFocus(), wx.TextCtrl):
			event.Skip()
			return
		if event.GetKeyCode() == wx.WXK_ESCAPE and self.FindFocus() not in self.square_buttons.values():
			escape = resolve_escape_action(
				line_preview_open=getattr(self, "_variation_navigator", None) is not None,
				analyze_mode=(
					getattr(getattr(self, "_analysis_mode_state", None), "mode", None)
					is InteractionMode.ANALYZE
				),
				analysis_branch_active=self._analysis_branch is not None,
			)
			if escape is EscapeAction.LEAVE_ACTIVITY:
				self.Close()
			else:
				self._execute_semantic_action(escape.value)
			return
		board_focused = self.FindFocus() in self.square_buttons.values()
		engine_controls_focused = self.FindFocus() in {
			*self._engine_analysis_controls,
			self.engine_results,
			self.analysis_status,
		}
		action = map_board_gesture(
			key_gesture_from_event(event, wx_special_key_map(wx)),
			board_focused=board_focused,
			command_focused=False,
			spectator_mode=True,
			engine_controls_focused=engine_controls_focused,
			line_preview_open=self._variation_navigator is not None,
			analysis_branch_active=(
				getattr(getattr(self, "_analysis_mode_state", None), "mode", None)
				is InteractionMode.ANALYZE
				and self._analysis_branch is not None
			),
		selected_piece_active=getattr(self, "_analysis_move_origin", None) is not None,
		)
		if action is None:
			event.Skip()
			return
		if not should_process_board_key_action(action, event):
			return
		if action.name != "inspect_square" and hasattr(self, "_square_inspection_repeat"):
			self._square_inspection_repeat.reset()
		if action.name == "cancel_selection":
			self._analysis_move_origin = None
			self._render_position()
			self._announce("Selection cancelled.", kind=FeedbackKind.USER_QUERY)
		elif action.name == "escape":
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
			if target != previous_square:
				self._focus_square(target)
			else:
				present_board_edge_feedback(
					workspace_id=self._speech_session_id,
					square_name=square_accessible_name(self._display_board, target),
					announce=self._announce,
					sound_feedback=self._sound_feedback,
				)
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
		elif action.name == "inspect_square":
			self._inspect_focused_square()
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
		elif action.name == "announce_live_clock":
			self._announce_clock(live=True)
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

	def _execute_command_field(self, command: BoardCommand) -> bool | CommandResult:
		return WatchGameDialog._dispatch_command(self, command, present_here=False)

	def _inspect_focused_square(self) -> None:
		"""Read deterministic tactical facts for the currently displayed square."""
		board = self._display_board
		square = self._focused_square
		origin = self._analysis_move_origin if self._analysis_mode_state.mode is InteractionMode.ANALYZE else None
		repeat = getattr(self, "_square_inspection_repeat", None)
		if repeat is None:
			repeat = self._square_inspection_repeat = SquareInspectionRepeat()
		detailed = repeat.next_is_detailed(board.fen, square, origin)
		try:
			command = square_inspection_command(
				board.fen, square, selected_origin=origin, detailed=detailed,
			)
		except ValueError as error:
			self._announce(str(error), kind=FeedbackKind.USER_QUERY)
			return
		self._run_workspace_command(command)

	def _execute_command(self, command: BoardCommand) -> bool | CommandResult:
		return WatchGameDialog._dispatch_command(self, command, present_here=True)

	def _dispatch_command(self, command: BoardCommand, *, present_here: bool) -> bool | CommandResult:
		if command.kind is CommandKind.BOARD:
			if command.argument is not None:
				if command.argument not in self.square_buttons:
					raise ValueError("Board square must be a1 through h8")
				self._focused_square = command.argument
				if self._analysis_branch is not None and self._analysis_mode_state.mode is InteractionMode.ANALYZE:
					self._analysis_square = command.argument
			return CommandResult(True, True, focus_target="board")
		if command.kind is CommandKind.HELP:
			report, hint = resolve_command_help(
				command.argument,
				available_topics=_SPECTATOR_HELP_TOPICS,
				title_prefix=self._help_title_prefix(),
			)
			if report is not None:
				return CommandResult(True, True, report=report)
			return CommandResult(False, False, hint)
		if command.kind is CommandKind.READ_MOVES:
			history = self.cursor.validated_history()
			if history is None or not history.moves:
				return CommandResult(False, False, "No confirmed move history is available yet.")
			document = LineHistory.from_uci(history.fens[0], history.moves).followed_by(())
			title = "Game moves" if self.cursor.view.history_complete else "Available confirmed game moves"
			if not present_here:
				return CommandResult(True, True, document=document)
			present_move_document(
				document, self._announce, title=title, parent=self, verbosity=current_speech_verbosity(self),
			)
			return True
		if command.kind is CommandKind.ANNOUNCE_POSITION_STATUS:
			self._announce_live_position_status()
			return True
		if command.kind is CommandKind.ANNOUNCE_CONTEXT:
			self._announce_analysis_context()
			return True
		if command.kind is CommandKind.ANNOUNCE_LAST_MOVE:
			self._announce_last_move()
			return True
		if command.kind is CommandKind.ANNOUNCE_CLOCK:
			self._announce_clock()
			return True
		if command.kind is CommandKind.ANNOUNCE_LIVE_CLOCK:
			self._announce_clock(live=True)
			return True
		if command.kind is CommandKind.ANNOUNCE_HISTORICAL_CLOCK:
			self._announce_clock(historical=True)
			return True
		if command.kind is CommandKind.ANNOUNCE_CLOCK_STATUS:
			self._announce_clock(detailed=True)
			return True
		if (
			command.category is not None
			and command.category is not CommandCategory.GAME_INFORMATION
			and command.kind not in {CommandKind.BOARD, CommandKind.PIECES, CommandKind.SCAN}
		):
			if present_here:
				return self._run_workspace_command(command)
			return WatchGameDialog._dispatch_workspace_command(self, command)
		raise ValueError("That command is unavailable in the read-only spectator workspace.")

	def _execute_semantic_action(self, name: str, argument: str | None = None) -> bool:
		return self._run_workspace_command(BoardCommand(name, argument))

	def _dispatch_workspace_command(self, command: BoardCommand, *, _line_ready: bool = False) -> bool | CommandResult:
		if (
			not _line_ready
			and command.name == "analysis_select_line"
		):
			return self._open_engine_line_rank(command.argument)
		result = self.workspace_session.dispatch(command)
		present_hypothetical_move_sound(
			command,
			result,
			workspace_id=self._speech_session_id,
			sound_feedback=self._sound_feedback,
		)
		presented = present_navigation_result(
			command,
			result,
			workspace_id=self._speech_session_id,
			announce=self._announce,
			sound_feedback=self._sound_feedback,
			verbosity=current_speech_verbosity(self),
		)
		return CommandResult(result.accepted, result.clear_input) if presented else result

	def _run_workspace_command(self, command: BoardCommand, *, _line_ready: bool = False) -> bool:
		if (
			not _line_ready
			and command.name == "analysis_select_line"
		):
			return self._open_engine_line_rank(command.argument)
		result = self.workspace_session.dispatch(command)
		if command.name in {"analysis_next_line", "analysis_prev_line"}:
			sync_preview = getattr(self, "_sync_variation_analysis_position", None)
			if callable(sync_preview):
				sync_preview(clear_results=True)
		present_hypothetical_move_sound(
			command,
			result,
			workspace_id=self._speech_session_id,
			sound_feedback=self._sound_feedback,
		)
		presented = present_navigation_result(
			command,
			result,
			workspace_id=self._speech_session_id,
			announce=self._announce,
			sound_feedback=self._sound_feedback,
			verbosity=current_speech_verbosity(self),
		)
		if not presented:
			self._present_command_result(result)
		return result.accepted

	def _present_command_result(self, result: CommandResult) -> None:
		"""Open a move list or read-only text document when produced, otherwise speak its message."""
		def speak(message: str) -> None:
			announce_user_query(self._announce, message)

		present_command_result(
			result,
			self._announce,
			lambda document: present_move_document(
				document, speak, parent=self, verbosity=current_speech_verbosity(self),
			),
			lambda report: present_text_document(report, speak, parent=self),
			verbosity=current_speech_verbosity(self),
		)

	def _line_history(self) -> LineHistory:
		"""Moves already played before the selected line, from the exported spectator history."""
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			branch = self.analysis_modes.active_branch
			if branch is not None:
				return branch_line_history(branch)
		history = self.cursor.validated_history()
		if history is None or not history.fens:
			return LineHistory()
		ply = min(self.cursor.view.ply, len(history.moves))
		return LineHistory.from_uci(history.fens[0], history.moves[:ply])

	def _help_title_prefix(self) -> str:
		if getattr(self, "_broadcast_mode", False):
			return "Broadcast game command help"
		return "Watch Game command help"

	def _read_command_help(self) -> None:
		report, _hint = resolve_command_help(
			None,
			available_topics=_SPECTATOR_HELP_TOPICS,
			title_prefix=self._help_title_prefix(),
		)
		if report is not None:
			present_text_document(report, self._announce, parent=self)

	def _open_context_help(self) -> None:
		if getattr(self, "_broadcast_mode", False):
			game_id = getattr(getattr(self, "session", None), "game_id", None)
			report = broadcast_watcher_help_report(game_id)
		else:
			report = context_help_report(Activity.WATCH_LIVE)
		present_text_document(report, self._announce, parent=self)

	def _execute_source_semantic_action(self, command: BoardCommand) -> bool | CommandResult:
		name, argument = command.name, command.argument
		if name == "move":
			raise ValueError("Moves cannot be submitted from Watch Game. Switch to Analyze mode for hypothetical moves.")
		if name == "first_position":
			return self._first_position()
		if name in {"previous_move", "previous_board_move"}:
			return self._previous_move()
		if name in {"next_move", "next_board_move"}:
			return self._next_move()
		if name == "latest_position":
			return self._latest_position()
		if name == "return_live":
			return self._return_live()
		if name == "announce_clock":
			self._announce_clock()
			return True
		if name == "announce_live_clock":
			self._announce_clock(live=True)
			return True
		if name == "announce_historical_clock":
			self._announce_clock(historical=True)
			return True
		if name == "announce_clock_status":
			self._announce_clock(detailed=True)
			return True
		if name == "analysis_eval":
			self._begin_explicit_query("evaluation")
			return self._announce_evaluation()
		if name == "analysis_best":
			query_action = f"{'best_move_only' if argument is None else 'best_move'}:{argument or 1}"
			self._begin_explicit_query(query_action)
			return self._announce_best_move(
				int(argument) if argument else 1,
				move_only=argument is None,
			)
		if name == "analysis_play_best":
			self._play_best_move()
			return False
		if name == "analysis_start":
			if self.engine_controller.auto_analysis_enabled or self.analysis_orchestrator.branch_analysis_auto_enabled:
				self._announce("Automatic analysis is already enabled.")
			else:
				self._start_analysis()
			return True
		if name == "toggle_engine_analysis":
			self._toggle_analysis()
			return True
		return False

	def _play_best_move(self) -> bool:
		"""Apply one completed engine move to an editable spectator variation."""
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE and self._variation_navigator is None:
			return self._analyze_branch_position("play_best", request_origin=AnalysisRequestOrigin.USER_ACTION)
		try:
			self.analysis_modes.validate_mode(InteractionMode.ANALYZE)
			self.analysis_modes.require_engine_access()
		except PolicyError as error:
			self._announce(describe_feedback_error(error))
			return False
		result = self._current_result(pending_action="play_best_move")
		if result is None:
			if self.analysis_orchestrator.pending_engine_action == "play_best_move":
				self._request_play_best_search()
			return False
		if result.status is not AnalysisStatus.COMPLETE or result.fen != self._display_board.fen:
			self._announce("The engine result does not match the displayed position.")
			return False
		if not result.variations or not result.variations[0].uci_moves:
			self._announce("No best move is available from the current analysis.")
			return False
		uci = result.variations[0].uci_moves[0]
		viewer = self._variation_navigator
		if viewer is not None:
			return self._continue_preview_with_best_move(result, viewer)

		was_view = self._analysis_mode_state.mode is InteractionMode.VIEW
		if was_view:
			mode_result = self.workspace_session.dispatch(BoardCommand("mode_analyze"))
			if not mode_result.accepted:
				self._announce(mode_result.message or "Analyze mode is unavailable for this position.")
				return False
		try:
			self.analysis_modes.require_analyze()
			self.analysis_modes.require_engine_access()
		except PolicyError as error:
			if was_view:
				self.workspace_session.dispatch(BoardCommand("mode_view"))
			self._announce(describe_feedback_error(error))
			return False
		if self._analysis_branch is None or self._analysis_branch.current_fen != result.fen:
			if was_view:
				self.workspace_session.dispatch(BoardCommand("mode_view"))
			self._announce("The displayed position changed. Ask again for its best move.")
			return False
		return bool(self._run_workspace_command(BoardCommand("move", uci)))

	def _continue_preview_with_best_move(
		self,
		result: AnalysisResult,
		viewer: EngineLineViewer,
	) -> bool:
		"""Forward one fresh preview best move to the shared workspace transition."""
		if result.status is not AnalysisStatus.COMPLETE or result.fen != viewer.board.fen():
			self._announce("The engine result does not match the displayed variation position.")
			return False
		if not result.variations or not result.variations[0].uci_moves:
			self._announce("No best move is available from the current analysis.")
			return False
		uci = result.variations[0].uci_moves[0]
		try:
			self.analysis_modes.require_engine_access()
		except PolicyError as error:
			self._announce(describe_feedback_error(error))
			return False
		return bool(self._run_workspace_command(BoardCommand("move", uci)))

	def _request_play_best_search(self) -> bool:
		try:
			options = self._current_engine_options()
			if options.path is None:
				self.analysis_orchestrator.set_pending_engine_action(None)
				self._announce("Choose a default analysis engine in Chess engines first.")
				return False
			self.analysis_orchestrator.set_pending_engine_action("play_best_move")
			search_id, started = self._request_analysis_job(
				options,
				request_type=AnalysisRequestType.APPLY_BEST_MOVE,
				request_origin=AnalysisRequestOrigin.USER_ACTION,
			)
		except (OSError, PolicyError, RuntimeError, ValueError) as error:
			self.analysis_orchestrator.set_pending_engine_action(None)
			self._announce(describe_feedback_error(error))
			return False
		self._announce(
			"Analyzing this position before applying the best move."
			if started else "Engine analysis is running. The move will be applied when ready."
		)
		return bool(search_id)

	def _on_workspace_source_position_changed(
		self, command: BoardCommand, _position: PositionRef, was_following_live: bool
	) -> None:
		announcements = getattr(self, "_engine_announcements", None)
		if announcements is not None:
			announcements.suppress_automatic_speech(
				command.name in {"previous_move", "next_move"},
			)
		self._view_snapshot_override = None
		self._leave_variation()
		if command.name == "return_live":
			analysis_source = getattr(self, "analysis_source", None)
			if analysis_source is not None:
				analysis_source.set_analysis_position(None, None)
		focus_board = command.name == "return_live" and self._focused_button_coordinate() is not None
		self._render_position(focus_board=focus_board)
		if command.name == "return_live":
			self._announce(
				"Following the latest available position."
				if was_following_live
				else "Returned to live position."
			)
		elif command.name in {"previous_move", "next_move"}:
			backward = command.name == "previous_move"
			cursor = getattr(self, "cursor", None)
			crossed_move = None
			if cursor is not None and cursor.position_available:
				ply = cursor.view.ply
				crossed_move = cursor.move_record_at(ply + 1 if backward else ply)
			if crossed_move is not None:
				present_history_step(
					crossed_move,
					backward=backward,
					workspace_id=self._speech_session_id,
					verbosity=current_speech_verbosity(self),
					announce=self._announce,
					sound_feedback=self._sound_feedback,
				)
			else:
				self._announce_view(navigation_backward=backward)
		else:
			self._announce_view(navigation_backward=None)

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
					self._current_engine_options(),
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
					self._current_engine_options(),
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

	def _analyze_branch_position(
		self, action: str, rank: int = 1, *,
		request_origin: AnalysisRequestOrigin = AnalysisRequestOrigin.USER_QUERY,
	) -> bool:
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
		query_action = "evaluation" if action == "evaluation" else f"best:{rank}"
		query_session = (
			self._begin_explicit_query(query_action)
			if request_origin is AnalysisRequestOrigin.USER_QUERY else None
		)
		if action != "select_line":
			self.engine_exploration.cancel()
			self.engine_controller.stop_analysis()
		position_id = branch.position_id
		root_fen = branch.current_fen
		options = self._current_engine_options()
		if action in {"best", "select_line"}:
			try:
				options = resolve_candidate_search(options, rank)
			except ValueError:
				self._announce(f"Choice {rank} is out of range.")
				return False
		cached = branch.current_node.evaluation
		cached_options = self._branch_result_options.get((id(branch), position_id))
		if (
			cached is not None
			and cached.status in {AnalysisStatus.COMPLETE, AnalysisStatus.PROVISIONAL}
			and (request_origin is not AnalysisRequestOrigin.AUTOMATIC or cached.status is AnalysisStatus.COMPLETE)
			and cached.position_id == position_id
			and cached.fen == root_fen
			and cached_options is not None
			and EngineAnalysisController._options_satisfy(cached_options, options)
			and self.analysis_orchestrator.is_branch_result_current(
				cached,
				source_identity=branch.source_session_id,
				position_id=position_id,
				fen=root_fen,
				authorization_context=self.analysis_source.context,
				policy_revision=self._account_guard.policy_service.engine_authorization_revision(
					self.analysis_source.context
				),
				options=options,
			)
		):
			if request_origin is AnalysisRequestOrigin.AUTOMATIC:
				if cached.status is AnalysisStatus.COMPLETE:
					self._announce_engine_result(cached)
				return True
			if action == "evaluation" and cached.variations:
				self._announce_explicit_query_update("evaluation", cached, session=query_session)
				return True
			if action in {"best", "select_line"}:
				variation = variation_by_rank(cached.variations, rank)
				if variation is not None:
					self._announce_explicit_query_update(f"best:{rank}", cached, session=query_session)
					return True
			if (
				action == "play_best"
				and cached.status is AnalysisStatus.COMPLETE
				and cached.variations
				and cached.variations[0].uci_moves
			):
				move = cached.variations[0].uci_moves[0]
				result = self.workspace_session.dispatch(BoardCommand("analysis_engine_move", move))
				if result.accepted:
					if result.move is not None:
						present_hypothetical_move_sound(
							BoardCommand("analysis_engine_move", move),
							result,
							workspace_id=self._speech_session_id,
							sound_feedback=self._sound_feedback,
							event_id=f"branch:{branch.source_position_id}:{branch.current_node_id}",
						)
						self._present_command_result(result)
					else:
						self._announce(result.message or "Applied the best move to the analysis branch.")
					return True
				self._announce(result.message or "Could not apply the best move to the analysis branch.")
				return False
		self._branch_result_options[(id(branch), position_id)] = options
		if action == "play_best":
			request_origin = AnalysisRequestOrigin.USER_ACTION
		self._branch_analysis_request = (branch, position_id, root_fen, action, rank, request_origin)
		authorization_context = self.analysis_source.context
		policy_revision = self._account_guard.policy_service.engine_authorization_revision(authorization_context)
		source_identity = branch.source_session_id
		try:
			self.analysis_orchestrator.start_branch_analysis(
				root_fen,
				position_id,
				options,
				source_identity=source_identity,
				authorization_context=authorization_context,
				policy_revision=policy_revision,
				request_type={
					"evaluation": AnalysisRequestType.EVALUATION,
				"best": AnalysisRequestType.CANDIDATE if rank > 1 else AnalysisRequestType.BEST_MOVE,
				"select_line": AnalysisRequestType.OPEN_LINE,
					"play_best": AnalysisRequestType.APPLY_BEST_MOVE,
				}[action],
				request_origin=request_origin,
				requested_rank=rank if action in {"best", "select_line"} else None,
				workspace_revision=branch.revision,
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
			if query_session is not None and self.analysis_orchestrator.active_request is not None:
				query_session.bind_request(self.analysis_orchestrator.active_request)
			return True
		except (PolicyError, ValueError, RuntimeError) as error:
			self._branch_analysis_request = None
			self._announce(describe_feedback_error(error))
			return False

	def _stop_branch_analysis(
		self,
		reason: AnalysisCancellationReason = AnalysisCancellationReason.USER_STOPPED,
	) -> None:
		self._clear_explicit_query()
		self._branch_analysis_request = None
		orchestrator = getattr(self, "analysis_orchestrator", None)
		if orchestrator is not None:
			orchestrator.cancel(reason)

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
			self.engine_controller.stop_analysis(AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self.engine_exploration.cancel(reason=AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self._stop_branch_analysis(AnalysisCancellationReason.AUTHORIZATION_REVOKED)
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
		active_request = getattr(self, "_branch_analysis_request", None)
		request_origin = AnalysisRequestOrigin.AUTOMATIC
		if (
			active_request is not None
			and ticket == self.analysis_orchestrator.active_ticket
			and active_request[:3] == (branch, position_id, root_fen)
		):
			action, rank, request_origin = active_request[3:]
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
			self._branch_analysis_request = None
			return
		if result.status is AnalysisStatus.PROVISIONAL:
			previous = branch.current_node.evaluation
			if previous is None or previous.status is not AnalysisStatus.COMPLETE:
				self.analysis_modes.analysis_workspace.attach_evaluation(branch, result)
			self._analysis_result = result
			self.engine_results.Set([
				self._engine_presenter.variation(variation, result.fen) for variation in result.variations
			])
			if result.variations:
				self.engine_results.SetSelection(0)
			if request_origin is AnalysisRequestOrigin.USER_QUERY and action == "evaluation" and result.variations:
				self._announce_explicit_query_update(
					"evaluation", result,
					request_id=self.analysis_orchestrator.active_request.request_id
					if self.analysis_orchestrator.active_request else None,
				)
			elif request_origin is AnalysisRequestOrigin.USER_QUERY and action == "best" and result.variations:
				variation = variation_by_rank(result.variations, rank)
				if variation is not None:
					self._announce_explicit_query_update(
						f"best:{rank}", result,
						request_id=self.analysis_orchestrator.active_request.request_id
						if self.analysis_orchestrator.active_request else None,
					)
			return
		self._branch_analysis_request = None
		if result.status is not AnalysisStatus.COMPLETE:
			self._announce(describe_engine_error(result.error.code) if result.error else "Engine analysis failed.")
			return
		self.analysis_modes.analysis_workspace.attach_evaluation(branch, result)
		if action != "play_best":
			options = self._current_engine_options()
			context = self.analysis_source.context
			policy_service = self._account_guard.policy_service

			def prefetch_is_current() -> bool:
				try:
					decision = policy_service.evaluate(PolicyRequest(
						action=PolicyAction.ENGINE_ANALYSIS,
						context=context,
						source_capabilities=frozenset({Capability.ENGINE_RECOMMENDATIONS}),
					))
					return (
						not self._closing
						and self._analysis_branch is branch
						and branch.position_id == position_id
						and branch.current_fen == root_fen
						and branch.source_session_id == ticket.source_identity
						and self._analysis_mode_state.mode is InteractionMode.ANALYZE
						and self.analysis_source.context is context
						and policy_service.is_engine_decision_current(decision, context)
						and policy_service.engine_authorization_revision(context) == policy_revision
						and decision.allowed
					)
				except (OSError, RuntimeError, ValueError, PolicyError):
					return False

			self.analysis_orchestrator.prefetch_completed_result(
				result, options, request_current=prefetch_is_current,
			)
		self._analysis_result = result
		self.engine_results.Set([self._engine_presenter.variation(variation, result.fen) for variation in result.variations])
		if result.variations:
			self.engine_results.SetSelection(0)
		if action == "select_line":
			self._open_branch_engine_line(result, rank)
			return
		if action == "play_best":
			if not result.variations or not result.variations[0].uci_moves:
				self._announce("No best move is available from the current analysis.")
				return
			move_command = BoardCommand("analysis_engine_move", result.variations[0].uci_moves[0])
			move_result = self.workspace_session.dispatch(move_command)
			if not move_result.accepted:
				self._announce(move_result.message or "Could not apply the engine move to the analysis branch.")
				return
			present_hypothetical_move_sound(
				move_command,
				move_result,
				workspace_id=self._speech_session_id,
				sound_feedback=self._sound_feedback,
				event_id=f"branch:{branch.source_position_id}:{branch.current_node_id}",
			)
			self._announce(
				f"{describe_move(move_result.move, current_speech_verbosity(self))}."
				if move_result.move is not None else "The engine move was added to the analysis branch."
			)
			return
		if request_origin is AnalysisRequestOrigin.AUTOMATIC:
			self._announce_engine_result(result, request_origin)
			return
		if action == "evaluation":
			self._announce_explicit_query_update(
				"evaluation", result,
				request_id=self.analysis_orchestrator.active_request.request_id
				if self.analysis_orchestrator.active_request else None,
			)
		else:
			variation = variation_by_rank(result.variations, rank)
			self._announce_explicit_query_update(
				f"best:{rank}", result,
				request_id=self.analysis_orchestrator.active_request.request_id
				if self.analysis_orchestrator.active_request else None,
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
			self.analysis_orchestrator.set_branch_analysis_auto_enabled(False)
			self.engine_controller.stop_analysis(AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self.engine_exploration.cancel(reason=AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self._stop_branch_analysis(AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self._variation_navigator = None
			self._variation_from_branch = False
			self._variation_root_fen = None
			self._variation_root_position_id = None
			analysis_source = getattr(self, "analysis_source", None)
			if analysis_source is not None:
				analysis_source.set_analysis_position(None, None)
			self._render_position()
			self._announce(describe_feedback_error(error))
			return False
		return True

	def _guard_hypothetical_mode(self) -> bool:
		try:
			self.analysis_modes.require_analyze()
		except PolicyError as error:
			self.analysis_orchestrator.set_branch_analysis_auto_enabled(False)
			self.engine_controller.stop_analysis(AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self.engine_exploration.cancel(reason=AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self._stop_branch_analysis(AnalysisCancellationReason.AUTHORIZATION_REVOKED)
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
		self._clear_explicit_query()
		self._stop_branch_analysis(AnalysisCancellationReason.POSITION_CHANGED)
		branch = self.analysis_modes.active_branch
		result = branch.current_node.evaluation if branch is not None and self._can_analyze_mode() else None
		self._analysis_result = result
		self._preview_analysis_result = None
		if result is None:
			self.engine_results.Clear()
		else:
			self.engine_results.Set([self._engine_presenter.variation(variation, result.fen) for variation in result.variations])
			if result.variations:
				self.engine_results.SetSelection(0)
		if (
			self.analysis_orchestrator.branch_analysis_auto_enabled
			and self._analysis_mode_state.mode is InteractionMode.ANALYZE
			and self._can_analyze_mode()
		):
			self._analyze_branch_position("evaluation", request_origin=AnalysisRequestOrigin.AUTOMATIC)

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
		category, priority = resolve_board_feedback_levels(
			category=category, priority=priority, kind=kind,
		)
		announce_speech_text(
			self._speech,
			message,
			lambda value: _deliver_speech_message(value, priority),
			source="spectator-workspace",
			category=category,
			priority=priority,
			session_id=self._speech_session_id,
			revision=revision,
			event_id=event_id,
		)

	def _previous_move(self) -> bool:
		return self._step_history(backward=True)

	def _next_move(self) -> bool:
		return self._step_history(backward=False)

	def _step_history(self, *, backward: bool) -> bool:
		self._view_snapshot_override = None
		moved = self.cursor.previous_move() if backward else self.cursor.next_move()
		if not moved:
			present_history_boundary(
				"Earlier game history is unavailable."
				if backward else "No later position is available in the exported game history.",
				workspace_id=self._speech_session_id,
				announce=self._announce,
				sound_feedback=self._sound_feedback,
			)
			return False
		self._engine_announcements.suppress_automatic_speech(True)
		self._leave_variation()
		self._render_position()
		ply = self.cursor.view.ply
		move = self.cursor.move_record_at(ply + 1 if backward else ply)
		if move is None:
			self._announce_view()
		else:
			present_history_step(
				move,
				backward=backward,
				workspace_id=self._speech_session_id,
				verbosity=current_speech_verbosity(self),
				announce=self._announce,
				sound_feedback=self._sound_feedback,
			)
		return True

	def _first_position(self) -> bool:
		self._view_snapshot_override = None
		if not self.cursor.first_position():
			self._announce("Full move history is unavailable.")
			return False
		self._leave_variation()
		self._render_position()
		self._announce_view()
		return True

	def _latest_position(self) -> bool:
		self._view_snapshot_override = None
		if not self.cursor.latest_position():
			self._announce("Full move history is unavailable.")
			return False
		self._leave_variation()
		self._render_position()
		self._announce_view()
		return True

	def _return_live(self) -> bool:
		self._view_snapshot_override = None
		was_reviewing = not self.cursor.view.following_live
		if not self.cursor.return_to_live():
			self._announce("Live position is unavailable.")
			return False
		self._leave_variation()
		self._render_position(focus_board=self._focused_button_coordinate() is not None)
		self._announce("Returned to live position." if was_reviewing else "Following the latest available position.")
		return True

	def _announce_view(self, *, navigation_backward: bool | None = None) -> None:
		view = self.cursor.view
		move = self._display_last_move()
		if move is not None:
			text = (
				format_navigation_move(
					move, backward=navigation_backward, verbosity=current_speech_verbosity(self),
				)
				if navigation_backward is not None
				else format_history_move(move, current_speech_verbosity(self))
			)
			self._announce(text, kind=FeedbackKind.USER_QUERY)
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
			self._announce(
				format_move_announcement(move, self._display_board, verbosity=current_speech_verbosity(self)),
				kind=FeedbackKind.USER_QUERY,
			)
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
		self._announce(
			format_legal_move_list(
				self._display_board, self._focused_square,
				captures_only=captures_only, verbosity=current_speech_verbosity(self),
			),
			kind=FeedbackKind.USER_QUERY,
		)

	def _flip_board(self) -> None:
		self._white_at_bottom = not self._white_at_bottom
		self._board_grid_view.reorder(self._display_board.ordered_squares(self._white_at_bottom))
		self._focus_square(self._focused_square)
		self._announce("Board flipped. White at bottom." if self._white_at_bottom else "Board flipped. Black at bottom.")

	def _announce_clock(self, *, live: bool = False, historical: bool = False, detailed: bool = False) -> None:
		snapshot = self._last_snapshot
		if snapshot is None:
			self._announce("Clock information is not available yet.", kind=FeedbackKind.USER_QUERY)
			return
		if historical and not live:
			try:
				view = self.cursor.view
			except RuntimeError:
				self._announce("No clock was recorded at this position.", kind=FeedbackKind.USER_QUERY)
				return
			reading = self._historical_clock_reading(snapshot.game_id, view.ply, view.fen)
			if reading is None:
				self._announce("No clock was recorded at this position.", kind=FeedbackKind.USER_QUERY)
				return
			historical_move = reading.history_ply
		else:
			reading = self._clock_reading(snapshot)
			historical_move = None
		tag = getattr(self, "_time_control", None)
		control = parse_pgn_time_control(tag) if reading is None else None
		if control is not None and control.untimed:
			text = "This game has no clock."
		else:
			text = project_clock_reading(reading, historical_move=historical_move, detailed=detailed).spoken_text
		if detailed and (timing := format_time_control(tag)):
			text += f" Time control. {timing}."
		self._announce(text, kind=FeedbackKind.USER_QUERY)

	def _announce_live_position_status(self) -> None:
		if self._last_snapshot is None or not self.cursor.position_available:
			self._announce("No confirmed game position is available yet.", kind=FeedbackKind.USER_QUERY)
			return
		view = self.cursor.view
		snapshot = self._last_snapshot
		latest_board = BoardState(snapshot.fen).board
		latest_move = latest_board.fullmove_number
		if self._broadcast_mode and self._broadcast_session is not None:
			connection = self._broadcast_session.snapshot().state.value.replace("_", " ")
		else:
			connection = self.session.connection_state.value.replace("_", " ")
		if connection == "connected" and self.session.synchronized:
			connection_text = "The stream is connected and synchronized."
		elif self.session.synchronized:
			connection_text = f"The stream is {connection}; the last position is confirmed."
		else:
			connection_text = f"The stream is {connection}; synchronization is not confirmed."
		if getattr(self, "_variation_navigator", None) is not None:
			position_text = (
				f"Viewing an engine variation at ply {self._variation_navigator.current_ply}; "
				f"the latest confirmed game position is move {latest_move}. Use live to return."
			)
		elif self._analysis_branch is not None and self._analysis_mode_state.mode is InteractionMode.ANALYZE:
			position_text = (
				f"Viewing a hypothetical analysis branch; the latest confirmed game position is move {latest_move}. "
				"Use live to return."
			)
		elif self._view_snapshot_override is not None:
			position_text = (
				f"Viewing a saved position; the latest confirmed game position is move {latest_move}. Use live to return."
			)
		elif view.following_live:
			position_text = (
				f"Following the latest confirmed position, move {view.full_move_number}, "
				f"{view.side_to_move} to move."
			)
		else:
			behind_unit = "ply" if view.plies_behind_live == 1 else "plies"
			position_text = (
				f"Reviewing move {view.full_move_number}, {view.side_to_move} to move, "
				f"{view.plies_behind_live} {behind_unit} behind the latest confirmed position, move {latest_move}. "
				"Use live to return."
			)
		if view.history_reconciliation_required and not self._variation_navigator and not self._analysis_branch:
			position_text += (
				f" Earlier move history is incomplete through ply {view.latest_history_ply}; "
				f"the live position is ply {view.ply + view.plies_behind_live}."
			)
		self._announce(f"{position_text} {connection_text}", kind=FeedbackKind.USER_QUERY)

	def _announce_analysis_context(self) -> None:
		if not self.cursor.position_available:
			self._announce("No displayed game position is available yet.", kind=FeedbackKind.USER_QUERY)
			return
		board = self._display_board().board
		activity = "Official broadcast" if self._broadcast_mode else "Watch Live"
		kwargs = {}
		branch = self._analysis_branch if self._analysis_mode_state.mode is InteractionMode.ANALYZE else None
		if self._variation_navigator is not None:
			viewer = self._variation_navigator
			kwargs = {
				"candidate_rank": viewer.selected_rank,
				"preview_ply": viewer.current_ply,
				"preview_length": len(viewer.selected_line.uci_moves),
				"candidate_origin_move": BoardState(viewer.root_fen).board.fullmove_number,
			}
		elif branch is not None:
			pass
		else:
			view = self.cursor.view
			live_move_number = (
				BoardState(self._last_snapshot.fen).board.fullmove_number
				if self._last_snapshot is not None else None
			)
			kwargs = {
				"spectator_plies_behind": view.plies_behind_live,
				"following_live": view.following_live,
				"live_move_number": live_move_number,
			}
		text = format_analysis_context(
			activity=activity,
			mode=self._analysis_mode_state.mode,
			board=board,
			automatic_analysis=(
				self.analysis_orchestrator.branch_analysis_auto_enabled
				or self.engine_controller.auto_analysis_enabled
			),
			branch_ply=branch.current_node.ply_depth if branch is not None else None,
			branch_origin_move=branch.root_board.fullmove_number if branch is not None else None,
			**kwargs,
		)
		self._announce(text, kind=FeedbackKind.USER_QUERY)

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

	def _open_engine_manager(self, _event: wx.CommandEvent) -> None:
		if self._on_manage_engines is None:
			self._announce("Open Chess engines from the main menu to change shared engine settings.")
			return
		self._on_manage_engines(self)
		self._engine_announcements.update_policy(self._engine_settings.current().announcements)

	def _read_engine_status(self, _event: wx.CommandEvent | None = None) -> None:
		status = self._engine_service.get_analysis_status().value.replace("_", " ")
		self._announce(f"Engine analysis status: {status}.")

	def _read_engine_settings(self, _event: wx.CommandEvent | None = None) -> None:
		snapshot = self._engine_settings.current()
		self._announce(
			self._engine_presenter.settings_summary(
				self._current_engine_options(),
				self._engine_service.capabilities(),
				snapshot.exploration_budgets,
			)
			+ " "
			+ describe_announcement_policy(snapshot.announcements)
		)

	def _on_engine_settings_changed(self) -> None:
		if self._closing:
			return
		options = self._current_engine_options()
		self.engine_controller.configuration_changed(options)
		self.engine_exploration.configuration_changed(options)
		self.analysis_orchestrator.configuration_changed(options)
		if not options.prefetch:
			self.engine_exploration.cancel_prefetch()

	def _start_analysis(self, _event: wx.CommandEvent | None = None) -> None:
		try:
			announcements = getattr(self, "_engine_announcements", None)
			if announcements is not None:
				announcements.suppress_automatic_speech(False)
			options = self._current_engine_options()
			if options.path is None:
				self._update_engine_analysis_controls()
				self._announce("Choose an installed UCI engine executable first.")
				return
			self._analysis_result = None
			self.analysis_orchestrator.set_pending_engine_action(None)
			self.engine_results.Clear()
			self._leave_variation()
			position_board = chess.Board(self.analysis_source.fen)
			self.engine_controller.enable_auto_analysis(
				self._current_engine_options,
				callback=lambda result: wx.CallAfter(self._on_engine_result, result),
			)
			self.analysis_status.SetLabel("Automatic analysis enabled")
			self._update_engine_analysis_controls()
			self._announce(
				f"Analyzing viewed position, move {position_board.fullmove_number}."
			)
		except PolicyError as error:
			self._update_engine_analysis_controls()
			self._announce(describe_feedback_error(error))
		except (OSError, RuntimeError, ValueError):
			log.exception("Could not start spectator engine analysis")
			self._update_engine_analysis_controls()
			self._announce("Unable to start engine analysis. Check the engine path and settings.")

	def _stop_workspace_analysis(self) -> bool:
		was_auto_running = self.analysis_orchestrator.branch_analysis_auto_enabled
		self.analysis_orchestrator.set_branch_analysis_auto_enabled(False)
		exploration_stopped = self.engine_exploration.cancel()
		if (
			getattr(self, "_variation_navigator", None) is None
			and self._analysis_mode_state.mode is InteractionMode.ANALYZE
			and self._analysis_branch is not None
		):
			was_running = was_auto_running or exploration_stopped or self._branch_analysis_search_id is not None
			was_running = self.engine_controller.stop_analysis() or was_running
			self._stop_branch_analysis()
			self._update_engine_analysis_controls()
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
		self._clear_explicit_query()
		stopped = self.engine_controller.stop_analysis() or exploration_stopped
		self.analysis_orchestrator.set_pending_engine_action(None)
		self.analysis_status.SetLabel("Stopping analysis" if stopped else "No analysis is running")
		self._announce("Stopping engine analysis." if stopped else "No engine analysis is running.")
		self._update_engine_analysis_controls()

	def _current_result(
		self,
		*,
		pending_action: str | None = None,
		widen_rank: int | None = None,
	) -> AnalysisResult | None:
		preview_active = getattr(self, "_variation_navigator", None) is not None
		if (
			not preview_active
			and self._analysis_mode_state.mode is InteractionMode.ANALYZE
			and self._analysis_branch is not None
		):
			if not self._guard_analysis_mode():
				return None
			result = self._analysis_branch.current_node.evaluation
			if result is None or result.status is not AnalysisStatus.COMPLETE:
				self._announce("No current engine analysis is available for this analysis branch.")
				return None
			return result
		result = self._preview_analysis_result if preview_active else self._analysis_result
		preliminary = getattr(self, "_preliminary_analysis_result", None)
		if (
			preliminary is not None
			and preliminary.status is AnalysisStatus.PROVISIONAL
			and self.engine_controller.is_result_current(preliminary)
			and pending_action != "play_best_move"
		):
			result = preliminary
		elif (
			result is None or result.status is not AnalysisStatus.COMPLETE
			or not self.engine_controller.is_result_current(result)
		):
			result = None
		if result is None:
			if widen_rank is not None:
				self._request_candidate_search(
					widen_rank,
					action=(
						"best_move_only"
						if pending_action is not None and pending_action.startswith("best_move_only:")
						else "best_move"
					),
				)
			elif pending_action:
				self.analysis_orchestrator.set_pending_engine_action(pending_action)
				if self.engine_controller.auto_analysis_enabled:
					self._announce(
						"Engine analysis is running. Your request will be announced when it finishes.",
						kind=FeedbackKind.BACKGROUND_PROGRESS,
					)
			return None
		return result

	def _announce_evaluation(self) -> bool:
		result = self._current_result(pending_action="evaluation")
		if result is None:
			if self.analysis_orchestrator.pending_engine_action == "evaluation" and self.engine_controller.auto_analysis_enabled:
				return True
			return self._request_evaluation_search()
		if result.status is AnalysisStatus.PROVISIONAL:
			self.analysis_orchestrator.set_pending_engine_action("evaluation")
			self._bind_explicit_query_to_search("evaluation")
			self._announce_explicit_query_update("evaluation", result)
			return True
		if result and result.variations:
			self._announce_explicit_query_update("evaluation", result)
			return True
		return self.analysis_orchestrator.pending_engine_action == "evaluation"

	def _begin_explicit_query(self, action: str) -> ExplicitQuerySpeechSession:
		current = getattr(self, "_explicit_query_session", None)
		if current is not None and current.action == action and not current.terminal:
			return current
		if current is not None:
			current.cancel()
		current = ExplicitQuerySpeechSession(action)
		self._explicit_query_session = current
		return current

	def _clear_explicit_query(self) -> None:
		current = getattr(self, "_explicit_query_session", None)
		if current is not None:
			current.cancel()
		self._explicit_query_session = None

	def _bind_explicit_query_to_search(self, action: str, rank: int = 1) -> None:
		current = getattr(self, "_explicit_query_session", None)
		request = self.analysis_orchestrator.active_position_request
		if current is not None and request is not None and current.request_id != request.request_id:
			current.bind_request(request)

	def _announce_explicit_query_update(
		self, action: str, result: AnalysisResult, *, request_id: str | None = None,
		session: ExplicitQuerySpeechSession | None = None,
	) -> None:
		query = session or getattr(self, "_explicit_query_session", None)
		if query is None or query.action != action:
			query = self._begin_explicit_query(action)
		text = query.update(result, self._engine_presenter, request_id=request_id)
		if text:
			self._announce(text, kind=FeedbackKind.USER_QUERY)

	def _announce_best_move(
		self, rank: int = 1, *, move_only: bool = False, progressive_update: bool = False,
	) -> bool:
		pending_action = f"{'best_move_only' if move_only else 'best_move'}:{rank}"
		result = self._current_result(pending_action=pending_action, widen_rank=rank)
		if result is None:
			return self.analysis_orchestrator.pending_engine_action == pending_action
		if result.status is AnalysisStatus.PROVISIONAL:
			self.analysis_orchestrator.set_pending_engine_action(pending_action)
			self._bind_explicit_query_to_search(pending_action, rank)
			self._announce_explicit_query_update(pending_action, result)
			return True
		if not result.variations:
			self._announce_explicit_query_update(pending_action, result)
			return False
		variation = variation_by_rank(result.variations, rank)
		if result.status is AnalysisStatus.PROVISIONAL and variation is None:
			return False
		if variation is None:
			if self.analysis_orchestrator.widened_candidate_rank == rank:
				# The engine answered with fewer lines than asked for (the
				# position itself may have that few moves); stop instead of
				# searching forever.
				self.analysis_orchestrator.set_widened_candidate_rank(None)
			elif self._request_candidate_search(rank):
				return True
			self._announce_explicit_query_update(pending_action, result)
			return False
		self.analysis_orchestrator.set_widened_candidate_rank(None)
		if not variation.san_moves:
			self._announce_explicit_query_update(pending_action, result)
			return False
		self._announce_explicit_query_update(pending_action, result)
		return True

	def _request_candidate_search(self, rank: int, *, action: str = "best_move") -> bool:
		"""Search this viewed position again with at least ``rank`` lines."""
		cursor = getattr(self, "cursor", None)
		if cursor is not None and not cursor.position_available:
			self.analysis_orchestrator.set_pending_engine_action(None)
			self._announce(
				"No confirmed game position is available yet. Wait for the game to load, then try again.",
				kind=FeedbackKind.USER_QUERY,
			)
			return False
		if (
			getattr(self, "_variation_navigator", None) is None
			and self._analysis_mode_state.mode is InteractionMode.ANALYZE
			and self._analysis_branch is not None
		):
			# A widened source search would answer from a different position than
			# the branch being analysed, so the branch keeps what it returned.
			return False
		self.analysis_orchestrator.set_pending_engine_action(f"{action}:{rank}")
		try:
			options = resolve_candidate_search(self._current_engine_options(), rank)
		except ValueError:
			self.analysis_orchestrator.set_pending_engine_action(None)
			self._announce(f"Line {rank} is out of range." if action == "select_line" else f"Choice {rank} is out of range.")
			return False
		self.analysis_orchestrator.set_widened_candidate_rank(rank)
		self._announce(
			f"Searching this position for {rank} candidate lines."
			if action == "select_line"
			else f"Searching this position for choice {rank}."
		)
		try:
			self._request_analysis_job(
				options,
				request_type=(
					AnalysisRequestType.OPEN_LINE
					if action == "select_line"
					else AnalysisRequestType.CANDIDATE
					if rank > 1
					else AnalysisRequestType.BEST_MOVE
				),
				request_origin=(
					AnalysisRequestOrigin.USER_ACTION
					if action == "select_line"
					else AnalysisRequestOrigin.USER_QUERY
				),
				requested_rank=rank,
			)
		except PolicyError as error:
			self.analysis_orchestrator.set_pending_engine_action(None)
			self.analysis_orchestrator.set_widened_candidate_rank(None)
			self._announce(describe_feedback_error(error))
			return False
		except (OSError, RuntimeError, ValueError):
			self.analysis_orchestrator.set_pending_engine_action(None)
			self.analysis_orchestrator.set_widened_candidate_rank(None)
			log.exception("Could not search for the requested candidate")
			self._announce("Unable to search for that candidate. Check the engine path and settings.")
			return False
		return True

	def _request_evaluation_search(self) -> bool:
		"""Run or join an analysis when evaluation is explicitly requested."""
		cursor = getattr(self, "cursor", None)
		if cursor is not None and not cursor.position_available:
			self.analysis_orchestrator.set_pending_engine_action(None)
			self._announce(
				"No confirmed game position is available yet. Wait for the game to load, then try again.",
				kind=FeedbackKind.USER_QUERY,
			)
			return False
		try:
			options = self._current_engine_options()
			if options.path is None:
				self.analysis_orchestrator.set_pending_engine_action(None)
				self._announce("Choose a default analysis engine in Chess engines first.")
				return False
			self.analysis_orchestrator.set_pending_engine_action("evaluation")
			_search_id, started = self._request_analysis_job(
				options, request_type=AnalysisRequestType.EVALUATION,
			)
		except PolicyError as error:
			self.analysis_orchestrator.set_pending_engine_action(None)
			self._announce(describe_feedback_error(error))
			return False
		except (OSError, RuntimeError, ValueError):
			self.analysis_orchestrator.set_pending_engine_action(None)
			log.exception("Could not request an engine evaluation")
			self._announce("Unable to analyze this position. Check the engine path and settings.")
			return False
		self._announce(
			"Analyzing this position for an evaluation."
			if started else "Engine analysis is running. The evaluation will be read when ready."
		)
		return True

	def _request_analysis_job(
		self,
		options: EngineOptions,
		*,
		request_type: AnalysisRequestType = AnalysisRequestType.EVALUATION,
		request_origin: AnalysisRequestOrigin = AnalysisRequestOrigin.USER_QUERY,
		requested_rank: int | None = None,
	) -> tuple[str, bool]:
		callback = lambda result: wx.CallAfter(self._on_engine_result, result)
		search_id, started = self.analysis_orchestrator.request_position_analysis(
			options,
			callback=callback,
			progressive=True,
			request_type=request_type,
			request_origin=request_origin,
			requested_rank=requested_rank,
		)
		request = self.analysis_orchestrator.active_position_request
		current = getattr(self, "_explicit_query_session", None)
		if (
			request is not None and request.origin is AnalysisRequestOrigin.USER_QUERY
			and current is not None and not current.terminal
			and (
				request.request_type is AnalysisRequestType.EVALUATION and current.action == "evaluation"
				or request.request_type in {AnalysisRequestType.BEST_MOVE, AnalysisRequestType.CANDIDATE}
				and current.action.startswith(("best_move:", "best_move_only:"))
			)
		):
			current.bind_request(request)
		return search_id, started

	def _open_engine_line_rank(self, argument: str | None) -> bool:
		"""Open the engine line behind an Alt+number shortcut.

		Without a staged exploration the shortcut had nothing to select; the
		current analysis result is a line list too, so it becomes the viewer. With
		no result yet, the position is searched for that many lines and the line
		opens when the result arrives.
		"""
		text = (argument or "").strip()
		rank = int(text) if text.isdecimal() else 1
		if self._ensure_engine_line_viewer():
			viewer = self.analysis_modes.engine_line_viewer
			if viewer is not None and not any(line.rank == rank for line in viewer.lines):
				if self._analysis_mode_state.mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
					return self._analyze_branch_position(
						"select_line", rank, request_origin=AnalysisRequestOrigin.USER_ACTION,
					)
				return self._request_candidate_search(rank, action="select_line")
			return self._activate_engine_line_rank(rank)
		if self._analysis_mode_state.mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
			return self._analyze_branch_position("select_line", rank, request_origin=AnalysisRequestOrigin.USER_ACTION)
		return self._request_candidate_search(rank, action="select_line")

	def _activate_engine_line_rank(self, rank: int) -> bool:
		"""Select a candidate and open its first move as the immediately useful preview."""
		selected = self._run_workspace_command(
			BoardCommand("analysis_select_line", str(rank)), _line_ready=True,
		)
		if not selected:
			return False
		move = self.analysis_modes.next_line_move()
		viewer = self.analysis_modes.engine_line_viewer
		if viewer is not None and move is not None:
			self._announce(
				f"{'White' if viewer.board.turn else 'Black'} to move.",
				kind=FeedbackKind.USER_QUERY,
			)
		return True

	def _open_branch_engine_line(self, result: AnalysisResult, rank: int) -> bool:
		if not result.variations or variation_by_rank(result.variations, rank) is None:
			self._announce(f"Line {rank} is unavailable for this position.")
			return False
		branch = self._analysis_branch
		if branch is None or result.fen != branch.current_fen or result.position_id != branch.position_id:
			return False
		viewer = EngineLineViewer(result.fen, result.variations, result.position_id)
		self.analysis_modes.set_engine_line_viewer(
			viewer, origin_branch=branch, base_node_id=branch.current_node_id,
		)
		return self._activate_engine_line_rank(rank)

	def _ensure_engine_line_viewer(self) -> bool:
		"""Make the current analysis result selectable without a staged exploration."""
		preview_active = self._variation_navigator is not None
		if self.analysis_modes.engine_line_viewer is not None and not preview_active:
			if self.workspace_session.engine_line_context_is_current():
				return True
			self.analysis_modes.clear_exploration_lines()
		result = self._analysis_result
		branch_result = (
			self._analysis_mode_state.mode is InteractionMode.ANALYZE
			and self._analysis_branch is not None
			and result is self._analysis_branch.current_node.evaluation
		)
		if (
			result is None
			or result.status is not AnalysisStatus.COMPLETE
			or not result.variations
			or (
				branch_result
				and not self.analysis_orchestrator.is_branch_result_current(
					result,
					source_identity=self._analysis_branch.source_session_id,
					position_id=self._analysis_branch.position_id,
					fen=self._analysis_branch.current_fen,
					authorization_context=self.analysis_source.context,
					policy_revision=self._account_guard.policy_service.engine_authorization_revision(
						self.analysis_source.context
					),
					options=self._current_engine_options(),
				)
			)
			or (not branch_result and not self.engine_controller.is_result_current(result))
		):
			return False
		if not preview_active and self._analysis_mode_state.mode is InteractionMode.VIEW:
			current_fen, current_position_id = self._mode_source_position()
			if result.fen != current_fen or result.position_id != current_position_id:
				return False
		viewer = EngineLineViewer(result.fen, result.variations, result.position_id)
		self.analysis_modes.set_engine_line_viewer(
			viewer,
			origin_branch=self._analysis_branch if branch_result else None,
			base_node_id=self._analysis_branch.current_node_id if branch_result else None,
		)
		return True

	def _on_engine_result(self, result: AnalysisResult) -> None:
		if self._closing or not self.analysis_orchestrator.accepts_position_result(result):
			return
		self._update_engine_analysis_controls()
		self.analysis_status.SetLabel(result.status.value.replace("_", " ").capitalize())
		if result.status is AnalysisStatus.PROVISIONAL:
			self._preliminary_analysis_result = result
			if getattr(self, "_variation_navigator", None) is not None:
				self._preview_analysis_result = result
			if result.variations:
				selection = self.engine_results.GetSelection()
				self.engine_results.Set([
					self._engine_presenter.variation(variation, result.fen) for variation in result.variations
				])
				if 0 <= selection < len(result.variations):
					self.engine_results.SetSelection(selection)
				elif self.engine_results.GetCount():
					self.engine_results.SetSelection(0)
			self.analysis_status.SetLabel(
				f"Preliminary result: {self._engine_presenter.variation(result.variations[0], result.fen)}"
				if result.variations else "Preliminary analysis"
			)
			pending_action = self.analysis_orchestrator.pending_engine_action
			if pending_action == "evaluation":
				self._announce_evaluation()
			elif pending_action and pending_action.startswith(("best_move:", "best_move_only:")):
				self._announce_best_move(
					int(pending_action.split(":", 1)[1]),
					move_only=pending_action.startswith("best_move_only:"),
					progressive_update=True,
				)
			return
		if result.status is AnalysisStatus.ERROR:
			self.analysis_orchestrator.set_pending_engine_action(None)
			self._preliminary_analysis_result = None
			if getattr(self, "_variation_navigator", None) is not None:
				self._preview_analysis_result = None
			self._announce(describe_engine_error(result.error.code) if result.error else "Engine analysis failed.")
		elif result.status is AnalysisStatus.CANCELLED:
			self.analysis_orchestrator.set_pending_engine_action(None)
			self._preliminary_analysis_result = None
			if getattr(self, "_variation_navigator", None) is not None:
				self._preview_analysis_result = None
			self._announce("Analysis stopped.")
		elif result.variations:
			self._preliminary_analysis_result = None
			if getattr(self, "_variation_navigator", None) is not None:
				self._preview_analysis_result = result
			else:
				self._analysis_result = result
			self.engine_results.Set([self._engine_presenter.variation(line, result.fen) for line in result.variations])
			pending_action = self.analysis_orchestrator.pending_engine_action
			self.analysis_orchestrator.set_pending_engine_action(None)
			if pending_action == "evaluation":
				self._announce_explicit_query_update(pending_action, result)
				return
			if pending_action == "play_best_move":
				self._play_best_move()
				return
			if pending_action and pending_action.startswith(("best_move:", "best_move_only:")):
				self._announce_best_move(
					int(pending_action.split(":", 1)[1]),
					move_only=pending_action.startswith("best_move_only:"),
				progressive_update=True,
				)
				return
			if pending_action and pending_action.startswith("select_line:"):
				rank = int(pending_action.split(":", 1)[1])
				if variation_by_rank(result.variations, rank) is None:
					self._announce(f"Line {rank} is unavailable for this position.")
					return
				self._open_engine_line_rank(str(rank))
				return
			self._announce_engine_result(result)
		else:
			pending_action = self.analysis_orchestrator.pending_engine_action
			self.analysis_orchestrator.set_pending_engine_action(None)
			if pending_action and pending_action.startswith("select_line:"):
				rank = int(pending_action.split(":", 1)[1])
				self._announce(f"Line {rank} is unavailable for this position.")
				return
			if pending_action == "play_best_move":
				self._announce("No best move is available from the current analysis.")
				return
			if pending_action == "evaluation" or (
				pending_action and pending_action.startswith(("best_move:", "best_move_only:"))
			):
				self._announce_explicit_query_update(pending_action, result)
			else:
				self._announce_engine_result(result)

	def _announce_engine_result(
		self,
		result: AnalysisResult,
		request_origin: AnalysisRequestOrigin = AnalysisRequestOrigin.AUTOMATIC,
	) -> None:
		"""Speak this result only if the saved announcement policy allows it."""
		self._engine_announcements.update_policy(self._engine_settings.current().announcements)
		announcement = self._engine_announcements.announcement_for_origin(
			request_origin, result, self._engine_presenter
		)
		if announcement:
			self._announce(announcement)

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
			self._push_current_preview(viewer.root_fen)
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

	def _push_current_preview(self, next_root_fen: str) -> None:
		"""Save the currently displayed preview before opening a nested line."""
		viewer = getattr(self, "_variation_navigator", None)
		if viewer is None or viewer.board.fen() != next_root_fen:
			return
		if not hasattr(self, "_preview_stack"):
			self._preview_stack = []
		self._preview_stack.append((
			viewer,
			self._variation_root_fen,
			self._variation_root_position_id,
			self._variation_from_branch,
			self._focused_square,
			self._selection_before_variation,
			self._preview_analysis_result,
			self.analysis_modes.engine_line_origin_branch,
			self.analysis_modes.engine_line_base_node_id,
		))

	def _restore_parent_preview(self) -> bool:
		if not getattr(self, "_preview_stack", None):
			return False
		(
			viewer,
			root_fen,
			root_position_id,
			from_branch,
			focused_square,
			selection_before,
			analysis_result,
			origin_branch,
			base_node_id,
		) = self._preview_stack.pop()
		self._variation_navigator = viewer
		self._variation_root_fen = root_fen
		self._variation_root_position_id = root_position_id
		self._variation_from_branch = from_branch
		self._focused_square = focused_square
		self._selection_before_variation = selection_before
		self._preview_analysis_result = analysis_result
		self._preliminary_analysis_result = None
		self.analysis_modes.set_engine_line_viewer(
			viewer,
			origin_branch=origin_branch,
			base_node_id=base_node_id,
		)
		self._sync_variation_analysis_position()
		self._render_position()
		if analysis_result is not None:
			self.engine_results.Set([
				self._engine_presenter.variation(line, analysis_result.fen)
				for line in analysis_result.variations
			])
		self._focus_square(focused_square)
		self._announce("Returned to the previous engine variation position.")
		return True

	def _sync_variation_analysis_position(self, *, clear_results: bool = False) -> None:
		navigator = getattr(self, "_variation_navigator", None)
		if (
			navigator is None or self._variation_root_fen is None
			or self._variation_root_position_id is None
		):
			return
		analysis_source = getattr(self, "analysis_source", None)
		if analysis_source is None:
			return
		if navigator.current_ply == 0:
			analysis_source.set_analysis_position(
				self._variation_root_fen, self._variation_root_position_id
			)
		else:
			fen = navigator.board.fen()
			position_id = (
				f"{self._variation_root_position_id}:pv:{navigator.selected_variation.rank}:"
				f"{navigator.current_ply}:{fen}"
			)
			analysis_source.set_analysis_position(fen, position_id)
		if clear_results:
			self._preview_analysis_result = None
			self._preliminary_analysis_result = None
			self.engine_results.Clear()
			self.analysis_status.SetLabel("Variation position changed. Analyze this position to inspect it.")

	def _return_from_line_preview(self) -> bool:
		viewer = self._variation_navigator
		if viewer is None:
			return False
		if self._restore_parent_preview():
			return True
		view = self.cursor.view
		root_position_id = (
			self._analysis_branch.source_position_id
			if self._variation_from_branch and self._analysis_branch is not None
			else self._variation_root_position_id
		)
		live_advanced = (
			view.following_live
			and self._view_snapshot_override is None
			and root_position_id != view.position_id
		)
		viewer.return_to_root()
		self._leave_variation(render=not live_advanced)
		if live_advanced:
			# Incoming moves kept the preview pinned. Reconcile the visible position
			# and analysis branch now that the preview no longer owns the display.
			self._on_view_position_changed()
		self._focus_square(self._focused_square)
		self._announce(
			"Returned to the latest confirmed game position."
			if live_advanced else "Returned to the position where the line began."
		)
		return True

	def _leave_variation(self, *, render: bool = True) -> None:
		if getattr(self, "_variation_navigator", None) is not None:
			self._variation_navigator = None
			getattr(self, "_preview_stack", []).clear()
			self._focused_square = self._selection_before_variation
			if self._variation_from_branch:
				self._analysis_square = self._focused_square
				self._variation_from_branch = False
			# The preview borrows the analysis source. The game cursor or branch owns
			# the position after exit, including explicit history selections.
			analysis_source = getattr(self, "analysis_source", None)
			if analysis_source is not None:
				analysis_source.set_analysis_position(None, None)
			self._preview_analysis_result = None
			self._variation_root_fen = None
			self._variation_root_position_id = None
			if render:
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
		history = self.cursor.validated_history()
		if history is None:
			self._announce("Validated move history is not available to save yet.")
			return
		if not self.cursor.view.history_complete:
			latest_ply = self.cursor.view.latest_history_ply or 0
			self._announce(
				f"Only validated history through ply {latest_ply} can be saved while later moves are being reconciled."
			)
		dialog = wx.FileDialog(self, message="Save observed Lichess game as PGN", wildcard="PGN files (*.pgn)|*.pgn", style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT)
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			path = Path(dialog.GetPath())
			pgn = serialize_spectator_history(history, self._pgn_text)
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

	def _begin_close(self) -> None:
		if self._closing:
			return
		self._closing = True

		def attempt(description: str, step) -> None:
			# Retirement must reach every owned resource even when an earlier
			# release fails; a stuck cleanup step cannot strand the rest.
			try:
				step()
			except Exception:
				log.exception("Spectator workspace could not %s during close", description)

		def unsubscribe_engine_settings() -> None:
			if getattr(self, "_unsubscribe_engine_settings", None) is not None:
				self._unsubscribe_engine_settings()
				self._unsubscribe_engine_settings = None

		def unsubscribe_engine_selection() -> None:
			if getattr(self, "_unsubscribe_engine_selection", None) is not None:
				self._unsubscribe_engine_selection()
				self._unsubscribe_engine_selection = None

		def close_position_source() -> None:
			if self.position_source is not None:
				self.position_source.close()

		def shutdown_engine_service() -> None:
			threading.Thread(
				target=self._engine_service.shutdown, name="ChessBeaconSpectatorEngineShutdown", daemon=True,
			).start()

		def close_stream() -> None:
			if self.stream is not None:
				threading.Thread(
					target=self.stream.close, name="ChessBeaconSpectatorShutdown", daemon=True
				).start()

		attempt("unsubscribe engine settings", unsubscribe_engine_settings)
		attempt("unsubscribe engine selection", unsubscribe_engine_selection)
		attempt("cancel history reconciliation", self.cursor.history_reconciliation.cancel)
		attempt("retire its lifecycle", self.workspace_session.close)
		attempt(
			"cancel its analysis jobs",
			lambda: self.analysis_job_manager.cancel_workspace(self._analysis_job_workspace_id),
		)
		attempt("close its analysis orchestrator", self.analysis_orchestrator.close)
		attempt("unsubscribe policy revisions", self._unsubscribe_policy_revision)
		attempt("unsubscribe the broadcast session", self._unsubscribe_broadcast_session)
		attempt("invalidate its speech session", lambda: self._speech.invalidate_session(self._speech_session_id))
		attempt("cancel its sound feedback", self._cancel_sound_feedback)
		attempt("release speech ownership", self._release_speech_ownership)
		attempt("stop its timer", self._timer.Stop)
		attempt("unsubscribe cursor changes", self._unsubscribe_cursor)
		attempt("close its position source", close_position_source)
		attempt("close engine exploration", self.engine_exploration.close)
		attempt(
			"stop branch analysis",
			lambda: self._stop_branch_analysis(AnalysisCancellationReason.WORKSPACE_CLOSED),
		)
		attempt("release the engine controller", self.engine_controller.release)
		attempt("shut down the engine service", shutdown_engine_service)
		attempt("close the analysis source", self.analysis_source.close)
		attempt("close the spectator stream", close_stream)

	def _cancel_sound_feedback(self) -> None:
		if self._sound_feedback is not None:
			self._sound_feedback.cancel_workspace(self._speech_session_id)

	def _release_speech_ownership(self) -> None:
		if self._speech.foreground_session == self._speech_session_id:
			self._speech.set_foreground_session(None)

	def prepare_for_shutdown(self) -> None:
		"""Stop owned timers, streams and engine work without ending the modal loop."""
		self._begin_close()

	def _on_close(self, event: wx.CloseEvent) -> None:
		self._begin_close()
		if self.IsModal():
			self.EndModal(wx.ID_CANCEL)
		else:
			event.Skip()
