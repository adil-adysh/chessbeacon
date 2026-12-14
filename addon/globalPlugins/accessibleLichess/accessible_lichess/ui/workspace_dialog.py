from __future__ import annotations

import threading
import webbrowser
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from time import monotonic
from typing import Literal
from uuid import uuid4

import chess
import config
import logHandler
import wx

from ..application import lifecycle
from ..application.analysis_jobs import (
	AnalysisCancellationReason,
	AnalysisJobManager,
)
from ..application.analysis_modes import AnalysisModeCoordinator, ViewSnapshot
from ..application.analysis_orchestrator import AnalysisOrchestrator, AnalysisResultDisposition
from ..application.board_workspace import BoardWorkspaceSession
from ..application.capability_probe import CapabilityProbe
from ..application.commands import BoardCommand, CommandKind, CommandResult
from ..application.diagnostics import DiagnosticEvent, DiagnosticKind, DiagnosticSink, record_diagnostic
from ..application.displayed_position import (
	DisplayBranch,
	DisplayPreview,
	resolve_display_position,
)
from ..application.engine_line_viewer import EngineLineViewer, PreviewCursor
from ..application.escape_behavior import EscapeAction, resolve_escape_action
from ..application.exploration_dsl import ExplorationRequest
from ..application.exploration_origin import resolve_exploration_origin
from ..application.game_updates import GameUpdateKind, GameUpdateState, classify_game_update
from ..application.interaction_mode import (
	InteractionMode,
	historical_position_blocks_real_move,
)
from ..application.line_document import LineHistory, branch_line_history
from ..application.matchmaking import (
	PRESETS,
	BoardSeekSupport,
	MatchmakingConfig,
	MatchmakingMode,
	format_config_summary,
	format_preset_announcement,
	validate_config,
)
from ..application.notifications import (
	NotificationKind,
	NotificationPreferences,
	NotificationPreferencesStore,
	correspondence_turns_started,
	should_notify,
)
from ..application.online_activity import (
	AccountActivityState,
	GameLifecycle,
	GameOrigin,
	MatchmakingState,
	OnlineActivitySnapshot,
	OnlineSurface,
)
from ..application.online_game_recovery import (
	apply_recovered_terminal_event,
	terminal_event_from_pgn,
)
from ..application.operations import OperationCoordinator, OperationKind, OperationTicket
from ..application.position_sources import (
	MoveSubmitter,
	OfflineGamePositionSource,
	OnlineGamePositionSource,
	PGNReviewPositionSource,
)
from ..application.runtime import Submission
from ..application.sound_events import (
	FeedbackOrigin,
	SoundCue,
	offline_result_cue,
	online_result_cue,
)
from ..application.sound_preferences import SoundPreferencesStore
from ..application.square_inspection import SquareInspectionRepeat, square_inspection_command
from ..application.workspace import (
	DisplayKind,
	DisplayPosition,
	PositionRef,
	SourceIdentity,
	WorkspaceOperation,
	WorkspaceSnapshot,
	WorkspaceSourceBinding,
	display_kind_for,
)
from ..application.workspace_lifecycle import (
	WorkspaceLifecycle,
	WorkspaceLifecycleSnapshot,
	WorkspacePhase,
	WorkspaceTransitionError,
)
from ..chess_core.board import BoardState, resolve_move_notation
from ..chess_core.move_line import describe_uci_line
from ..controller.controller import AppMode, ChessController
from ..controller.game_controller import OfflineGameController
from ..controller.keyboard import BoardKeyAction, KeyGesture, map_board_gesture
from ..engine.branch import AnalysisBranch, AnalysisNode
from ..engine.controller import DisplayedPositionAnalysisSource, EngineAnalysisController
from ..engine.exploration import EngineExplorationService
from ..engine.models import (
	AnalysisRequestOrigin,
	AnalysisRequestType,
	AnalysisResult,
	AnalysisStatus,
	EngineOptions,
	EngineRole,
	ExplorationBudgets,
	ExplorationResult,
)
from ..engine.opponent import EngineOpponentController
from ..engine.selection import EngineSelectionService
from ..engine.service import EngineService
from ..engine.settings import (
	EngineSettingsSnapshot,
	EngineSettingsStore,
	resolve_candidate_search,
)
from ..engine.variation import (
	StaleVariationError,
	VariationNavigator,
	cycle_variation_piece,
	move_variation_selection,
	scan_variation_ray,
)
from ..lichess.async_streams import AsyncOnlineGameStreamService
from ..lichess.auth import LichessAccount, LichessOAuth, OAuthError
from ..lichess.cache import LichessDataCache
from ..lichess.challenges import (
	ChallengeLists,
	LichessChallenges,
	default_opponent_rating_range,
)
from ..lichess.client import AuthenticatedLichessClient, LichessAPIError
from ..lichess.credentials import WindowsCredentialStore
from ..lichess.game_history import LichessGameHistory
from ..lichess.games import LichessGames, OngoingGame
from ..lichess.models import MoveSubmissionState, OnlineGameSnapshot, OnlineSessionState, PendingMove
from ..lichess.online_session import (
	AccountListRefreshCoordinator,
	AccountListRefreshToken,
	AccountRefreshFence,
	OnlineGameSession,
)
from ..lichess.streaming.retirement import retire
from ..lichess.streams import (
	AccountConnectionState,
	AccountEvent,
	AccountEventKind,
	AccountEventService,
	OnlineGameStreamService,
	apply_account_stream_state,
)
from ..lichess.sync_service import LichessPlatform
from ..offline.archive import OfflineGameArchive
from ..offline.game_settings import GameSettings, OpponentKind, PlayerColor
from ..offline.persistence import (
	LoadedGame,
	parse_pgn_collection,
	resume_game,
	serialize_session_state,
	write_pgn_atomically,
)
from ..offline.preferences import save_game_preferences
from ..policies.capabilities import Capability, GameContext, PolicyAction, PolicyError
from ..policies.service import (
	PolicyRequest,
	PolicyService,
	decode_protected_account_marker,
	encode_protected_account_marker,
	protected_marker_revision_is_current,
)
from ..presentation.analysis_context import format_analysis_context
from ..presentation.announcements import (
	ClockWarningTracker,
	format_game_status,
	format_legal_move_list,
	format_move_announcement,
	format_online_result,
	format_pgn_boundary,
	format_square,
	plan_opponent_move_announcements,
	square_accessible_name,
	summary_announcement,
)
from ..presentation.board_view import BoardViewDriver, apply_display_projection
from ..presentation.command_feedback import describe_branch_choices
from ..presentation.command_help import resolve_command_help
from ..presentation.connection_status import (
	plan_account_connection_announcement,
	plan_game_connection_announcement,
	plan_pgn_export_message,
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
from ..presentation.game_clock import project_clock_reading
from ..presentation.game_controls import project_offline_game_controls
from ..presentation.history_controls import project_history_controls
from ..presentation.inspection import inspect_position
from ..presentation.move_confirmation import confirmed_move_record, describe_confirmation
from ..presentation.move_speech import (
	Verbosity,
	describe_move,
)
from ..presentation.online_activity import (
	project_online_activity,
)
from ..presentation.online_controls import (
	ChallengeFilter,
	format_challenge_row,
	format_ongoing_game_count,
	project_challenge_controls,
	project_matchmaking_controls,
	project_ongoing_game_openability,
	project_online_game_controls,
)
from ..presentation.position_subject import last_move_of_display
from ..presentation.sound_feedback_service import SoundFeedbackService
from ..presentation.speech import (
	AnnouncementCategory,
	AnnouncementPriority,
	FeedbackKind,
	SpeechCoordinator,
	announce_speech_text,
	format_exploration_line,
	format_exploration_request,
	format_exploration_summary,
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
from ..sessions.models import MoveRejected, PlayerKind, SessionStatus
from ..sessions.offline import OfflineGameSession
from ..ui.account_control_state import (
	AccountControlState,
	account_control_state_from_snapshot,
)
from ..ui.account_controls import LichessAccountControls
from ..ui.navigation import (
	Activity,
	FocusPolicy,
	OngoingGameSummary,
	format_ongoing_game_label,
)
from .accessibility import NamedAccessible as _NamedAccessible
from .accessibility import name_field
from .activity_state import resolve_activity_page, shows_board, workspace_pages
from .board_grid import BoardGrid
from .challenge_dialog import ChallengeCreationForm
from .command_field import CommandField
from .command_result_presenter import announce_user_query, present_command_result
from .control_visibility import set_control_visibility
from .engine_line_control_view import EngineLineControlView
from .focus import focus_if_available, focus_is_within
from .key_event_policy import should_process_board_key_action
from .keyboard_adapter import is_unmodified_f1, key_gesture_from_event, wx_special_key_map
from .line_document_view import present_move_document, present_text_document
from .nvda_speech import current_speech_verbosity
from .nvda_speech import deliver_speech_message as _deliver_speech_message
from .online_activity_view import OnlineActivityView
from .settings_adapter import (
	GAME_CONFIG_SECTION as _GAME_CONFIG_SECTION,
)
from .settings_adapter import create_engine_settings_store
from .settings_view import SettingsView

log = logHandler.log


def _create_game_stream(platform, api, session, game_id):
	"""Build the game-stream service through the platform when it can.

	The platform owns the runtime and the asynchronous transport, so it decides
	whether the stream is a coroutine task or a worker thread. Without a platform
	the dialog falls back to the thread implementation.
	"""
	factory = getattr(platform, "game_stream", None)
	if callable(factory):
		return factory(api, session, game_id)
	return OnlineGameStreamService(api, session, game_id)


def _close_game_stream(
	service,
	*,
	thread_name: str = "ChessBeaconGameClose",
	preserve_session: bool = False,
) -> None:
	"""Close a game stream without blocking the UI thread.

	The asynchronous service's ``close()`` only cancels a task, so it runs
	inline. The synchronous service joins its reader thread, so that close is
	retired to a short-lived thread as before.
	"""
	if isinstance(service, AsyncOnlineGameStreamService):
		service.stop(preserve_session=preserve_session)
		return
	stop = getattr(service, "stop", None)
	if callable(stop):
		target = stop
		kwargs = {"preserve_session": preserve_session}
	else:
		target = service.close
		kwargs = {}
	threading.Thread(
		target=target,
		kwargs=kwargs,
		name=thread_name,
		daemon=True,
	).start()


class ChessDialog(wx.Dialog):
	"""A screen-reader-friendly, keyboard-driven offline chess board."""

	def __init__(
		self,
		parent: wx.Window,
		on_destroy: Callable[[ChessDialog], None],
		on_menu: Callable[[], None],
		on_help: Callable[[Activity], None],
		speech: SpeechCoordinator | None = None,
		diagnostic_sink: DiagnosticSink | None = None,
		*,
		review_only: bool = False,
		offline_only: bool = False,
		policy_service: PolicyService | None = None,
		sound_feedback: SoundFeedbackService | None = None,
		sound_preferences: SoundPreferencesStore | None = None,
		notification_preferences: NotificationPreferencesStore | None = None,
		lichess_platform: LichessPlatform | None = None,
		engine_settings: EngineSettingsStore | None = None,
		analysis_job_manager: AnalysisJobManager | None = None,
		engine_selection: EngineSelectionService | None = None,
		on_manage_engines: Callable[[], None] | None = None,
		offline_game_archive: OfflineGameArchive | None = None,
	):
		display = wx.GetDisplaySize()
		size = (min(1440, max(800, display.width - 48)), min(900, max(560, display.height - 80)))
		title = "ChessBeacon — Review & Analyze" if review_only else "ChessBeacon"
		super().__init__(parent, title=title, size=size, style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
		self._review_only = review_only
		self._offline_only = offline_only
		account_enabled = not (review_only or offline_only)
		self._platform = lichess_platform if account_enabled else None
		self._platform_for_cache = lichess_platform
		self._offline_game_archive = offline_game_archive
		self._archived_session_ids: set[str] = set()
		self.SetMinSize((min(size[0], 960), min(size[1], 640)))
		self.Centre()
		self._diagnostic_sink = diagnostic_sink
		self._sound_feedback = sound_feedback
		self._sound_preferences = sound_preferences
		self._notification_preferences = notification_preferences
		# wx.Accessible adapters must outlive the windows they describe. A local
		# list can be collected while the native control still holds the pointer.
		self._named_accessibles: list[wx.Accessible] = []
		effective_policy = policy_service or (
			lichess_platform.policy_service if (account_enabled and lichess_platform is not None) else PolicyService(diagnostic_sink=diagnostic_sink)
		)
		self.controller = ChessController(
			policy_service=effective_policy,
		)
		self.controller.select_square("e4")
		self.session = OfflineGameSession(GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, analysis_only=True))
		self.engine_opponent_controller = None
		self.game_controller = OfflineGameController(
			self.session,
			self.controller,
			dispatch=lambda callback: wx.CallAfter(callback),
		)
		self._analysis_job_workspace_id = f"workspace:{uuid4().hex}"
		# Ownership is explicit: an injected manager is borrowed from the global
		# plugin and outlives this dialog, while a privately created one is closed
		# here. Closing a borrowed manager used to disable analysis for every other
		# activity in the add-on.
		self._owns_analysis_job_manager = analysis_job_manager is None
		self.analysis_job_manager = analysis_job_manager or AnalysisJobManager(diagnostic_sink=diagnostic_sink)
		self.engine_service = EngineService(
			authorize=lambda: self._require_source_capability(Capability.ENGINE_RECOMMENDATIONS),
			authorize_opponent=self._authorize_engine_opponent,
		)
		self.engine_settings = engine_settings or create_engine_settings_store()
		self._unsubscribe_engine_settings = self.engine_settings.subscribe(
			lambda: wx.CallAfter(self._on_engine_settings_changed)
		)
		self._engine_selection = engine_selection
		self._on_manage_engines = on_manage_engines
		self._selected_analysis_engine_id: str | None = None
		self._unsub_engine_selection: Callable[[], None] | None = (
			engine_selection.subscribe(lambda: wx.CallAfter(self._on_engine_selection_changed))
			if engine_selection is not None
			else None
		)
		self._engine_presenter = EngineFeedbackPresenter(self._current_engine_verbosity)
		self._engine_announcements = EngineAnnouncementPlanner()
		self._explicit_query_session: ExplicitQuerySpeechSession | None = None
		# Set while a search asks for more candidate lines than the saved MultiPV.
		self._displayed_analysis_source = DisplayedPositionAnalysisSource(self.controller)
		self.engine_controller = EngineAnalysisController(
			self._displayed_analysis_source,
			self.engine_service,
			job_manager=self.analysis_job_manager,
			workspace_id=self._analysis_job_workspace_id,
			source_identity=self._analysis_job_source_identity,
		)
		self.engine_exploration = EngineExplorationService(
			self.engine_service,
			job_manager=self.analysis_job_manager,
			workspace_id=self._analysis_job_workspace_id,
		)
		self.analysis_orchestrator = AnalysisOrchestrator(
			self.analysis_job_manager,
			self._analysis_job_workspace_id,
			self.engine_service,
			self.engine_exploration,
			position_controller=self.engine_controller,
		)
		self._engine_shutdown = False
		self._dirty = False
		self._clock_warnings = ClockWarningTracker()
		self._last_announced_moves: tuple[str, ...] = ()
		self._last_announced_result = None
		self._last_announced_status = self.session.snapshot.status
		self._engine_shutdown_thread: threading.Thread | None = None
		self._analysis_result: AnalysisResult | None = None
		self._preview_analysis_result: AnalysisResult | None = None
		self._preliminary_analysis_result: AnalysisResult | None = None
		self._preview_stack: list[tuple] = []
		self._branch_result_options: dict[tuple[int, str], EngineOptions] = {}
		self._variation_navigator: VariationNavigator | None = None
		self._variation_root_fen: str | None = None
		self._variation_root_position_id: str | None = None
		self._variation_square = "e4"
		self._analysis_branch: AnalysisBranch | None = None
		self._analysis_square = self.controller.focused_square
		self._analysis_move_origin: str | None = None
		self._view_move_origin: str | None = None
		self.analysis_orchestrator.set_branch_analysis_auto_enabled(False)
		self._branch_analysis_request: tuple | None = None
		self._selection_before_variation = self.controller.focused_square
		self._on_destroy = on_destroy
		self._on_menu = on_menu
		self._menu_action_override: Callable[[], None] | None = None
		self._on_help = on_help
		self._activity = Activity.REVIEW_ANALYZE if review_only else Activity.OFFLINE
		self._focus_policy = FocusPolicy()
		self._speech = speech or SpeechCoordinator()
		self._speech_session_id = f"workspace-{uuid4().hex}"
		self._workspace_lifecycle = WorkspaceLifecycle(
			self._speech_session_id,
			on_phase_changed=self._on_workspace_phase_changed,
		)
		self._auto_analysis_requested = False
		self._operations = OperationCoordinator(self._speech_session_id)
		self._position_source: OfflineGamePositionSource | OnlineGamePositionSource | PGNReviewPositionSource | None = (
			OfflineGamePositionSource(
				self.session,
				policy_service=self.controller.policy_service,
				interaction_mode=lambda: self.controller.interaction_mode,
			)
		)
		self._ray_indexes = {True: 0, False: 0}
		self._ray_square = self.controller.focused_square
		self._online_closed = not account_enabled
		self._online_activity_view = OnlineActivityView(self)
		self._lichess_data_cache = (
			lichess_platform.memory_cache if lichess_platform is not None else LichessDataCache()
		)
		self._platform_unsubscribers: list[Callable[[], None]] = []
		self._online_oauth: LichessOAuth | None = None
		self._online_api: AuthenticatedLichessClient | None = None
		self._online_account: LichessAccount | None = None
		self._account_events: AccountEventService | None = None
		self._challenges: LichessChallenges | None = None
		self._games: LichessGames | None = None
		self._history: LichessGameHistory | None = None
		self._game_session: OnlineGameSession | None = None
		self._game_open_ticket: OperationTicket | None = None
		self._game_stream: OnlineGameStreamService | AsyncOnlineGameStreamService | None = None
		self._final_game_recovery_keys: set[tuple[str, int, int]] = set()
		self._current_game_id: str | None = None
		self._game_origin = GameOrigin.UNKNOWN
		self._game_seek_config: MatchmakingConfig | None = None
		self._game_seek_game_id: str | None = None
		self._claim_deadline: float | None = None
		self._claim_game_id: str | None = None
		self._claim_ready_announced = False
		self._last_opponent_gone = False
		self._challenge_streams = []
		self._challenge_creation_open = False
		self._challenge_creation_pending = False
		self._challenge_creation_ticket: OperationTicket | None = None
		self._seek_stream = None
		self._seek_cancel: threading.Event | None = None
		self._seek_configuration_open = False
		self._correspondence_seek_pending = False
		self._last_seek_config: MatchmakingConfig | None = None
		self._seek_rating_auto_range: tuple[int, int] | None = None
		self._seek_rating_user_modified = False
		self._updating_seek_rating_defaults = False
		self._seek_summary = ""
		self._seek_failure_message: str | None = None
		self._seek_ticket: OperationTicket | None = None
		self._seek_match_pending = False
		self._seek_match_generation = 0
		self._seek_match_timer = None
		self._seek_known_games: frozenset[str] = frozenset()
		self._matched_seek_game_id: str | None = None
		self._displayed_challenges = ChallengeLists((), ())
		self._eligible_challenge_ids: set[str] = set()
		self._last_online_snapshot: OnlineGameSnapshot | None = None
		self._last_online_update_state: GameUpdateState | None = None
		self._last_account_connection: AccountConnectionState | None = None
		self._last_game_connection: OnlineSessionState | None = None
		self._online_event_revision = 0
		self._announced_move_states: dict[str, MoveSubmissionState] = {}
		self._challenge_ids: list[str] = []
		self._incoming_challenge_ids: set[str] = set()
		self._outgoing_challenge_ids: set[str] = set()
		self._ongoing_games: list[OngoingGame] = []
		self._all_ongoing_games: tuple[OngoingGame, ...] = ()
		self._correspondence_turn_baseline: dict[str, bool] | None = None
		self._online_timer = wx.Timer(self)
		self._online_cancel = threading.Event()
		self._logout_pending = False
		self._online_action_lock = threading.Lock()
		self._online_connect_lock = threading.Lock()
		self._online_worker_slots = threading.BoundedSemaphore(4)
		self._online_workers_lock = threading.Lock()
		self._online_workers: set[threading.Thread] = set()
		self._online_submissions: set[Submission] = set()
		self._account_refresh_fence = AccountRefreshFence()
		self._account_list_refresh_coordinator = AccountListRefreshCoordinator()
		self._account_status_notice: str | None = None
		self._last_account_list_update: datetime | None = None
		self._legacy_lists_fresh = False
		self._challenge_streams_lock = threading.Lock()
		active_game_id = self._restore_active_game_guard() if account_enabled else None
		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.HORIZONTAL)
		board_container = wx.Panel(panel)
		self._board_container = board_container
		self._root_panel = panel
		self._board_focus_window: wx.Window | None = None
		board_layout = wx.BoxSizer(wx.VERTICAL)
		instructions = wx.StaticText(
			board_container,
			label=(
				"Arrows: move square. Space or Enter: select/move. In Review & Analyze View, select a side-to-move "
				"piece and then a legal destination to start an analysis branch. O: square and piece. "
				"Shift+O: tactical square facts; repeat for details. M: legal moves. F: flip. "
				"Shift+A/D and Page Up/Down: previous/next source history move. Ctrl+F: FEN. Ctrl+O: open PGN. "
				"V/G: evaluation/best move. Shift+G applies one best move to a hypothetical branch in eligible "
				"View, Analyze, or preview; Play keeps its session permission checks. "
				"Z toggles analysis. Alt+Shift+A/D cycles candidates or steps a selected staged line. I: commands. "
				"Commands view, analyze, and play switch modes. Analyze moves are hypothetical branches. "
				"Use line <ranks>(<plies>), lines <count>(<plies>), selectline <rank>, readline, or insertline. "
				"Escape: return from a line or Analyze branch, or open the main menu."
			),
		)
		instructions.Wrap(720)
		board_layout.Add(instructions, 0, wx.ALL | wx.EXPAND, 8)
		menu_button = wx.Button(board_container, label="Main menu")
		self._menu_button = menu_button
		menu_button.SetName("Return to the ChessBeacon main menu without ending the game")
		menu_button.Bind(wx.EVT_BUTTON, lambda _event: self._handle_menu_action())
		board_layout.Add(menu_button, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		board_layout.Add(wx.StaticText(board_container, label="Current position"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
		self.position = wx.TextCtrl(board_container, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2)
		self.position.SetName("Chessboard position and selected square")
		board_layout.Add(self.position, 0, wx.ALL | wx.EXPAND, 8)
		board_layout.Add(wx.StaticText(board_container, label="Board squares"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
		board_grid = BoardGrid(
			board_container,
			self.controller.ordered_squares(),
			name_for_square=self._square_accessible_name,
			on_square=self._on_square_button,
			on_key=self._on_key,
		)
		self.board_panel = board_grid.panel
		self.board_grid = board_grid.grid
		self.square_buttons = board_grid.buttons
		self._square_accessibility = board_grid.accessibility
		self._board_grid_view = board_grid
		board_layout.Add(self.board_panel, 1, wx.ALL | wx.EXPAND, 8)
		board_layout.Add(wx.StaticText(board_container, label="Command input"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
		self.command_input = wx.TextCtrl(board_container, style=wx.TE_PROCESS_ENTER)
		self._command_field = CommandField(
			self.command_input, self._execute_command_field, self.focus_selected_square, self._present_command_result,
		)
		board_layout.Add(self.command_input, 0, wx.ALL | wx.EXPAND, 8)
		command_help_button = wx.Button(board_container, label="Command help")
		command_help_button.SetName("Read available command help topics")
		command_help_button.Bind(wx.EVT_BUTTON, lambda _event: self._read_command_help())
		board_layout.Add(command_help_button, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		board_container.SetSizer(board_layout)
		self.activity_notebook = wx.Notebook(panel)
		self.activity_notebook.SetName("ChessBeacon activity workspace")
		if not review_only:
			self.offline_panel = self._new_activity_page("Play Offline")
			offline_layout = wx.BoxSizer(wx.VERTICAL)
			self._build_game_controls(self.offline_panel, offline_layout)
			self.offline_panel.SetSizer(offline_layout)
			self.offline_panel.FitInside()
			if account_enabled:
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
		if not review_only:
			self.settings_panel = self._new_activity_page("Settings")
			settings_layout = wx.BoxSizer(wx.VERTICAL)
			self.settings_view = SettingsView(
				self.settings_panel,
				settings_layout,
				engine_settings=self.engine_settings,
				sound_preferences=self._sound_preferences,
				notification_preferences=self._notification_preferences,
				edit_game_defaults=self._edit_game_defaults,
				edit_engine=self._on_manage_engines,
				choose_sound_pack=self._choose_sound_pack,
				preview_sound=self._preview_chess_sound,
				clear_cache=self._clear_downloaded_cache,
				cache_available=self._platform_for_cache is not None,
				return_to_menu=self._handle_menu_action,
			)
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
			show_engine_line=self._show_engine_line,
			can_analyze=self._can_edit_hypothetical,
			can_use_engine=self._can_analyze_mode,
			analyze_denial=lambda: self._source_capability_denial(
				Capability.HYPOTHETICAL_BRANCH_EDITING
			),
			engine_denial=lambda: self._source_capability_denial(Capability.ENGINE_RECOMMENDATIONS),
			can_play=self._can_play_mode,
			get_source_session_id=self._mode_source_session_id,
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
			format_line_summary=lambda line: format_exploration_line(
				line, self._variation_root_fen, current_speech_verbosity(self)
			),
			format_inspection=inspect_position,
			format_line_details=lambda line: self._engine_presenter.line_details(line, self._variation_root_fen),
			format_branch_choices=lambda moves: describe_branch_choices(moves, current_speech_verbosity(self)),
			fallback=self._execute_source_semantic_action,
			position_reader=self._position_source,
			move_submitter=self._position_source,
			policy_revision=lambda: self.controller.policy_service.revision,
			diagnostic_sink=self._diagnostic_sink,
			line_history=self._line_history,
			engine_position_id_provider=lambda: self.controller.engine_position_snapshot()[1],
		)
		if self.controller.interaction_mode is InteractionMode.ANALYZE:
			self.workspace_session.dispatch(BoardCommand("mode_analyze"))
		self._game_unsubscribe = (
			self.game_controller.subscribe_position_changes(lambda: wx.CallAfter(self._on_game_position_change)),
			self.game_controller.subscribe_move_rejections(
				lambda event: wx.CallAfter(self._on_move_rejected, event)
			),
		)
		self._clock_timer = wx.Timer(self)
		self.Bind(wx.EVT_TIMER, self._on_clock_timer, self._clock_timer)
		self._render_all()
		self._update_game_controls()
		self._unsubscribe_policy_revision = self.controller.policy_service.subscribe_revision_changes(
			self._on_policy_revision_changed
		)
		self._clock_timer.Start(1000)
		if account_enabled:
			self._update_account_controls()
			if self._platform is not None:
				self._subscribe_platform()
			self._online_timer.Start(250)
		if active_game_id:
			self.online_game_status.SetLabel("A prior Lichess game may still be active. Connect to restore its state.")

	def _restore_active_game_guard(self) -> str | None:
		self._active_game_guard = WindowsCredentialStore("ChessBeacon/Lichess/ActiveGame")
		self._active_game_guard_policy_revision: int | None = None
		try:
			stored_game_ids = self._active_game_guard.load()
			stored_activity = decode_protected_account_marker(stored_game_ids)
		except OSError:
			stored_game_ids = None
			stored_activity = None
			self.controller.policy_service.mark_account_activity_unknown()
			self._active_game_guard_saved = False
		except ValueError:
			stored_game_ids = None
			stored_activity = None
			self.controller.policy_service.mark_account_activity_unknown()
			self._active_game_guard_saved = False
		else:
			self._active_game_guard_saved = True
		self._guarded_game_ids = (
			set(stored_activity.active_game_ids) if stored_activity is not None else set()
		)
		if stored_activity is not None and stored_activity.relevant:
			self.controller.policy_service.restore_active_games(self._guarded_game_ids)
		for game_id in sorted(self._guarded_game_ids):
			self.controller.register_active_competitive_game(game_id)
		if self._active_game_guard_saved:
			self._active_game_guard_policy_revision = self.controller.policy_service.revision
		active_game_id = min(self._guarded_game_ids, default=None)
		if active_game_id:
			self.controller.begin_online_game(active_game_id)
		return active_game_id

	@property
	def _branch_analysis_search_id(self) -> str | None:
		return self.analysis_orchestrator.active_search_id

	def _square_accessible_name(self, coordinate: str) -> str:
		return square_accessible_name(
			self._display_board,
			coordinate,
			is_move_origin=self._variation_navigator is None and coordinate == self._display_move_origin,
		)

	@property
	def _display_move_origin(self) -> str | None:
		if self._analysis_branch is not None and self.controller.interaction_mode is InteractionMode.ANALYZE:
			return self._analysis_move_origin
		if self.controller.interaction_mode is InteractionMode.VIEW and self._view_move_origin is not None:
			return self._view_move_origin
		return self.controller.move_origin

	def _mode_source_position(self) -> tuple[str, str]:
		if self._variation_navigator is not None and self._variation_root_fen and self._variation_root_position_id:
			return self._variation_root_fen, self._variation_root_position_id
		if self._position_source is not None:
			position = self._position_source.current_position
			return position.fen, position.cursor_id
		return self.controller.fen, self.controller.position_id

	def _mode_source_session_id(self) -> str:
		if self._position_source is not None:
			return self._position_source.source_identity.source_id
		return self._speech_session_id

	def _capture_view_snapshot(self) -> ViewSnapshot:
		fen, position_id = self._mode_source_position()
		return ViewSnapshot(
			self._speech_session_id, position_id, fen, self.controller.focused_square,
			self.controller.white_at_bottom,
		)

	def _derive_display_position(self) -> DisplayPosition:
		preview = None
		if self._variation_navigator is not None:
			variation = self._variation_navigator.selected_variation
			preview = DisplayPreview(
				self._variation_root_position_id or self._variation_navigator.source_position_id,
				variation.rank,
				self._variation_navigator.current_ply,
				self._variation_navigator.board.fen(),
			)
		branch = (
			DisplayBranch(self._analysis_branch.current_node.position_id, self._analysis_branch.current_fen)
			if self._analysis_branch is not None
			else None
		)
		return resolve_display_position(
			source_id=SourceIdentity(self._mode_source_session_id()),
			source_cursor_id=self.controller.position_id,
			source_fen=self.controller.board.fen,
			focused_square=self._display_square,
			white_at_bottom=self.controller.white_at_bottom,
			mode=self.controller.interaction_mode,
			preview=preview,
			branch=branch,
		)

	def _workspace_snapshot(self, revision: int) -> WorkspaceSnapshot:
		source_fen, source_cursor = self._mode_source_position()
		source_id = SourceIdentity(self._mode_source_session_id())
		source = PositionRef(source_id, source_cursor, source_fen)
		return WorkspaceSnapshot(
			self._speech_session_id,
			revision,
			source,
			self._derive_display_position(),
			self.controller.interaction_mode,
		)

	def _bind_position_source(
		self,
		source: OfflineGamePositionSource | OnlineGamePositionSource | PGNReviewPositionSource | None,
		history_navigator=None,
	) -> None:
		self._operations.advance_generation()
		if self._challenge_creation_ticket is not None:
			self._challenge_creation_ticket = None
			self._challenge_creation_pending = False
		previous = self._position_source
		self._position_source = source
		if source is None:
			self.workspace_session.set_position_source(
				WorkspaceSourceBinding(None),
				on_position_changed=None,
			)
			self._analysis_result = None
			self.engine_results.Clear()
			if previous is not None:
				previous.close()
			return
		try:
			binding = WorkspaceSourceBinding(
				source,
				history_navigator=history_navigator,
				move_submitter=source if isinstance(source, MoveSubmitter) else None,
				default_mode_intent=source.default_mode_intent,
				play_ready=source.play_ready,
			)
			self.workspace_session.set_position_source(
				binding,
				on_position_changed=self._on_workspace_source_position_changed,
			)
		except (PolicyError, RuntimeError, ValueError):
			self._position_source = previous
			raise
		if previous is not None and previous is not source:
			previous.close()
		self._analysis_result = None
		self.engine_results.Clear()
		self._variation_navigator = None
		self._variation_from_branch = False
		self._variation_root_fen = None
		self._variation_root_position_id = None
		self._branch_position_changed()

	def _on_workspace_source_position_changed(
		self, command: BoardCommand, position: PositionRef, _was_following_live: bool
	) -> None:
		self._view_move_origin = None
		self._clear_explicit_query()
		if isinstance(self._position_source, PGNReviewPositionSource):
			index = self._position_source.history_state.current_index
			moves = self.controller.get_move_history()
			self.controller.navigate_move_history(index)
			if command.name == "previous_move" and index < len(moves):
				self.controller.select_square(moves[index].from_square)
			elif command.name == "next_move" and index > 0:
				self.controller.select_square(moves[index - 1].to_square)
			announcements = getattr(self, "_engine_announcements", None)
			if announcements is not None:
				announcements.suppress_automatic_speech(command.name in {"previous_move", "next_move"})
			self._reset_ray_cycle()
			self._render_all(focus_board=True)
			if command.name in {"previous_move", "next_move"}:
				backward = command.name == "previous_move"
				crossed_move = (
					moves[index]
					if backward and index < len(moves)
					else moves[index - 1]
					if not backward and index > 0
					else None
				)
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
					self._announce("Starting position." if index == 0 else "Latest position in game history.")
			else:
				self._announce("Starting position." if index == 0 else "Latest position in game history.")
		elif isinstance(self._position_source, OnlineGamePositionSource):
			self.controller.set_online_position(position.fen)
			index = self._position_source.history_state.current_index
			announcements = getattr(self, "_engine_announcements", None)
			if announcements is not None:
				announcements.suppress_automatic_speech(command.name in {"previous_move", "next_move"})
			announcements = getattr(self, "_engine_announcements", None)
			if announcements is not None:
				announcements.suppress_automatic_speech(command.name in {"previous_move", "next_move"})
			backward = command.name == "previous_move"
			move = (
				self._position_source.move_at(index + 1 if backward else index)
				if command.name in {"previous_move", "next_move"}
				else self._position_source.move_at(index)
			)
			self._reset_ray_cycle()
			self._render_all(focus_board=True)
			if move is not None and command.name in {"previous_move", "next_move"}:
				present_history_step(
					move,
					backward=backward,
					workspace_id=self._speech_session_id,
					verbosity=current_speech_verbosity(self),
					announce=self._announce,
					sound_feedback=self._sound_feedback,
				)
			elif command.name == "return_live":
				self._announce("Returned to the latest confirmed online position.")
			else:
				self._announce("Online game history position changed.")
		else:
			self._render_all()

	def _before_workspace_mode_change(self, mode: InteractionMode) -> None:
		if mode is not InteractionMode.VIEW:
			self._view_move_origin = None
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
		self._view_move_origin = None
		self._analysis_square = node.destination_square or self._analysis_square
		self._render_all()
		self._branch_position_changed()

	def _restore_view_snapshot(self, snapshot: ViewSnapshot) -> None:
		self._analysis_branch = None
		self._analysis_move_origin = None
		self._view_move_origin = None
		self._variation_navigator = None
		self.controller.select_square(snapshot.selected_square)
		self.controller.set_orientation(snapshot.white_at_bottom)
		self._render_all()

	def _show_analysis_branch(self, branch: AnalysisBranch) -> None:
		self._analysis_branch = branch
		self._analysis_move_origin = None
		self._view_move_origin = None
		self._analysis_square = self.controller.focused_square
		self._variation_navigator = None
		self._render_all()
		self._branch_position_changed()

	def _show_engine_line(self, viewer: EngineLineViewer) -> None:
		if not self._can_analyze_mode():
			self.analysis_modes.clear_exploration_lines()
			self._variation_navigator = None
			self._render_all()
			return
		if self._variation_navigator is None:
			self._selection_before_variation = self._display_square
			self._variation_square = self._selection_before_variation
		self._variation_navigator = viewer
		self._variation_root_fen = viewer.root_fen
		self._variation_root_position_id = viewer.source_position_id
		self._variation_from_branch = self.analysis_modes.engine_line_origin_branch is not None
		self._render_all()

	@property
	def _capability_probe(self) -> CapabilityProbe:
		return CapabilityProbe(self._require_source_capability)

	def _can_analyze_mode(self) -> bool:
		return self._capability_probe.allows(Capability.ENGINE_RECOMMENDATIONS)

	def _can_edit_hypothetical(self) -> bool:
		return self._capability_probe.allows(Capability.HYPOTHETICAL_BRANCH_EDITING)

	def _source_capability_denial(self, capability: Capability) -> PolicyError:
		return self._capability_probe.denial(capability)

	def _require_source_capability(self, capability: Capability) -> None:
		source = self._position_source
		context = source.policy_context if source is not None else self.controller.context
		capabilities = source.capabilities if source is not None else frozenset(Capability)
		self.controller.policy_service.require(
			PolicyRequest(
				action=PolicyAction.CAPABILITY_ACCESS,
				context=context,
				source_capabilities=capabilities,
				capability=capability,
			)
		)

	def _can_play_mode(self) -> bool:
		if isinstance(self._position_source, OfflineGamePositionSource):
			return self._position_source.play_ready
		if self.controller.mode is AppMode.ONLINE_GAME:
			snapshot = self._game_session.snapshot if self._game_session is not None else None
			return (
				self._position_source is not None
				and self._position_source.play_ready
				and self._online_source_follows_live()
				and snapshot is not None
				and snapshot.status == "started"
			)
		if self.controller.mode in (AppMode.OFFLINE_BOARD, AppMode.ANALYSIS):
			return (
				not self.session.settings.analysis_only
				and self.session.snapshot.status.value in {"active", "paused", "engineError"}
			)
		return False

	def _online_source_follows_live(self) -> bool:
		return (
			isinstance(self._position_source, OnlineGamePositionSource)
			and self._position_source.history_state.following_live
		)

	@property
	def _display_board(self):
		display_kind = display_kind_for(
			engine_preview=self._variation_navigator is not None,
			analysis_branch=(
				getattr(self, "_analysis_branch", None) is not None
				and self.controller.interaction_mode is InteractionMode.ANALYZE
			),
		)
		if display_kind is DisplayKind.ENGINE_PREVIEW:
			return type(self.controller.board)(self._variation_navigator.board)
		if display_kind is DisplayKind.ANALYSIS_BRANCH:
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

	def _focused_display_square(self) -> str:
		"""Use the native focused square when available, falling back to the display cursor."""
		return self._focused_button_coordinate() or self._display_square

	def _focus_square_button(self, coordinate: str) -> None:
		self.square_buttons[coordinate].SetFocus()

	def _set_square_accessible_name(self, coordinate: str, name: str) -> None:
		button = self.square_buttons[coordinate]
		if hasattr(button, "SetAccessibleName"):
			button.SetAccessibleName(name)
		elif coordinate in self._square_accessibility:
			self._square_accessibility[coordinate].name = name

	def _reorder_square_buttons(self, coordinates) -> None:
		self._board_grid_view.reorder(coordinates)

	def focus_selected_square(self) -> None:
		self.view.focus_square(self._display_square)

	@property
	def workspace_phase(self) -> WorkspacePhase:
		"""Expose the lifecycle phase for navigation and regression tests."""
		return self._workspace_lifecycle.phase

	@property
	def workspace_is_reusable(self) -> bool:
		return self._workspace_lifecycle.reusable

	def _on_workspace_phase_changed(self, snapshot: WorkspaceLifecycleSnapshot) -> None:
		record_diagnostic(
			self._diagnostic_sink,
			DiagnosticEvent(
				DiagnosticKind.WORKSPACE_LIFECYCLE,
				operation="workspace_phase",
				outcome=snapshot.phase.value,
				reason_code=snapshot.failure_reason,
			),
		)

	def _prepare_workspace_activation(self) -> bool:
		"""Advance CREATED/FAILED to STARTING, then STARTING/SUSPENDED to ACTIVE."""
		lifecycle = self._workspace_lifecycle
		if not lifecycle.reusable:
			return False
		try:
			if lifecycle.phase in {WorkspacePhase.CREATED, WorkspacePhase.FAILED}:
				lifecycle.start()
			lifecycle.activate()
		except WorkspaceTransitionError:
			log.exception("Could not prepare ChessBeacon workspace activation")
			return False
		return True

	def show(self, *, focus_after_show: bool = True) -> None:
		if not self._prepare_workspace_activation():
			return
		try:
			self.Show()
			self.Raise()
			self._speech.set_foreground_session(self._speech_session_id)
			self._reconcile_activation()
		except Exception:
			self._workspace_lifecycle.fail("activationFailed")
			raise
		# wx may restore notebook focus after Show; reapply the activity's intended focus afterward.
		if focus_after_show:
			wx.CallAfter(self.focus)

	def _reconcile_activation(self) -> None:
		"""Revalidate and re-render the workspace whenever it becomes foreground.

		Each step is independently guarded: a stale control refresh cannot prevent
		the board from rendering or the user from receiving focus.
		"""
		if self._engine_shutdown:
			return

		def attempt(description: str, step) -> None:
			try:
				step()
			except Exception:
				log.exception("Workspace could not %s during activation", description)

		attempt("refresh engine preferences", self._refresh_engine_controls_from_store)
		attempt("reconcile engine configuration", self._apply_engine_configuration_change)
		attempt("revalidate permissions", self._cancel_policy_bound_searches)
		attempt("reconcile analysis requests", self._resume_activation_analysis)
		attempt("render the current position", self._render_all)

	def _resume_activation_analysis(self) -> None:
		"""Restart eligible analysis that expired while another activity owned it."""
		if self._engine_shutdown:
			return
		if (
			self._auto_analysis_requested
			and not self.engine_controller.auto_analysis_enabled
			and self.controller.interaction_mode is not InteractionMode.PLAY
		):
			self._start_engine_analysis()
			return
		if (
			self.analysis_orchestrator.branch_analysis_auto_enabled
			and self.controller.interaction_mode is InteractionMode.ANALYZE
			and self.analysis_orchestrator.active_ticket is None
			and self._can_analyze_mode()
		):
			accepted = self._analyze_branch_position(
				"evaluation", request_origin=AnalysisRequestOrigin.AUTOMATIC
			)
			if not accepted:
				self.analysis_orchestrator.set_branch_analysis_auto_enabled(False)
				self._update_engine_analysis_controls()

	def hide(self) -> None:
		self._cancel_public_seek(announce=False)
		self._remember_current_focus()
		self.Hide()
		self._workspace_lifecycle.suspend()
		if self._speech.foreground_session == self._speech_session_id:
			self._speech.set_foreground_session(None)

	def focus(self) -> None:
		if self._activity is Activity.ONLINE and self._ongoing_games:
			# Recompute action eligibility before restoring a remembered control.
			self._on_ongoing_game_selected(None)
		target = self._focus_policy.target(self._activity, self._focus_target_is_valid, None)
		if target is not None and self._restore_focus_target(target):
			return
		if self._activity is Activity.SETTINGS:
			self.settings_view.speech_verbosity.SetFocus()
		elif self._activity is Activity.ONLINE:
			if self.account_username is None:
				focus_if_available(self.connect_account_button if self.connect_account_button.IsShown() else self.refresh_lichess_button)
			elif self._current_game_id is not None:
				self.focus_selected_square()
			elif self._ongoing_games:
				if self.ongoing_games.GetSelection() == wx.NOT_FOUND:
					self.ongoing_games.SetSelection(0)
				# Focus never decides eligibility: the openability projection does.
				self._on_ongoing_game_selected(None)
				self._update_online_activity_surfaces()
				focus_if_available(self.ongoing_games)
			elif self._all_ongoing_games:
				focus_if_available(self.ongoing_filter)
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
		page = resolve_activity_page(
			activity,
			review_only=self._review_only,
			offline_only=self._offline_only,
		)
		if self._review_only:
			return
		pages = workspace_pages(offline_only=self._offline_only)
		self.activity_notebook.SetSelection(pages.index(page))
		self._activity = activity
		self._update_online_activity_surfaces()
		self._apply_board_visibility(
			shows_board(
				activity,
				has_position_source=(
					isinstance(self._position_source, OnlineGamePositionSource)
					and self._online_account is not None
				),
			)
		)
		if activity is Activity.ONLINE and self._platform is not None:
			self._sync_online_from_repositories(refresh_if_stale=True)
		elif activity is Activity.SETTINGS:
			self.settings_view.refresh()
		elif activity in {Activity.OFFLINE, Activity.REVIEW_ANALYZE}:
			self._refresh_engine_controls_from_store()

	def set_temporary_return_action(self, callback: Callable[[], None] | None) -> None:
		"""Temporarily route the workspace's exit action to an owning activity."""
		self._menu_action_override = callback
		if callback is None:
			self._menu_button.SetLabel("Main menu")
			self._menu_button.SetName("Return to the ChessBeacon main menu without ending the game")
		else:
			self._menu_button.SetLabel("Return to puzzle")
			self._menu_button.SetName("Return to the active puzzle")

	def _handle_menu_action(self) -> None:
		callback = self._menu_action_override or self._on_menu
		callback()

	def show_challenge_for(self, username: str) -> None:
		"""Open Play Online with the direct challenge editor prefilled for a known player."""
		username = (username or "").strip()
		if not username:
			return
		self.show_activity(Activity.ONLINE)
		self._challenge_creation_open = True
		self.challenge_username.SetValue(username)
		self._update_challenge_controls()
		self._challenge_form.apply_mode_visibility()
		focus_if_available(self.challenge_username)

	def _apply_board_visibility(self, visible: bool) -> None:
		if self._board_container.IsShown() == visible:
			return
		if visible:
			self._board_container.Show()
			focus = self._board_focus_window
			self._board_focus_window = None
			focus_if_available(focus)
		else:
			focus = self.FindFocus()
			self._board_focus_window = (
				focus if focus_is_within(focus, self._board_container) else None
			)
			self._board_container.Hide()
			if self._board_focus_window is not None:
				self.activity_notebook.SetFocus()
		self._root_panel.Layout()

	@property
	def account_username(self) -> str | None:
		if self._platform is not None:
			return self._platform.account_service.username
		return self._online_account.username if self._online_account is not None else None

	@property
	def account_control_state(self) -> AccountControlState:
		if self._platform is not None:
			return account_control_state_from_snapshot(self._platform.account_service.state())
		return AccountControlState(
			username=self.account_username,
			connecting=self._online_connect_lock.locked() and self._online_account is None,
			disconnecting=self._logout_pending,
			message=self._account_status_notice,
		)

	@property
	def account_id(self) -> str | None:
		if self._platform is not None:
			return self._platform.account_service.account_id
		return self._online_account.id if self._online_account is not None else None

	@property
	def lichess_data_cache(self) -> LichessDataCache:
		return self._lichess_data_cache

	@property
	def engine_options(self) -> EngineOptions:
		return self.engine_settings.current().options

	def authenticated_client(self) -> AuthenticatedLichessClient | None:
		if self._platform is not None:
			return self._platform.account_service.authenticated_client()
		return self._online_api if self._online_account is not None else None

	def connect_account(self) -> None:
		self._connect_lichess()

	def disconnect_account(self) -> None:
		self._disconnect_lichess()

	def _on_square_button(self, coordinate: str) -> None:
		if self._variation_navigator is not None:
			self._variation_square = coordinate
			self._announce(format_square(self._display_board, coordinate))
			return
		if self.controller.interaction_mode is InteractionMode.ANALYZE:
			if not self._guard_hypothetical_mode():
				return
			self._analysis_square = coordinate
			self._activate_analysis_square()
			return
		self.controller.select_square(coordinate)
		self._reset_ray_cycle()
		self._activate_square()

	def _on_key(self, event: wx.KeyEvent) -> None:
		if is_unmodified_f1(event, wx):
			self._on_help(self._activity)
			return
		if self.FindFocus() is self.command_input:
			self._command_field.on_key(event)
			return
		if isinstance(self.FindFocus(), wx.TextCtrl):
			event.Skip()
			return
		if (
			self.FindFocus() in getattr(self, "square_buttons", {}).values()
			and event.GetKeyCode() in {
				getattr(wx, "WXK_SHIFT", 306),
				getattr(wx, "WXK_CONTROL", 308),
				getattr(wx, "WXK_ALT", 307),
			}
		):
			# Let the following key event carry the modifier; native button handling may steal focus.
			return
		if event.GetKeyCode() == wx.WXK_ESCAPE and self.FindFocus() not in self.square_buttons.values():
			escape = resolve_escape_action(
				leave_immediately=self._activity is Activity.SETTINGS,
				line_preview_open=getattr(self, "_variation_navigator", None) is not None,
				analyze_mode=(
					getattr(getattr(self, "controller", None), "interaction_mode", None)
					is InteractionMode.ANALYZE
				),
				analysis_branch_active=getattr(self, "_analysis_branch", None) is not None,
			)
			if escape is EscapeAction.LEAVE_ACTIVITY:
				self._handle_menu_action()
			else:
				self._execute_semantic_action(escape.value)
			return
		if self._activity is Activity.SETTINGS:
			event.Skip()
			return
		gesture = self._gesture_from_event(event)
		board_focused = self.FindFocus() in self.square_buttons.values()
		engine_controls_focused = self.FindFocus() in {
			*self._engine_analysis_controls,
			self.engine_results,
			self.engine_status,
		}
		action = map_board_gesture(
			gesture,
			board_focused=board_focused,
			command_focused=False,
			engine_controls_focused=engine_controls_focused,
			line_preview_open=self._variation_navigator is not None,
			analysis_branch_active=(
				getattr(getattr(self, "controller", None), "interaction_mode", None)
				is InteractionMode.ANALYZE
				and self._analysis_branch is not None
			),
			selected_piece_active=(
				getattr(getattr(self, "controller", None), "move_origin", None) is not None
				or getattr(self, "_analysis_move_origin", None) is not None
				or getattr(self, "_view_move_origin", None) is not None
			),
		)
		if action is None:
			event.Skip()
			return
		if not should_process_board_key_action(action, event):
			return
		if action.name != "inspect_square" and hasattr(self, "_square_inspection_repeat"):
			self._square_inspection_repeat.reset()
		try:
			if action.name == "cancel_selection":
				if getattr(self.controller, "move_origin", None) is not None:
					origin = self.controller.move_origin
					self.controller.cancel_move_selection()
					self.view.update_squares({origin: self._square_accessible_name(origin)})
				elif self._analysis_move_origin is not None:
					self._analysis_move_origin = None
					self._render_all()
				elif self._view_move_origin is not None:
					origin = self._view_move_origin
					self._view_move_origin = None
					self.view.update_squares({origin: self._square_accessible_name(origin)})
				self._announce("Selection cancelled.", kind=FeedbackKind.USER_QUERY)
			elif action.name == "escape":
				self._handle_menu_action()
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
			elif action.name == "inspect_square":
				self._inspect_focused_square()
			elif action.name == "announce_capture":
				self._announce_capture()
			elif action.name == "announce_last_move":
				self._announce_last_move()
			elif action.name in ("announce_legal_moves", "announce_legal_captures"):
				self._announce_legal_moves(captures_only=action.name == "announce_legal_captures")
			elif action.name == "flip":
				self._flip_board()
			elif (command := action.workspace_command) is not None:
				self._run_workspace_command(command)
			elif action.name in ("navigate_rank", "navigate_file"):
				self._navigate_rank_or_file(action)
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
		return key_gesture_from_event(event, wx_special_key_map(wx))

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
			present_board_edge_feedback(
				workspace_id=self._speech_session_id,
				square_name=self._square_accessible_name(previous),
				announce=self._announce,
				sound_feedback=self._sound_feedback,
			)

	def _activate_square(self) -> None:
		if self._variation_navigator is not None:
			self._announce("Engine variations are read only.")
			return
		if self.controller.interaction_mode is InteractionMode.ANALYZE:
			if not self._guard_hypothetical_mode():
				return
			self._activate_analysis_square()
			return
		is_historical = (
			self.controller.mode is AppMode.ONLINE_GAME and not self._online_source_follows_live()
		)
		if historical_position_blocks_real_move(self.controller.interaction_mode, is_historical):
			self._announce("Historical online positions are read only. Return to the live position to move.")
			return
		if self.controller.interaction_mode is InteractionMode.VIEW:
			if self._activity is Activity.REVIEW_ANALYZE:
				self._activate_view_hypothetical_square()
				return
			self._announce("Switch to Analyze or Play mode before making a move.")
			return
		if (
			self.controller.mode is AppMode.ONLINE_GAME
			and isinstance(self._position_source, OnlineGamePositionSource)
			and not self._position_source.move_writable
		):
			self._announce("A move cannot be selected from this position right now.")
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
			result = self.workspace_session.dispatch(
				BoardCommand("move", origin + coordinate + (promotion or ""))
			)
		except (PolicyError, RuntimeError, ValueError) as error:
			self._announce(describe_feedback_error(error))
			return
		if result.message:
			self._announce(result.message)
		if not result.accepted:
			return
		self._reset_ray_cycle()

	def _activate_view_hypothetical_square(self) -> None:
		"""Select a move origin in View, then enter Analyze only for a legal destination."""
		coordinate = self._display_square
		try:
			self.analysis_modes.validate_mode(InteractionMode.ANALYZE)
		except PolicyError as error:
			self._announce(describe_feedback_error(error))
			return
		board = self._display_board.board
		target = chess.parse_square(coordinate)
		if self._view_move_origin is None:
			piece = board.piece_at(target)
			if piece is None or piece.color != board.turn or not any(
				move.from_square == target for move in board.legal_moves
			):
				self._announce(f"No legal moves from {coordinate}.")
				return
			self._view_move_origin = coordinate
			self.view.update_squares({coordinate: self._square_accessible_name(coordinate)})
			self._announce(
				f"Selected {self.controller.board.describe_square(coordinate).piece} on {coordinate}. Choose a destination."
			)
			return

		origin = self._view_move_origin
		origin_square = chess.parse_square(origin)
		if coordinate == origin:
			self._view_move_origin = None
			self.view.update_squares({coordinate: self._square_accessible_name(coordinate)})
			self._announce("Move selection cancelled.")
			return
		piece = board.piece_at(target)
		if piece is not None and piece.color == board.turn and any(
			move.from_square == target for move in board.legal_moves
		):
			self._view_move_origin = coordinate
			self.view.update_squares({
				origin: self._square_accessible_name(origin),
				coordinate: self._square_accessible_name(coordinate),
			})
			self._announce(
				f"Selected {self.controller.board.describe_square(coordinate).piece} on {coordinate}. Choose a destination."
			)
			return
		candidates = [
			move for move in board.legal_moves
			if move.from_square == origin_square and move.to_square == target
		]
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
		command = BoardCommand("move", move.uci())
		try:
			result = self.workspace_session.dispatch(command)
		except (PolicyError, RuntimeError, ValueError) as error:
			self._announce(describe_feedback_error(error))
			return
		if not result.accepted:
			self._announce(result.message or "The move could not be added to the analysis branch.")
			return
		self._view_move_origin = None
		self._reset_ray_cycle()
		self._render_all()
		branch = self.analysis_modes.active_branch
		present_hypothetical_move_sound(
			command,
			result,
			workspace_id=self._speech_session_id,
			sound_feedback=self._sound_feedback,
			event_id=(
				f"branch:{branch.source_position_id}:{branch.current_node_id}"
				if branch is not None else "view-analysis-move"
			),
		)
		self._present_command_result(result)

	def _activate_analysis_square(self) -> None:
		if not self._guard_hypothetical_mode():
			return
		branch = self._analysis_branch
		if branch is None:
			self._announce("Analysis branch is unavailable for this position.")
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
		result = self.workspace_session.dispatch(BoardCommand("move", move.uci()))
		present_hypothetical_move_sound(
			BoardCommand("move", move.uci()),
			result,
			workspace_id=self._speech_session_id,
			sound_feedback=self._sound_feedback,
			event_id=f"branch:{branch.source_position_id}:{branch.current_node_id}",
		)
		if result.message:
			self._announce(result.message, category=AnnouncementCategory.USER_REQUESTED)

	def _render_all(self, *, focus_board: bool = False) -> None:
		self._update_workspace_availability_controls()
		if self._variation_navigator is not None:
			expected_root = (
				self._analysis_branch.current_fen
				if self.controller.interaction_mode is InteractionMode.ANALYZE and self._analysis_branch is not None
				else self.controller.board.board.fen()
			)
			if self._variation_navigator.root_fen != expected_root:
				self._variation_navigator = None
		display = self._derive_display_position()
		if display.kind is DisplayKind.ENGINE_PREVIEW:
			if self._displayed_analysis_source.show_displayed_position(
				display.position.fen, display.position.cursor_id,
			):
				self._preview_analysis_result = None
		else:
			if self._displayed_analysis_source.restore_source_position():
				self._preview_analysis_result = None
		board = self._display_board
		move_origin = None
		if self._variation_navigator is None:
			move_origin = self._display_move_origin
		apply_display_projection(
			self.view,
			display,
			board=board,
			squares=self.square_buttons,
			move_origin=move_origin,
			focus_board=focus_board,
		)
		self.view.update_summary(summary_announcement(board, current_speech_verbosity(self)))
		self._update_engine_line_controls()
		self._update_history_controls()
		self._update_engine_analysis_controls()

	def _update_engine_analysis_controls(self) -> None:
		if not hasattr(self, "engine_analysis_toggle_button"):
			return
		controls = project_engine_analysis_controls(
			automatic_enabled=self.engine_controller.auto_analysis_enabled,
			branch_auto_enabled=self.analysis_orchestrator.branch_analysis_auto_enabled,
			branch_search_active=self._branch_analysis_search_id is not None,
			exploration_active=self.engine_exploration.has_active_job,
			search_status=self.engine_service.get_analysis_status(),
		)
		availability = self.workspace_session.availability() if hasattr(self, "workspace_session") else None
		allowed = (
			availability is not None
			and availability.is_enabled(WorkspaceOperation.ENGINE_ANALYSIS)
		)
		state = project_engine_analysis_control_state(
			controls,
			allowed=allowed,
			denial_reason=(
				availability.denial_reason(WorkspaceOperation.ENGINE_ANALYSIS)
				if availability is not None
				else None
			),
		)
		self.engine_analysis_toggle_button.SetLabel(state.label)
		self.engine_analysis_toggle_button.Enable(state.enabled)
		self.engine_analysis_toggle_button.SetName(state.accessible_name)

	def _activate_engine_analysis_toggle(self, event: wx.CommandEvent | None = None) -> None:
		self._toggle_engine_analysis()

	def _toggle_engine_analysis(self) -> None:
		controls = project_engine_analysis_controls(
			automatic_enabled=self.engine_controller.auto_analysis_enabled,
			branch_auto_enabled=self.analysis_orchestrator.branch_analysis_auto_enabled,
			branch_search_active=self._branch_analysis_search_id is not None,
			exploration_active=self.engine_exploration.has_active_job,
			search_status=self.engine_service.get_analysis_status(),
		)
		execute_engine_toggle(
			controls,
			analyze_mode=self.controller.interaction_mode is InteractionMode.ANALYZE,
			handlers=EngineToggleHandlers(
				stop=self._stop_workspace_analysis,
				guard_analyze=self._guard_analysis_mode,
				set_branch_auto=self.analysis_orchestrator.set_branch_analysis_auto_enabled,
				request_branch_evaluation=lambda: self._analyze_branch_position(
					"evaluation", request_origin=AnalysisRequestOrigin.AUTOMATIC,
				),
				start_position=self._start_engine_analysis,
				announce=self._announce,
				update_controls=self._update_engine_analysis_controls,
			),
		)

	def _update_history_controls(self) -> None:
		if not hasattr(self, "previous_game_move_button") or not hasattr(self, "workspace_session"):
			return
		controls = project_history_controls(self.workspace_session.history_state)
		self.previous_game_move_button.Enable(controls.previous_enabled)
		self.next_game_move_button.Enable(controls.next_enabled)

	def _update_engine_line_controls(self) -> None:
		if not hasattr(self, "_engine_line_control_view"):
			return
		self._engine_line_control_view.update(self._variation_navigator)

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

	def _render_move(self, move) -> None:
		self.view.update_squares({square: self._square_accessible_name(square) for square in move.changed_squares})
		self.view.update_summary(summary_announcement(self._display_board, current_speech_verbosity(self)))

	def _notification_allowed(self, kind: NotificationKind, *, initial_sync: bool = False) -> bool:
		"""Apply the user's notification preferences and activity context."""
		store = getattr(self, "_notification_preferences", None)
		preferences = store.current() if store is not None else NotificationPreferences()
		return should_notify(
			preferences,
			kind,
			game_active=getattr(self, "_current_game_id", None) is not None,
			initial_sync=initial_sync,
		)

	def _announce(
		self,
		text: str,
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
			text,
			lambda message: _deliver_speech_message(message, priority),
			source="chess-workspace",
			category=category,
			priority=priority,
			session_id=self._speech_session_id,
			revision=revision,
			event_id=event_id,
		)

	def _announce_if_open(self, text: str) -> None:
		if not self._engine_shutdown:
			self._announce(text)

	def _announce_connection(self, announcement) -> None:
		if announcement is None:
			return
		self._announce(
			announcement.text,
			category=announcement.category,
			priority=announcement.priority,
			event_id=announcement.event_id,
			revision=self._online_event_revision,
		)

	def _announce_square(self) -> None:
		self._announce(
			format_square(self._display_board, self._focused_display_square()),
			kind=FeedbackKind.USER_QUERY,
		)

	def _inspect_focused_square(self) -> None:
		"""Read deterministic tactical facts for the currently displayed square."""
		board = self._display_board
		square = self._focused_display_square()
		if self._variation_navigator is not None:
			self._variation_square = square
		elif self.controller.interaction_mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
			self._analysis_square = square
		if self._variation_navigator is not None:
			origin = None
		elif self.controller.interaction_mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
			origin = self._analysis_move_origin
		else:
			origin = getattr(self.controller, "move_origin", None)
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
		self._run_workspace_command(command, _report_inline=True)
		button = self.square_buttons.get(square)
		if button is not None and self._focused_button_coordinate() != square:
			button.SetFocus()

	def _announce_fen(self) -> None:
		self._announce(
			self._display_board.fen,
			kind=FeedbackKind.USER_QUERY,
		)

	def _announce_analysis_context(self) -> None:
		board = self._display_board.board
		activity = {
			"offlineBoard": "Analysis board",
			"pgnReview": "PGN review",
			"liveBroadcast": "Live broadcast",
			"onlineGame": "Online game",
			"analysis": "Analysis board",
		}.get(self.controller.mode.value, "Chess workspace")
		kwargs = {}
		branch = self._analysis_branch if self.controller.interaction_mode is InteractionMode.ANALYZE else None
		if self._variation_navigator is not None:
			viewer = self._variation_navigator
			kwargs = {
				"candidate_rank": viewer.selected_rank,
				"preview_ply": viewer.current_ply,
				"preview_length": len(viewer.selected_line.uci_moves),
				"candidate_origin_move": BoardState(viewer.root_fen).board.fullmove_number,
			}
		auto_enabled = self.analysis_orchestrator.branch_analysis_auto_enabled or self.engine_controller.auto_analysis_enabled
		text = format_analysis_context(
			activity=activity,
			mode=self.controller.interaction_mode,
			board=board,
			automatic_analysis=auto_enabled,
			branch_ply=branch.current_node.ply_depth if branch is not None else None,
			branch_origin_move=branch.root_board.fullmove_number if branch is not None else None,
			**kwargs,
		)
		self._announce(text, kind=FeedbackKind.USER_QUERY)

	def _display_last_move(self):
		"""The move before the displayed position, from that position's own subject."""
		return last_move_of_display(
			self._display_board,
			kind=self._derive_display_position().kind,
			cursor_move=self.controller.last_move,
		)

	def _announce_capture(self) -> None:
		move = self._display_last_move()
		self._announce(
			f"Captured {move.captured_piece}." if move and move.captured_piece else "No piece was captured on the last move.",
			kind=FeedbackKind.USER_QUERY,
		)

	def _announce_last_move(self) -> None:
		move = self._display_last_move()
		self._announce(
			format_move_announcement(
				move, self._display_board, verbosity=current_speech_verbosity(self),
			) if move else "No moves have been made.",
			kind=FeedbackKind.USER_QUERY,
		)

	def _announce_move(self, move) -> None:
		self._announce(format_move_announcement(move, self.controller.board, verbosity=current_speech_verbosity(self)))

	def _announce_legal_moves(self, *, captures_only: bool = False) -> None:
		self._announce(
			format_legal_move_list(
				self._display_board, self._focused_display_square(),
				captures_only=captures_only, verbosity=current_speech_verbosity(self),
			),
			kind=FeedbackKind.USER_QUERY,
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

	def _navigate_rank_or_file(self, action: BoardKeyAction) -> None:
		current_square = self._display_square
		coordinate = action.rank_or_file_target(current_square)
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

	def _execute_command_field(self, command: BoardCommand) -> bool | CommandResult:
		return ChessDialog._dispatch_command(self, command, present_here=False)

	def _execute_command(self, command: BoardCommand) -> bool | CommandResult:
		return ChessDialog._dispatch_command(self, command, present_here=True)

	def _dispatch_command(self, command: BoardCommand, *, present_here: bool) -> bool | CommandResult:
		kind = command.kind
		if kind is CommandKind.BOARD:
			if command.argument is not None:
				if self._variation_navigator is not None:
					self._variation_square = command.argument
				else:
					self.controller.select_square(command.argument)
			self._reset_ray_cycle()
			return CommandResult(True, True, focus_target="board")
		elif kind is CommandKind.PIECES:
			self._announce_pieces(command.argument)
			return True
		elif kind is CommandKind.SCAN:
			self._announce_rank_or_file(command.argument)
			return True
		elif kind is CommandKind.HELP:
			report, hint = resolve_command_help(
				command.argument,
				available_topics=(
					self._available_command_topics()
					if hasattr(self, "_available_command_topics") else None
				),
			)
			if report is not None:
				return CommandResult(True, True, report=report)
			return CommandResult(False, False, hint)
		if kind is CommandKind.ANNOUNCE_CONTEXT:
			self._announce_analysis_context()
			return True
		if kind is None:
			return False
		if present_here:
			return self._run_workspace_command(command)
		return ChessDialog._dispatch_workspace_command(self, command)

	def _execute_semantic_action(self, name: str, argument: str | None = None) -> bool:
		return self._run_workspace_command(BoardCommand(name, argument))

	def _dispatch_workspace_command(
		self,
		command: BoardCommand,
		*,
		_line_ready: bool = False,
	) -> bool | CommandResult:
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

	def _run_workspace_command(
		self,
		command: BoardCommand,
		*,
		_line_ready: bool = False,
		_report_inline: bool = False,
	) -> bool:
		if (
			not _line_ready
			and command.name == "analysis_select_line"
		):
			return self._open_engine_line_rank(command.argument)
		result = self.workspace_session.dispatch(command)
		if _report_inline and result.report is not None:
			self._announce(result.report.contents, kind=FeedbackKind.USER_QUERY)
			return result.accepted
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
		if presented:
			return result.accepted
		message = result.message or ""
		now = monotonic()
		last = getattr(self, "_last_command_presentation", None)
		if (
			result.document is None
			and result.report is None
			and message
			and last is not None
			and last[0] == message
			and now - last[1] < 0.2
		):
			return result.accepted
		self._last_command_presentation = (message, now)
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
		"""Moves already played before the selected engine line, in source or branch order."""
		if self.controller.interaction_mode is InteractionMode.ANALYZE:
			branch = self.analysis_modes.active_branch
			if branch is not None:
				return branch_line_history(branch)
		return LineHistory.from_board(self.controller.board.board)

	def _execute_source_semantic_action(self, command: BoardCommand) -> bool | CommandResult:
		name, argument = command.name, command.argument
		if name in {"previous_move", "previous_board_move"}:
			return self._navigate_pgn(forward=False)
		if name in {"next_move", "next_board_move"}:
			return self._navigate_pgn(forward=True)
		if name == "move":
			return self._execute_source_move(command)
		if name in {"announce_clock", "announce_live_clock"}:
			self._announce_clock()
			return True
		if name == "announce_clock_status":
			self._announce_clock(detailed=True)
			return True
		if name == "announce_historical_clock":
			self._announce_historical_clock()
			return True
		if name == "announce_last_move":
			self._announce_last_move()
			return True
		if name == "announce_opponent":
			self._announce_opponent()
			return True
		if name == "announce_position_status":
			if self.controller.mode is AppMode.ONLINE_GAME:
				message = (
					"Following the latest server-confirmed online game position."
					if self._online_source_follows_live()
					else "Reviewing a historical online game position. Return to the live position before moving."
				)
			else:
				message = "Live spectator sync status is available in Watch Live or an official broadcast game."
			self._announce(message)
			return True
		if name == "analysis_eval":
			self._begin_explicit_query("evaluation")
			return self._announce_current_evaluation()
		if name == "analysis_best":
			rank = int(argument) if argument else 1
			query_action = f"{'best_move_only' if argument is None else 'best_move'}:{rank}"
			self._begin_explicit_query(query_action)
			return self._announce_best_move(
				int(argument) if argument else 1,
				move_only=argument is None,
			)
		if name == "analysis_play_best":
			self._play_best_move()
			return False
		if name == "toggle_engine_analysis":
			self._toggle_engine_analysis()
			return True
		if name == "return_live":
			self._announce("Use live in the Watch Game workspace to return to the latest spectator position.")
			return False
		return False

	def _current_clock_reading(self):
		if self.controller.mode is AppMode.ONLINE_GAME and self._game_session is not None:
			return self._game_session.clock.current_reading()
		if self._game_session is not None and not self._offline_only and not self._review_only:
			return self._game_session.clock.current_reading()
		return self.session.clock_reading()

	def _announce_clock(self, *, detailed: bool = False) -> None:
		reading = self._current_clock_reading()
		projection = project_clock_reading(reading, detailed=detailed)
		self._announce(projection.spoken_text, kind=FeedbackKind.USER_QUERY)

	def _announce_historical_clock(self) -> None:
		if self.controller.mode is AppMode.ONLINE_GAME:
			ply = self.controller.online_history_ply if hasattr(self.controller, "online_history_ply") else 0
			self._announce(
				project_clock_reading(None, historical_move=ply).spoken_text,
				kind=FeedbackKind.USER_QUERY,
			)
			return
		self._announce(
			project_clock_reading(None, historical_move=0).spoken_text,
			kind=FeedbackKind.USER_QUERY,
		)

	def _execute_source_move(self, command: BoardCommand) -> bool | CommandResult:
		if self._variation_navigator is not None:
			self._announce("Engine variations are read only.")
			return False
		is_historical = (
			self.controller.mode is AppMode.ONLINE_GAME and not self._online_source_follows_live()
		)
		if historical_position_blocks_real_move(self.controller.interaction_mode, is_historical):
			self._announce("Historical online positions are read only. Return to the live position to move.")
			return False
		if self.controller.mode is AppMode.PGN_REVIEW:
			self._announce("PGN review is read only. Switch to Analyze mode to make a hypothetical move.")
			return False
		if self.controller.interaction_mode is InteractionMode.VIEW:
			self._announce("Switch to Analyze or Play mode before making a move.")
			return False
		move = resolve_move_notation(self.controller.board.board, command.argument)
		if self.controller.mode is AppMode.ONLINE_GAME:
			return self._submit_online_move(move.uci())
		if isinstance(self._position_source, OfflineGamePositionSource):
			try:
				self._submit_offline_real_move(move.uci())
			except (PolicyError, RuntimeError, ValueError) as error:
				self._announce(describe_feedback_error(error))
				return False
			self._reset_ray_cycle()
			return True
		try:
			self._submit_offline_real_move(move.uci())
		except (PolicyError, RuntimeError, ValueError) as error:
			self._announce(describe_feedback_error(error))
			return False
		self._reset_ray_cycle()
		return True

	def _submit_offline_real_move(self, uci: str) -> str:
		snapshot = self.game_controller.session.snapshot
		if snapshot.status.value in {"paused", "engineError"}:
			raise ValueError("Game paused. Resume the game to move.")
		if snapshot.status.value != "active":
			raise ValueError("The game is over. Review its moves or start a new game.")
		current_player = snapshot.white if snapshot.turn == "white" else snapshot.black
		if current_player.kind.value != "human":
			raise ValueError("It is the engine's turn.")
		return self.workspace_session.submit_real_move(uci)

	def _stop_workspace_analysis(self) -> bool:
		self._auto_analysis_requested = False
		was_auto_running = self.analysis_orchestrator.branch_analysis_auto_enabled
		self.analysis_orchestrator.set_branch_analysis_auto_enabled(False)
		exploration_stopped = self.engine_exploration.cancel()
		if self.controller.interaction_mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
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
		self._stop_engine_analysis(None, exploration_stopped=exploration_stopped)
		return True

	def _cycle_engine_variation(self, forward: bool) -> bool:
		if not self._guard_analysis_mode():
			return False
		result = self._current_engine_result(require_base_position=False)
		if result is None:
			return False
		if len(result.variations) < 2:
			self._announce("Only one engine variation is available.")
			return False
		selection = self.engine_results.GetSelection()
		if selection == wx.NOT_FOUND:
			selection = 0
		selection = (selection + (1 if forward else -1)) % len(result.variations)
		self.engine_results.SetSelection(selection)
		self._select_engine_variation(None)
		return True

	def _start_branch_exploration(self, name: str, request: ExplorationRequest) -> bool:
		try:
			if self.controller.interaction_mode not in {InteractionMode.VIEW, InteractionMode.ANALYZE}:
				raise ValueError("Engine lines can be inspected in View or Analyze mode")
			if not self._guard_analysis_mode():
				return False
			viewer = self._variation_navigator
			branch = self.analysis_modes.active_branch if self.controller.interaction_mode is InteractionMode.ANALYZE else None
			if self.controller.interaction_mode is InteractionMode.ANALYZE and branch is None:
				raise ValueError("Analysis branch is unavailable")
			if branch is not None and not self._can_edit_hypothetical():
				raise self._source_capability_denial(Capability.HYPOTHETICAL_BRANCH_EDITING)
			origin = resolve_exploration_origin(
				viewer=viewer,
				branch=branch,
				source_board=self.controller.board.board.copy(stack=True),
				source_position_id=self.controller.position_id,
			)
			if origin.preview is None:
				self._leave_variation()
				self.analysis_modes.clear_exploration_lines()
			preview = origin.preview
			root_board = origin.board
			root_fen = origin.root_fen
			position_id = origin.position_id
			base_node_id = origin.base_node_id
			authorization_context = self.controller.context
			policy_revision = self.controller.policy_service.engine_authorization_revision(
				authorization_context
			)
			source_identity = (
				branch.source_session_id if branch is not None else self._analysis_job_source_identity()
			)
			plies = request.plies
			self.engine_controller.stop_analysis()
			is_current = lambda searched_position_id: (
				self.controller.context is authorization_context
				and self.controller.policy_service.engine_authorization_revision(authorization_context)
				== policy_revision
				and (
					branch.source_session_id == source_identity
					if branch is not None
					else self._analysis_job_source_identity() == source_identity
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
				snapshot = self._engine_settings_from_controls()
				request_speech = format_exploration_request(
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
				snapshot = self._engine_settings_from_controls()
				request_speech = format_exploration_request(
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

	def _analyze_branch_position(
		self, action: str, rank: int = 1, *,
		request_origin: AnalysisRequestOrigin = AnalysisRequestOrigin.USER_QUERY,
	) -> bool:
		if self._engine_shutdown:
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
		position_id = branch.position_id
		root_fen = branch.current_fen
		options = self._engine_options_from_controls()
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
				authorization_context=self.controller.context,
				policy_revision=self.controller.policy_service.engine_authorization_revision(
					self.controller.context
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
					if action == "select_line":
						self._open_branch_engine_line(cached, rank)
					else:
						self._announce_explicit_query_update(f"best:{rank}", cached, session=query_session)
					return True
			if action == "play_best" and cached.variations and cached.variations[0].uci_moves:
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
		if action != "select_line":
			self.engine_exploration.cancel(reason=AnalysisCancellationReason.POSITION_CHANGED)
			self.engine_controller.stop_analysis(AnalysisCancellationReason.POSITION_CHANGED)
		if action == "play_best":
			request_origin = AnalysisRequestOrigin.USER_ACTION
		self._branch_analysis_request = (branch, position_id, root_fen, action, rank, request_origin)
		authorization_context = self.controller.context
		policy_revision = self.controller.policy_service.engine_authorization_revision(authorization_context)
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
			self._branch_result_options[(id(branch), position_id)] = options
			return True
		except (PolicyError, ValueError, RuntimeError) as error:
			self._branch_analysis_request = None
			self._announce(describe_feedback_error(error))
			return False

	def _stop_branch_analysis(
		self,
		reason: AnalysisCancellationReason = AnalysisCancellationReason.USER_STOPPED,
	) -> None:
		self._branch_analysis_request = None
		self.analysis_orchestrator.cancel(reason)

	def _on_policy_revision_changed(self, _revision: int) -> None:
		if not self._engine_shutdown:
			wx.CallAfter(self._cancel_policy_bound_searches)

	def _cancel_policy_bound_searches(self) -> None:
		if self._engine_shutdown:
			return
		was_analyzing = self.controller.interaction_mode is InteractionMode.ANALYZE
		authorization = self.analysis_modes.reconcile_authorizations()
		engine_allowed = authorization.engine_recommendations_allowed
		analyze_allowed = authorization.hypothetical_editing_allowed
		if not engine_allowed or (was_analyzing and not analyze_allowed):
			self.engine_exploration.cancel(reason=AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self._stop_branch_analysis(AnalysisCancellationReason.AUTHORIZATION_REVOKED)
		if not engine_allowed:
			self._auto_analysis_requested = False
			self._analysis_result = None
			self.engine_results.Clear()
			if self._variation_navigator is not None:
				self._variation_navigator = None
				self._variation_from_branch = False
				self._variation_root_fen = None
				self._variation_root_position_id = None
				if self.controller.interaction_mode is InteractionMode.ANALYZE:
					self._analysis_square = self._selection_before_variation
				else:
					self.controller.select_square(self._selection_before_variation)
				self._render_all()
			try:
				self._require_source_capability(Capability.ENGINE_RECOMMENDATIONS)
			except PolicyError as error:
				self.engine_status.SetLabel(str(error))
		if was_analyzing and not analyze_allowed:
			self._announce(
				str(self._source_capability_denial(Capability.HYPOTHETICAL_BRANCH_EDITING)),
				category=AnnouncementCategory.APPLICATION_STATE,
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
			and self.controller.interaction_mode is InteractionMode.ANALYZE
		)
		decision = self.controller.policy_service.evaluate(
			PolicyRequest(
				action=PolicyAction.ENGINE_RESULT_PRESENTATION,
				context=self.controller.context,
				source_capabilities=frozenset({Capability.ENGINE_RECOMMENDATIONS}),
			)
		)
		engine_policy_revision = self.controller.policy_service.engine_authorization_revision(
			self.controller.context
		)
		authorized = (
			decision.allowed
			and self.controller.policy_service.is_engine_decision_current(decision, self.controller.context)
			and engine_policy_revision == policy_revision == ticket.policy_revision
			and ticket.authorization_context == self.controller.context.value
		)
		disposition = self.analysis_orchestrator.accepts_result(
			ticket,
			result,
			expected_fen=root_fen,
			expected_position_id=position_id,
			current_source_identity=branch.source_session_id,
			authorization_context=self.controller.context,
			policy_revision=engine_policy_revision,
			authorized=authorized,
			source_current=source_current,
		)
		if disposition is AnalysisResultDisposition.REJECTED:
			return
		if (
			self._engine_shutdown or self._analysis_branch is not branch or branch.position_id != position_id
			or self.controller.interaction_mode is not InteractionMode.ANALYZE
			or self.controller.policy_service.engine_authorization_revision(self.controller.context)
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
			self._branch_result_options[(id(branch), position_id)] = self._engine_options_from_controls()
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
			options = self._branch_result_options.get(
				(id(branch), position_id), self._engine_options_from_controls(),
			)
			context = self.controller.context
			policy_service = self.controller.policy_service

			def prefetch_is_current() -> bool:
				try:
					decision = policy_service.evaluate(PolicyRequest(
						action=PolicyAction.ENGINE_ANALYSIS,
						context=context,
						source_capabilities=frozenset({Capability.ENGINE_RECOMMENDATIONS}),
					))
					return (
						not self._engine_shutdown
						and self._analysis_branch is branch
						and branch.position_id == position_id
						and branch.current_fen == root_fen
						and branch.source_session_id == ticket.source_identity
						and self.controller.interaction_mode is InteractionMode.ANALYZE
						and self.controller.context is context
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
			if variation is None:
				self._announce(f"Choice {rank} is unavailable for this position.")
			else:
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
			else self._analysis_job_source_identity() == source_identity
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
			self._engine_shutdown or not job_is_current or not source_identity_is_current
			or preview is not None and not preview.is_current(self._variation_navigator)
			or result.source_position_id != position_id
			or self.controller.context is not authorization_context
			or self.controller.policy_service.engine_authorization_revision(authorization_context)
			!= policy_revision
			or not self._exploration_origin_is_current(branch, root_fen, position_id, result.source_position_id)
			or not self._can_analyze_mode()
			or branch is not None and not self._can_edit_hypothetical()
		):
			return
		if result.error:
			self._announce(format_exploration_summary(result))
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
		self._announce(format_exploration_summary(result))

	def _exploration_origin_is_current(
		self,
		branch: AnalysisBranch | None,
		root_fen: str,
		position_id: str,
		searched_position_id: str,
	) -> bool:
		if searched_position_id != position_id or not self._can_analyze_mode():
			return False
		mode = self.controller.interaction_mode
		if mode is InteractionMode.VIEW:
			return branch is None and self.controller.position_id == position_id and self.controller.fen == root_fen
		if mode is not InteractionMode.ANALYZE:
			return False
		active = self.analysis_modes.active_branch
		if branch is not None:
			return active is branch and branch.position_id == position_id and branch.current_fen == root_fen
		return (
			active is not None
			and active.source_position_id == self.controller.position_id
			and active.root_fen == root_fen
			and active.current_fen == root_fen
		)

	def _guard_analysis_mode(self) -> bool:
		try:
			self.analysis_modes.require_engine_access()
		except PolicyError as error:
			self.analysis_orchestrator.set_branch_analysis_auto_enabled(False)
			self.engine_controller.stop_analysis()
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self._variation_navigator = None
			self._variation_root_fen = None
			self._variation_root_position_id = None
			self._render_all()
			self._announce(describe_feedback_error(error))
			return False
		return True

	def _guard_hypothetical_mode(self) -> bool:
		try:
			self.analysis_modes.require_analyze()
		except PolicyError as error:
			self.analysis_orchestrator.set_branch_analysis_auto_enabled(False)
			self.engine_controller.stop_analysis()
			self.engine_exploration.cancel()
			self._stop_branch_analysis()
			self._variation_navigator = None
			self._render_all()
			self._announce(describe_feedback_error(error))
			return False
		return True

	def _branch_position_changed(self) -> None:
		self._clear_explicit_query()
		self._stop_branch_analysis(AnalysisCancellationReason.POSITION_CHANGED)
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
			self.analysis_orchestrator.branch_analysis_auto_enabled
			and self.controller.interaction_mode is InteractionMode.ANALYZE
			and self._can_analyze_mode()
		):
			self._analyze_branch_position("evaluation", request_origin=AnalysisRequestOrigin.AUTOMATIC)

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
			("Pause game", "Pause, resume, or restart the current game", self._perform_game_action),
			("Retry engine", "Retry the engine opponent move", self._retry_engine),
			("Undo turn", "Undo the last move or turn", self._undo_game),
			("Resign", "Resign the current game", self._resign_game),
			("Claim draw", "Claim a valid draw", self._claim_draw),
			("Save PGN…", "Save the current game as PGN", self._save_game),
			("Analyze completed game", "Analyze the completed offline game", self._analyze_completed_game),
			("Read status", "Read game status", self._read_game_status),
			("Read clock", "Read remaining clock time", self._read_clock),
			("Read last move", "Read the last game move", self._announce_last_move),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, callback=handler: callback())
			buttons.Add(button, 0, wx.EXPAND)
			if label == "New game…":
				self.new_game_button = button
			elif label == "Pause game":
				self.game_action_button = button
			elif label == "Retry engine":
				self.retry_engine_button = button
			elif label == "Resign":
				self.resign_button = button
			elif label == "Undo turn":
				self.undo_button = button
			elif label == "Claim draw":
				self.claim_button = button
			elif label == "Save PGN…":
				self.save_game_button = button
			elif label == "Analyze completed game":
				self.analyze_completed_button = button
		section.Add(buttons, 0, wx.ALL | wx.EXPAND, 5)
		self.game_status = wx.StaticText(box, label="White to move. Game active.")
		self.game_status.SetName("Offline game status")
		section.Add(self.game_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		self.clock_status = wx.StaticText(box, label="Clock off")
		self.clock_status.SetName("Remaining game clock")
		section.Add(self.clock_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		layout.Add(section, 0, wx.ALL | wx.EXPAND, 8)

	def _update_game_controls(self) -> None:
		self.return_button.Enable(self.controller.mode is AppMode.PGN_REVIEW)
		if self._review_only:
			return
		snapshot = self.session.snapshot
		analysis_only = self.session.settings.analysis_only
		controls = project_offline_game_controls(
			actions=snapshot.actions,
			analysis_only=analysis_only,
			has_moves=bool(snapshot.move_uci),
			save_pending=self._operations.is_active(OperationKind.PGN_SAVE),
		)
		self.game_action_button.SetLabel(controls.game_action_label)
		self.game_action_button.SetName(controls.game_action_label)
		self.game_action_button.Enable(controls.game_action_enabled)
		self._set_optional_game_control(
			self.retry_engine_button, controls.retry_visible, self.new_game_button,
		)
		self.resign_button.Enable(controls.resign_enabled)
		self.undo_button.Enable(controls.undo_enabled)
		self.claim_button.Enable(controls.claim_draw_enabled)
		self.save_game_button.Enable(controls.save_enabled)
		self.analyze_completed_button.Enable(
			snapshot.status is SessionStatus.COMPLETED and self._can_analyze_mode()
		)
		result = snapshot.result.result if snapshot.result is not None else None
		self.game_status.SetLabel(format_game_status(
			side_to_move=snapshot.turn,
			status="analysis board" if analysis_only else snapshot.status.value,
			result=result,
		))
		clock_label = project_clock_reading(self.session.clock_reading()).display_text
		if self.clock_status.GetLabel() != clock_label:
			self.clock_status.SetLabel(clock_label)

	def _perform_game_action(self) -> None:
		"""Run the game lifecycle action projected from the current session."""
		controls = project_offline_game_controls(
			actions=self.session.snapshot.actions,
			analysis_only=self.session.settings.analysis_only,
		)
		if controls.game_action in {"pause", "resume"}:
			self._toggle_pause()
		elif controls.game_action == "restart":
			self._restart_game()

	def _set_optional_game_control(self, control: wx.Window, visible: bool, fallback: wx.Window) -> None:
		"""Hide irrelevant actions without stranding focus on a hidden control."""
		if self._set_control_visibility(control, visible, fallback):
			control.GetParent().Layout()

	def _set_control_visibility(self, control: wx.Window, visible: bool, fallback: wx.Window) -> bool:
		return set_control_visibility(control, visible, fallback)

	def _on_game_position_change(self) -> None:
		if self._engine_shutdown:
			return
		was_analyzing = self.controller.interaction_mode is InteractionMode.ANALYZE
		authorization = self.analysis_modes.reconcile_authorizations()
		if not authorization.engine_recommendations_allowed:
			self.engine_controller.stop_analysis(AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self.engine_exploration.cancel(reason=AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self._stop_branch_analysis(AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self._analysis_result = None
			self.engine_results.Clear()
			if self._variation_navigator is not None:
				self._variation_navigator = None
				self._variation_from_branch = False
				self._variation_root_fen = None
				self._variation_root_position_id = None
				if self.controller.interaction_mode is InteractionMode.ANALYZE:
					self._analysis_square = self._selection_before_variation
				else:
					self.controller.select_square(self._selection_before_variation)
		if was_analyzing and not authorization.hypothetical_editing_allowed:
			self.engine_controller.stop_analysis(AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self.engine_exploration.cancel(reason=AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self._stop_branch_analysis(AnalysisCancellationReason.AUTHORIZATION_REVOKED)
			self._announce(
				str(self._source_capability_denial(Capability.HYPOTHETICAL_BRANCH_EDITING)),
				category=AnnouncementCategory.APPLICATION_STATE,
			)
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
				confirmed_records = []
				for index, uci in enumerate(moves):
					move = announcement_board.push_uci(uci)
					if index >= common:
						confirmed_records.append(move)
						self._announce(
							format_move_announcement(move, announcement_board, verbosity=current_speech_verbosity(self))
						)
				if self._sound_feedback is not None and confirmed_records:
					for offset, record in enumerate(confirmed_records):
						move_index = common + offset
						player = snapshot.white if record.color == "white" else snapshot.black
						self._sound_feedback.moves(
							snapshot.session_id,
							(record,),
							origin=(
								FeedbackOrigin.ENGINE_MOVE
								if player.kind is PlayerKind.ENGINE
								else FeedbackOrigin.OFFLINE
							),
							move_ids=(
								(
									f"{snapshot.session_id}:rev:{snapshot.position_revision}:"
									f"ply:{move_index + 1}:{moves[move_index]}"
								),
							),
						)
			self._last_announced_moves = moves
			self._dirty = True
		if snapshot.result != self._last_announced_result and snapshot.result is not None:
			self._dirty = True
			if self._sound_feedback is not None:
				human_color = next(
					(
						player.color
						for player in (snapshot.white, snapshot.black)
						if player.kind is PlayerKind.HUMAN
						and any(
							other.kind is PlayerKind.ENGINE
							for other in (snapshot.white, snapshot.black)
							if other.color != player.color
						)
					),
					None,
				)
				self._sound_feedback.cue(
					snapshot.session_id,
					offline_result_cue(
						snapshot.result.result,
						snapshot.result.winner,
						human_color,
					),
					event_id=f"result:{snapshot.session_id}:rev:{snapshot.position_revision}:{snapshot.result.result}",
				)
			self._announce(format_game_status(
				side_to_move=snapshot.turn,
				status=snapshot.status.value,
				result=snapshot.result.result,
			))
		self._last_announced_result = snapshot.result
		if (
			snapshot.status is SessionStatus.COMPLETED
			and not self.session.settings.analysis_only
			and getattr(self, "_offline_game_archive", None) is not None
			and snapshot.session_id not in getattr(self, "_archived_session_ids", set())
		):
			self._archive_completed_offline_game(snapshot.session_id)
		if snapshot.status != self._last_announced_status:
			self._dirty = True
			if snapshot.status.value == "engineError":
				self._announce("The engine could not make a move. The game is paused. Choose Retry engine to try again.")
			self._last_announced_status = snapshot.status
		if snapshot.status.value == "completed" and self.controller.interaction_mode is InteractionMode.PLAY:
			self.workspace_session.dispatch(BoardCommand("mode_view"))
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
				if self._sound_feedback is not None:
					threshold = next((limit for limit in (10, 30, 60) if seconds <= limit), 60)
					self._sound_feedback.cue(
						self.session.snapshot.session_id,
						SoundCue.LOW_TIME,
						event_id=f"low-time:{side}:{threshold}",
					)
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
			self._announce(format_move_announcement(
				move, self.session.snapshot.to_board_state(), action="undone", verbosity=current_speech_verbosity(self),
			))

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
		self._announce_clock()

	def _new_game(self) -> None:
		settings = self._collect_game_settings()
		if settings is not None:
			self._confirm_replace(lambda: self._install_session(OfflineGameSession(settings), dirty=True))

	def open_new_game_dialog(self) -> None:
		"""Open the existing setup dialog when Play Offline is selected from the main menu."""
		self._new_game()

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
		engine_choices: list[tuple[str, str | None]] = []
		if self._engine_selection is not None:
			for inst in self._engine_selection.registry.list_installations():
				engine_choices.append((inst.display_name, inst.installation_id))
		engine_selector = wx.Choice(
			panel,
			choices=[label for label, _id in engine_choices] if engine_choices else ["No engine installed"],
		)
		engine_selector.SetName("Engine")
		if engine_choices:
			default_opp = self._engine_selection.registry.default_id(EngineRole.OPPONENT) if self._engine_selection is not None else None
			sel_idx = next((i for i, (_lbl, eid) in enumerate(engine_choices) if eid == default_opp), 0)
			engine_selector.SetSelection(sel_idx)
		else:
			engine_selector.SetSelection(0)
		engine_path = wx.TextCtrl(panel, value=self.engine_settings.current().options.path or "")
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
		named_accessibles = self._named_accessibles
		for label, control in (
			("Opponent", opponent),
			("Your color", color),
			("Engine strength", difficulty),
			("Engine" if self._engine_selection is not None else "Engine executable", engine_selector if self._engine_selection is not None else engine_path),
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
		if self._engine_selection is not None:
			engine_path.Hide()
		else:
			engine_selector.Hide()
		engine_btn_row = wx.BoxSizer(wx.HORIZONTAL)
		browse = wx.Button(panel, label="Browse for engine…")
		browse.SetName("Browse for game engine executable")
		browse.Bind(wx.EVT_BUTTON, lambda _event: self._browse_game_engine(dialog, engine_path))
		manage_game_engines = wx.Button(panel, label="Manage chess engines…")

		def refresh_game_engines() -> None:
			if self._engine_selection is None:
				return
			prev_id = None
			idx = engine_selector.GetSelection()
			if engine_choices and idx != wx.NOT_FOUND and idx < len(engine_choices):
				prev_id = engine_choices[idx][1]
			engine_choices.clear()
			for inst in self._engine_selection.registry.list_installations():
				engine_choices.append((inst.display_name, inst.installation_id))
			if engine_choices:
				engine_selector.SetItems([lbl for lbl, _eid in engine_choices])
				default_opp = prev_id or self._engine_selection.registry.default_id(EngineRole.OPPONENT)
				sel_idx = next((i for i, (_lbl, eid) in enumerate(engine_choices) if eid == default_opp), 0)
				engine_selector.SetSelection(sel_idx)
			else:
				engine_selector.SetItems(["No engine installed"])
				engine_selector.SetSelection(0)

		def on_manage_game_engines(_event: wx.CommandEvent) -> None:
			if self._on_manage_engines is not None:
				self._on_manage_engines()
				refresh_game_engines()

		manage_game_engines.Bind(wx.EVT_BUTTON, on_manage_game_engines)
		if self._engine_selection is not None:
			browse.Hide()
			if self._on_manage_engines is not None:
				engine_btn_row.Add(manage_game_engines, 0)
			else:
				manage_game_engines.Hide()
		else:
			manage_game_engines.Hide()
			engine_btn_row.Add(browse, 0)
		layout.Add(engine_btn_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

		def update_game_mode(_event=None) -> None:
			analysis_mode = opponent.GetSelection() == 0
			engine_mode = opponent.GetSelection() == 2
			difficulty.Enable(engine_mode)
			engine_selector.Enable(engine_mode)
			engine_path.Enable(engine_mode)
			browse.Enable(engine_mode)
			manage_game_engines.Enable(engine_mode)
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
			wx.CallAfter(opponent.SetFocus)
			if dialog.ShowModal() != wx.ID_OK:
				return None
			analysis_only = opponent.GetSelection() == 0
			is_engine = opponent.GetSelection() == 2
			if self._engine_selection is not None:
				if is_engine and not engine_choices:
					self._announce("An engine is required for a computer opponent. Download Stockfish or add an existing UCI engine.")
					return None
				engine_options = None
				if is_engine:
					idx = engine_selector.GetSelection()
					sel_id = engine_choices[idx][1] if idx != wx.NOT_FOUND and idx < len(engine_choices) else None
					engine_options = self._offline_engine_options(installation_id=sel_id)
			else:
				path = engine_path.GetValue().strip()
				if is_engine and not path:
					self._announce("Choose an installed UCI engine executable first.")
					return None
				engine_options = self._engine_options_from_controls() if is_engine else None
				if engine_options is not None:
					engine_options = replace(engine_options, path=path)
					self._publish_engine_settings(EngineSettingsSnapshot(
						options=engine_options,
						exploration_budgets=self._exploration_budgets_from_controls(),
					))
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
			self._announce(describe_feedback_error(error))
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

	def _offline_engine_options(self, *, installation_id: str | None = None) -> EngineOptions:
		"""Resolve the selected opponent engine and its per-engine profile."""
		if self._engine_selection is not None:
			if (
				installation_id is not None
				and self._engine_selection.registry.get_installation(installation_id) is None
			):
				installation_id = None
			return self._engine_selection.resolve_options(
				EngineRole.OPPONENT,
				installation_id=installation_id,
			)
		return self.engine_settings.current().options

	def _install_session(self, session: OfflineGameSession, *, dirty: bool = False) -> None:
		if self._engine_shutdown:
			return
		engine_controller = EngineOpponentController(session, self.engine_service) if session.settings.opponent is OpponentKind.ENGINE else None
		self.game_controller.replace_session(session, engine_controller)
		self.session = session
		self._bind_position_source(
			OfflineGamePositionSource(
				session,
				policy_service=self.controller.policy_service,
				interaction_mode=lambda: self.controller.interaction_mode,
			)
		)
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

	def _analyze_completed_game(self) -> None:
		if self.session.snapshot.status is not SessionStatus.COMPLETED:
			return
		if not self._can_analyze_mode():
			self._announce(str(self._source_capability_denial(Capability.ENGINE_RECOMMENDATIONS)))
			return
		self.workspace_session.dispatch(BoardCommand("mode_analyze"))
		self._announce("Analysis mode enabled for the completed game.")

	def _archive_completed_offline_game(self, session_id: str) -> None:
		archive = self._offline_game_archive
		if archive is None:
			return
		self._archived_session_ids.add(session_id)
		persistence_state = self.session.persistence_state()

		def worker() -> None:
			try:
				archive.save_state(session_id, persistence_state)
				wx.CallAfter(self._finish_offline_archive, session_id, persistence_state, None)
			except (OSError, ValueError) as error:
				log.warning("Could not archive completed offline game: %s", error)
				wx.CallAfter(self._finish_offline_archive, session_id, persistence_state, error)

		try:
			lifecycle.start(worker, name="ChessBeaconOfflineArchive", owner="workspace")
		except lifecycle.LifecycleClosed:
			self._archived_session_ids.discard(session_id)

	def _finish_offline_archive(
		self,
		session_id: str,
		persistence_state: tuple,
		error: OSError | ValueError | None,
	) -> None:
		if self._engine_shutdown:
			return
		if error is not None:
			self._archived_session_ids.discard(session_id)
			self._announce("Unable to save this completed offline game to the local game archive.")
			return
		if self.session.snapshot.session_id == session_id and self.session.persistence_state() == persistence_state:
			self._dirty = False
		self._announce("Completed offline game saved locally for later review.")

	def _review_saved_offline_games(self) -> None:
		archive = self._offline_game_archive
		if archive is None:
			self._announce("Local game archive is unavailable.")
			return

		def worker() -> None:
			try:
				games = archive.load_all()
				if not games:
					wx.CallAfter(self._announce_if_open, "There are no saved offline games to review yet.")
					return
				wx.CallAfter(self._show_pgn_collection, games, "review")
			except (OSError, UnicodeError, ValueError) as error:
				log.warning("Unable to load local offline game archive: %s", error)
				wx.CallAfter(self._announce_if_open, "Unable to load saved offline games.")

		try:
			lifecycle.start(worker, name="ChessBeaconOfflineArchiveLoad", owner="workspace")
		except lifecycle.LifecycleClosed:
			self._announce_if_open("Unable to load saved offline games while ChessBeacon is closing.")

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
		ticket = self._operations.begin(OperationKind.PGN_SAVE, identity=str(path))
		self._operations.start(ticket)
		self._update_game_controls()
		persistence_state = session.persistence_state()

		def finish(success: bool, error_message: str | None = None) -> None:
			if self._engine_shutdown:
				return
			still_current = (
				session is self.session
				and self._operations.is_valid(ticket)
				and session.persistence_state() == persistence_state
			)
			if success and still_current:
				self._operations.complete(ticket)
				self._dirty = False
				self._last_saved_revision = revision
			elif not success:
				self._operations.fail(ticket)
			if error_message:
				self._announce(error_message)
			elif success and not still_current:
				self._announce(plan_pgn_export_message(saved=False, superseded=True))
			self._update_game_controls()
			on_complete(success and still_current)

		def worker() -> None:
			try:
				pgn = serialize_session_state(persistence_state)
				write_pgn_atomically(path, pgn)
				wx.CallAfter(finish, True)
			except (OSError, ValueError) as error:
				log.warning("Could not save offline game: %s", error)
				wx.CallAfter(finish, False, "Unable to save the PGN file.")

		threading.Thread(target=worker, name="ChessBeaconPgnSave", daemon=True).start()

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
			pgn_source = PGNReviewPositionSource(
				game.review,
				fork_review=False,
			)
			self._bind_position_source(pgn_source, pgn_source)
			self._render_all()
			self._update_game_controls()
			self.focus_selected_square()
			return_label = "Return to analysis board" if self._review_only else "Return to game"
			self._announce(f"PGN review opened. Use Shift+D for the next move, or {return_label}.")
			return
		if not game.resumable:
			self._announce(game.resume_error or "This game cannot be resumed.")
			return
		try:
			opponent = OpponentKind(game.headers.get("ChessBeaconOpponent", "human"))
			color = PlayerColor(game.headers.get("ChessBeaconPlayerColor", "white"))
			engine_id = game.headers.get("ChessBeaconEngineInstallationId")
			settings = GameSettings(
				opponent,
				color,
				engine_options=(
					self._offline_engine_options(installation_id=engine_id)
					if opponent is OpponentKind.ENGINE
					else None
				),
				engine_difficulty=game.headers.get("ChessBeaconEngineDifficulty", "medium"),
				white_name=game.headers.get("White", "White"),
				black_name=game.headers.get("Black", "Black"),
			)
			# Build the restored session before any save prompt so a failure is reported here
			# and no partially reconstructed session is ever installed.
			resumed = resume_game(game, settings)
			self._confirm_replace(lambda: self._install_session(resumed))
		except (ValueError, PolicyError) as error:
			self._announce(describe_feedback_error(error))

	def _return_to_game(self) -> None:
		self._variation_navigator = None
		try:
			self.controller.set_position_snapshot(self.session.snapshot, context=self.game_controller.context)
		except PolicyError as error:
			self._announce(describe_feedback_error(error))
			return
		self._bind_position_source(
			OfflineGamePositionSource(
				self.session,
				policy_service=self.controller.policy_service,
				interaction_mode=lambda: self.controller.interaction_mode,
			)
		)
		self._render_all()
		self._update_game_controls()
		self.focus_selected_square()
		self._announce("Returned to the analysis board." if self._review_only else "Returned to the current game.")

	def _open_pgn(self) -> None:
		self._review_pgn()

	def _navigate_pgn(self, *, forward: bool) -> bool:
		if isinstance(self._position_source, OnlineGamePositionSource):
			result = self.workspace_session.dispatch(
				BoardCommand("next_move" if forward else "previous_move")
			)
			return result.accepted
		if self._variation_navigator is not None:
			self._announce("Leave engine variation mode before navigating the game.")
			return False
		move = self.controller.next_move() if forward else self.controller.previous_move()
		if move is None:
			if self.controller.has_online_history:
				message = "At the end of online game history." if forward else "At the start of online game history."
			elif self.controller.mode in (AppMode.OFFLINE_BOARD, AppMode.ANALYSIS):
				self._announce("This game has no review history. Use Undo to take back a move.")
				return False
			else:
				message = format_pgn_boundary(forward=forward, has_pgn=self.controller.mode is AppMode.PGN_REVIEW)
			present_history_boundary(
				message,
				workspace_id=self._speech_session_id,
				announce=self._announce,
				sound_feedback=self._sound_feedback,
			)
			return False
		self._engine_announcements.suppress_automatic_speech(True)
		self._reset_ray_cycle()
		self._render_move(move)
		self.focus_selected_square()
		present_history_step(
			move,
			backward=not forward,
			workspace_id=self._speech_session_id,
			verbosity=current_speech_verbosity(self),
			announce=self._announce,
			sound_feedback=self._sound_feedback,
		)
		return True

	def _build_engine_controls(self, parent: wx.Window, layout: wx.BoxSizer) -> None:
		self._engine_analysis_controls = []
		self._engine_analysis_control_names = {}
		section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Engine analysis")
		box = section.GetStaticBox()
		intro = wx.StaticText(
			box,
			label="Choose and configure engines and shared analysis defaults in Chess engines.",
		)
		intro.Wrap(560)
		section.Add(intro, 0, wx.ALL | wx.EXPAND, 5)
		self.manage_engines_button = wx.Button(box, label="Manage chess engines…")
		self.manage_engines_button.SetName("Configure engines and shared analysis preferences")
		self.manage_engines_button.Bind(wx.EVT_BUTTON, lambda _e: self._on_manage_engines() if self._on_manage_engines else None)
		if self._on_manage_engines is None:
			self.manage_engines_button.Hide()
		section.Add(self.manage_engines_button, 0, wx.ALL, 5)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Analyze current position", "Start engine analysis of the current position", self._activate_engine_analysis_toggle),
			("Read status", "Read engine analysis status", self._read_engine_status),
			("Read settings", "Read effective engine settings", self._read_engine_settings),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, handler)
			if label == "Analyze current position":
				self._engine_analysis_controls.append(button)
				self._engine_analysis_control_names[button] = name
				self.engine_analysis_toggle_button = button
			buttons.Add(button, 0, wx.RIGHT, 6)
		section.Add(buttons, 0, wx.ALL, 5)
		variation_row = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Previous engine move", "Previous engine move", self._step_variation_backward),
			("Next engine move", "Next engine move", self._step_variation_forward),
			("Return to starting position", "Return to the position where the line began", self._return_from_line_preview),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=handler: action())
			variation_row.Add(button, 0, wx.RIGHT, 6)
			if label == "Previous engine move":
				self.previous_engine_move_button = button
			elif label == "Next engine move":
				self.next_engine_move_button = button
			else:
				self.return_engine_line_button = button
		section.Add(variation_row, 0, wx.LEFT | wx.RIGHT, 5)
		self.engine_status = wx.StaticText(box, label="Engine not configured")
		self.engine_status.SetName("Engine analysis status")
		section.Add(self.engine_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		candidates_label = "Engine candidate lines"
		section.Add(wx.StaticText(box, label=candidates_label), 0, wx.LEFT | wx.RIGHT, 5)
		self.engine_results = wx.ListBox(box, name=candidates_label)
		self.engine_results.Bind(wx.EVT_LISTBOX, self._select_engine_variation)
		section.Add(self.engine_results, 0, wx.ALL | wx.EXPAND, 5)
		self._engine_line_control_view = EngineLineControlView(
			self.previous_engine_move_button,
			self.next_engine_move_button,
			self.return_engine_line_button,
			self.engine_results,
			lambda: self.previous_engine_move_button.GetParent().Layout(),
		)
		layout.Add(section, 0, wx.ALL | wx.EXPAND, 8)

	def _build_review_controls(self, parent: wx.Window, layout: wx.BoxSizer) -> None:
		section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Game review")
		box = section.GetStaticBox()
		buttons = wx.FlexGridSizer(rows=0, cols=2, vgap=5, hgap=5)
		for label, name, handler in (
			("Open PGN collection…", "Open a PGN collection for review", self._review_pgn),
			("Review saved offline games…", "Review completed offline games saved on this computer", self._review_saved_offline_games),
			("Return to analysis board" if self._review_only else "Return to game",
			 "Return from PGN review", self._return_to_game),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, callback=handler: callback())
			buttons.Add(button, 0, wx.EXPAND)
			if handler == self._return_to_game:
				self.return_button = button
		for label, action in (("Previous game move", "previous_move"), ("Next game move", "next_move")):
			button = wx.Button(box, label=label)
			button.SetName(label)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=action: self._execute_semantic_action(action))
			buttons.Add(button, 0, wx.EXPAND)
			if action == "previous_move":
				self.previous_game_move_button = button
			else:
				self.next_game_move_button = button
		section.Add(buttons, 0, wx.ALL | wx.EXPAND, 5)
		layout.Add(section, 0, wx.ALL | wx.EXPAND, 8)

	def _choose_sound_pack(self) -> None:
		if self._sound_preferences is None:
			return
		current = self._sound_preferences.current()
		with wx.DirDialog(self, "Choose a folder containing cue WAV files", defaultPath=current.custom_pack_path) as dialog:
			if dialog.ShowModal() == wx.ID_OK:
				self._sound_preferences.update(custom_pack_path=dialog.GetPath(), theme="custom")
				self.settings_view.refresh()

	def _preview_chess_sound(self) -> None:
		if self._sound_feedback is not None:
			self._sound_feedback.cue(self._speech_session_id, SoundCue.MOVE, event_id=f"preview:{uuid4().hex}")

	def _edit_game_defaults(self) -> None:
		settings = self._collect_game_settings(title="Offline game defaults")
		if settings is not None:
			self._announce("Offline game defaults saved.")

	def _read_engine_settings(self, _event: wx.CommandEvent | None = None) -> None:
		try:
			snapshot = self._engine_settings_from_controls()
		except ValueError:
			self._announce("Engine settings could not be read. Check the option values.")
			return
		self._announce(
			self._engine_presenter.settings_summary(
				snapshot.options,
				self.engine_service.capabilities(),
				snapshot.exploration_budgets,
			)
			+ " "
			+ describe_announcement_policy(snapshot.announcements),
			kind=FeedbackKind.USER_QUERY,
		)

	def _clear_downloaded_cache(self) -> None:
		if self._platform_for_cache is None:
			return
		dialog = wx.MessageDialog(
			self,
			"Clear cached Lichess discovery and broadcast data? Choose Yes to clear API cache only, "
			"or No to cancel. Saved PGN files, preferences, and fair-play protections are preserved.",
			"Clear downloaded cache",
			wx.YES_NO | wx.ICON_QUESTION,
		)
		try:
			if dialog.ShowModal() != wx.ID_YES:
				return
		finally:
			dialog.Destroy()
		sync_service = self._platform_for_cache.sync_service

		def complete(removed: int | None, error: Exception | None) -> None:
			if error is not None:
				self._announce(f"The cached Lichess data could not be cleared: {error}")
				return
			self._announce(f"Cleared {removed} cached Lichess entries.")

		# The clear is one redb transaction, so it runs as a runtime task on the
		# owned database context; the inline call is the no-runtime fallback.
		if sync_service.submit_clear_downloaded_data(complete) is None:
			complete(sync_service.clear_downloaded_data(include_game_library=False), None)

	def _refresh_engine_controls_from_store(self) -> None:
		if not hasattr(self, "engine_results"):
			return
		snapshot = self.engine_settings.current()
		self._engine_announcements.update_policy(snapshot.announcements)
		self._update_engine_analysis_controls()

	def _build_online_controls(self, parent: wx.Window, layout: wx.BoxSizer) -> None:
		account_section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Lichess account")
		account_box = account_section.GetStaticBox()
		self._online_account_box = account_box
		self.account_controls = LichessAccountControls(account_box, self.connect_account, self.disconnect_account)
		self.online_status = self.account_controls.status
		account_section.Add(self.online_status, 0, wx.ALL | wx.EXPAND, 5)
		connection_buttons = self.account_controls.buttons
		self.connect_account_button = self.account_controls.connect_button
		self.disconnect_lichess_button = self.account_controls.disconnect_button
		if self._platform is not None:
			self.disconnect_lichess_button.Hide()
		account_section.Add(connection_buttons, 0, wx.ALL, 5)
		layout.Add(account_section, 0, wx.ALL | wx.EXPAND, 8)

		games_section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Your Lichess games")
		games_box = games_section.GetStaticBox()
		self._online_games_box = games_box
		self.online_game_status = wx.StaticText(games_box, label="No Lichess game is open.")
		self.online_game_status.SetName("Current Lichess game status")
		games_section.Add(self.online_game_status, 0, wx.ALL | wx.EXPAND, 5)
		result_actions = wx.BoxSizer(wx.HORIZONTAL)
		self.review_finished_game_button = wx.Button(games_box, label="Review & Analyze")
		self.review_finished_game_button.SetName("Review the completed Lichess game")
		self.review_finished_game_button.Bind(wx.EVT_BUTTON, lambda _event: self._review_completed_online_game())
		self.save_finished_game_button = wx.Button(games_box, label="Save PGN…")
		self.save_finished_game_button.SetName("Save the completed Lichess game as PGN")
		self.save_finished_game_button.Bind(wx.EVT_BUTTON, lambda _event: self._save_completed_online_game())
		self.play_another_game_button = wx.Button(games_box, label="Return to Play Online")
		self.play_another_game_button.SetName("Return to the online lobby after a completed game")
		self.play_another_game_button.Bind(wx.EVT_BUTTON, lambda _event: self._return_to_online_lobby_after_game())
		self.open_game_page_button = wx.Button(games_box, label="Open on Lichess")
		self.open_game_page_button.SetName(
			"Open the finished game on Lichess for a rematch or the official page"
		)
		self.open_game_page_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_finished_game_page())
		self.follow_opponent_button = wx.Button(games_box, label="Follow opponent")
		self.follow_opponent_button.SetName("Follow the opponent from the completed Lichess game")
		self.follow_opponent_button.Bind(wx.EVT_BUTTON, lambda _event: self._follow_completed_opponent())
		self.challenge_again_button = wx.Button(games_box, label="Challenge opponent again")
		self.challenge_again_button.SetName(
			"Open the direct challenge form for the opponent from the completed game"
		)
		self.challenge_again_button.Bind(wx.EVT_BUTTON, lambda _event: self._challenge_completed_opponent())
		self.play_again_button = wx.Button(games_box, label="Find another opponent with these settings")
		self.play_again_button.SetName(
			"Start another public game search with the settings this game was matched with"
		)
		self.play_again_button.Bind(wx.EVT_BUTTON, lambda _event: self._play_again_same_settings())
		self.retry_final_sync_button = wx.Button(games_box, label="Retry game connection or sync")
		self.retry_final_sync_button.SetName("Reconnect to synchronize the finished online game")
		self.retry_final_sync_button.Bind(wx.EVT_BUTTON, lambda _event: self._retry_final_game_sync())
		result_actions.Add(self.review_finished_game_button, 0, wx.RIGHT, 5)
		result_actions.Add(self.save_finished_game_button, 0, wx.RIGHT, 5)
		result_actions.Add(self.play_again_button, 0, wx.RIGHT, 5)
		result_actions.Add(self.challenge_again_button, 0, wx.RIGHT, 5)
		result_actions.Add(self.follow_opponent_button, 0, wx.RIGHT, 5)
		result_actions.Add(self.open_game_page_button, 0, wx.RIGHT, 5)
		result_actions.Add(self.play_another_game_button, 0)
		games_section.Add(result_actions, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		games_section.Add(self.retry_final_sync_button, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		self.review_finished_game_button.Hide()
		self.save_finished_game_button.Hide()
		self.open_game_page_button.Hide()
		self.follow_opponent_button.Hide()
		self.challenge_again_button.Hide()
		self.play_again_button.Hide()
		self.play_another_game_button.Hide()
		self.retry_final_sync_button.Hide()
		self.online_clock = wx.StaticText(games_box, label="Clock: unavailable")
		self.online_clock.SetName("Online game clock")
		games_section.Add(self.online_clock, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		self.refresh_lichess_button = wx.Button(games_box, label="Refresh games and challenges")
		self.refresh_lichess_button.SetName("Refresh my Lichess games and challenges")
		self.refresh_lichess_button.Bind(wx.EVT_BUTTON, lambda _event: self._refresh_lichess_lists())
		games_section.Add(self.refresh_lichess_button, 0, wx.ALL, 5)
		self.online_lists_status = wx.StaticText(games_box, label="Games and challenges have not been refreshed yet.")
		self.online_lists_status.SetName("Lichess games and challenge refresh status")
		games_section.Add(self.online_lists_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 5)
		self.ongoing_games_label = wx.StaticText(games_box, label="Ongoing games")
		games_section.Add(self.ongoing_games_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
		self.ongoing_filter = wx.Choice(games_box, choices=[
			"All ongoing games", "My turn", "Correspondence", "Correspondence, my turn",
		])
		self.ongoing_filter.SetName("Filter ongoing games by turn or correspondence")
		self.ongoing_filter.SetSelection(0)
		self.ongoing_filter.Bind(wx.EVT_CHOICE, self._on_ongoing_filter_changed)
		games_section.Add(self.ongoing_filter, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		self.ongoing_games = wx.ListBox(games_box, name="Ongoing Lichess games", size=(-1, 70))
		name_field(self.ongoing_games, "Ongoing Lichess games", store=self._named_accessibles)
		self.ongoing_games.Bind(wx.EVT_LISTBOX, self._on_ongoing_game_selected)
		self.ongoing_games.Bind(wx.EVT_LISTBOX_DCLICK, lambda _event: self._resume_selected_game())
		self.ongoing_games.Bind(wx.EVT_KEY_DOWN, self._on_ongoing_game_key)
		games_section.Add(self.ongoing_games, 0, wx.ALL | wx.EXPAND, 5)
		self.resume_game_button = wx.Button(games_box, label="Open selected game")
		self.resume_game_button.SetName("Open selected ongoing Lichess game")
		self.resume_game_button.Bind(wx.EVT_BUTTON, lambda _event: self._resume_selected_game())
		games_section.Add(self.resume_game_button, 0, wx.ALL, 5)
		action_row = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Read clock", "Read online game clocks", self._read_online_clock),
			("Offer draw", "Offer or accept an online draw", self._offer_draw),
			("Accept draw", "Accept opponent draw offer", self._accept_draw),
			("Decline draw", "Decline opponent draw offer", self._decline_draw),
			("Resign…", "Resign from online game with confirmation", self._resign_online_game),
		):
			button = wx.Button(games_box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=handler: action())
			action_row.Add(button, 0, wx.RIGHT, 5)
			if label == "Offer draw":
				self.offer_draw_button = button
			elif label == "Read clock":
				self.read_online_clock_button = button
			elif label == "Accept draw":
				self.accept_draw_button = button
			elif label == "Decline draw":
				self.decline_draw_button = button
			elif label == "Resign…":
				self.resign_online_button = button
		games_section.Add(action_row, 0, wx.ALL, 5)
		extra_action_row = wx.BoxSizer(wx.HORIZONTAL)
		self.request_takeback_button = wx.Button(games_box, label="Request takeback")
		self.request_takeback_button.SetName("Propose a takeback in the online game")
		self.request_takeback_button.Bind(wx.EVT_BUTTON, lambda _event: self._request_takeback())
		self.accept_takeback_button = wx.Button(games_box, label="Accept takeback")
		self.accept_takeback_button.SetName("Accept the opponent takeback offer")
		self.accept_takeback_button.Bind(wx.EVT_BUTTON, lambda _event: self._accept_takeback())
		self.decline_takeback_button = wx.Button(games_box, label="Decline takeback")
		self.decline_takeback_button.SetName("Decline the opponent takeback offer")
		self.decline_takeback_button.Bind(wx.EVT_BUTTON, lambda _event: self._decline_takeback())
		self.claim_victory_button = wx.Button(games_box, label="Claim victory")
		self.claim_victory_button.SetName("Claim victory because the opponent left")
		self.claim_victory_button.Bind(wx.EVT_BUTTON, lambda _event: self._claim_victory())
		self.claim_draw_button = wx.Button(games_box, label="Claim draw")
		self.claim_draw_button.SetName("Claim a draw because the opponent left")
		self.claim_draw_button.Bind(wx.EVT_BUTTON, lambda _event: self._claim_draw())
		for button in (
			self.request_takeback_button, self.accept_takeback_button, self.decline_takeback_button,
			self.claim_victory_button, self.claim_draw_button,
		):
			button.Hide()
			extra_action_row.Add(button, 0, wx.RIGHT, 5)
		games_section.Add(extra_action_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		preset_row = wx.FlexGridSizer(rows=0, cols=2, vgap=4, hgap=8)
		preset_label = wx.StaticText(games_box, label="Quick pairing")
		self.seek_preset = wx.Choice(
			games_box,
			choices=tuple(
				["Custom game"] + [format_preset_announcement(preset) for preset in PRESETS]
			),
		)
		name_field(self.seek_preset, "Quick pairing preset", store=self._named_accessibles)
		self.seek_preset.SetSelection(0)
		self.seek_preset.Bind(wx.EVT_CHOICE, self._on_seek_preset_changed)
		preset_row.Add(preset_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 3)
		preset_row.Add(self.seek_preset, 0, wx.RIGHT, 5)
		mode_label = wx.StaticText(games_box, label="Game type")
		self.seek_mode = wx.Choice(games_box, choices=["Real-time", "Correspondence"])
		name_field(self.seek_mode, "Real-time or correspondence game", store=self._named_accessibles)
		self.seek_mode.SetSelection(0)
		self.seek_mode.Bind(wx.EVT_CHOICE, self._on_seek_mode_changed)
		preset_row.Add(mode_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 3)
		preset_row.Add(self.seek_mode, 0, wx.RIGHT, 5)
		days_label = wx.StaticText(games_box, label="Days per move")
		self._seek_days_label = days_label
		self.seek_days = wx.SpinCtrl(games_box, min=1, max=14, initial=3)
		name_field(self.seek_days, "Correspondence days per move", store=self._named_accessibles)
		preset_row.Add(days_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 3)
		preset_row.Add(self.seek_days, 0, wx.RIGHT, 5)
		games_section.Add(preset_row, 0, wx.ALL | wx.EXPAND, 5)
		seek_row = wx.FlexGridSizer(rows=0, cols=2, vgap=4, hgap=8)
		seek_minutes_label = wx.StaticText(games_box, label="Seek minutes")
		self._seek_minutes_label = seek_minutes_label
		self.seek_minutes = wx.SpinCtrl(games_box, min=1, max=180, initial=10)
		name_field(self.seek_minutes, "Public seek clock minutes", store=self._named_accessibles)
		self.seek_minutes.Bind(wx.EVT_SPINCTRL, self._on_seek_clock_changed)
		self.seek_minutes.Bind(wx.EVT_TEXT, self._on_seek_clock_changed)
		seek_increment_label = wx.StaticText(games_box, label="Increment")
		self._seek_increment_label = seek_increment_label
		self.seek_increment = wx.SpinCtrl(games_box, min=0, max=180, initial=0)
		name_field(self.seek_increment, "Public seek clock increment seconds", store=self._named_accessibles)
		self.seek_increment.Bind(wx.EVT_SPINCTRL, self._on_seek_clock_changed)
		self.seek_increment.Bind(wx.EVT_TEXT, self._on_seek_clock_changed)
		self.seek_rated = wx.CheckBox(games_box, label="Rated seek")
		name_field(self.seek_rated, "Rated public seek", store=self._named_accessibles)
		seek_color_label = wx.StaticText(games_box, label="Color")
		self.seek_color = wx.Choice(games_box, choices=["Random color", "White", "Black"])
		name_field(self.seek_color, "Public seek color", store=self._named_accessibles)
		self.seek_color.SetSelection(0)
		seek_min_rating_label = wx.StaticText(games_box, label="Min rating")
		self.seek_rating_min = wx.SpinCtrl(games_box, min=0, max=4000, initial=0)
		name_field(
			self.seek_rating_min, "Minimum opponent rating", store=self._named_accessibles,
		)
		self.seek_rating_min.Bind(wx.EVT_SPINCTRL, self._on_seek_rating_range_changed)
		self.seek_rating_min.Bind(wx.EVT_TEXT, self._on_seek_rating_range_changed)
		seek_max_rating_label = wx.StaticText(games_box, label="Max rating")
		self.seek_rating_max = wx.SpinCtrl(games_box, min=0, max=4000, initial=0)
		name_field(
			self.seek_rating_max, "Maximum opponent rating", store=self._named_accessibles,
		)
		self.seek_rating_max.Bind(wx.EVT_SPINCTRL, self._on_seek_rating_range_changed)
		self.seek_rating_max.Bind(wx.EVT_TEXT, self._on_seek_rating_range_changed)
		self._seek_configuration_controls = []
		self._seek_configuration_controls.extend((
			preset_label, self.seek_preset, mode_label, self.seek_mode, days_label, self.seek_days,
		))
		for label_control, control in ((seek_minutes_label, self.seek_minutes), (seek_increment_label, self.seek_increment),
			(seek_color_label, self.seek_color), (seek_min_rating_label, self.seek_rating_min),
			(seek_max_rating_label, self.seek_rating_max)):
			self._seek_configuration_controls.append(label_control)
			self._seek_configuration_controls.append(control)
			seek_row.Add(label_control, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 3)
			seek_row.Add(control, 0, wx.RIGHT, 5)
		games_section.Add(seek_row, 0, wx.ALL | wx.EXPAND, 5)
		games_section.Add(self.seek_rated, 0, wx.ALL, 5)
		self._seek_configuration_controls.append(self.seek_rated)
		self.seek_status = wx.StaticText(games_box, label="")
		self.seek_status.SetName("Public search status and submitted settings")
		games_section.Add(self.seek_status, 0, wx.ALL | wx.EXPAND, 5)
		self.find_public_game_button = wx.Button(games_box, label="Find Public Game…")
		self.find_public_game_button.SetName("Configure a public standard Lichess search")
		self.find_public_game_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_seek_configuration())
		self.seek_button = wx.Button(games_box, label="Start search")
		self.seek_button.SetName("Start public standard Lichess seek")
		self.seek_button.Bind(wx.EVT_BUTTON, lambda _event: self._start_public_seek())
		self.cancel_seek_configuration_button = wx.Button(games_box, label="Cancel")
		self.cancel_seek_configuration_button.SetName("Cancel public game search configuration")
		self.cancel_seek_configuration_button.Bind(
			wx.EVT_BUTTON, lambda _event: self._cancel_seek_configuration(),
		)
		self.cancel_seek_button = wx.Button(games_box, label="Cancel search")
		self.cancel_seek_button.SetName("Cancel pending public seek")
		self.cancel_seek_button.Bind(wx.EVT_BUTTON, lambda _event: self._cancel_public_seek())
		self.open_lobby_button = wx.Button(games_box, label="Open Lichess lobby")
		self.open_lobby_button.SetName(
			"Open the official Lichess lobby in the browser for bullet, blitz and lobby offers"
		)
		self.open_lobby_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_lichess_lobby())
		self._seek_configuration_controls.extend((self.open_lobby_button,))
		seek_actions = wx.BoxSizer(wx.HORIZONTAL)
		seek_actions.Add(self.open_lobby_button, 0, wx.RIGHT, 5)
		seek_actions.Add(self.find_public_game_button, 0, wx.RIGHT, 5)
		seek_actions.Add(self.seek_button, 0, wx.RIGHT, 5)
		seek_actions.Add(self.cancel_seek_configuration_button, 0, wx.RIGHT, 5)
		seek_actions.Add(self.cancel_seek_button, 0)
		games_section.Add(seek_actions, 0, wx.ALL, 5)
		self.seek_button.Hide()
		self.cancel_seek_configuration_button.Hide()
		self.cancel_seek_button.Hide()
		self.seek_status.Hide()
		for control in self._seek_configuration_controls:
			control.Hide()
		layout.Add(games_section, 0, wx.ALL | wx.EXPAND, 8)

		challenges_section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Lichess challenges")
		challenges_box = challenges_section.GetStaticBox()
		self._challenge_box = challenges_box
		self.challenge_status = wx.StaticText(challenges_box, label="Challenges have not been checked yet.")
		challenges_section.Add(self.challenge_status, 0, wx.ALL | wx.EXPAND, 5)
		filter_row = wx.FlexGridSizer(rows=0, cols=2, vgap=4, hgap=8)
		self.challenge_filter_opponent = wx.TextCtrl(challenges_box, size=(110, -1))
		self.challenge_filter_opponent.SetName("Filter challenges by opponent")
		self.challenge_filter_min_rating = wx.SpinCtrl(challenges_box, min=0, max=4000, initial=0)
		self.challenge_filter_min_rating.SetName("Minimum challenge opponent rating; zero disables filter")
		self.challenge_filter_max_rating = wx.SpinCtrl(challenges_box, min=0, max=4000, initial=0)
		self.challenge_filter_max_rating.SetName("Maximum challenge opponent rating; zero disables filter")
		self.challenge_filter_format = wx.Choice(
			challenges_box, choices=["All formats", "Blitz", "Rapid", "Classical", "Correspondence", "Unlimited"],
		)
		self.challenge_filter_format.SetName("Filter challenges by time format")
		self.challenge_filter_format.SetSelection(0)
		self.challenge_filter_rated = wx.Choice(challenges_box, choices=["All games", "Rated", "Casual"])
		self.challenge_filter_rated.SetName("Filter challenges by rated or casual")
		self.challenge_filter_rated.SetSelection(0)
		self._challenge_filter_controls = []
		for label, control in (("Opponent", self.challenge_filter_opponent), ("Min rating", self.challenge_filter_min_rating),
			("Max rating", self.challenge_filter_max_rating), ("Format", self.challenge_filter_format),
			("Type", self.challenge_filter_rated)):
			label_control = wx.StaticText(challenges_box, label=label)
			self._challenge_filter_controls.extend((label_control, control))
			filter_row.Add(label_control, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 3)
			filter_row.Add(control, 0, wx.RIGHT, 5)
		challenges_section.Add(filter_row, 0, wx.ALL | wx.EXPAND, 5)
		for control in (self.challenge_filter_opponent, self.challenge_filter_min_rating,
			self.challenge_filter_max_rating, self.challenge_filter_format, self.challenge_filter_rated):
			control.Bind(wx.EVT_TEXT if isinstance(control, wx.TextCtrl) else wx.EVT_CHOICE if isinstance(control, wx.Choice) else wx.EVT_SPINCTRL,
				self._on_challenge_filter_changed)
		challenges_section.Add(wx.StaticText(challenges_box, label="Pending challenges"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
		self.challenge_list = wx.ListBox(challenges_box, name="Pending Lichess challenges", size=(-1, 80))
		name_field(self.challenge_list, "Pending Lichess challenges", store=self._named_accessibles)
		self.challenge_list.Bind(wx.EVT_LISTBOX, self._on_challenge_selected)
		challenges_section.Add(self.challenge_list, 0, wx.ALL | wx.EXPAND, 5)
		challenge_actions = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler, attribute in (
			(
				"Accept challenge", "Accept selected incoming challenge",
				self._accept_challenge, "accept_challenge_button",
			),
			(
				"Decline challenge", "Decline selected incoming challenge",
				self._decline_challenge, "decline_challenge_button",
			),
			(
				"Cancel challenge", "Cancel selected outgoing challenge",
				self._cancel_challenge, "cancel_challenge_button",
			),
		):
			button = wx.Button(challenges_box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=handler: action())
			challenge_actions.Add(button, 0, wx.RIGHT, 5)
			setattr(self, attribute, button)
		challenges_section.Add(challenge_actions, 0, wx.ALL, 5)
		self.create_challenge_button = wx.Button(challenges_box, label="Create Challenge…")
		self.create_challenge_button.SetName("Open direct challenge configuration")
		self.create_challenge_button.Bind(wx.EVT_BUTTON, lambda _event: self._toggle_challenge_creation())
		challenges_section.Add(self.create_challenge_button, 0, wx.ALL, 5)
		self._challenge_form = ChallengeCreationForm(
			challenges_box,
			self._create_challenge,
			on_create_link=self._create_challenge_link,
			on_play_computer=self._play_lichess_computer,
		)
		self._challenge_form_controls = self._challenge_form.controls
		self.challenge_username = self._challenge_form.username
		self.challenge_minutes = self._challenge_form.minutes
		self.challenge_increment = self._challenge_form.increment
		self.challenge_rated = self._challenge_form.rated
		self.challenge_color = self._challenge_form.color
		self.challenge_mode = self._challenge_form.mode
		self.challenge_days = self._challenge_form.days
		self.challenge_ai_level = self._challenge_form.ai_level
		self.send_challenge_button = self._challenge_form.send_button
		self.create_challenge_link_button = self._challenge_form.create_link_button
		self.play_computer_button = self._challenge_form.play_computer_button
		challenges_section.Add(self._challenge_form.sizer, 0, wx.EXPAND)

		layout.Add(challenges_section, 0, wx.ALL | wx.EXPAND, 8)

		self._update_seek_controls()
		self._update_challenge_controls()

	def _subscribe_platform(self) -> None:
		platform = self._platform
		if platform is None:
			return
		self._platform_unsubscribers.extend((
			platform.account_service.subscribe(self._on_platform_account_changed),
			platform.account_service.subscribe_events(
				lambda event: wx.CallAfter(self._handle_platform_account_event, event)
			),
			platform.active_games.subscribe(self._on_platform_active_games_changed),
			platform.challenges.subscribe(self._on_platform_challenges_changed),
		))
		self._apply_platform_account_state(platform.account_service.state(), announce=False)
		self._sync_online_from_repositories(refresh_if_stale=False)

	def _on_platform_account_changed(self, state) -> None:
		if not self._online_closed:
			wx.CallAfter(self._apply_platform_account_state, state, True)

	def _on_platform_active_games_changed(self, snapshot) -> None:
		if not self._online_closed:
			wx.CallAfter(self._apply_active_games_snapshot, snapshot)

	def _on_platform_challenges_changed(self, snapshot) -> None:
		if not self._online_closed:
			wx.CallAfter(self._apply_challenges_snapshot, snapshot)

	def _sync_online_from_repositories(self, *, refresh_if_stale: bool) -> None:
		platform = self._platform
		if platform is None or self._online_closed:
			return
		self._apply_active_games_snapshot(platform.active_games.snapshot())
		self._apply_challenges_snapshot(platform.challenges.snapshot())
		if refresh_if_stale and platform.account_service.state().is_verified:
			platform.active_games.refresh(force=False, reconcile_policy=True)
			platform.challenges.refresh(force=False)

	def _apply_platform_account_state(self, state, announce: bool = True) -> None:
		if self._online_closed or self._platform is None:
			return
		prev_id = self._online_account.id if self._online_account is not None else None
		# A temporary verification refresh for the same account must not discard a
		# server-confirmed matchmaking result while the automatic game handoff runs.
		if state.account_id != prev_id:
			if self._challenge_creation_ticket is not None:
				self._operations.fail(self._challenge_creation_ticket)
			self._challenge_creation_ticket = None
			self._challenge_creation_pending = False
			self._cancel_public_seek(announce=False)
			self._matched_seek_game_id = None
			self._seek_match_pending = False
			self._stop_seek_match_timer()
			# Matchmaking settings belong to the account that created them.
			self._last_seek_config = None
			self._game_seek_config = None
			self._game_seek_game_id = None
			self._reset_claim_state()
			self._correspondence_turn_baseline = None
		if prev_id is not None and prev_id != state.account_id:
			self._render_ongoing_games(())
			self._render_challenge_lists(ChallengeLists((), ()), fresh=False)
			# Emptying the list must not become the next account's baseline.
			self._correspondence_turn_baseline = None
		client = self._platform.account_service.authenticated_client()
		if state.is_verified and state.account_id and state.username and client is not None:
			self._online_account = LichessAccount(state.account_id, state.username)
			self._online_api = client
			self._challenges = LichessChallenges(
				client,
				cache=self._lichess_data_cache,
				account_id=state.account_id,
				gateway=self._platform.gateway,
			)
			self._games = LichessGames(
				client,
				gateway=self._platform.gateway,
				account_id=state.account_id,
			)
			self._history = LichessGameHistory(client)
			self._account_status_notice = None
			if prev_id != state.account_id and announce:
				self._announce(f"Connected to Lichess as {state.username}.")
		else:
			if not state.has_usable_identity:
				self._online_account = None
				self._online_api = None
				self._challenges = None
				self._games = None
				self._history = None
				if self._game_stream is not None:
					service, self._game_stream = self._game_stream, None
					_close_game_stream(service, thread_name="ChessBeaconPlatformGameClose")
				self._game_session = None
				self._current_game_id = None
			self._account_status_notice = state.message
		self._update_account_controls()
		self._update_seek_controls()
		self._update_challenge_controls()

	def _render_ongoing_games(self, games: tuple[OngoingGame, ...]) -> None:
		self._all_ongoing_games = tuple(games)
		announce_turns = getattr(self, "_announce_correspondence_turns", None)
		if announce_turns is not None:
			announce_turns(self._all_ongoing_games)
		visible = self._filtered_ongoing_games(self._all_ongoing_games)
		selection = self.ongoing_games.GetSelection()
		selected_id = self._ongoing_games[selection].game_id if 0 <= selection < len(self._ongoing_games) else None
		labels = [
			format_ongoing_game_label(OngoingGameSummary(
				game.game_id, game.opponent, game.color, game.variant, game.rated, game.is_my_turn,
				game.opponent_rating, game.speed, game.board_compatible,
				game.move_number, game.seconds_left, game.days_per_turn,
			))
			for game in visible
		]
		ids = [game.game_id for game in visible]
		if labels != list(self.ongoing_games.GetStrings()) or ids != [game.game_id for game in self._ongoing_games]:
			self.ongoing_games.Set(labels)
		if selected_id not in ids:
			selected_id = self._matched_seek_game_id
		if selected_id in ids:
			target = ids.index(selected_id)
			if self.ongoing_games.GetSelection() != target:
				self.ongoing_games.SetSelection(target)
		elif self.ongoing_games.GetSelection() != wx.NOT_FOUND:
			# A filter or refresh removed the selection; never leave a stale index.
			self.ongoing_games.SetSelection(wx.NOT_FOUND)
		self._ongoing_games = list(visible)
		self._on_ongoing_game_selected(None)
		self._update_online_activity_surfaces()

	def _filtered_ongoing_games(self, games: tuple[OngoingGame, ...]) -> tuple[OngoingGame, ...]:
		choice = getattr(self, "ongoing_filter", None)
		index = choice.GetSelection() if choice is not None else 0
		if index == 1:
			return tuple(game for game in games if game.is_my_turn)
		if index == 2:
			return tuple(game for game in games if game.days_per_turn is not None or game.speed == "correspondence")
		if index == 3:
			return tuple(
				game for game in games
				if game.is_my_turn and (game.days_per_turn is not None or game.speed == "correspondence")
			)
		return games

	def _on_ongoing_filter_changed(self, _event: wx.CommandEvent) -> None:
		"""Re-render the ongoing list for the chosen filter and say what remains."""
		games = getattr(self, "_all_ongoing_games", tuple(self._ongoing_games))
		if not games:
			return
		visible = self._filtered_ongoing_games(games)
		self._render_ongoing_games(games)
		label = self.ongoing_filter.GetStringSelection()
		if self.ongoing_filter.GetSelection() == 0:
			self._announce(f"Showing all {len(games)} ongoing games.")
		elif visible:
			self._announce(f"Showing {len(visible)} of {len(games)} ongoing games. {label}.")
		else:
			self._announce(
				f"No games match {label}. {len(games)} ongoing games in total."
			)

	def _announce_correspondence_turns(self, games: tuple[OngoingGame, ...]) -> None:
		"""Announce a correspondence game that has newly become the user's turn."""
		current = {
			game.game_id: game.is_my_turn
			for game in games
			if game.days_per_turn is not None or game.speed == "correspondence"
		}
		previous, self._correspondence_turn_baseline = self._correspondence_turn_baseline, current
		if previous is None:
			return
		for game_id in correspondence_turns_started(previous, current):
			if game_id == self._current_game_id:
				continue
			if not self._notification_allowed(NotificationKind.CORRESPONDENCE_TURN):
				continue
			game = next((item for item in games if item.game_id == game_id), None)
			if game is not None:
				self._announce(f"Your turn in the correspondence game against {game.opponent}.")

	def _apply_active_games_snapshot(self, snapshot) -> None:
		if self._online_closed or self._platform is None:
			return
		if snapshot.account_identity != self._platform.account_service.state().account_id:
			return
		if not snapshot.has_value:
			if snapshot.last_error:
				self.online_lists_status.SetLabel(f"Could not refresh games: {snapshot.last_error}")
			return
		games = snapshot.items
		self._render_ongoing_games(games)
		had_guarded_ids = bool(self._guarded_game_ids)
		removed_ids = (
			set(self._guarded_game_ids) - {game.game_id for game in games}
			if snapshot.freshness == "fresh" and not snapshot.last_error else set()
		)
		if self._current_game_id in removed_ids and self._game_session is not None:
			self._game_session.mark_finalizing()
			self.online_game_status.SetLabel("Game has left the active-games list. Synchronizing its final position…")
			self._update_online_game_controls()
			self._recover_final_game_from_export(self._current_game_id)
		self._guarded_game_ids = set(self.controller.active_competitive_game_ids)
		if not games and had_guarded_ids and not self._guarded_game_ids:
			if self._game_stream is not None:
				service, self._game_stream = self._game_stream, None
				_close_game_stream(service, thread_name="ChessBeaconStaleGameClose")
			self._game_session = None
			self._current_game_id = None
			self._announce("Lichess reports no active game. Offline engine analysis is available again.")
		challenges_snap = self._platform.challenges.snapshot()
		c_in = len(challenges_snap.items.incoming) if challenges_snap.has_value else 0
		c_out = len(challenges_snap.items.outgoing) if challenges_snap.has_value else 0
		filter_choice = getattr(self, "ongoing_filter", None)
		filter_label = (
			filter_choice.GetStringSelection()
			if filter_choice is not None and filter_choice.GetSelection() > 0 else None
		)
		game_count = format_ongoing_game_count(len(self._ongoing_games), len(games), filter_label)
		if snapshot.last_error:
			self.online_lists_status.SetLabel(
				f"Showing previous ongoing games: {game_count}. Refresh failed: {snapshot.last_error}"
			)
		elif snapshot.refresh_in_progress:
			self.online_lists_status.SetLabel(
				f"Showing {game_count}. Refreshing in the background…"
			)
		else:
			self.online_lists_status.SetLabel(
				f"Synced: {game_count}, {c_in + c_out} challenges."
			)

	def _apply_challenges_snapshot(self, snapshot) -> None:
		if self._online_closed or self._platform is None:
			return
		if snapshot.account_identity != self._platform.account_service.state().account_id:
			return
		fresh = snapshot.has_value and snapshot.freshness == "fresh" and not snapshot.last_error
		lists = snapshot.items if snapshot.has_value else ChallengeLists((), ())
		self._render_challenge_lists(lists, fresh=fresh)
		if snapshot.last_error and hasattr(self, "challenge_status"):
			self.challenge_status.SetLabel(f"Challenge refresh failed. {snapshot.last_error}")
		self._update_online_activity_surfaces()

	def _render_challenge_lists(self, lists: ChallengeLists, *, fresh: bool) -> None:
		self._displayed_challenges = lists
		criteria = self._current_challenge_filter()
		selected = self._selected_challenge_id_quiet()
		incoming, outgoing = (
			tuple(challenge for challenge in group if challenge.status == "created" and criteria.matches(challenge))
			for group in (lists.incoming, lists.outgoing)
		)
		self._incoming_challenge_ids = {challenge.id for challenge in incoming} if fresh else set()
		self._outgoing_challenge_ids = {challenge.id for challenge in outgoing} if fresh else set()
		self._eligible_challenge_ids = {item.id for item in incoming if item.variant == "standard"} if fresh else set()
		rows = [
			(challenge.id, format_challenge_row(challenge, direction))
			for direction, group in (("Incoming", incoming), ("Outgoing", outgoing))
			for challenge in group
		]
		ids = [identifier for identifier, _ in rows]
		labels = [label for _, label in rows]
		if labels != list(self.challenge_list.GetStrings()) or ids != self._challenge_ids:
			self.challenge_list.Set(labels)
			self._challenge_ids = ids
			if selected in ids:
				self.challenge_list.SetSelection(ids.index(selected))
			elif self.challenge_list.GetSelection() != wx.NOT_FOUND:
				# A filter or refresh removed the selected row; never act on a stale index.
				self.challenge_list.SetSelection(wx.NOT_FOUND)
		if hasattr(self, "challenge_status"):
			suffix = " Refresh to act on these challenges." if not fresh else ""
			available = sum(
				1 for group in (lists.incoming, lists.outgoing)
				for challenge in group if challenge.status == "created"
			)
			shown = len(incoming) + len(outgoing)
			if not criteria.is_empty and shown == 0 and available:
				self.challenge_status.SetLabel(
					f"No challenges match your filters. {available} challenges are available. "
					f"Clear the filters to show all.{suffix}"
				)
			elif not criteria.is_empty and shown < available:
				self.challenge_status.SetLabel(
					f"{shown} of {available} challenges match your filters. "
					f"{len(incoming)} incoming and {len(outgoing)} outgoing shown.{suffix}"
				)
			else:
				self.challenge_status.SetLabel(
					f"{len(incoming)} incoming and {len(outgoing)} outgoing shown.{suffix}"
				)
		self._update_challenge_controls()
		self._update_online_activity_surfaces()

	def _handle_platform_account_event(self, event: AccountEvent) -> None:
		if self._online_closed:
			return
		if event.kind is AccountEventKind.CHALLENGE:
			if self._notification_allowed(NotificationKind.INCOMING_CHALLENGE):
				self._announce("You received a Lichess challenge.")
		elif event.kind in {AccountEventKind.CHALLENGE_CANCELED, AccountEventKind.CHALLENGE_DECLINED}:
			if self._notification_allowed(NotificationKind.CHALLENGE_DECLINED):
				self._announce("A Lichess challenge was canceled or declined.")
		elif event.kind is AccountEventKind.GAME_START:
			game = event.payload.get("game", {})
			if (
				isinstance(game, dict) and game.get("source") == "lobby"
				and self._seek_match_pending
				and event.entity_id not in self._seek_known_games
			):
				seek_worker_pending = self._seek_cancel is not None
				self._matched_seek_game_id = event.entity_id
				self._seek_match_pending = False
				self._stop_seek_match_timer()
				self._cancel_public_seek(announce=False)
				self._render_ongoing_games(getattr(self, "_all_ongoing_games", tuple(self._ongoing_games)))
				game_data = event.payload.get("game", {})
				opponent_data = game_data.get("opponent", {}) if isinstance(game_data, dict) else {}
				opponent = opponent_data.get("username", "opponent") if isinstance(opponent_data, dict) else "opponent"
				self._start_online_game(
					event.entity_id,
					announce=f"Game found. Connecting to your game with {opponent}.",
					origin=GameOrigin.MATCHMAKING,
					seek_config=getattr(self, "_last_seek_config", None),
				)
				if not seek_worker_pending:
					self._matched_seek_game_id = None
				self._refresh_lichess_lists(force_challenges=False)
		elif event.kind is AccountEventKind.GAME_FINISH:
			if event.entity_id == self._current_game_id and self._game_session is not None:
				self._game_session.mark_finalizing()
				self._update_online_game_controls()
				self._recover_final_game_from_export(event.entity_id)
			self._announce("A Lichess game has finished; synchronizing its final position.")

	def _connect_lichess(self) -> None:
		if self._online_closed:
			return
		if self._platform is not None:
			self._platform.account_service.sign_in(
				on_failure=lambda msg: wx.CallAfter(self._online_connection_failed, msg),
			)
			return
		if self._account_events is not None:
			self._refresh_lichess_lists()
			return
		self._account_status_notice = None
		self.controller.policy_service.mark_account_activity_unknown()
		self._schedule_active_game_marker_persist()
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
		self._history = LichessGameHistory(api)
		self._account_events = AccountEventService(
			api,
			on_publish=self._note_account_activity,
			on_state_change=self._note_account_stream_state,
		)
		self._account_events.start()
		self._account_status_notice = None
		self.online_status.SetLabel(f"Connected as {account.username}")
		self._update_account_controls()
		self._announce(f"Connected to Lichess as {account.username}.")
		self._refresh_lichess_lists()

	def _online_connection_failed(self, message: str) -> None:
		if self._online_closed:
			return
		self._logout_pending = False
		self._account_status_notice = f"Connection failed: {message}"
		self._update_account_controls()
		self._announce(f"Could not connect to Lichess. {message}")

	def refresh_account_lists(self) -> None:
		"""Refresh the visible Lichess lists after an explicit user request."""
		self._refresh_lichess_lists(force_challenges=True)

	def _refresh_lichess_lists(self, *, force_challenges: bool = True) -> None:
		if self._platform is not None:
			if not self._platform.account_service.state().is_verified:
				self._announce("Sign in to Lichess from Lichess Account before refreshing challenges and games.")
				return
			self._platform.active_games.refresh(force=True, reconcile_policy=True)
			self._platform.challenges.refresh(force=force_challenges)
			return
		challenges, games = self._challenges, self._games
		if challenges is None or games is None:
			self._announce("Connect to Lichess before refreshing challenges and games.")
			return
		refresh_lease = self._account_list_refresh_coordinator.request_with_token(
			force_challenges=force_challenges
		)
		if refresh_lease is None:
			self.online_lists_status.SetLabel("An update is queued after the current Lichess refresh.")
			return
		self.controller.policy_service.mark_account_activity_unknown()
		self._schedule_active_game_marker_persist()
		self.online_lists_status.SetLabel("Refreshing challenges and checking ongoing games…")

		activity_token = self._account_refresh_fence.begin()

		def refresh() -> None:
			try:
				challenge_lists = challenges.list_challenges(force_refresh=force_challenges)
				ongoing_games = games.list_ongoing(limit=50)
			except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
				wx.CallAfter(
					self._complete_account_list_refresh,
					refresh_lease,
					activity_token,
					None,
					None,
					str(error),
				)
				return
			except Exception as error:  # noqa: BLE001 - release the refresh lease after any worker failure
				log.error("Unexpected error refreshing Lichess account lists: %s", type(error).__name__)
				wx.CallAfter(
					self._complete_account_list_refresh,
					refresh_lease,
					activity_token,
					None,
					None,
					"Unexpected refresh failure. Try again.",
				)
				return
			wx.CallAfter(
				self._complete_account_list_refresh,
				refresh_lease,
				activity_token,
				challenge_lists,
				ongoing_games,
				None,
			)

		try:
			started = self._start_online_worker(refresh, "ChessBeaconLichessRefresh")
		except RuntimeError as error:
			self._complete_account_list_refresh(
				refresh_lease,
				activity_token,
				None,
				None,
				str(error),
			)
			return
		if not started:
			self._complete_account_list_refresh(
				refresh_lease,
				activity_token,
				None,
				None,
				"Online requests are busy. Wait for one to finish, then retry.",
			)

	def _complete_account_list_refresh(
		self,
		refresh_lease: AccountListRefreshToken,
		activity_token,
		challenge_lists: ChallengeLists | None,
		games: tuple[OngoingGame, ...] | None,
		error: str | None,
	) -> None:
		if not self._account_list_refresh_coordinator.is_current(refresh_lease):
			return
		if self._online_closed:
			self._account_list_refresh_coordinator.complete(refresh_lease)
			return
		if error is not None:
			if self._account_refresh_fence.accepts(activity_token):
				self._online_list_refresh_failed(error)
			else:
				self.online_lists_status.SetLabel("Refresh superseded by newer account activity; showing the previous lists.")
		elif (
			challenge_lists is not None
			and games is not None
			and not self._online_lists_refreshed(activity_token, challenge_lists, games)
		):
			self.online_lists_status.SetLabel("Refresh superseded by newer account activity; showing the previous lists.")
		follow_up_force = self._account_list_refresh_coordinator.complete(refresh_lease)
		if follow_up_force is not None:
			self._refresh_lichess_lists(force_challenges=follow_up_force)

	def _note_account_activity(self, event: AccountEvent) -> None:
		if event.kind in {AccountEventKind.GAME_START, AccountEventKind.GAME_FINISH}:
			self._account_refresh_fence.note_activity()
		if event.kind is AccountEventKind.GAME_START:
			self.controller.policy_service.register_active_competitive_game(event.entity_id)
			self._schedule_active_game_marker_persist()
		elif event.kind is AccountEventKind.GAME_FINISH:
			self.controller.policy_service.mark_account_activity_unknown()
			self._schedule_active_game_marker_persist()

	def _note_account_stream_state(self, state: AccountConnectionState) -> None:
		if state is not AccountConnectionState.CONNECTED:
			self._legacy_lists_fresh = False
		apply_account_stream_state(
			state,
			refresh_fence=self._account_refresh_fence,
			policy_service=self.controller.policy_service,
		)
		if state in {
			AccountConnectionState.CONNECTING,
			AccountConnectionState.RECONNECTING,
			AccountConnectionState.FAILED,
			AccountConnectionState.CLOSED,
		} and not (
			state is AccountConnectionState.CLOSED
			and (self._online_closed or self._active_game_marker_is_current())
		):
			self._schedule_active_game_marker_persist()

	def _online_list_refresh_failed(self, message: str) -> None:
		if not self._online_closed:
			self._legacy_lists_fresh = False
			self.controller.policy_service.mark_account_activity_unknown()
			self._persist_active_game_marker()
			last_updated = (
				self._last_account_list_update.astimezone().strftime("%H:%M")
				if self._last_account_list_update is not None
				else "no successful refresh yet"
			)
			self.online_lists_status.SetLabel(
				f"Could not refresh games and challenges: {message}. Showing the previous lists. "
				f"Last successful check: {last_updated}. Try Refresh games and challenges again."
			)
			self._announce(f"Could not refresh Lichess games. {message}")

	def _online_lists_refreshed(
		self,
		refresh_token,
		challenge_lists: ChallengeLists,
		games: tuple[OngoingGame, ...],
	) -> bool:
		if self._online_closed or not self._account_refresh_fence.accepts(refresh_token):
			return False
		self._last_account_list_update = datetime.now().astimezone()
		self._legacy_lists_fresh = True
		last_updated = self._last_account_list_update.strftime("%H:%M")
		filter_choice = getattr(self, "ongoing_filter", None)
		filter_label = (
			filter_choice.GetStringSelection()
			if filter_choice is not None and filter_choice.GetSelection() > 0 else None
		)
		game_count = format_ongoing_game_count(
			len(self._filtered_ongoing_games(games)), len(games), filter_label,
		)
		self.online_lists_status.SetLabel(
			f"Checked at {last_updated}: {game_count} and "
			f"{len(challenge_lists.incoming) + len(challenge_lists.outgoing)} challenges. "
			"Challenge updates may be cached for up to 15 seconds."
		)
		self._render_challenge_lists(challenge_lists, fresh=True)
		self._render_ongoing_games(games)
		had_guarded_ids = bool(self._guarded_game_ids)
		removed_ids = self.controller.reconcile_active_competitive_games(game.game_id for game in games)
		if self._current_game_id in removed_ids and self._game_session is not None:
			self._game_session.mark_finalizing()
			self.online_game_status.SetLabel("Game has left the active-games list. Synchronizing its final position…")
			self._update_online_game_controls()
		self._guarded_game_ids = set(self.controller.active_competitive_game_ids)
		self._persist_active_game_marker()
		if (
			not games
			and had_guarded_ids
			and self._current_game_id is None
			and not self.controller.active_competitive_game_ids
		):
			if self._game_stream is not None:
				service, self._game_stream = self._game_stream, None
				_close_game_stream(service, thread_name="ChessBeaconStaleGameClose")
			self._game_session = None
			self._current_game_id = None
			self.controller.reconcile_active_competitive_games(())
			self._guarded_game_ids.clear()
			self._clear_active_game_marker()
			self._announce("Lichess reports no active game. Offline engine analysis is available again.")
		self._announce(
			f"Found {len(challenge_lists.incoming)} incoming challenges, {len(challenge_lists.outgoing)} outgoing challenges, and {len(games)} ongoing games.",

		)
		return True

	def _create_challenge(self) -> None:
		if self._challenge_creation_pending:
			self._announce("Challenge submission is already in progress.")
			return
		challenges = self._challenges
		account = self._online_account
		username = self.challenge_username.GetValue().strip()
		if challenges is None or account is None:
			self._announce("Connect to Lichess before creating a challenge.")
			return
		blocked = self._challenge_mutation_block_reason()
		if blocked is not None:
			self._announce(blocked)
			return
		if self._online_action_lock.locked():
			self._announce("Wait for the current online operation to finish before creating a challenge.")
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
		platform = getattr(self, "_platform", None)
		account_id = account.id
		account_generation = (
			platform.account_service.state().session_generation if platform is not None else None
		)
		account_cancel = self._online_cancel
		ticket = self._operations.begin(
			OperationKind.CHALLENGE_MUTATION,
			identity=f"direct-challenge:{account_generation if account_generation is not None else 'legacy'}",
		)
		if not self._operations.start(ticket):
			self._operations.fail(ticket)
			self._announce("Challenge submission could not start. Try again.")
			return
		self._challenge_creation_ticket = ticket
		self._challenge_creation_pending = True
		self._update_challenge_controls()

		if self._challenge_form.correspondence:
			days = self.challenge_days.GetValue()

			def send_correspondence() -> None:
				try:
					challenges.create_correspondence(username, days=days, rated=rated, color=color)
				except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
					wx.CallAfter(
						self._challenge_creation_failed, ticket, account, account_generation, str(error),
					)
					return
				wx.CallAfter(
					self._challenge_creation_succeeded, ticket, account, account_generation, username,
				)

			if not self._start_online_worker(send_correspondence, "ChessBeaconCorrespondenceChallenge"):
				self._challenge_creation_failed(ticket, account, account_generation, "No worker was available.")
			return

		def keep_alive() -> None:
			try:
				blocked = self._challenge_mutation_block_reason()
				if blocked is not None:
					raise ValueError(blocked)
				if self._online_closed or self._online_account != account or self._logout_pending:
					raise ValueError("The Lichess account connection changed.")
				if platform is not None:
					current = platform.account_service.state()
					if (
						not current.is_verified
						or current.account_id != account_id
						or current.session_generation != account_generation
					):
						raise ValueError("The Lichess account connection changed.")
				stream = challenges.create(
					username,
					rated=rated,
					initial_seconds=initial_seconds,
					increment_seconds=increment_seconds,
					color=color,
				)
			except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
				wx.CallAfter(self._challenge_creation_failed, ticket, account, account_generation, str(error))
				return
			if account_cancel.is_set() or self._online_closed:
				stream.close()
				wx.CallAfter(
					self._challenge_creation_failed, ticket, account, account_generation,
					"The account connection changed.",
				)
				return
			if platform is not None:
				current = platform.account_service.state()
				if (
					not current.is_verified
					or current.account_id != account_id
					or current.session_generation != account_generation
				):
					stream.close()
					wx.CallAfter(
						self._challenge_creation_failed, ticket, account, account_generation,
						"The Lichess account connection changed.",
					)
					return
			if (
				self._online_account != account or self._logout_pending
				or self._challenge_mutation_block_reason() is not None
			):
				stream.close()
				wx.CallAfter(
					self._challenge_creation_failed, ticket, account, account_generation,
					"The account or activity state changed.",
				)
				return
			wx.CallAfter(self._challenge_creation_succeeded, ticket, account, account_generation, username)
			with self._challenge_streams_lock:
				stream_is_current = not account_cancel.is_set() and self._online_account == account
				if stream_is_current:
					self._challenge_streams.append(stream)
			if not stream_is_current:
				stream.close()
				return
			try:
				for _event in stream.iter_events(account_cancel):
					if account_cancel.is_set():
						return
			finally:
				stream.close()
				with self._challenge_streams_lock:
					if stream in self._challenge_streams:
						self._challenge_streams.remove(stream)

		# Keep-alive streams are long-lived; run on a dedicated daemon thread so they never exhaust _online_worker_slots.
		try:
			threading.Thread(target=keep_alive, name="ChessBeaconChallengeKeepAlive", daemon=True).start()
		except RuntimeError as error:
			self._challenge_creation_failed(ticket, account, account_generation, str(error))

	def _create_challenge_link(self) -> None:
		"""Create a shareable open challenge from the editor's current settings."""
		challenges = self._challenges
		account = self._online_account
		if challenges is None or account is None:
			self._announce("Connect to Lichess before creating a challenge link.")
			return
		blocked = self._challenge_mutation_block_reason()
		if blocked is not None:
			self._announce(blocked)
			return
		if self._online_action_lock.locked():
			self._announce("Wait for the current online operation to finish.")
			return
		rated = self.challenge_rated.GetValue()
		if self._challenge_form.correspondence:
			clock: dict[str, int] = {}
			days = self.challenge_days.GetValue()
		else:
			clock = {
				"initial_seconds": self.challenge_minutes.GetValue() * 60,
				"increment_seconds": self.challenge_increment.GetValue(),
			}
			days = 0

		def run() -> None:
			try:
				if days:
					challenge = challenges.create_open(rated=rated, days=days)
				else:
					challenge = challenges.create_open(rated=rated, **clock)
			except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
				wx.CallAfter(self._announce_online_action, f"Could not create challenge link. {error}")
				return
			wx.CallAfter(self._open_challenge_created, challenge.url)

		if not self._start_online_worker(run, "ChessBeaconOpenChallenge"):
			self._announce("Could not start the challenge link request.")

	def _open_challenge_created(self, url: str) -> None:
		clipboard = wx.TheClipboard
		if clipboard.Open():
			try:
				clipboard.SetData(wx.TextDataObject(url))
			finally:
				clipboard.Close()
		self.challenge_status.SetLabel(f"Open challenge link: {url}")
		self._announce_online_action(f"Challenge link created and copied. {url}")
		self._refresh_challenges_after_action()

	def _play_lichess_computer(self) -> None:
		challenges = self._challenges
		account = self._online_account
		if challenges is None or account is None:
			self._announce("Connect to Lichess before playing the computer.")
			return
		blocked = self._challenge_mutation_block_reason()
		if blocked is not None:
			self._announce(blocked)
			return
		if self._online_action_lock.locked():
			self._announce("Wait for the current online operation to finish.")
			return
		level = self.challenge_ai_level.GetValue()
		color = ["random", "white", "black"][self.challenge_color.GetSelection()]
		if self._challenge_form.correspondence:
			settings: dict[str, int] = {"days": self.challenge_days.GetValue()}
		else:
			settings = {
				"initial_seconds": self.challenge_minutes.GetValue() * 60,
				"increment_seconds": self.challenge_increment.GetValue(),
			}

		def run() -> None:
			try:
				game_id = challenges.create_ai(level=level, color=color, **settings)
			except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
				wx.CallAfter(
					self._announce_online_action, f"Could not start a Lichess computer game. {error}",
				)
				return
			wx.CallAfter(
				self._start_online_game,
				game_id,
				announce="Playing the Lichess computer.",
				origin=GameOrigin.COMPUTER,
			)

		if not self._start_online_worker(run, "ChessBeaconComputerGame"):
			self._announce("Could not start the computer game request.")

	def _challenge_creation_failed(
		self, ticket: OperationTicket, account: LichessAccount, generation: int | None, message: str,
	) -> None:
		if not self._finish_challenge_creation_ticket(ticket, account, generation, success=False):
			return
		self._update_challenge_controls()
		self._announce_online_action(f"Could not create challenge. {message}")

	def _challenge_creation_succeeded(
		self, ticket: OperationTicket, account: LichessAccount, generation: int | None, username: str,
	) -> None:
		if not self._finish_challenge_creation_ticket(ticket, account, generation, success=True):
			return
		self._challenge_creation_open = False
		self._update_challenge_controls()
		self._refresh_challenges_after_action()
		self._announce_online_action(f"Challenge sent to {username}; waiting for a response.")

	def _finish_challenge_creation_ticket(
		self,
		ticket: OperationTicket,
		account: LichessAccount,
		generation: int | None,
		*,
		success: bool,
	) -> bool:
		if (
			self._online_closed or ticket is not self._challenge_creation_ticket
			or not self._operations.is_valid(ticket)
		):
			return False
		current_valid = self._online_account == account and not self._logout_pending
		if self._platform is not None:
			state = self._platform.account_service.state()
			current_valid = current_valid and (
				state.is_verified and state.account_id == account.id
				and state.session_generation == generation
			)
		self._challenge_creation_ticket = None
		self._challenge_creation_pending = False
		if not current_valid:
			self._operations.fail(ticket)
			return False
		if success:
			return self._operations.complete(ticket)
		self._operations.fail(ticket)
		return True

	def _toggle_challenge_creation(self) -> None:
		if self._challenge_creation_pending:
			return
		self._challenge_creation_open = not self._challenge_creation_open
		self._update_challenge_controls()
		if self._challenge_creation_open:
			self._challenge_form.apply_mode_visibility()
			self.challenge_username.SetFocus()

	def _start_public_seek(self) -> None:
		if self._seek_cancel is not None:
			self._announce("A public game search is still active.")
			return
		eligible, unavailable_reason = ChessDialog._public_seek_eligibility(self)
		if not eligible:
			self._announce(unavailable_reason)
			return
		challenges = self._challenges
		account = self._online_account
		platform = self._platform
		account_service = platform.account_service if platform is not None else None
		try:
			config = self._matchmaking_config()
			validate_config(config)
		except ValueError as error:
			self._announce(str(error))
			return
		self._last_seek_config = config
		if config.mode is MatchmakingMode.CORRESPONDENCE:
			self._start_correspondence_seek(config)
			return
		minutes, increment = config.minutes, config.increment
		rating_range = config.rating_range
		color = config.color
		rated = config.rated
		generation = account_service.state().session_generation if account_service is not None else None
		operations = getattr(self, "_operations", None)
		ticket = operations.begin(
			OperationKind.PUBLIC_MATCHMAKING,
			identity=f"account:{account.id if account is not None else 'legacy'}:{generation}",
		) if operations is not None else None
		if ticket is not None and not operations.start(ticket):
			operations.fail(ticket)
			return
		self._seek_ticket = ticket
		self._seek_failure_message = None
		self._stop_seek_match_timer()
		self._seek_match_generation += 1
		self._seek_match_pending = True
		cancel = threading.Event()
		self._seek_cancel = cancel
		self._seek_configuration_open = False
		self._matched_seek_game_id = None
		self._seek_known_games = frozenset(game.game_id for game in getattr(self, "_all_ongoing_games", tuple(self._ongoing_games)))
		self._seek_summary = format_config_summary(config)

		def run_seek() -> None:
			stream = None
			message = "Public search ended. Check Ongoing games for a confirmed match."
			try:
				if cancel.is_set():
					return
				if account_service is not None:
					current = account_service.state()
					if (
						current.account_id != account.id
						or current.session_generation != generation
						or not account_service.event_stream_connected
					):
						return
				stream = challenges.seek(
					minutes=minutes, increment_seconds=increment, rated=rated, color=color, rating_range=rating_range,
				)
				with self._challenge_streams_lock:
					if cancel.is_set():
						return
					self._seek_stream = stream
				for _ in stream.iter_events(cancel):
					pass
			except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
				message = f"Public search failed. {error}"
			finally:
				try:
					if stream is not None:
						stream.close()
				finally:
					with self._challenge_streams_lock:
						if self._seek_stream is stream:
							self._seek_stream = None
					wx.CallAfter(self._finish_public_seek, cancel, message)

		if not self._start_online_worker(run_seek, "ChessBeaconPublicSeek"):
			self._operations.fail(ticket)
			self._seek_ticket = None
			self._seek_cancel = None
			self._seek_match_pending = False
			self._seek_configuration_open = True
			self._update_seek_controls()
			return
		self._update_seek_controls()
		self._update_challenge_controls()
		self._announce("Searching for a public standard game. Use Cancel search to stop.")

	def _start_correspondence_seek(self, config: MatchmakingConfig) -> None:
		"""Create a correspondence seek; Lichess owns it after the response."""
		if getattr(self, "_correspondence_seek_pending", False):
			self._announce("A correspondence seek is already being created.")
			return
		eligible, reason = self._public_seek_eligibility()
		if not eligible:
			self._announce(reason)
			return
		challenges = self._challenges
		platform = self._platform
		account_service = platform.account_service if platform is not None else None
		if challenges is None or account_service is None:
			self._announce("Connect to Lichess before creating a correspondence seek.")
			return
		generation = account_service.state().session_generation
		summary = format_config_summary(config)
		operations = getattr(self, "_operations", None)
		ticket = operations.begin(
			OperationKind.PUBLIC_MATCHMAKING,
			identity=f"account:{account_service.state().account_id}:{generation}",
		) if operations is not None else None
		if ticket is not None and not operations.start(ticket):
			operations.fail(ticket)
			return
		self._seek_ticket = ticket
		self._correspondence_seek_pending = True
		self._seek_summary = summary
		self._seek_configuration_open = False
		self._update_seek_controls()

		def run() -> None:
			error_message: str | None = None
			seek_id: str | None = None
			try:
				current = account_service.state()
				if current.account_id is None or current.session_generation != generation:
					return
				seek_id = challenges.seek_correspondence(
					days=config.days, rated=config.rated, color=config.color,
				)
			except (LichessAPIError, OSError, TimeoutError, ValueError) as error:
				error_message = str(error)
			wx.CallAfter(self._finish_correspondence_seek, seek_id, error_message)

		if not self._start_online_worker(run, "ChessBeaconCorrespondenceSeek"):
			if ticket is not None and operations is not None:
				operations.fail(ticket)
			self._correspondence_seek_pending = False
			self._seek_ticket = None
			self._seek_configuration_open = True
			self._update_seek_controls()
			return
		self._announce(
			f"{summary} Creating a correspondence seek. "
			"It stays active on Lichess until an opponent accepts."
		)

	def _finish_correspondence_seek(self, seek_id: str | None, error: str | None) -> None:
		self._correspondence_seek_pending = False
		operations = getattr(self, "_operations", None)
		ticket, self._seek_ticket = getattr(self, "_seek_ticket", None), None
		if error is not None:
			if ticket is not None and operations is not None:
				operations.fail(ticket)
			self._seek_failure_message = f"Correspondence seek failed. {error}"
			self._announce(self._seek_failure_message)
		else:
			if ticket is not None and operations is not None:
				operations.complete(ticket)
			self._seek_failure_message = None
			self._seek_summary = (
				f"Correspondence seek {seek_id} is active on Lichess. "
				"Cancel it from the Lichess website if needed."
			)
			self._announce(
				"Correspondence seek created. It stays active on Lichess until an opponent accepts. "
				"Manage or cancel it on the Lichess website."
			)
		self._update_seek_controls()

	def _public_seek_eligibility(self) -> tuple[bool, str]:
		account_ready, event_ready, active_game, operation_busy = self._public_seek_availability()
		if not account_ready:
			return False, "Connect to Lichess and verify the account before searching for a public game."
		if active_game:
			return False, "Public matchmaking is unavailable while an account game is active."
		if operation_busy:
			return False, "Wait for the current online operation to finish."
		if not event_ready:
			return False, "Wait for the Lichess event connection before starting a public search."
		if getattr(self, "_seek_cancel", None) is not None:
			return False, "A public game search is still active."
		if getattr(self, "_correspondence_seek_pending", False):
			return False, "A correspondence seek is being created."
		return True, ""

	def _public_seek_availability(self) -> tuple[bool, bool, bool, bool]:
		"""Read the same account, stream, game and operation gates for UI and execution."""
		platform = getattr(self, "_platform", None)
		account_ready = (
			getattr(self, "_online_account", None) is not None
			and getattr(self, "_challenges", None) is not None
			and not getattr(self, "_logout_pending", False)
		)
		if platform is not None:
			account_ready = account_ready and platform.account_service.state().is_verified
			event_ready = platform.account_service.event_stream_connected
		else:
			events = getattr(self, "_account_events", None)
			event_ready = events is not None and events.state is AccountConnectionState.CONNECTED
		controller = getattr(self, "controller", None)
		active_game = (
			getattr(self, "_current_game_id", None) is not None
			or controller is not None and bool(controller.active_competitive_game_ids)
		)
		action_lock = getattr(self, "_online_action_lock", None)
		operation_busy = (
			action_lock is not None and action_lock.locked()
		) or getattr(self, "_challenge_creation_pending", False) or getattr(
			self, "_correspondence_seek_pending", False,
		)
		return account_ready, event_ready, active_game, operation_busy

	def _open_seek_configuration(self) -> None:
		eligible, reason = self._public_seek_eligibility()
		if not eligible:
			self._announce(reason)
			return
		self._update_default_seek_rating_range()
		self._seek_configuration_open = True
		self._seek_failure_message = None
		self._apply_seek_mode_visibility()
		self._update_seek_controls()
		self.seek_minutes.SetFocus()

	def _on_seek_clock_changed(self, event: wx.CommandEvent) -> None:
		self._update_default_seek_rating_range()
		event.Skip()

	def _on_seek_preset_changed(self, event: wx.CommandEvent) -> None:
		"""Fill the custom clock from a lobby preset and say where it can run."""
		index = self.seek_preset.GetSelection()
		if index <= 0:
			event.Skip()
			return
		preset = PRESETS[index - 1]
		self.seek_mode.SetSelection(0)
		self._apply_seek_mode_visibility()
		self.seek_minutes.SetValue(preset.minutes)
		self.seek_increment.SetValue(preset.increment)
		self._update_default_seek_rating_range()
		if preset.support is BoardSeekSupport.LOBBY_ONLY:
			self._announce(
				f"{format_preset_announcement(preset)} This clock needs the Lichess lobby. "
				"Use Open Lichess lobby, or choose a rapid or classical preset."
			)
		else:
			self._announce(format_preset_announcement(preset))
		event.Skip()

	def _on_seek_mode_changed(self, event: wx.CommandEvent) -> None:
		self._apply_seek_mode_visibility()
		event.Skip()

	def _apply_seek_mode_visibility(self) -> None:
		"""Show correspondence days instead of the clock for a correspondence seek."""
		if not hasattr(self, "seek_days"):
			return
		correspondence = self.seek_mode.GetSelection() == 1
		for control in (
			self._seek_minutes_label, self.seek_minutes,
			self._seek_increment_label, self.seek_increment,
		):
			control.Show(not correspondence)
		for control in (self._seek_days_label, self.seek_days):
			control.Show(correspondence)
		self.online_panel.Layout()

	def _open_lichess_lobby(self) -> None:
		webbrowser.open("https://lichess.org/lobby")
		self._announce(
			"Opening the official Lichess lobby. Bullet, blitz and lobby offers are available there; "
			"Quick pairing in ChessBeacon serves rapid and classical clocks."
		)

	def _matchmaking_config(self) -> MatchmakingConfig:
		mode = (
			MatchmakingMode.CORRESPONDENCE
			if self.seek_mode.GetSelection() == 1
			else MatchmakingMode.REAL_TIME
		)
		minimum, maximum = self.seek_rating_min.GetValue(), self.seek_rating_max.GetValue()
		if minimum == 0 and maximum == 0:
			minimum = maximum = 0
		return MatchmakingConfig(
			mode=mode,
			minutes=self.seek_minutes.GetValue(),
			increment=self.seek_increment.GetValue(),
			days=self.seek_days.GetValue(),
			rated=self.seek_rated.GetValue(),
			color=("random", "white", "black")[max(0, self.seek_color.GetSelection())],
			rating_min=minimum,
			rating_max=maximum,
		)

	def _on_seek_rating_range_changed(self, event: wx.CommandEvent) -> None:
		if not self._updating_seek_rating_defaults:
			self._seek_rating_user_modified = True
			self._seek_rating_auto_range = None
		event.Skip()

	def _update_default_seek_rating_range(self) -> None:
		"""Keep generated limits in step with the selected clock until the user edits them."""
		if not hasattr(self, "seek_rating_min") or self._seek_rating_user_modified:
			return
		current = (self.seek_rating_min.GetValue(), self.seek_rating_max.GetValue())
		if current != (0, 0) and current != self._seek_rating_auto_range:
			self._seek_rating_user_modified = True
			return
		platform = getattr(self, "_platform", None)
		if platform is None:
			return
		state = platform.account_service.state()
		rating_range = default_opponent_rating_range(
			state.perf_ratings, self.seek_minutes.GetValue(), self.seek_increment.GetValue(),
		)
		if rating_range is None:
			if self._seek_rating_auto_range is not None:
				self._updating_seek_rating_defaults = True
				try:
					self.seek_rating_min.SetValue(0)
					self.seek_rating_max.SetValue(0)
				finally:
					self._updating_seek_rating_defaults = False
			self._seek_rating_auto_range = None
			return
		self._updating_seek_rating_defaults = True
		try:
			self.seek_rating_min.SetValue(rating_range[0])
			self.seek_rating_max.SetValue(rating_range[1])
		finally:
			self._updating_seek_rating_defaults = False
		self._seek_rating_auto_range = rating_range

	def _cancel_seek_configuration(self) -> None:
		if not self._seek_configuration_open:
			return
		self._seek_configuration_open = False
		self._update_seek_controls()
		if self.find_public_game_button.IsShown() and self.find_public_game_button.IsEnabled():
			self.find_public_game_button.SetFocus()

	def _finish_public_seek(self, cancel: threading.Event, message: str) -> None:
		if self._seek_cancel is not cancel:
			return
		ticket, self._seek_ticket = getattr(self, "_seek_ticket", None), None
		self._seek_cancel = None
		if self._online_closed:
			return
		failed = not cancel.is_set() and message.startswith("Public search failed.")
		if failed:
			self._seek_failure_message = message
			if ticket is not None and getattr(self, "_operations", None) is not None:
				self._operations.fail(ticket)
		elif ticket is not None and getattr(self, "_operations", None) is not None:
			self._operations.complete(ticket)
		self._update_seek_controls()
		self._update_challenge_controls()
		if cancel.is_set():
			if self._matched_seek_game_id is None:
				self._schedule_seek_match_expiry("Public game search canceled.")
			else:
				self._matched_seek_game_id = None
		elif self._matched_seek_game_id is None:
			self._schedule_seek_match_expiry(message)
			self._refresh_lichess_lists(force_challenges=False)
		else:
			self._matched_seek_game_id = None

	def _schedule_seek_match_expiry(self, message: str) -> None:
		"""Allow a queued server game-start event to beat the seek worker's EOF callback."""
		generation = self._seek_match_generation
		self._stop_seek_match_timer()
		self._seek_match_pending = True
		self._seek_match_timer = wx.CallLater(
			1500, self._expire_seek_match_window, generation, message,
		)

	def _expire_seek_match_window(
		self, generation: int, message: str,
	) -> None:
		if generation != self._seek_match_generation:
			return
		self._seek_match_timer = None
		self._seek_match_pending = False
		if self._online_closed or self._matched_seek_game_id is not None:
			return
		self._announce(message)

	def _stop_seek_match_timer(self) -> None:
		timer, self._seek_match_timer = self._seek_match_timer, None
		if timer is not None:
			timer.Stop()

	def _update_seek_controls(self) -> None:
		if not hasattr(self, "seek_button"):
			return
		cancel = self._seek_cancel
		account_ready, event_ready, active_game, busy = self._public_seek_availability()
		if active_game and self._seek_configuration_open:
			self._seek_configuration_open = False
		controls = project_matchmaking_controls(
			account_ready=account_ready,
			event_stream_ready=event_ready,
			active_game=active_game,
			operation_busy=busy,
			configuration_open=self._seek_configuration_open,
			searching=cancel is not None,
			canceling=cancel is not None and cancel.is_set(),
		)
		fallback = self.activity_notebook if active_game else (
			self.refresh_lichess_button
			if cancel is not None
			else self.seek_button
			if self._seek_configuration_open
			else self.find_public_game_button
		)
		for control, visible in (
			(self.cancel_seek_button, controls.cancel_visible),
			(self.seek_status, controls.progress_visible),
			(self.find_public_game_button, controls.configure_visible),
			(self.seek_button, controls.start_visible),
			(self.cancel_seek_configuration_button, controls.cancel_configuration_visible),
		):
			self._set_control_visibility(control, visible, fallback)
		for control in self._seek_configuration_controls:
			self._set_control_visibility(control, controls.configuration_visible, fallback)
		self.seek_button.Enable(controls.start_enabled)
		self.find_public_game_button.Enable(controls.configure_enabled)
		self.cancel_seek_button.Enable(controls.cancel_enabled)
		if cancel is not None:
			self.seek_status.SetLabel(
				("Canceling public game search. " if cancel.is_set() else "")
				+ self._seek_summary
			)
		elif self._seek_failure_message is not None:
			self.seek_status.SetLabel(self._seek_failure_message)
			self.seek_status.Show()
		elif self.seek_status.GetLabel():
			self.seek_status.SetLabel("")
		if controls.configuration_visible:
			# Re-apply the clock/days choice after the bulk visibility pass;
			# otherwise the hidden correspondence field stays in the tab order.
			self._apply_seek_mode_visibility()
		self.online_panel.Layout()

	def _cancel_public_seek(self, *, announce: bool = True) -> None:
		cancel = getattr(self, "_seek_cancel", None)
		if cancel is None or cancel.is_set():
			return
		cancel.set()
		with self._challenge_streams_lock:
			stream = self._seek_stream
		if stream is not None:
			retire(stream.close)
		self._update_seek_controls()
		if announce:
			self._announce("Canceling public game search.")

	def _submit_online_move(self, uci: str) -> bool:
		if not self._online_source_follows_live():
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
		if not isinstance(self._position_source, OnlineGamePositionSource):
			self._announce("The current online game position is unavailable.")
			return False
		return self._run_online_action(
			lambda: self.workspace_session.submit_real_move(uci),
			None,
			operation=OperationKind.MOVE_SUBMISSION,
			operation_identity=f"move:{snapshot.game_id}:{snapshot.revision}:{uci}",
		)

	def _persist_active_game_marker(self) -> bool:
		activity = self.controller.policy_service.account_activity
		game_ids = set(activity.active_game_ids)
		self._guarded_game_ids = game_ids
		marker = encode_protected_account_marker(activity)
		if marker is None:
			return self._clear_active_game_marker(activity)
		try:
			self._active_game_guard.save(marker)
			self._active_game_guard_policy_revision = activity.revision
			self._active_game_guard_saved = protected_marker_revision_is_current(
				self.controller.policy_service.account_activity,
				self._active_game_guard_policy_revision,
			)
			if not self._active_game_guard_saved:
				wx.CallAfter(self._persist_active_game_marker)
			return self._active_game_guard_saved
		except OSError:
			self._active_game_guard_saved = False
			self._announce("Could not save the protected active-game list. Keep ChessBeacon open until it can be reconciled.")
			return False

	def _clear_active_game_marker(self, activity=None) -> bool:
		activity = activity or self.controller.policy_service.account_activity
		marker = encode_protected_account_marker(activity)
		if marker is not None:
			try:
				self._active_game_guard.save(marker)
				self._active_game_guard_policy_revision = activity.revision
				self._active_game_guard_saved = protected_marker_revision_is_current(
					self.controller.policy_service.account_activity,
					self._active_game_guard_policy_revision,
				)
				if not self._active_game_guard_saved:
					wx.CallAfter(self._persist_active_game_marker)
				return self._active_game_guard_saved
			except OSError:
				self._active_game_guard_policy_revision = None
				self._active_game_guard_saved = False
				self._announce("Could not preserve unknown Lichess activity in the protected marker.")
				return False
		try:
			self._active_game_guard.clear()
			self._active_game_guard_policy_revision = activity.revision
			self._active_game_guard_saved = (
				not self._guarded_game_ids
				and protected_marker_revision_is_current(
					self.controller.policy_service.account_activity,
					self._active_game_guard_policy_revision,
				)
			)
			if not self._active_game_guard_saved:
				wx.CallAfter(self._persist_active_game_marker)
			return self._active_game_guard_saved
		except OSError:
			self._active_game_guard_policy_revision = None
			self._active_game_guard_saved = False
			self._announce("Could not clear the protected game marker; Lichess status will be checked again.")
			return False

	def _active_game_marker_is_current(self, activity=None) -> bool:
		activity = activity or self.controller.policy_service.account_activity
		return self._active_game_guard_saved and protected_marker_revision_is_current(
			activity,
			self._active_game_guard_policy_revision,
		)

	def _schedule_active_game_marker_persist(self) -> None:
		self._active_game_guard_saved = False
		wx.CallAfter(self._persist_active_game_marker)

	def _selected_challenge_id(self) -> str | None:
		selection = self.challenge_list.GetSelection()
		if selection == wx.NOT_FOUND or not 0 <= selection < len(self._challenge_ids):
			self._announce("Select a challenge first.")
			return None
		return self._challenge_ids[selection]

	def _accept_challenge(self) -> None:
		challenge_id = self._selected_challenge_id()
		self._run_challenge_mutation(
			challenge_id, direction="incoming", success_message="Challenge accepted. Check Ongoing games.",
			action=lambda client, identifier: client.accept(identifier),
		)

	def _decline_challenge(self) -> None:
		challenge_id = self._selected_challenge_id()
		self._run_challenge_mutation(
			challenge_id, direction="incoming", success_message="Challenge declined.",
			action=lambda client, identifier: client.decline(identifier),
		)

	def _cancel_challenge(self) -> None:
		selection = self.challenge_list.GetSelection()
		if selection == wx.NOT_FOUND or not 0 <= selection < len(self._challenge_ids):
			self._announce("Select an outgoing challenge first.")
			return
		challenge_id = self._challenge_ids[selection]
		self._run_challenge_mutation(
			challenge_id, direction="outgoing", success_message="Challenge canceled.",
			action=lambda client, identifier: client.cancel(identifier),
		)

	def _run_challenge_mutation(
		self,
		challenge_id: str | None,
		*,
		direction: str,
		success_message: str,
		action: Callable[[LichessChallenges, str], object],
	) -> None:
		"""Fence challenge mutations by the selected row and current account session."""
		if challenge_id is None:
			return
		client = self._challenges
		account = self._online_account
		if client is None or account is None:
			self._announce("Connect to Lichess before changing a challenge.")
			return
		blocked = self._challenge_mutation_block_reason()
		if blocked is not None:
			self._announce(blocked)
			return
		if self._platform is not None:
			repository = self._platform.challenges.snapshot()
			repository_fresh = (
				repository.has_value
				and getattr(repository.freshness, "value", repository.freshness) == "fresh"
				and not repository.last_error
			)
		else:
			repository_fresh = self._legacy_lists_fresh
		if not repository_fresh:
			if self._platform is not None:
				self._platform.challenges.refresh(force=True)
			else:
				self._refresh_lichess_lists(force_challenges=True)
			self._announce("Challenge data is stale. Refreshing the challenge list before acting.")
			return
		ids = self._incoming_challenge_ids if direction == "incoming" else self._outgoing_challenge_ids
		if challenge_id not in ids:
			self._announce("Select a current challenge first. Refresh the challenge list before acting.")
			return
		if direction == "incoming" and challenge_id not in self._eligible_challenge_ids:
			self._announce("Select a current incoming Standard challenge.")
			return
		platform = self._platform
		service = platform.account_service if platform is not None else None
		generation = service.state().session_generation if service is not None else None

		def mutate_current_challenge() -> None:
			blocked = self._challenge_mutation_block_reason()
			if blocked is not None:
				raise ValueError(blocked)
			if self._online_closed or self._online_account != account or self._logout_pending:
				raise ValueError("The Lichess connection changed.")
			if service is not None:
				current = service.state()
				if (
					not current.is_verified or current.account_id != account.id
					or current.session_generation != generation
				):
					raise ValueError("The Lichess connection changed.")
			lists = client.list_challenges(force_refresh=True)
			group = lists.incoming if direction == "incoming" else lists.outgoing
			challenge = next(
				(item for item in group if item.id == challenge_id and item.status == "created"),
				None,
			)
			if challenge is None or direction == "incoming" and challenge.variant != "standard":
				raise ValueError("That challenge is no longer available or supported.")
			blocked = self._challenge_mutation_block_reason()
			if blocked is not None:
				raise ValueError(blocked)
			if self._online_closed or self._online_account != account or self._logout_pending:
				raise ValueError("The Lichess connection changed.")
			if service is not None:
				current = service.state()
				if (
					not current.is_verified or current.account_id != account.id
					or current.session_generation != generation
				):
					raise ValueError("The Lichess connection changed.")
			action(client, challenge_id)

		self._run_online_action(
			mutate_current_challenge,
			success_message,
			on_finish=self._refresh_challenges_after_action,
			operation=OperationKind.CHALLENGE_MUTATION,
			operation_identity=f"challenge:{direction}:{challenge_id}",
		)

	def _challenge_mutation_block_reason(self) -> str | None:
		"""Return the shared busy reason checked before and immediately before a mutation."""
		if self._seek_cancel is not None:
			return "Cancel the public search before changing a challenge."
		if self._current_game_id is not None or self.controller.active_competitive_game_ids:
			return "Challenge actions are unavailable while an account game is active."
		return None

	def _on_challenge_selected(self, _event: wx.CommandEvent) -> None:
		self._update_challenge_controls()

	def _on_challenge_filter_changed(self, _event: wx.CommandEvent) -> None:
		if self._platform is not None:
			self._apply_challenges_snapshot(self._platform.challenges.snapshot())
		else:
			self._render_challenge_lists(self._displayed_challenges, fresh=self._legacy_lists_fresh)

	def _current_challenge_filter(self) -> ChallengeFilter:
		if not hasattr(self, "challenge_filter_opponent"):
			return ChallengeFilter()
		formats = (None, "blitz", "rapid", "classical", "correspondence", "unlimited")
		return ChallengeFilter(
			opponent=self.challenge_filter_opponent.GetValue(),
			minimum_rating=self.challenge_filter_min_rating.GetValue() or None,
			maximum_rating=self.challenge_filter_max_rating.GetValue() or None,
			game_format=formats[max(0, self.challenge_filter_format.GetSelection())],
			rated=(None, True, False)[max(0, self.challenge_filter_rated.GetSelection())],
		)

	def _selected_challenge_id_quiet(self) -> str | None:
		selection = self.challenge_list.GetSelection()
		if selection == wx.NOT_FOUND or not 0 <= selection < len(self._challenge_ids):
			return None
		return self._challenge_ids[selection]

	def _update_challenge_controls(self) -> None:
		account_ready = self._online_account is not None and not self._logout_pending
		busy = (
			self._online_action_lock.locked()
			or getattr(self, "_challenge_creation_pending", False)
			or getattr(self, "_seek_cancel", None) is not None
			or getattr(self, "_current_game_id", None) is not None
		)
		challenge_snapshot = self._platform.challenges.snapshot() if self._platform is not None else None
		repository_fresh = (
			challenge_snapshot is not None and challenge_snapshot.has_value
			and challenge_snapshot.freshness == "fresh" and not challenge_snapshot.last_error
			if self._platform is not None else self._legacy_lists_fresh
		)
		controls = project_challenge_controls(
			selected_challenge_id=self._selected_challenge_id_quiet(),
			incoming_challenge_ids=frozenset(self._incoming_challenge_ids),
			outgoing_challenge_ids=frozenset(self._outgoing_challenge_ids),
			busy=busy,
			repository_fresh=repository_fresh,
			connected=(
				account_ready
				and getattr(self, "_current_game_id", None) is None
				and getattr(self, "_seek_cancel", None) is None
			),
		)
		fallback = self.refresh_lichess_button if account_ready else self.connect_account_button
		self._set_control_visibility(self.create_challenge_button, controls.create_visible, fallback)
		self.create_challenge_button.SetLabel(
			"Cancel challenge setup" if self._challenge_creation_open else "Create Challenge…"
		)
		self.create_challenge_button.Enable(controls.create_enabled)
		form_visible = controls.create_visible and self._challenge_creation_open
		changed = False
		for control in self._challenge_form_controls:
			changed = self._set_control_visibility(control, form_visible, self.create_challenge_button) or changed
		self.send_challenge_button.Enable(controls.create_enabled and not self._challenge_creation_pending)
		if changed:
			self.send_challenge_button.GetParent().Layout()
		self.accept_challenge_button.Enable(
			controls.accept_enabled and self._selected_challenge_id_quiet() in getattr(self, "_eligible_challenge_ids", ()),
		)
		self.decline_challenge_button.Enable(controls.decline_enabled)
		self.cancel_challenge_button.Enable(controls.cancel_enabled)
		selected_id = self._selected_challenge_id_quiet()
		fresh = selected_id in self._incoming_challenge_ids or selected_id in self._outgoing_challenge_ids
		for button, visible in (
			(self.accept_challenge_button, controls.accept_visible and fresh),
			(self.decline_challenge_button, controls.decline_visible and fresh),
			(self.cancel_challenge_button, controls.cancel_visible and fresh),
		):
			self._set_control_visibility(button, visible, fallback)

	def _reset_claim_state(self) -> None:
		self._claim_deadline = None
		self._claim_game_id = None
		self._claim_ready_announced = False
		self._last_opponent_gone = False

	def _claim_is_eligible(self, snapshot: OnlineGameSnapshot | None) -> bool:
		"""Whether the documented opponent-gone countdown has elapsed."""
		if snapshot is None or not snapshot.opponent_gone:
			return False
		if snapshot.opponent_gone_claim_seconds in (None, 0):
			return True
		deadline = getattr(self, "_claim_deadline", None)
		return deadline is not None and monotonic() >= deadline

	def _sync_opponent_gone(self, snapshot: OnlineGameSnapshot | None) -> None:
		"""Announce disconnect and claim readiness once per confirmed transition."""
		if snapshot is not None and snapshot.status != "started":
			snapshot = None
		if snapshot is None or not snapshot.opponent_gone:
			if getattr(self, "_last_opponent_gone", False):
				self._last_opponent_gone = False
				self._claim_deadline = None
				self._claim_game_id = None
				self._claim_ready_announced = False
				if self._notification_allowed(NotificationKind.OPPONENT_DISCONNECT):
					self._announce("Your opponent reconnected.")
				self._refresh_claim_surfaces()
			return
		if getattr(self, "_last_opponent_gone", False) and getattr(self, "_claim_game_id", None) == snapshot.game_id:
			if (
				getattr(self, "_claim_deadline", None) is not None
				and not getattr(self, "_claim_ready_announced", False)
				and monotonic() >= self._claim_deadline
			):
				self._claim_ready_announced = True
				if self._notification_allowed(NotificationKind.OPPONENT_DISCONNECT):
					self._announce("You can now claim victory or a draw.")
				self._refresh_claim_surfaces()
			return
		seconds = snapshot.opponent_gone_claim_seconds
		self._last_opponent_gone = True
		self._claim_game_id = snapshot.game_id
		self._claim_ready_announced = False
		self._claim_deadline = monotonic() + seconds if seconds else None
		if self._notification_allowed(NotificationKind.OPPONENT_DISCONNECT):
			if seconds:
				self._announce(
					f"Your opponent disconnected. You can claim victory in {seconds} seconds.",
				)
			else:
				self._announce(
					"Your opponent disconnected. You can claim victory or a draw now.",
				)

	def _refresh_claim_surfaces(self) -> None:
		self._update_online_game_controls()
		self._update_online_activity_surfaces()

	def _update_online_game_controls(self) -> None:
		snapshot = self._game_session.snapshot if self._game_session is not None else None
		actions_allowed = (
			self._game_session is not None
			and self._game_session.state is OnlineSessionState.PLAYING
		)
		controls = project_online_game_controls(
			snapshot,
			connected=self._online_account is not None,
			busy=self._online_action_lock.locked(),
			actions_allowed=actions_allowed,
			claim_eligible=self._claim_is_eligible(snapshot),
		)
		changed = False
		reading = self._game_session.clock.current_reading() if self._game_session is not None else None
		clock_visible = reading is not None
		changed = self._set_control_visibility(
			self.online_clock, clock_visible, self.online_game_status
		) or changed
		changed = self._set_control_visibility(
			self.read_online_clock_button, clock_visible, self.online_game_status
		) or changed
		for button, visible, enabled in (
			(self.offer_draw_button, controls.offer_draw_visible, controls.offer_draw_enabled),
			(self.accept_draw_button, controls.accept_draw_visible, controls.accept_draw_enabled),
			(self.decline_draw_button, controls.decline_draw_visible, controls.decline_draw_enabled),
			(self.resign_online_button, controls.resign_visible, controls.resign_enabled),
			(self.request_takeback_button, controls.takeback_request_visible, controls.takeback_request_enabled),
			(self.accept_takeback_button, controls.takeback_accept_visible, controls.takeback_accept_enabled),
			(self.decline_takeback_button, controls.takeback_decline_visible, controls.takeback_decline_enabled),
			(self.claim_victory_button, controls.claim_victory_visible, controls.claim_victory_enabled),
			(self.claim_draw_button, controls.claim_draw_visible, controls.claim_draw_enabled),
		):
			changed = self._set_control_visibility(button, visible, self.ongoing_games) or changed
			button.Enable(enabled)
		if changed:
			self.offer_draw_button.GetParent().Layout()

	def _update_online_action_controls(self) -> None:
		if self._online_closed:
			return
		self._update_online_game_controls()
		self._update_challenge_controls()
		self._update_seek_controls()
		self._update_online_activity_surfaces()

	def _update_online_activity_surfaces(self) -> None:
		"""Render section boundaries from one snapshot of existing online authorities."""
		if not hasattr(self, "_online_games_box"):
			return
		account_event_service = (
			self._platform.account_service.account_events if self._platform is not None
			else self._account_events
		)
		connection = account_event_service.state if account_event_service is not None else None
		if self._online_account is None:
			account_state = AccountActivityState.CONNECTING if self._online_connect_lock.locked() else AccountActivityState.SIGNED_OUT
		elif self._logout_pending:
			account_state = AccountActivityState.SYNCHRONIZING
		elif connection is AccountConnectionState.RECONNECTING:
			account_state = AccountActivityState.RECONNECTING
		elif connection is AccountConnectionState.FAILED:
			account_state = AccountActivityState.FAILED
		elif connection is AccountConnectionState.CONNECTED:
			account_state = AccountActivityState.READY
		else:
			account_state = AccountActivityState.SYNCHRONIZING
		source = self._position_source
		online_source = isinstance(source, OnlineGamePositionSource)
		session = self._game_session
		snapshot = session.snapshot if session is not None else None
		if self._current_game_id is not None:
			if session is not None and session.state is OnlineSessionState.FINALIZING:
				game_state = GameLifecycle.FINALIZING
			elif not online_source or session is None or snapshot is None:
				game_state = GameLifecycle.CONNECTING
			elif snapshot.status != "started":
				game_state = GameLifecycle.COMPLETED
			else:
				game_state = GameLifecycle.ACTIVE
		elif online_source and snapshot is not None and snapshot.status != "started":
			game_state = GameLifecycle.COMPLETED
		else:
			game_state = GameLifecycle.NONE
		if self._seek_cancel is None:
			matchmaking = (
				MatchmakingState.MATCH_FOUND if self._matched_seek_game_id is not None
				else MatchmakingState.FAILED if self._seek_failure_message is not None
				else MatchmakingState.CONFIGURING if self._seek_configuration_open else MatchmakingState.IDLE
			)
		elif self._seek_cancel.is_set():
			matchmaking = (
				MatchmakingState.MATCH_FOUND if self._matched_seek_game_id is not None
				else MatchmakingState.CANCELING
			)
		else:
			matchmaking = MatchmakingState.SEARCHING
		active_snapshot = self._platform.active_games.snapshot() if self._platform is not None else None
		challenge_snapshot = self._platform.challenges.snapshot() if self._platform is not None else None
		active_games_fresh = (
			active_snapshot is not None and active_snapshot.has_value
			and active_snapshot.freshness == "fresh" and not active_snapshot.last_error
			if self._platform is not None else self._legacy_lists_fresh
		)
		pending = session.pending_move if session is not None else None
		turn = snapshot.turn if snapshot is not None else None
		selected_index = self.ongoing_games.GetSelection()
		selected_game_id = (
			self._ongoing_games[selected_index].game_id
			if 0 <= selected_index < len(self._ongoing_games) else None
		)
		completed = snapshot if game_state is GameLifecycle.COMPLETED else None
		review_available = completed is not None and bool(completed.moves)
		opponent_is_human = (
			completed is not None and not completed.opponent_is_ai and bool(completed.opponent)
		)
		follow_opponent_available = (
			opponent_is_human and self._opponent_is_not_followed(completed)
		)
		find_another_available = (
			completed is not None
			and self._game_seek_config is not None
			and self._game_seek_game_id == completed.game_id
		)
		created_challenges = sum(
			1
			for group in (self._displayed_challenges.incoming, self._displayed_challenges.outgoing)
			for challenge in group
			if challenge.status == "created"
		)
		activity = project_online_activity(OnlineActivitySnapshot(
			account=account_state,
			authenticated=self._online_account is not None and not self._logout_pending,
			current_activity=(
				OnlineSurface.PLAY_ONLINE if self._activity is Activity.ONLINE
				else OnlineSurface.REVIEW_ANALYZE if self._activity is Activity.REVIEW_ANALYZE
				else OnlineSurface.OTHER
			),
			game=game_state,
			selected_game_id=selected_game_id,
			current_game_id=(
				snapshot.game_id if game_state is GameLifecycle.COMPLETED and snapshot is not None
				else self._current_game_id
			),
			position_source_id=(
				source.source_identity.source_id if online_source else None
			),
			game_connection=(session.state if session is not None and game_state is not GameLifecycle.NONE else None),
			matchmaking=matchmaking,
			has_position_source=online_source,
			historical_position=(online_source and not source.history_state.following_live),
			interaction_mode=self.controller.interaction_mode,
			player_color=snapshot.player_color if snapshot is not None else None,
			turn=turn,
			pending_move=pending.state if pending is not None else None,
			pending_action="online_game_action" if self._online_action_lock.locked() else None,
			draw_offer_by=snapshot.draw_offered_by if snapshot is not None else None,
			challenge_repository_fresh=(
				challenge_snapshot is not None and challenge_snapshot.has_value
				and challenge_snapshot.freshness == "fresh" and not challenge_snapshot.last_error
				if self._platform is not None else self._legacy_lists_fresh
			),
			active_games_fresh=active_games_fresh,
			policy_allows_move=(
				online_source and Capability.MOVE_SUBMISSION in source.capabilities
				and source.move_writable
			),
			policy_allows_analysis=(
				online_source and Capability.ENGINE_RECOMMENDATIONS in source.capabilities
			),
			game_result=(
				f"{format_online_result(snapshot.status, snapshot.winner)} "
				f"You played {snapshot.player_color} against {snapshot.opponent}."
				if snapshot is not None and snapshot.status != "started" else None
			),
			can_export_completed_game=self._platform is not None,
			final_sync_pending=self._operations.is_active(OperationKind.FINAL_GAME_SYNC),
			completed_export_pending=self._operations.is_active(OperationKind.COMPLETED_GAME_EXPORT),
			game_origin=self._game_origin,
			review_available=review_available,
			rematch_available=opponent_is_human,
			find_another_available=find_another_available,
			follow_opponent_available=follow_opponent_available,
			open_game_page_available=completed is not None,
			opponent_gone=bool(snapshot is not None and snapshot.status == "started" and snapshot.opponent_gone),
			claim_eligible=self._claim_is_eligible(snapshot),
		))
		self._online_activity_view.render(
			activity,
			has_games=bool(self._all_ongoing_games),
			has_challenges=created_challenges > 0,
			challenge_filter_active=not self._current_challenge_filter().is_empty,
		)
		if (
			game_state in {GameLifecycle.CONNECTING, GameLifecycle.FINALIZING, GameLifecycle.COMPLETED}
			or session is not None and session.state in {OnlineSessionState.RECONNECTING, OnlineSessionState.ERROR}
		):
			self.online_game_status.SetLabel(activity.status)
		elif (
			session is not None and snapshot is not None
			and session.state is OnlineSessionState.PLAYING
		):
			target_status = activity.status
			if target_status == "Online game active.":
				target_status = f"Connected to Lichess game {snapshot.game_id} against {snapshot.opponent}."
			if self.online_game_status.GetLabel() != target_status:
				self.online_game_status.SetLabel(target_status)

	def _retry_final_game_sync(self) -> None:
		game_id = self._current_game_id
		session = self._game_session
		if game_id is None or session is None or self._online_api is None:
			self._announce("There is no finalizing online game to synchronize.")
			return
		if session.state not in {OnlineSessionState.FINALIZING, OnlineSessionState.ERROR}:
			self._announce("Final game synchronization is not currently waiting for retry.")
			return
		previous, self._game_stream = self._game_stream, None
		if previous is not None:
			_close_game_stream(
				previous,
				thread_name="ChessBeaconFinalGameRetryClose",
				preserve_session=True,
			)
		try:
			stream = _create_game_stream(self._platform, self._online_api, session, game_id)
			self._game_stream = stream
			stream.start()
		except (OSError, RuntimeError, ValueError) as error:
			self._game_stream = None
			self.online_game_status.SetLabel(f"Final game synchronization could not restart. {error}")
			self._announce("Final game synchronization could not restart. Try again shortly.")
			self._update_online_action_controls()
			return
		self.online_game_status.SetLabel("Reconnecting to synchronize the final game position and result…")
		self._update_online_action_controls()
		self._recover_final_game_from_export(game_id)
		self._announce("Retrying final game synchronization.")

	def _recover_final_game_from_export(self, game_id: str) -> None:
		"""Recover a missing terminal stream event from Lichess's completed PGN export."""
		platform = self._platform
		session = self._game_session
		stream = self._game_stream
		if (
			platform is None or session is None or stream is None
			or game_id != self._current_game_id or session.snapshot is None
			or session.snapshot.game_id != game_id
			or session.state not in {
				OnlineSessionState.FINALIZING,
				OnlineSessionState.ERROR,
				OnlineSessionState.RECONNECTING,
			}
		):
			return
		account = platform.account_service.state()
		account_id = account.account_id
		if (
			not account.is_verified or not account_id or self._online_account is None
			or account_id.casefold() != self._online_account.id.casefold()
		):
			return
		key = (game_id, id(session), account.session_generation)
		if key in self._final_game_recovery_keys:
			return
		self._final_game_recovery_keys.add(key)
		ticket = self._operations.begin(
			OperationKind.FINAL_GAME_SYNC,
			identity=f"{game_id}:{id(session)}:{account.session_generation}",
		)
		if not self._operations.start(ticket):
			self._operations.fail(ticket)
			self._final_game_recovery_keys.discard(key)
			return
		self._update_online_activity_surfaces()
		current = session.snapshot
		exports = platform.game_exports

		def worker() -> None:
			try:
				pgn = exports.fetch_pgn(
					game_id,
					account_id=account_id,
					force_refresh=True,
				)
				event = terminal_event_from_pgn(game_id, current, pgn)
			except (LichessAPIError, OSError, ValueError) as error:
				wx.CallAfter(
					self._complete_final_game_recovery,
					ticket, key, game_id, session, stream, account_id,
					account.session_generation, None, str(error),
				)
			except Exception:
				log.exception("Unexpected failure recovering a completed online game")
				wx.CallAfter(
					self._complete_final_game_recovery,
					ticket, key, game_id, session, stream, account_id,
					account.session_generation, None, "Unexpected recovery error.",
				)
			else:
				wx.CallAfter(
					self._complete_final_game_recovery,
					ticket, key, game_id, session, stream, account_id,
					account.session_generation, event, None,
				)

		if not self._start_online_worker(worker, "ChessBeaconFinalGameRecovery"):
			self._operations.fail(ticket)
			self._final_game_recovery_keys.discard(key)
			self._update_online_activity_surfaces()

	def _complete_final_game_recovery(
		self,
		ticket: OperationTicket,
		key: tuple[str, int, int],
		game_id: str,
		session: OnlineGameSession,
		stream: OnlineGameStreamService | AsyncOnlineGameStreamService,
		account_id: str,
		account_generation: int,
		event: dict[str, str | None] | None,
		error_message: str | None,
	) -> None:
		self._final_game_recovery_keys.discard(key)
		if self._online_closed or self._platform is None or not self._operations.is_valid(ticket):
			return
		account = self._platform.account_service.state()
		if (
			self._current_game_id != game_id or self._game_session is not session
			or self._game_stream is not stream or account.account_id != account_id
			or account.session_generation != account_generation
		):
			self._operations.fail(ticket)
			self._update_online_activity_surfaces()
			return
		if error_message is not None:
			self._operations.fail(ticket)
			self.online_game_status.SetLabel(
				f"Final game export recovery did not complete. {error_message} Retry synchronization when ready."
			)
			self._update_online_action_controls()
			return
		if event is None:
			self._operations.fail(ticket)
			self.online_game_status.SetLabel(
				"The game export did not extend the confirmed stream history. The last confirmed position is preserved."
			)
			self._update_online_action_controls()
			return
		try:
			snapshot = apply_recovered_terminal_event(session, game_id, event)
		except ValueError as error:
			self._operations.fail(ticket)
			self.online_game_status.SetLabel(
				f"The game export could not be applied. {error} The last confirmed position is preserved."
			)
			self._update_online_action_controls()
			return
		if not stream.publish_recovered_snapshot(snapshot):
			self._operations.fail(ticket)
			self.online_game_status.SetLabel(
				"The final result was recovered, but the workspace could not receive it. Retry synchronization."
			)
			self._update_online_action_controls()
			return
		self._operations.complete(ticket)
		self.online_game_status.SetLabel("Final game history recovered from Lichess.")
		self._update_online_action_controls()

	def _review_completed_online_game(self) -> None:
		snapshot = self._last_online_snapshot
		if (
			not isinstance(self._position_source, OnlineGamePositionSource)
			or snapshot is None
			or snapshot.status == "started"
		):
			self._announce("The completed online game is no longer available in this workspace.")
			return
		self.show_activity(Activity.REVIEW_ANALYZE)
		self._announce(
			"Review & Analyze opened for the completed Lichess game. Analysis remains unavailable while your account has an active competitive game."
			if self._position_source.policy_context is GameContext.ACTIVE_COMPETITIVE_GAME
			else "Review & Analyze opened for the completed Lichess game."
		)

	def _save_completed_online_game(self) -> None:
		snapshot = self._last_online_snapshot
		platform = self._platform
		if snapshot is None or snapshot.status == "started" or platform is None:
			self._announce("There is no completed Lichess game available to save.")
			return
		if self._operations.is_active(OperationKind.COMPLETED_GAME_EXPORT):
			self._announce("A completed-game PGN export is already in progress.")
			return
		account_state = platform.account_service.state()
		account_id = self._online_account.id if self._online_account is not None else None
		account_generation = account_state.session_generation
		dialog = wx.FileDialog(
			self,
			message="Save completed Lichess game",
			wildcard="Portable Game Notation (*.pgn)|*.pgn",
			style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
		)
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			path = dialog.GetPath()
		finally:
			dialog.Destroy()
		current_account = platform.account_service.state()
		current_snapshot = self._last_online_snapshot
		current_account_id = self._online_account.id if self._online_account is not None else None
		if (
			current_snapshot is None or current_snapshot.game_id != snapshot.game_id
			or current_snapshot.status == "started"
			or current_account.session_generation != account_generation
			or (current_account.account_id or "").casefold() != (account_state.account_id or "").casefold()
			or (current_account_id or "").casefold() != (account_id or "").casefold()
		):
			self._announce("The completed game or Lichess account changed before the PGN export started.")
			return
		exports = platform.game_exports
		ticket = self._operations.begin(
			OperationKind.COMPLETED_GAME_EXPORT,
			identity=f"{snapshot.game_id}:{account_state.account_id}:{account_generation}:{path}",
		)
		if not self._operations.start(ticket):
			self._operations.fail(ticket)
			return
		self._update_online_activity_surfaces()
		if self._start_pgn_save_task(
			exports, snapshot.game_id, path, account_id, ticket, account_generation=account_generation,
		):
			return

		def worker() -> None:
			try:
				pgn = exports.fetch_pgn(
					snapshot.game_id,
					account_id=account_id,
					force_refresh=True,
				)
				write_pgn_atomically(path, pgn)
			except (LichessAPIError, OSError, ValueError) as error:
				wx.CallAfter(
					self._complete_finished_pgn_export,
					ticket, path, snapshot.game_id, account_id, account_generation, str(error),
				)
			except Exception:
				log.exception("Unexpected failure saving the completed Lichess game")
				wx.CallAfter(
					self._complete_finished_pgn_export,
					ticket, path, snapshot.game_id, account_id, account_generation, "Could not save the PGN.",
				)
			else:
				wx.CallAfter(
					self._complete_finished_pgn_export,
					ticket, path, snapshot.game_id, account_id, account_generation, None,
				)

		try:
			started = self._start_online_worker(worker, "ChessBeaconSaveCompletedGame")
		except RuntimeError as error:
			self._operations.fail(ticket)
			self._announce(f"Could not start PGN export. {error}")
			self._update_online_activity_surfaces()
			return
		if not started:
			self._operations.fail(ticket)
			self._update_online_activity_surfaces()

	def _complete_finished_pgn_export(
		self,
		ticket: OperationTicket,
		path: str,
		game_id: str,
		account_id: str | None,
		account_generation: int | None,
		error_message: str | None,
	) -> None:
		if self._online_closed or not self._operations.is_valid(ticket):
			return
		platform = self._platform
		account = platform.account_service.state() if platform is not None else None
		current = self._last_online_snapshot
		current_account_id = self._online_account.id if self._online_account is not None else None
		if (
			account is None or current is None or current.game_id != game_id
			or account.session_generation != account_generation
			or (account.account_id or "").casefold() != (account_id or "").casefold()
			or (current_account_id or "").casefold() != (account_id or "").casefold()
		):
			self._operations.fail(ticket)
			self._update_online_activity_surfaces()
			return
		if error_message is not None:
			self._operations.fail(ticket)
			self._announce_online_action(f"Could not save the PGN. {error_message}")
		else:
			self._operations.complete(ticket)
			self._announce_online_action(f"PGN saved to {path}.")
		self._update_online_activity_surfaces()

	def _open_finished_game_page(self) -> None:
		"""The Board API has no rematch; open the official game page instead."""
		game_id = self._current_game_id
		if game_id is None and self._game_session is not None and self._game_session.snapshot is not None:
			game_id = self._game_session.snapshot.game_id
		if game_id is None:
			self._announce("There is no finished online game to open.")
			return
		webbrowser.open(f"https://lichess.org/{game_id}")
		self._announce(
			"Opening the finished game on Lichess. Use Challenge opponent again to start a new game here."
		)

	def _play_again_same_settings(self) -> None:
		"""Repeat matchmaking only when this game's own seek is confirmed."""
		snapshot = self._completed_opponent_snapshot()
		config = self._game_seek_config
		if (
			config is None
			or snapshot is None
			or self._game_seek_game_id != snapshot.game_id
		):
			self._announce(
				"This game was not created by a public search, so there are no confirmed matchmaking "
				"settings to repeat. Use Find Public Game or Challenge opponent again."
			)
			return
		self._return_to_online_lobby_after_game(announce=False)
		self.seek_mode.SetSelection(1 if config.mode is MatchmakingMode.CORRESPONDENCE else 0)
		self.seek_days.SetValue(config.days)
		self.seek_minutes.SetValue(config.minutes)
		self.seek_increment.SetValue(config.increment)
		self.seek_rated.SetValue(config.rated)
		self.seek_color.SetSelection({"random": 0, "white": 1, "black": 2}[config.color])
		self.seek_rating_min.SetValue(config.rating_min)
		self.seek_rating_max.SetValue(config.rating_max)
		self._seek_rating_user_modified = True
		self._seek_configuration_open = True
		self._apply_seek_mode_visibility()
		self._update_seek_controls()
		self._announce("Starting another public game search with the settings this game was matched with.")
		self._start_public_seek()

	def _completed_opponent_snapshot(self) -> OnlineGameSnapshot | None:
		snapshot = self._game_session.snapshot if self._game_session is not None else None
		if snapshot is None or snapshot.status == "started":
			return None
		return snapshot

	@staticmethod
	def _opponent_handle(snapshot: OnlineGameSnapshot) -> str:
		"""The username Lichess APIs accept, preferring the stable account id."""
		return snapshot.opponent_id or snapshot.opponent

	def _opponent_is_not_followed(self, snapshot: OnlineGameSnapshot | None) -> bool:
		"""Only offer Follow when relationship data confirms it is meaningful."""
		platform = getattr(self, "_platform", None)
		social = getattr(platform, "social", None) if platform is not None else None
		if snapshot is None or social is None:
			return False
		identity = snapshot.opponent_id or snapshot.opponent
		if not identity or snapshot.opponent_is_ai:
			return False
		data = social.snapshot()
		if not data.has_value:
			return False
		names = {player.id.casefold() for player in data.players}
		names.update(player.username.casefold() for player in data.players)
		return identity.casefold() not in names

	def _challenge_completed_opponent(self) -> None:
		"""Open a prefilled challenge form instead of pretending a rematch is native."""
		snapshot = self._completed_opponent_snapshot()
		if snapshot is None or snapshot.opponent_is_ai or not snapshot.opponent:
			self._announce("There is no human opponent from the completed game to challenge.")
			return
		self._return_to_online_lobby_after_game(announce=False)
		self.challenge_username.SetValue(self._opponent_handle(snapshot))
		self._challenge_creation_open = True
		self._update_challenge_controls()
		self._challenge_form.apply_mode_visibility()
		self.challenge_username.SetFocus()
		self._announce(
			f"Challenge form opened for {snapshot.opponent}. Choose the time control and send."
		)

	def _follow_completed_opponent(self) -> None:
		snapshot = self._completed_opponent_snapshot()
		platform = getattr(self, "_platform", None)
		if snapshot is None or platform is None or snapshot.opponent_is_ai:
			self._announce("There is no human opponent from the completed game to follow.")
			return
		opponent = self._opponent_handle(snapshot)
		display = snapshot.opponent

		def completed(error: str | None) -> None:
			self._announce_online_action(error or f"Following {display}.")

		platform.social.follow(opponent, on_complete=completed)

	def _return_to_online_lobby_after_game(self, *, announce: bool = True) -> None:
		if not isinstance(self._position_source, OnlineGamePositionSource):
			self._announce("The completed online game is no longer open.")
			return
		self._bind_position_source(None)
		session, self._game_session = self._game_session, None
		if session is not None:
			session.close()
		self._current_game_id = None
		self._game_origin = GameOrigin.UNKNOWN
		self._game_seek_config = None
		self._game_seek_game_id = None
		self._reset_claim_state()
		self._last_online_snapshot = None
		self._last_online_update_state = None
		self.online_game_status.SetLabel("No Lichess game is open.")
		self._activity = Activity.ONLINE
		self.show_activity(Activity.ONLINE)
		self._update_online_action_controls()
		if announce:
			self._announce("Returned to the Play Online lobby.")

	def _refresh_challenges_after_action(self) -> None:
		if self._online_closed or self._online_account is None:
			return
		if self._platform is not None:
			self._platform.challenges.note_mutation()
			return
		self._refresh_lichess_lists(force_challenges=False)

	def _resume_selected_game(self) -> None:
		selection = self.ongoing_games.GetSelection()
		if selection == wx.NOT_FOUND or not 0 <= selection < len(self._ongoing_games):
			self._announce("Select an ongoing game first.")
			return
		self.continue_online_game(self._ongoing_games[selection].game_id)

	def _on_ongoing_game_selected(self, _event: wx.CommandEvent) -> None:
		selection = self.ongoing_games.GetSelection()
		game = self._ongoing_games[selection] if 0 <= selection < len(self._ongoing_games) else None
		openability = project_ongoing_game_openability(
			game,
			account_ready=self._online_account is not None and not self._logout_pending,
			current_game_id=self._current_game_id,
		)
		self.resume_game_button.Enable(openability.available)
		self.resume_game_button.SetName(
			"Open selected ongoing Lichess game"
			if openability.available
			else f"Open selected ongoing Lichess game, unavailable: {openability.unavailable_reason}"
		)

	def _on_ongoing_game_key(self, event: wx.KeyEvent) -> None:
		if event.GetKeyCode() in {wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER}:
			self._resume_selected_game()
		else:
			event.Skip()

	def continue_online_game(self, game_id: str) -> None:
		authoritative = self._all_ongoing_games or tuple(self._ongoing_games)
		game = next((item for item in authoritative if item.game_id == game_id), None)
		openability = project_ongoing_game_openability(
			game,
			account_ready=self._online_account is not None and not self._logout_pending,
			current_game_id=self._current_game_id,
		)
		if not openability.available:
			self._announce(openability.unavailable_reason or "This game cannot be opened right now.")
			if self._platform is not None and game is None:
				self._platform.active_games.refresh(force=True, reconcile_policy=True)
			return
		if self._platform is not None:
			snapshot = self._platform.active_games.snapshot()
			if (
				not snapshot.has_value or snapshot.freshness != "fresh" or snapshot.last_error
				or not any(item.game_id == game_id for item in snapshot.items)
			):
				self._platform.active_games.refresh(force=True, reconcile_policy=True)
				self._announce("Refreshing Ongoing games. Open the game again when the list is current.")
				return
		assert game is not None
		announce = f"Reconnecting to your game with {game.opponent}."
		self._start_online_game(game_id, announce=announce, origin=GameOrigin.RESUMED)
	def _start_online_game(
		self,
		game_id: str,
		*,
		announce: str | None = None,
		origin: GameOrigin = GameOrigin.UNKNOWN,
		seek_config: MatchmakingConfig | None = None,
	) -> None:
		if self._online_api is None or self._online_account is None:
			return
		if self._current_game_id == game_id and self._game_stream is not None:
			return
		if self._current_game_id is not None and self._current_game_id != game_id:
			self._announce("Another online game session is still active.")
			return
		if self.engine_opponent_controller is not None:
			self.engine_opponent_controller.cancel()
		self.engine_controller.stop_analysis(AnalysisCancellationReason.SOURCE_REPLACED)
		try:
			self.controller.begin_online_game(game_id)
		except ValueError as error:
			self._announce(describe_feedback_error(error))
			return
		self._game_origin = origin
		self._game_seek_config = seek_config if origin is GameOrigin.MATCHMAKING else None
		self._game_seek_game_id = game_id if self._game_seek_config is not None else None
		self._reset_claim_state()
		self._bind_position_source(None)
		try:
			self._persist_active_game_marker()
		except OSError:
			self._active_game_guard_saved = False
		self._current_game_id = game_id
		account_state = self._platform.account_service.state() if self._platform is not None else None
		generation = account_state.session_generation if account_state is not None else "legacy"
		self._game_open_ticket = self._operations.begin(
			OperationKind.GAME_OPEN,
			identity=f"{self._online_account.id}:{generation}:{game_id}",
		)
		self._operations.start(self._game_open_ticket)
		if self._platform is not None:
			self._platform.active_games.protect_game_until_finished(game_id)
		self._last_online_snapshot = None
		self._last_online_update_state = None
		self._game_session = OnlineGameSession(self._online_api, self._online_account.id, self.controller)
		self._clock_warnings.reset()
		try:
			self._game_stream = _create_game_stream(
				self._platform,
				self._online_api,
				self._game_session,
				game_id,
			)
			self._game_stream.start()
		except (OSError, RuntimeError, ValueError) as error:
			stream, self._game_stream = self._game_stream, None
			if stream is not None:
				_close_game_stream(stream, thread_name="ChessBeaconGameStartFailureClose")
			self._game_session.mark_error()
			self._operations.fail(self._game_open_ticket)
			self._game_open_ticket = None
			self.online_game_status.SetLabel(
				f"Could not start the Lichess game connection. {error}"
			)
			self._update_online_game_controls()
			self._update_online_activity_surfaces()
			self._announce("The game was found, but its board connection failed to start. Retry the game connection.")
			return
		self.online_game_status.SetLabel(f"Connecting to Lichess game {game_id}…")
		self._update_online_game_controls()
		self._update_online_activity_surfaces()
		if announce:
			self._announce(announce)

	def _poll_online(self, _event: wx.TimerEvent) -> None:
		if self._online_closed:
			return
		last_snapshot = getattr(self, "_last_online_snapshot", None)
		if last_snapshot is not None:
			self._sync_opponent_gone(last_snapshot)
		platform = getattr(self, "_platform", None)
		account_events_service = (
			platform.account_service.account_events
			if platform is not None
			else self._account_events
		)
		if account_events_service is not None:
			account_state = account_events_service.state
			clean_eof_reconnect = getattr(account_events_service, "last_failure_was_clean_eof", False)
			if account_state is not self._last_account_connection:
				self._online_event_revision += 1
				self._update_online_action_controls()
			if account_state is AccountConnectionState.RECONNECTING and self._last_account_connection is not account_state:
				self.controller.policy_service.mark_account_activity_unknown()
				self._schedule_active_game_marker_persist()
				if self._seek_cancel is not None:
					self._cancel_public_seek(announce=False)
					self._announce("The Lichess event connection was lost. Canceling the public game search.")
				if not clean_eof_reconnect:
					self._announce_connection(
						plan_account_connection_announcement(
							self._last_account_connection.value if self._last_account_connection is not None else None,
							account_state.value,
						)
					)
			elif account_state is AccountConnectionState.CONNECTED and self._last_account_connection is AccountConnectionState.RECONNECTING:
				self.controller.policy_service.mark_account_activity_unknown()
				self._schedule_active_game_marker_persist()
				if not clean_eof_reconnect:
					self._announce_connection(
						plan_account_connection_announcement(
							AccountConnectionState.RECONNECTING.value,
							account_state.value,
						)
					)
				self._refresh_lichess_lists()
			elif account_state is AccountConnectionState.FAILED and self._last_account_connection is not account_state:
				self.controller.policy_service.mark_account_activity_unknown()
				self._schedule_active_game_marker_persist()
				if self._seek_cancel is not None:
					self._cancel_public_seek(announce=False)
					self._announce("The Lichess event connection failed. Canceling the public game search.")
				reason = account_events_service.terminal_reason
				self._announce_connection(
					plan_account_connection_announcement(
						self._last_account_connection.value if self._last_account_connection is not None else None,
						account_state.value,
						terminal_reason=reason.value if reason is not None else None,
					)
				)
			self._last_account_connection = account_state
		if self._game_session is not None:
			reading = self._game_session.clock.current_reading()
			clock_label = self._format_online_clock()
			if self.online_clock.GetLabel() != clock_label:
				self.online_clock.SetLabel(clock_label)
			active_ms = (
				reading.white_ms if reading and reading.active_color == "white"
				else reading.black_ms if reading else None
			)
			if (
				reading is not None
				and reading.freshness.value == "fresh"
				and reading.state.value == "running"
				and reading.active_color == self._game_session.snapshot.player_color
			):
				seconds = active_ms / 1000 if active_ms is not None else None
				if seconds is not None:
					warning = self._clock_warnings.warning(reading.active_color, seconds)
					if warning:
						self._announce(warning)
						if self._sound_feedback is not None:
							threshold = next((limit for limit in (10, 30, 60) if seconds <= limit), 60)
							self._sound_feedback.cue(
								self._game_session.snapshot.game_id,
								SoundCue.LOW_TIME,
								event_id=f"low-time:{reading.active_color}:{threshold}",
							)
		if self._game_session is not None:
			game_state = self._game_session.state
			if game_state is not self._last_game_connection:
				self._online_event_revision += 1
				self._update_online_game_controls()
			if game_state is OnlineSessionState.RECONNECTING and self._last_game_connection is not game_state:
				self._announce_connection(
					plan_game_connection_announcement(
						self._last_game_connection.value if self._last_game_connection is not None else None,
						game_state.value,
					)
				)
			elif game_state is OnlineSessionState.PLAYING and self._last_game_connection is OnlineSessionState.RECONNECTING:
				self._announce_connection(
					plan_game_connection_announcement(
						OnlineSessionState.RECONNECTING.value,
						game_state.value,
					)
				)
			elif game_state is OnlineSessionState.ERROR and self._last_game_connection is not game_state:
				reason = self._game_stream.terminal_reason if self._game_stream is not None else None
				self._announce_connection(
					plan_game_connection_announcement(
						self._last_game_connection.value if self._last_game_connection is not None else None,
						game_state.value,
						terminal_reason=reason.value if reason is not None else None,
					)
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
			previous = self._last_online_snapshot
			was_following_live = not isinstance(self._position_source, OnlineGamePositionSource) or (
				self._position_source.history_state.following_live
			)
			displayed_fen = (
				self._position_source.displayed_fen_for(snapshot)
				if isinstance(self._position_source, OnlineGamePositionSource)
				else None
			)
			if isinstance(self._position_source, OnlineGamePositionSource) and displayed_fen is None:
				continue
			if not self.controller.apply_online_snapshot(snapshot, displayed_fen=displayed_fen):
				continue
			if (
				previous is None
				and snapshot.status == "started"
				and self._game_session is not None
				and self._game_session.state is OnlineSessionState.PLAYING
			):
				self.online_game_status.SetLabel(
					f"Connected to Lichess game {snapshot.game_id} against {snapshot.opponent}."
				)
			elif (
				previous is None
				and self._game_session is not None
				and self._game_session.state is OnlineSessionState.FINALIZING
			):
				self.online_game_status.SetLabel(
					"The game ended before its first position arrived. Synchronizing the final game record…"
				)
			if self._game_session is not None and not isinstance(self._position_source, OnlineGamePositionSource):
				online_source = OnlineGamePositionSource(
					self._game_session,
					game_id=snapshot.game_id,
					interaction_mode=lambda: self.controller.interaction_mode,
				)
				self._bind_position_source(online_source, online_source)
			update_state = self._online_game_update_state(snapshot)
			update = classify_game_update(self._last_online_update_state, update_state)
			self._last_online_update_state = update_state
			self._last_online_snapshot = snapshot
			if (
				self._game_session is not None
				and self._game_session.state is OnlineSessionState.FINALIZING
				and snapshot.status == "started"
			):
				self._recover_final_game_from_export(snapshot.game_id)
			game_open_ticket = getattr(self, "_game_open_ticket", None)
			if game_open_ticket is not None:
				self._operations.complete(game_open_ticket)
				self._game_open_ticket = None
			position_changed = previous is None or bool(
				update.kinds
				& {
					GameUpdateKind.NEW_CONFIRMED_MOVE,
					GameUpdateKind.MULTIPLE_CONFIRMED_MOVES,
					GameUpdateKind.AUTHORITATIVE_HISTORY_CORRECTION,
					GameUpdateKind.SOURCE_REPLACED,
				}
			)
			if position_changed:
				self._render_all()
			self._update_online_game_controls()
			self.online_clock.SetLabel(self._format_online_clock())
			if previous is not None and update.confirmed_moves:
				if was_following_live:
					self._announce_online_moves(previous, snapshot)
				if (
					self._sound_feedback is not None
					and snapshot.moves[: len(previous.moves)] == previous.moves
				):
					new_uci = snapshot.moves[len(previous.moves):]
					board = BoardState(snapshot.initial_fen) if snapshot.initial_fen is not None else BoardState()
					records = tuple(board.push_uci(uci) for uci in snapshot.moves)
					records = records[len(previous.moves):]
					self._sound_feedback.moves(
						snapshot.game_id,
						records,
						origin=FeedbackOrigin.CATCH_UP if len(new_uci) > 1 else FeedbackOrigin.LIVE,
						pinned=not was_following_live,
						move_ids=tuple(
							f"{snapshot.game_id}:ply:{len(previous.moves) + index + 1}:{uci}"
							for index, uci in enumerate(new_uci)
						),
					)
			if (
				self._notification_allowed(NotificationKind.DRAW_OFFER)
				and previous is not None
				and snapshot.draw_offered_by is not None
				and snapshot.draw_offered_by != previous.draw_offered_by
				and snapshot.draw_offered_by != snapshot.player_color
			):
				self._announce(
					"Your opponent offered a draw. Choose Accept draw or Decline draw.",
					event_id=f"draw-offer:{snapshot.game_id}",
					revision=snapshot.revision,
				)
			if (
				self._notification_allowed(NotificationKind.TAKEBACK_OFFER)
				and previous is not None
				and snapshot.takeback_offered_by is not None
				and snapshot.takeback_offered_by != previous.takeback_offered_by
				and snapshot.takeback_offered_by != snapshot.player_color
			):
				self._announce(
					"Your opponent proposed a takeback. Choose Accept takeback or Decline takeback.",
					event_id=f"takeback-offer:{snapshot.game_id}",
					revision=snapshot.revision,
				)
			if snapshot.status != "started":
				if self._sound_feedback is not None:
					result_cue = online_result_cue(
						snapshot.status, snapshot.winner, snapshot.player_color
					)
					self._sound_feedback.cue(
						snapshot.game_id,
						result_cue,
						event_id=f"result:{snapshot.game_id}:{snapshot.status}:{snapshot.winner}",
					)
				self.controller.finish_online_game(snapshot.game_id, snapshot.status)
				platform = getattr(self, "_platform", None)
				if platform is not None:
					platform.active_games.release_protected_game(snapshot.game_id)
				if self.controller.interaction_mode is InteractionMode.PLAY:
					self.workspace_session.dispatch(BoardCommand("mode_view"))
				self._persist_active_game_marker()
				finished_text = format_online_result(snapshot.status, snapshot.winner)
				self._announce(
					finished_text,
					priority=AnnouncementPriority.CRITICAL,
					event_id=f"game-finished:{snapshot.game_id}",
					revision=snapshot.revision,
				)
				self.online_game_status.SetLabel(finished_text)
				service, self._game_stream = self._game_stream, None
				_close_game_stream(service, thread_name="ChessBeaconGameClose")
				self._current_game_id = None
				self._update_online_action_controls()
				break

	def _handle_account_event(self, event: AccountEvent) -> None:
		if event.kind is AccountEventKind.CHALLENGE:
			if self._challenges is not None:
				self._challenges.invalidate_cache()
			if self._notification_allowed(NotificationKind.INCOMING_CHALLENGE):
				self._announce("You received a Lichess challenge.")
			self._refresh_lichess_lists(force_challenges=False)
		elif event.kind in {AccountEventKind.CHALLENGE_CANCELED, AccountEventKind.CHALLENGE_DECLINED}:
			if self._challenges is not None:
				self._challenges.invalidate_cache()
			if self._notification_allowed(NotificationKind.CHALLENGE_DECLINED):
				self._announce("A Lichess challenge was canceled or declined.")
			self._refresh_lichess_lists(force_challenges=False)
		elif event.kind is AccountEventKind.GAME_START:
			game = event.payload.get("game", {})
			source = game.get("source") if isinstance(game, dict) else None
			if (
				source == "lobby"
				and self._seek_cancel is not None
				and event.entity_id not in self._seek_known_games
			):
				self._matched_seek_game_id = event.entity_id
			self._cancel_public_seek(announce=False)
			self.controller.register_active_competitive_game(event.entity_id)
			self._persist_active_game_marker()
			opponent = game.get("opponent", {}).get("username", "opponent") if isinstance(game, dict) else "opponent"
			if self._matched_seek_game_id == event.entity_id:
				origin = GameOrigin.MATCHMAKING
			elif source == "ai":
				origin = GameOrigin.COMPUTER
			elif source in {"friend", "api"}:
				origin = GameOrigin.CHALLENGE
			else:
				origin = GameOrigin.UNKNOWN
			self._start_online_game(
				event.entity_id,
				announce=f"Game started against {opponent}.",
				origin=origin,
				seek_config=self._last_seek_config if origin is GameOrigin.MATCHMAKING else None,
			)
			self._refresh_lichess_lists(force_challenges=False)
		elif event.kind is AccountEventKind.GAME_FINISH:
			if event.entity_id == self._current_game_id and self._game_session is not None:
				self._game_session.mark_finalizing()
				self._update_online_game_controls()
				self._recover_final_game_from_export(event.entity_id)
			self._announce("A Lichess game has finished; synchronizing its final position.")
			self._refresh_lichess_lists(force_challenges=False)

	def _announce_online_moves(self, previous: OnlineGameSnapshot, current: OnlineGameSnapshot) -> None:
		try:
			moves = plan_opponent_move_announcements(
				game_id=current.game_id,
				previous_fen=previous.fen,
				previous_moves=previous.moves,
				current_moves=current.moves,
				player_color=current.player_color,
				verbosity=current_speech_verbosity(self),
			)
			for move in moves:
				self._announce(
					f"Opponent moved: {move.text}.",
					event_id=move.event_id,
					revision=current.revision,
				)
		except ValueError:
			self._announce("The server position changed. The board is synchronized.")

	@staticmethod
	def _online_game_update_state(snapshot: OnlineGameSnapshot) -> GameUpdateState:
		"""Normalize a server snapshot for the shared semantic transition classifier."""
		clocks = tuple(
			None if value is None else round(value * 1000)
			for value in (snapshot.white_seconds, snapshot.black_seconds)
		)
		position = PositionRef(
			SourceIdentity(f"lichess:online:{snapshot.game_id}"),
			f"online:{snapshot.game_id}:live:{len(snapshot.moves)}:{snapshot.fen}",
			snapshot.fen,
			snapshot.revision,
		)
		return GameUpdateState(
			position,
			snapshot.revision,
			snapshot.moves,
			clocks=clocks,
			metadata=(snapshot.player_color, snapshot.opponent, snapshot.variant, str(snapshot.rated)),
			result=None if snapshot.status == "started" else f"{snapshot.status}:{snapshot.winner}",
		)

	def _format_online_clock(self) -> str:
		if self._game_session is None:
			return "Clock: unavailable"
		return project_clock_reading(self._game_session.clock.current_reading()).display_text

	def _read_online_clock(self) -> None:
		self._announce_clock()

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

	def _request_takeback(self) -> None:
		if self._game_session is None:
			self._announce("There is no active online game.")
			return
		self._run_online_action(self._game_session.request_takeback, "Takeback proposed.")

	def _accept_takeback(self) -> None:
		if self._game_session is None:
			self._announce("There is no active online game.")
			return
		self._run_online_action(self._game_session.accept_takeback, "Takeback accepted.")

	def _decline_takeback(self) -> None:
		if self._game_session is None:
			self._announce("There is no active online game.")
			return
		self._run_online_action(self._game_session.decline_takeback, "Takeback declined.")

	def _claim_victory(self) -> None:
		if self._game_session is None:
			self._announce("There is no active online game.")
			return
		self._run_online_action(self._game_session.claim_victory, "Victory claimed.")

	def _claim_draw(self) -> None:
		if self._game_session is None:
			self._announce("There is no active online game.")
			return
		self._run_online_action(self._game_session.claim_draw, "Draw claimed.")

	def _resign_online_game(self) -> None:
		session = self._game_session
		if session is None:
			self._announce("There is no active online game.")
			return
		snapshot = session.snapshot
		game_id = snapshot.game_id if snapshot is not None else None
		if game_id is None or session.state is not OnlineSessionState.PLAYING:
			self._announce("The online game is not accepting a resignation.")
			return
		dialog = wx.MessageDialog(self, "Resign this Lichess game?", "Confirm resignation", wx.YES_NO | wx.ICON_WARNING)
		try:
			if dialog.ShowModal() != wx.ID_YES:
				return
		finally:
			dialog.Destroy()
		current = session.snapshot
		if (
			self._game_session is not session or current is None or current.game_id != game_id
			or session.state is not OnlineSessionState.PLAYING
		):
			self._announce("The selected game changed before resignation could be sent.")
			return
		self._run_online_action(lambda: session.resign(confirm=True), "Resignation sent to Lichess.")

	def _run_online_action(
		self,
		action: Callable[[], object],
		success_message: str | None,
		*,
		on_finish: Callable[[], None] | None = None,
		operation: OperationKind = OperationKind.ONLINE_GAME_ACTION,
		operation_identity: str = "current-game",
	) -> bool:
		if not self._online_action_lock.acquire(blocking=False):
			self._announce("An online action is still in progress. Wait for it to finish.")
			return False
		if self._online_closed:
			self._online_action_lock.release()
			return False
		ticket = self._operations.begin(operation, identity=operation_identity)
		if not self._operations.start(ticket):
			self._online_action_lock.release()
			return False
		session = self._game_session
		self._update_online_action_controls()

		def run() -> None:
			result: object | None = None
			error: BaseException | None = None
			try:
				result = action()
			except (LichessAPIError, OSError, PolicyError, ValueError) as exc:
				error = exc
			except Exception as exc:
				log.exception("Unexpected online action failure")
				error = exc
			finally:
				scheduled = False
				try:
					wx.CallAfter(
						self._finish_online_action,
						ticket,
						session,
						result,
					error,
					success_message,
					on_finish,
				)
					scheduled = True
				except RuntimeError:
					log.warning("Could not schedule an online action completion callback after UI shutdown")
				if not scheduled:
					self._online_action_lock.release()

		try:
			started = self._start_online_worker(run, "ChessBeaconOnlineAction")
		except RuntimeError as error:
			self._operations.fail(ticket)
			self._online_action_lock.release()
			self._announce(f"Online action could not start. {error}")
			self._update_online_action_controls()
			return False
		if not started:
			self._operations.fail(ticket)
			self._online_action_lock.release()
			self._update_online_action_controls()
		return started

	def _finish_online_action(
		self,
		ticket: OperationTicket,
		session,
		result: object | None,
		error: BaseException | None,
		success_message: str | None,
		on_finish: Callable[[], None] | None,
	) -> None:
		try:
			if self._online_closed:
				return
			if not self._operations.is_valid(ticket):
				return
			if error is not None:
				self._operations.fail(ticket)
				pending = session.pending_move if session is not None else None
				if pending is not None and pending.state in {
					MoveSubmissionState.PENDING_CONFIRMATION, MoveSubmissionState.REJECTED
				}:
					self._announce_pending_move(pending)
				else:
					self._announce_online_action(f"Online action failed. {error}")
			else:
				self._operations.complete(ticket)
				if isinstance(result, PendingMove):
					self._announce_pending_move(result)
				elif success_message is not None:
					self._announce_online_action(success_message)
				if on_finish is not None:
					on_finish()
		finally:
			self._online_action_lock.release()
			if not self._online_closed:
				self._update_online_action_controls()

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
		elif pending.state is MoveSubmissionState.REJECTED:
			self._announce(
				"Lichess did not accept your move.",
				priority=AnnouncementPriority.CRITICAL,
				event_id=f"move:{pending.request_id}:rejected",
			)
		elif pending.state is MoveSubmissionState.PENDING_CONFIRMATION:
			self._announce(
				"Move sent. Waiting for Lichess to confirm it.",
				category=AnnouncementCategory.BACKGROUND,
				priority=AnnouncementPriority.BACKGROUND,
				event_id=f"move:{pending.request_id}:pending",
			)

	def _confirmed_move_announcement(self, pending: PendingMove) -> str:
		snapshot = self._game_session.snapshot if self._game_session is not None else None
		if snapshot is None:
			return "Your move was confirmed by Lichess."
		record = confirmed_move_record(
			initial_fen=snapshot.initial_fen,
			moves=snapshot.moves,
			base_moves=pending.base_moves,
			pending_uci=pending.uci,
		)
		if record is None:
			return "Your move was confirmed by Lichess."
		return describe_confirmation(record, current_speech_verbosity(self))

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

	def _start_history_import_task(
		self,
		ticket,
		exports,
		game_id: str,
		account_id: str | None,
	) -> bool:
		"""Import one completed game as a runtime task instead of a worker thread.

		Returns False when no task could be started, so the caller can fall back to
		the blocking worker path. The PGN is applied on the UI thread through
		``wx.CallAfter``, and the admission slot is released from the task's own
		``finally`` so a cancelled import releases it too. ``_shutdown_online``
		cancels whatever is still tracked here, which is the activity scope for
		this dialog's exports.
		"""
		runtime = self._platform.runtime if self._platform is not None else None
		if runtime is None or self._online_closed:
			return False
		if not self._online_worker_slots.acquire(blocking=False):
			self._operations.fail(ticket)
			self._announce("Online requests are busy. Wait for one to finish, then retry.")
			return True
		holder: list[Submission] = []

		async def run() -> None:
			try:
				pgn = await exports.fetch_pgn_async(game_id, account_id=account_id)
			except (LichessAPIError, OSError, ValueError) as error:
				wx.CallAfter(self._on_history_import_failed, ticket, str(error))
			except Exception:
				# UI boundary: log the unexpected failure, then fail the operation so
				# the user is told instead of the import silently disappearing.
				log.exception("Unexpected failure importing a completed game")
				wx.CallAfter(self._on_history_import_failed, ticket, "Unexpected error.")
			else:
				wx.CallAfter(self._load_history_pgn, ticket, pgn)
			finally:
				if holder:
					with self._online_workers_lock:
						self._online_submissions.discard(holder[0])
				self._online_worker_slots.release()

		submission = runtime.submit_quietly(
			run,
			name="ChessBeaconHistoryImport",
			owner="ui.workspace_dialog",
		)
		if submission is None:
			self._online_worker_slots.release()
			return False
		holder.append(submission)
		with self._online_workers_lock:
			# Drop finished imports so the tracked set stays bounded by the slots.
			self._online_submissions = {item for item in self._online_submissions if not item.done}
			self._online_submissions.add(submission)
		return True

	def _start_pgn_save_task(
		self,
		exports,
		game_id: str,
		path: str,
		account_id: str | None,
		ticket: OperationTicket | None = None,
		*,
		account_generation: int | None = None,
	) -> bool:
		"""Save one export as a runtime task instead of a worker thread.

		Returns False when no task could be started, so the caller can fall back to
		the blocking action. The fetch and the atomic write both happen inside the
		task, so cancelling it (``_cancel_online_submissions``) leaves the
		destination untouched, and the announcement is delivered on the UI thread.
		"""
		runtime = self._platform.runtime if self._platform is not None else None
		if runtime is None or self._online_closed:
			return False
		if not self._online_worker_slots.acquire(blocking=False):
			if ticket is not None:
				self._operations.fail(ticket)
				self._update_online_activity_surfaces()
			self._announce("Online requests are busy. Wait for one to finish, then retry.")
			return True
		holder: list[Submission] = []

		def notify(error_message: str | None) -> None:
			if ticket is None:
				message = f"Could not save the PGN. {error_message}" if error_message else f"PGN saved to {path}."
				wx.CallAfter(self._announce_online_action, message)
			else:
				wx.CallAfter(
					self._complete_finished_pgn_export,
					ticket, path, game_id, account_id, account_generation, error_message,
				)

		async def run() -> None:
			try:
				await exports.save_pgn_async(game_id, path, account_id=account_id)
			except (LichessAPIError, OSError, ValueError) as error:
				notify(str(error))
			except Exception:
				# UI boundary: log it, then tell the user instead of failing silently.
				log.exception("Unexpected failure saving a completed game")
				notify("Could not save the PGN.")
			else:
				notify(None)
			finally:
				if holder:
					with self._online_workers_lock:
						self._online_submissions.discard(holder[0])
				self._online_worker_slots.release()

		submission = runtime.submit_quietly(
			run,
			name="ChessBeaconSavePgn",
			owner="ui.workspace_dialog",
		)
		if submission is None:
			self._online_worker_slots.release()
			return False
		holder.append(submission)
		with self._online_workers_lock:
			self._online_submissions = {item for item in self._online_submissions if not item.done}
			self._online_submissions.add(submission)
		return True

	def _announce_online_action(self, message: str) -> None:
		if not self._online_closed:
			self._announce(message)

	def _disconnect_lichess(self) -> None:
		if self._game_session is not None and self._game_session.state.value == "playing":
			self._announce("Finish or resign from the active game before disconnecting.")
			return
		if self._challenge_creation_ticket is not None:
			self._operations.fail(self._challenge_creation_ticket)
		self._challenge_creation_ticket = None
		self._challenge_creation_pending = False
		self._matched_seek_game_id = None
		if self._platform is not None:
			def completed(ok: bool, err: str | None) -> None:
				if self._online_closed:
					return
				if not ok:
					self._announce(err or "Could not sign out right now.")
				elif err:
					self._online_logout_failed(err)
				else:
					self._online_logged_out()

			self._platform.account_service.sign_out(
				on_complete=lambda ok, err: wx.CallAfter(completed, ok, err)
			)
			return
		oauth = self._online_oauth
		if not self._close_online_connections(require_persisted=True):
			self._announce(
				"Could not save the protected Lichess activity state. Stay connected and retry disconnect after it can be saved."
			)
			return
		self._logout_pending = oauth is not None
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
				wx.CallAfter(self._online_logout_failed, str(error))
			else:
				wx.CallAfter(self._online_logged_out)

		try:
			started = self._start_online_worker(logout, "ChessBeaconLichessLogout")
		except RuntimeError as error:
			self._online_logout_start_failed(str(error))
			return
		if not started:
			try:
				threading.Thread(
					target=logout,
					name="ChessBeaconLichessLogoutPriority",
					daemon=True,
				).start()
			except RuntimeError as error:
				self._online_logout_start_failed(str(error))

	def _close_online_connections(self, *, require_persisted: bool = False) -> bool:
		self._cancel_public_seek(announce=False)
		account = self._account_events
		if account is not None:
			apply_account_stream_state(
				AccountConnectionState.CLOSED,
				refresh_fence=self._account_refresh_fence,
				policy_service=self.controller.policy_service,
			)
			activity = self.controller.policy_service.account_activity
			if not self._active_game_marker_is_current(activity):
				self._active_game_guard_saved = False
				self._persist_active_game_marker()
			activity = self.controller.policy_service.account_activity
			marker_required = bool(activity.active_game_ids) or (activity.relevant and not activity.authoritative)
			if require_persisted and marker_required and not self._active_game_marker_is_current(activity):
				return False
		self._account_list_refresh_coordinator.cancel()
		self._online_cancel.set()
		account, self._account_events = self._account_events, None
		game, self._game_stream = self._game_stream, None
		with self._challenge_streams_lock:
			streams, self._challenge_streams = self._challenge_streams, []
		self._online_api = None
		self._online_account = None
		self._challenges = None
		self._games = None
		self._history = None
		if self._game_session is None or self._game_session.state.value != "playing":
			self._current_game_id = None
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
		return True

	def _online_logged_out(self) -> None:
		if self._online_closed:
			return
		self._logout_pending = False
		self._account_status_notice = None
		self._update_account_controls()
		self.online_lists_status.SetLabel("Not connected. Challenge and game lists were cleared.")
		self.challenge_list.Clear()
		self.ongoing_games.Clear()
		self._challenge_ids.clear()
		self._incoming_challenge_ids.clear()
		self._outgoing_challenge_ids.clear()
		self._ongoing_games.clear()
		self._update_challenge_controls()
		self._announce("Disconnected from Lichess and revoked the access token.")

	def _online_logout_failed(self, message: str) -> None:
		if self._online_closed:
			return
		self._logout_pending = False
		self._account_status_notice = "Signed out on this device; Lichess did not confirm token revocation."
		self._update_account_controls()
		self.challenge_list.Clear()
		self.ongoing_games.Clear()
		self._challenge_ids.clear()
		self._incoming_challenge_ids.clear()
		self._outgoing_challenge_ids.clear()
		self._ongoing_games.clear()
		self._update_challenge_controls()
		self.online_lists_status.SetLabel("Not connected. Lichess did not confirm token revocation.")
		self._announce(f"Signed out on this device, but Lichess could not confirm token revocation. {message}")

	def _online_logout_start_failed(self, message: str) -> None:
		if self._online_closed:
			return
		self._logout_pending = False
		self._account_status_notice = "Sign-out could not start. Connect again and retry."
		self._update_account_controls()
		self.challenge_list.Clear()
		self.ongoing_games.Clear()
		self._challenge_ids.clear()
		self._incoming_challenge_ids.clear()
		self._outgoing_challenge_ids.clear()
		self._ongoing_games.clear()
		self._update_challenge_controls()
		self.online_lists_status.SetLabel("Sign-out did not run. Connect again and retry.")
		self._announce(f"Lichess sign-out could not start. Connect again and retry. {message}")

	def _update_account_controls(self) -> None:
		state = self.account_control_state
		self.account_controls.update(state)
		if self._platform is not None:
			self.disconnect_lichess_button.Hide()
			self.connect_account_button.Show(state.username is None)
			self.connect_account_button.GetParent().Layout()
		connected = self.account_username is not None
		self.refresh_lichess_button.Enable(connected and not self._logout_pending)
		self._update_seek_controls()
		self._on_ongoing_game_selected(None)
		self._update_online_action_controls()

	@staticmethod
	def _add_spin(parent: wx.Window, name: str, value: int, minimum: int, maximum: int) -> wx.SpinCtrl:
		control = wx.SpinCtrl(parent, min=minimum, max=maximum, initial=value)
		control.SetName(name)
		return control

	def _engine_options_from_controls(self) -> EngineOptions:
		opts = self.engine_settings.current().options
		if self._engine_selection is None:
			return replace(opts, verbosity=current_speech_verbosity(self).value)
		return self._engine_selection.resolve_options(
			EngineRole.ANALYSIS,
			installation_id=self._selected_analysis_engine_id,
			base_options=opts,
		)

	def _exploration_budgets_from_controls(self) -> ExplorationBudgets:
		return self.engine_settings.current().exploration_budgets

	def _engine_settings_from_controls(self) -> EngineSettingsSnapshot:
		current = self.engine_settings.current()
		return replace(current, options=self._engine_options_from_controls())

	def _current_engine_verbosity(self) -> Verbosity:
		return current_speech_verbosity(self)

	def _analysis_job_source_identity(self) -> str:
		return self.workspace_session.snapshot().source_position.source_id.source_id

	def _publish_engine_settings(self, snapshot: EngineSettingsSnapshot) -> None:
		self.engine_settings.save(replace(
			snapshot, options=replace(snapshot.options, verbosity=current_speech_verbosity(self).value),
		))
		self._apply_engine_configuration_change()
		if not snapshot.options.prefetch:
			self.engine_exploration.cancel_prefetch()

	def _apply_engine_configuration_change(self) -> None:
		options = self._engine_options_from_controls()
		self.engine_controller.configuration_changed(options)
		self.engine_exploration.configuration_changed(options)
		self.analysis_orchestrator.configuration_changed(options)

	def _on_engine_settings_changed(self) -> None:
		if self._engine_shutdown or getattr(self, "_closing", False):
			return
		self._apply_engine_configuration_change()

	def _start_engine_analysis(self, _event: wx.CommandEvent | None = None) -> None:
		self._engine_announcements.suppress_automatic_speech(False)
		try:
			snapshot = self._engine_settings_from_controls()
			options = snapshot.options
			if options.path is None:
				self._announce("Choose a default analysis engine in Chess engines first.")
				return
			self.engine_results.Clear()
			self._analysis_result = None
			if self._variation_navigator is not None:
				self._leave_variation()
			self.engine_status.SetLabel("Starting engine analysis")
			self.analysis_orchestrator.set_pending_engine_action(None)
			self.engine_controller.enable_auto_analysis(
				self._engine_options_from_controls,
				progressive=True,
				callback=lambda result: wx.CallAfter(self._on_engine_result, result),
			)
			self._auto_analysis_requested = True
			self.engine_status.SetLabel("Automatic analysis enabled")
			self._update_engine_analysis_controls()
		except PolicyError as error:
			self._announce(describe_feedback_error(error))
		except (OSError, RuntimeError, ValueError):
			log.exception("Could not start engine analysis")
			self._announce("Unable to start engine analysis. Check the engine path and settings.")

	def _stop_engine_analysis(
		self, _event: wx.CommandEvent | None, *, exploration_stopped: bool = False,
	) -> None:
		self._clear_explicit_query()
		self._auto_analysis_requested = False
		stopped = self.engine_controller.stop_analysis() or exploration_stopped
		self.analysis_orchestrator.set_pending_engine_action(None)
		self.engine_status.SetLabel("Stopping analysis" if stopped else "No analysis is running")
		self._announce("Stopping engine analysis." if stopped else "No engine analysis is running.")
		self._update_engine_analysis_controls()

	def _read_engine_status(self, _event: wx.CommandEvent) -> None:
		status = self.engine_service.get_analysis_status().value.replace("_", " ")
		self._announce(f"Engine analysis status: {status}.")

	def _read_command_help(self) -> None:
		report, _hint = resolve_command_help(
			None,
			available_topics=(
				self._available_command_topics()
				if hasattr(self, "_available_command_topics") else None
			),
		)
		if report is not None:
			present_text_document(report, self._announce, parent=self)

	def _available_command_topics(self) -> frozenset[str]:
		"""Limit command discovery to actions supported by this position and policy."""
		source = self._position_source
		return self.controller.command_help_topics(
			move_available=not isinstance(source, OnlineGamePositionSource) or source.move_writable,
		)

	def _current_engine_result(
		self,
		*,
		require_base_position: bool = True,
		pending_action: str | None = None,
		widen_rank: int | None = None,
	) -> AnalysisResult | None:
		preview_active = self._variation_navigator is not None
		if (
			not preview_active
			and self.controller.interaction_mode is InteractionMode.ANALYZE
			and self._analysis_branch is not None
		):
			if not self._guard_analysis_mode():
				return None
			result = self._analysis_branch.current_node.evaluation
			if result is None or result.status is not AnalysisStatus.COMPLETE:
				self._announce("No current engine analysis is available for this analysis branch.")
				return None
			return result
		try:
			self._require_source_capability(Capability.ENGINE_RECOMMENDATIONS)
		except PolicyError as error:
			self._announce(describe_feedback_error(error))
			return None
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
					self._announce("Engine analysis is running. Your request will be announced when it finishes.")
			return None
		if result.status is AnalysisStatus.PROVISIONAL and pending_action == "play_best_move":
			return None
		return result

	def _announce_current_evaluation(self) -> bool:
		result = self._current_engine_result(pending_action="evaluation")
		if result is None:
			if self.analysis_orchestrator.pending_engine_action == "evaluation" and self.engine_controller.auto_analysis_enabled:
				return True
			return self._request_evaluation_search()
		if result.status is AnalysisStatus.PROVISIONAL:
			self.analysis_orchestrator.set_pending_engine_action("evaluation")
			self._bind_explicit_query_to_search("evaluation")
			self._announce_explicit_query_update(
				"evaluation", result, request_id=self._active_position_request_id(),
			)
			return True
		if not result.variations:
			self._announce("Evaluation unavailable.")
			return False
		self._announce_explicit_query_update(
			"evaluation", result, request_id=self._active_position_request_id(),
		)
		return True

	def _begin_explicit_query(self, action: str) -> ExplicitQuerySpeechSession:
		"""Create a query session, preserving it across repeated keys while pending."""
		session = getattr(self, "_explicit_query_session", None)
		if session is not None and session.action == action and not session.terminal:
			return session
		if session is not None:
			session.cancel()
		session = ExplicitQuerySpeechSession(action)
		self._explicit_query_session = session
		return session

	def _clear_explicit_query(self) -> None:
		session = getattr(self, "_explicit_query_session", None)
		if session is not None:
			session.cancel()
		self._explicit_query_session = None

	def _active_position_request_id(self) -> str | None:
		request = self.analysis_orchestrator.active_position_request
		return request.request_id if request is not None else None

	def _bind_explicit_query_to_search(self, action: str, rank: int = 1) -> None:
		"""Attach the current explicit session to compatible in-flight work."""
		session = getattr(self, "_explicit_query_session", None)
		if session is None or session.terminal:
			return
		request = self.analysis_orchestrator.active_position_request
		if request is not None and session.request_id == request.request_id:
			return
		try:
			options = self._engine_options_from_controls()
			if rank > 1:
				options = resolve_candidate_search(options, rank)
			self._request_analysis_job(
				options,
				request_type=(
					AnalysisRequestType.EVALUATION
					if action == "evaluation"
					else AnalysisRequestType.CANDIDATE if rank > 1
					else AnalysisRequestType.BEST_MOVE
				),
				request_origin=AnalysisRequestOrigin.USER_QUERY,
				requested_rank=None if action == "evaluation" else rank,
			)
		except (OSError, RuntimeError, ValueError, PolicyError) as error:
			session.cancel()
			self._announce(describe_feedback_error(error))

	def _announce_explicit_query_update(
		self,
		action: str,
		result: AnalysisResult,
		*,
		request_id: str | None = None,
		session: ExplicitQuerySpeechSession | None = None,
	) -> None:
		"""Speak one interim or the session's single terminal update."""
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
		result = self._current_engine_result(
			pending_action=pending_action,
			widen_rank=rank,
		)
		if result is None:
			if self._variation_navigator is not None:
				request = self.analysis_orchestrator.active_position_request
				if request is not None and request.target.fen == self._display_board.fen:
					return True
				return self._request_candidate_search(
					rank,
					action="best_move_only" if move_only else "best_move",
				)
			return self.analysis_orchestrator.pending_engine_action == pending_action
		if result.status is AnalysisStatus.PROVISIONAL:
			self.analysis_orchestrator.set_pending_engine_action(pending_action)
			self._bind_explicit_query_to_search(pending_action, rank)
			self._announce_explicit_query_update(
				pending_action, result, request_id=self._active_position_request_id(),
			)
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
		self._announce_explicit_query_update(
			pending_action, result, request_id=self._active_position_request_id(),
		)
		return True

	def _request_candidate_search(self, rank: int, *, action: str = "best_move") -> bool:
		"""Search this position again with at least ``rank`` candidate lines."""
		if (
			self.controller.interaction_mode is InteractionMode.ANALYZE
			and self._analysis_branch is not None
			and self._variation_navigator is None
		):
			# A widened source search would answer from a different position than
			# the branch being analysed, so the branch keeps what it returned.
			return False
		self.analysis_orchestrator.set_pending_engine_action(f"{action}:{rank}")
		try:
			options = resolve_candidate_search(self._engine_options_from_controls(), rank)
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
		try:
			options = self._engine_options_from_controls()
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
		session = getattr(self, "_explicit_query_session", None)
		if (
			request is not None
			and request.origin is AnalysisRequestOrigin.USER_QUERY
			and session is not None
			and not session.terminal
			and (
				request.request_type is AnalysisRequestType.EVALUATION and session.action == "evaluation"
				or request.request_type in {AnalysisRequestType.BEST_MOVE, AnalysisRequestType.CANDIDATE}
				and session.action.startswith(("best_move:", "best_move_only:"))
			)
		):
			session.bind_request(request)
		return search_id, started

	def _open_engine_line_rank(self, argument: str | None) -> bool:
		"""Open the engine line behind an Alt+number shortcut.

		The shortcut used to need a staged exploration before it had anything to
		select. The current analysis result is a line list too, so it becomes the
		viewer; with no result yet, the position is searched for that many lines
		and the line opens when the result arrives.
		"""
		text = (argument or "").strip()
		rank = int(text) if text.isdecimal() else 1
		# While a preview is open, compare ranks from that viewer's pinned candidate
		# set. Rebuilding it from the displayed preview position changes the anchor.
		viewer = self.analysis_modes.engine_line_viewer
		if (
			self._variation_navigator is not None
			and viewer is not None
			and any(line.rank == rank for line in viewer.lines)
		):
			return self._activate_engine_line_rank(rank)
		if self._ensure_engine_line_viewer():
			viewer = self.analysis_modes.engine_line_viewer
			if viewer is not None and not any(line.rank == rank for line in viewer.lines):
				if self.controller.interaction_mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
					return self._analyze_branch_position(
						"select_line", rank, request_origin=AnalysisRequestOrigin.USER_ACTION,
					)
				return self._request_candidate_search(rank, action="select_line")
			if self.controller.interaction_mode is InteractionMode.PLAY:
				try:
					self._require_source_capability(Capability.ENGINE_RECOMMENDATIONS)
				except PolicyError as error:
					self._announce(str(error))
					return False
				self._line_preview_previous_mode = (
					self.controller.interaction_mode,
					self.controller.focused_square,
					self.controller.move_origin,
				)
				mode_result = self.workspace_session.dispatch(BoardCommand("mode_view"))
				if not mode_result.accepted:
					self._line_preview_previous_mode = None
					self._announce(mode_result.message or "Could not open the read-only line preview.")
					return False
				self.controller.select_square(self._line_preview_previous_mode[1])
				if self._line_preview_previous_mode[2] is not None:
					try:
						self.controller.select_move_origin(self._line_preview_previous_mode[2])
					except ValueError:
						self._line_preview_previous_mode = (
							self._line_preview_previous_mode[0],
							self._line_preview_previous_mode[1],
							None,
						)
			return self._activate_engine_line_rank(rank)
		if self.controller.interaction_mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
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
		result = self._preview_analysis_result if preview_active else self._analysis_result
		branch_result = (
			not preview_active
			and self.controller.interaction_mode is InteractionMode.ANALYZE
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
					authorization_context=self.controller.context,
					policy_revision=self.controller.policy_service.engine_authorization_revision(
						self.controller.context
					),
					options=self._engine_options_from_controls(),
				)
			)
			or (not branch_result and not self.engine_controller.is_result_current(result))
		):
			return False
		if not preview_active and self.controller.interaction_mode is InteractionMode.VIEW:
			current_fen, current_position_id = self.controller.engine_position_snapshot()
			if result.fen != current_fen or result.position_id != current_position_id:
				return False
		viewer = EngineLineViewer(result.fen, result.variations, result.position_id)
		if preview_active:
			self._push_current_preview(result.fen)
		self.analysis_modes.set_engine_line_viewer(
			viewer,
			origin_branch=self._analysis_branch if branch_result else None,
			base_node_id=self._analysis_branch.current_node_id if branch_result else None,
		)
		return True

	def _play_best_move(self) -> None:
		if self.controller.interaction_mode is InteractionMode.ANALYZE:
			if self._variation_navigator is not None:
				if not self._guard_hypothetical_mode():
					return
				result = self._current_engine_result(pending_action="play_best_move")
				if result is None:
					if self.analysis_orchestrator.pending_engine_action == "play_best_move":
						self._request_play_best_search()
					return
				self._continue_preview_with_best_move(result, self._variation_navigator)
				return
			self._analyze_branch_position("play_best")
			return
		if self.controller.interaction_mode is InteractionMode.VIEW:
			try:
				self.analysis_modes.validate_mode(InteractionMode.ANALYZE)
				self.analysis_modes.require_engine_access()
			except PolicyError as error:
				self._announce(describe_feedback_error(error))
				return
			result = self._current_engine_result(pending_action="play_best_move")
			if result is None:
				if self.analysis_orchestrator.pending_engine_action == "play_best_move":
					self._request_play_best_search()
				return
			if result.fen != self._display_board.fen:
				self._announce("The displayed position changed. Ask again for its best move.")
				return
			if not result.variations or not result.variations[0].uci_moves:
				self._announce("No best move is available from the current analysis.")
				return
			if self._variation_navigator is not None:
				self._continue_preview_with_best_move(result, self._variation_navigator)
				return
			# Create the hypothetical branch only after a complete, current engine result exists.
			mode_result = self.workspace_session.dispatch(BoardCommand("mode_analyze"))
			if not mode_result.accepted:
				self._announce(mode_result.message or "Analyze mode is unavailable for this position.")
				return
			if not self._guard_hypothetical_mode() or self._display_board.fen != result.fen:
				return
			self._run_workspace_command(BoardCommand("move", result.variations[0].uci_moves[0]))
			return
		if self.controller.mode is AppMode.PGN_REVIEW:
			self._announce("Playing the best move is unavailable in an archived game. Start an analysis branch first.")
			return
		if self.controller.interaction_mode is not InteractionMode.PLAY:
			self._announce("Switch to Analyze or Play mode before applying an engine move.")
			return
		result = self._current_engine_result(pending_action="play_best_move")
		if result is None:
			if self.analysis_orchestrator.pending_engine_action == "play_best_move" and not self.engine_controller.auto_analysis_enabled:
				self._request_play_best_search()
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
			self.workspace_session.submit_real_move(uci)
			self._announce(
				f"Submitted {describe_move(describe_uci_line(result.fen, (uci,))[0], current_speech_verbosity(self))}."
			)
		except (PolicyError, ValueError):
			self._announce("Playing the best move is unavailable in this position.")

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
		"""Search for a completed, authorized move after an explicit Shift+G."""
		try:
			options = self._engine_options_from_controls()
			if options.path is None:
				self.analysis_orchestrator.set_pending_engine_action(None)
				self._announce("Choose a default analysis engine in Chess engines first.")
				return False
			_search_id, started = self._request_analysis_job(
				options,
				request_type=AnalysisRequestType.APPLY_BEST_MOVE,
				request_origin=AnalysisRequestOrigin.USER_ACTION,
			)
		except (OSError, RuntimeError, ValueError, PolicyError) as error:
			self.analysis_orchestrator.set_pending_engine_action(None)
			self._announce(describe_feedback_error(error))
			return False
		self._announce(
			"Analyzing this position before applying the best move."
			if started else "Engine analysis is running. The move will be applied when ready."
		)
		return True

	def _on_engine_result(self, result: AnalysisResult) -> None:
		if self._engine_shutdown or not self.analysis_orchestrator.accepts_position_result(result):
			return
		self._update_engine_analysis_controls()
		if result.status is AnalysisStatus.PROVISIONAL:
			self._preliminary_analysis_result = result
			if result.variations:
				selection = self.engine_results.GetSelection()
				self.engine_results.Set([
					self._engine_presenter.variation(variation, result.fen) for variation in result.variations
				])
				if 0 <= selection < len(result.variations):
					self.engine_results.SetSelection(selection)
				elif self.engine_results.GetCount():
					self.engine_results.SetSelection(0)
				self.engine_status.SetLabel(f"Preliminary result: {self._engine_presenter.variation(result.variations[0], result.fen)}")
			pending_action = self.analysis_orchestrator.pending_engine_action
			if pending_action == "evaluation":
				self._announce_current_evaluation()
			elif pending_action and pending_action.startswith(("best_move:", "best_move_only:")):
				self._announce_best_move(
					int(pending_action.split(":", 1)[1]),
					move_only=pending_action.startswith("best_move_only:"),
					progressive_update=True,
				)
			return
		self.engine_status.SetLabel(result.status.value.replace("_", " ").capitalize())
		if result.status is AnalysisStatus.ERROR:
			self.analysis_orchestrator.set_pending_engine_action(None)
			self._preliminary_analysis_result = None
			self._announce(describe_engine_error(result.error.code) if result.error else "Engine analysis failed.")
			return
		if result.status is AnalysisStatus.CANCELLED:
			self.analysis_orchestrator.set_pending_engine_action(None)
			self._preliminary_analysis_result = None
			self._announce("Analysis stopped.")
			return
		self._preliminary_analysis_result = None
		if getattr(self, "_variation_navigator", None) is not None:
			self._preview_analysis_result = result
		else:
			self._analysis_result = result
		self.engine_results.Set([self._engine_presenter.variation(variation, result.fen) for variation in result.variations])
		if not result.variations:
			pending_action = self.analysis_orchestrator.pending_engine_action
			self.analysis_orchestrator.set_pending_engine_action(None)
			if pending_action and pending_action.startswith("select_line:"):
				rank = int(pending_action.split(":", 1)[1])
				self._announce(f"Line {rank} is unavailable for this position.")
				return
			if pending_action == "evaluation" or (
				pending_action and pending_action.startswith(("best_move:", "best_move_only:"))
			):
				self._announce_explicit_query_update(pending_action, result)
			else:
				self._announce_engine_result(result)
			return
		pending_action = self.analysis_orchestrator.pending_engine_action
		self.analysis_orchestrator.set_pending_engine_action(None)
		if pending_action == "evaluation":
			self._announce_explicit_query_update(pending_action, result)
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
		if pending_action == "play_best_move":
			self._play_best_move()
			return
		self._announce_engine_result(result)

	def _announce_engine_result(
		self,
		result: AnalysisResult,
		request_origin: AnalysisRequestOrigin = AnalysisRequestOrigin.AUTOMATIC,
	) -> None:
		"""Speak this result only if the saved announcement policy allows it."""
		self._engine_announcements.update_policy(self.engine_settings.current().announcements)
		announcement = self._engine_announcements.announcement_for_origin(
			request_origin, result, self._engine_presenter
		)
		if announcement:
			self._announce(announcement)

	def _select_engine_variation(self, _event: wx.CommandEvent) -> None:
		result = self._preview_analysis_result if self._variation_navigator is not None else self._analysis_result
		branch_result = (
			self.controller.interaction_mode is InteractionMode.ANALYZE
			and self._analysis_branch is not None
			and result is self._analysis_branch.current_node.evaluation
		)
		if result is None:
			return
		if not self._guard_analysis_mode():
			return
		if not branch_result and not self.engine_controller.is_result_current(result):
			return
		selection = self.engine_results.GetSelection()
		if selection == wx.NOT_FOUND:
			return
		try:
			viewer = EngineLineViewer(result.fen, result.variations, result.position_id)
			variation = viewer.select_line(result.variations[selection].rank)
			if result is self._preview_analysis_result:
				self._push_current_preview(result.fen)
			self.analysis_modes.set_engine_line_viewer(
				viewer,
				origin_branch=self._analysis_branch if branch_result else None,
				base_node_id=self._analysis_branch.current_node_id if branch_result else None,
			)
			self._show_engine_line(viewer)
			self._announce(self._engine_presenter.line_details(variation, result.fen))
		except StaleVariationError:
			self._announce("This engine variation is no longer available.")
		except ValueError:
			log.exception("Could not select the engine variation")
			self._announce("Unable to open this engine variation.")

	def _push_current_preview(self, root_fen: str) -> None:
		viewer = self._variation_navigator
		if viewer is None or viewer.board.fen() != root_fen:
			return
		self._preview_stack.append((
			viewer,
			self._variation_root_fen,
			self._variation_root_position_id,
			self._variation_from_branch,
			self._variation_square,
			self._selection_before_variation,
			self._preview_analysis_result,
			self.analysis_modes.engine_line_origin_branch,
			self.analysis_modes.engine_line_base_node_id,
		))
		self._selection_before_variation = self._display_square

	def _restore_parent_preview(self) -> bool:
		if not self._preview_stack:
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
		self._variation_square = focused_square
		self._selection_before_variation = selection_before
		self._preview_analysis_result = analysis_result
		self._preliminary_analysis_result = None
		self.analysis_modes.set_engine_line_viewer(
			viewer,
			origin_branch=origin_branch,
			base_node_id=base_node_id,
		)
		self._render_all()
		if analysis_result is not None:
			self.engine_results.Set([
				self._engine_presenter.variation(line, analysis_result.fen)
				for line in analysis_result.variations
			])
		self._focus_square_button(focused_square)
		self._announce("Returned to the previous engine variation position.")
		return True

	def _step_variation_forward(self) -> None:
		self._execute_semantic_action("analysis_next_line")

	def _step_variation_backward(self) -> None:
		self._execute_semantic_action("analysis_prev_line")

	def _return_from_line_preview(self) -> bool:
		viewer = self._variation_navigator
		if viewer is None:
			return False
		if self._restore_parent_preview():
			return True
		viewer.return_to_root()
		self._leave_variation()
		self.focus_selected_square()
		return True

	def _leave_variation(self) -> None:
		if self._variation_navigator is None:
			return
		self._variation_navigator = None
		self._preview_stack.clear()
		self._preview_analysis_result = None
		self._preliminary_analysis_result = None
		if self.controller.interaction_mode is InteractionMode.ANALYZE and self._analysis_branch is not None:
			self._analysis_square = self._selection_before_variation
		else:
			self.controller.select_square(self._selection_before_variation)
		self._restore_line_preview_mode()
		self._render_all()
		self._announce("Returned to the position where the line began.")

	def _restore_line_preview_mode(self) -> None:
		previous = getattr(self, "_line_preview_previous_mode", None)
		self._line_preview_previous_mode = None
		if previous is None or self.controller.interaction_mode is not InteractionMode.VIEW:
			return
		mode, selected_square, move_origin = previous
		try:
			result = self.workspace_session.dispatch(BoardCommand("mode_play" if mode is InteractionMode.PLAY else "mode_view"))
			if not result.accepted:
				self._announce(result.message or "Returned to View mode.")
				return
			self.controller.select_square(selected_square)
			if move_origin is not None:
				self.controller.select_move_origin(move_origin)
		except (PolicyError, ValueError, RuntimeError):
			self._announce("Returned to View mode because the previous Play mode is no longer available.")

	def _on_engine_selection_changed(self) -> None:
		if getattr(self, "_closing", False) or self.IsBeingDeleted():
			return
		self._refresh_engine_controls_from_store()
		self._apply_engine_configuration_change()

	def _shutdown_engine(self) -> None:
		if self._engine_shutdown:
			return
		self._engine_shutdown = True
		self._auto_analysis_requested = False
		lifecycle_state = getattr(self, "_workspace_lifecycle", None)
		try:
			if lifecycle_state is not None:
				lifecycle_state.begin_close()
		except WorkspaceTransitionError:
			log.exception("Could not begin workspace retirement")

		def attempt(description: str, step) -> None:
			# Closing must attempt every owned release: one failing cleanup step
			# cannot strand the rest of the workspace's resources.
			try:
				step()
			except Exception:
				log.exception("Workspace could not %s during shutdown", description)

		def close_position_source() -> None:
			if self._position_source is not None:
				self._position_source.close()
				self._position_source = None

		def close_analysis_jobs() -> None:
			self.analysis_job_manager.cancel_workspace(self._analysis_job_workspace_id)
			if self._owns_analysis_job_manager:
				self.analysis_job_manager.close()

		def shutdown_engine_process() -> None:
			def shutdown_engine() -> None:
				try:
					self.engine_controller.shutdown()
				except Exception:
					log.exception("Could not shut down the chess engine")

			try:
				self._engine_shutdown_thread = lifecycle.start(
					shutdown_engine,
					name="ChessBeaconEngineShutdown",
					owner="ui.workspace_dialog",
					essential=True,
				)
			except lifecycle.LifecycleClosed:
				self._engine_shutdown_thread = None
				shutdown_engine()

		attempt("unsubscribe engine settings", self._unsubscribe_engine_settings_subscription)
		attempt("unsubscribe engine selection", self._unsubscribe_engine_selection_subscription)
		attempt("retire its workspace lifecycle", self.workspace_session.close)
		attempt("close its position source", close_position_source)
		attempt("cancel and release analysis jobs", close_analysis_jobs)
		attempt("close its analysis orchestrator", self.analysis_orchestrator.close)
		attempt("unsubscribe policy revisions", self._unsubscribe_policy_revision)
		attempt("invalidate its speech session", lambda: self._speech.invalidate_session(self._speech_session_id))
		attempt("cancel its sound feedback", self._cancel_sound_feedback)
		attempt("stop its clock timer", self._clock_timer.Stop)
		attempt("unsubscribe its game events", self._unsubscribe_game_events)
		attempt("close its game controller", self.game_controller.close)
		attempt("close engine exploration", self.engine_exploration.close)
		attempt(
			"stop branch analysis",
			lambda: self._stop_branch_analysis(AnalysisCancellationReason.WORKSPACE_CLOSED),
		)
		attempt(
			"stop position analysis",
			lambda: self.engine_controller.stop_analysis(AnalysisCancellationReason.WORKSPACE_CLOSED),
		)
		attempt("close its displayed analysis source", self._displayed_analysis_source.close)
		attempt("shut down its engine process", shutdown_engine_process)
		attempt("close its online connections", self._shutdown_online)
		attempt(
			"finish its lifecycle",
			lambda: lifecycle_state.close() if lifecycle_state is not None else None,
		)

	def _unsubscribe_engine_settings_subscription(self) -> None:
		if getattr(self, "_unsubscribe_engine_settings", None) is not None:
			self._unsubscribe_engine_settings()
			self._unsubscribe_engine_settings = None

	def _unsubscribe_engine_selection_subscription(self) -> None:
		if getattr(self, "_unsub_engine_selection", None) is not None:
			self._unsub_engine_selection()
			self._unsub_engine_selection = None

	def _cancel_sound_feedback(self) -> None:
		if self._sound_feedback is not None:
			self._sound_feedback.cancel_workspace(self._speech_session_id)

	def _unsubscribe_game_events(self) -> None:
		for unsubscribe in self._game_unsubscribe:
			unsubscribe()

	def _shutdown_online(self) -> None:
		if self._online_closed:
			return
		for unsub in self._platform_unsubscribers:
			unsub()
		self._platform_unsubscribers.clear()
		self._prepare_account_activity_for_shutdown()
		self._seek_match_pending = False
		self._stop_seek_match_timer()
		self._online_closed = True
		self._operations.close()
		self._online_timer.Stop()
		self._cancel_online_submissions()
		self._close_online_connections()

	def _cancel_online_submissions(self) -> None:
		"""Cancel this dialog's runtime tasks: closing the activity ends their scope."""
		with self._online_workers_lock:
			pending = tuple(self._online_submissions)
			self._online_submissions.clear()
		for submission in pending:
			submission.cancel()

	def _prepare_account_activity_for_shutdown(self) -> None:
		if self._account_events is None or self._account_events.state is AccountConnectionState.CLOSED:
			return
		activity = self.controller.policy_service.account_activity
		if activity.authoritative:
			self.controller.policy_service.mark_account_activity_unknown()
		if not self._active_game_marker_is_current():
			self._active_game_guard_saved = False
			self._persist_active_game_marker()

	def _on_close(self, event: wx.CloseEvent) -> None:
		self._prepare_account_activity_for_shutdown()
		activity = self.controller.policy_service.account_activity
		marker_required = not (self._review_only or self._offline_only) and (
			bool(activity.active_game_ids) or (activity.relevant and not activity.authoritative)
		)
		if not event.CanVeto():
			if marker_required and not self._active_game_marker_is_current(activity):
				self._persist_active_game_marker()
			self._shutdown_engine()
			self._on_destroy(self)
			self.Destroy()
			return
		if marker_required and not self._active_game_marker_is_current(activity):
			self._persist_active_game_marker()
			activity = self.controller.policy_service.account_activity
			marker_required = bool(activity.active_game_ids) or (activity.relevant and not activity.authoritative)
			if marker_required and not self._active_game_marker_is_current(activity):
				event.Veto()
				self._announce(
					"Keep ChessBeacon open until Lichess account activity is reconciled because its protected state could not be saved."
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
