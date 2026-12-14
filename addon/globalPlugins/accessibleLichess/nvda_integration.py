from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from typing import ClassVar

import globalPluginHandler
import gui
import logHandler
import wx
from scriptHandler import script

from .accessible_lichess.application import lifecycle
from .accessible_lichess.application import runtime as runtime_module
from .accessible_lichess.application.activity_registry import ActivityRegistry
from .accessible_lichess.application.blocking import BlockingWorker
from .accessible_lichess.application.broadcast_browser import (
	BroadcastAccountState,
	BroadcastBrowserController,
	DiscoverySource,
)
from .accessible_lichess.application.broadcast_ports import ThreadBroadcastExecutor
from .accessible_lichess.application.diagnostics import DiagnosticEvent, DiagnosticKind, record_diagnostic
from .accessible_lichess.application.engine_manager import EngineManagerController
from .accessible_lichess.application.my_games import MyGamesController
from .accessible_lichess.application.operations import OperationCoordinator
from .accessible_lichess.application.position_sources import PGNReviewPositionSource
from .accessible_lichess.application.social import FriendsController
from .accessible_lichess.application.sound_coordinator import SoundCoordinator
from .accessible_lichess.application.workspace_lifecycle import WorkspacePhase
from .accessible_lichess.chess_core.pgn import PGNReview
from .accessible_lichess.controller.controller import ChessController
from .accessible_lichess.engine.catalogue import EngineCatalogue
from .accessible_lichess.engine.download import EngineHttpClient
from .accessible_lichess.engine.installation import EngineInstaller
from .accessible_lichess.engine.registry import EngineRegistry
from .accessible_lichess.engine.selection import EngineSelectionService
from .accessible_lichess.engine.settings import EngineSettingsStore
from .accessible_lichess.lichess.async_client import AsyncAuthenticatedLichessClient
from .accessible_lichess.lichess.async_streams import AsyncBroadcastRoundStreamService
from .accessible_lichess.lichess.auth import PUZZLE_SCOPES, RACER_SCOPES, REQUESTABLE_SCOPES, REQUIRED_SCOPES
from .accessible_lichess.lichess.broadcast_stream import BroadcastRoundStreamService
from .accessible_lichess.lichess.client import LichessClient
from .accessible_lichess.lichess.credentials import WindowsCredentialStore
from .accessible_lichess.lichess.persistent_store import StorageReadiness
from .accessible_lichess.lichess.streaming import retirement
from .accessible_lichess.lichess.sync_service import LichessPlatform
from .accessible_lichess.offline.archive import OfflineGameArchive
from .accessible_lichess.policies.capabilities import PolicyError
from .accessible_lichess.policies.service import PolicyService, decode_protected_account_marker
from .accessible_lichess.presentation.sound_feedback_service import SoundFeedbackService
from .accessible_lichess.presentation.speech import (
	AnnouncementCategory,
	AnnouncementPriority,
	FeedbackKind,
	SpeechCoordinator,
	announce_speech_text,
	resolve_board_feedback_levels,
)
from .accessible_lichess.puzzles.api import PuzzleApi
from .accessible_lichess.puzzles.offline_database import OfflinePuzzleHistory
from .accessible_lichess.sessions.broadcast_round import BroadcastRoundSession
from .accessible_lichess.ui.account_control_state import account_control_state_from_snapshot
from .accessible_lichess.ui.account_dialog import LichessAccountDialog
from .accessible_lichess.ui.broadcast_dialog import OfficialBroadcastsDialog
from .accessible_lichess.ui.engine_manager_dialog import EngineManagerDialog
from .accessible_lichess.ui.friends_dialog import FriendsDialog
from .accessible_lichess.ui.line_document_view import present_text_document
from .accessible_lichess.ui.main_menu import MainMenuDialog
from .accessible_lichess.ui.main_thread_watchdog import MainThreadWatchdog
from .accessible_lichess.ui.my_games_dialog import MyGamesDialog
from .accessible_lichess.ui.navigation import (
	Activity,
	ApplicationCoordinator,
	ContinueSource,
	NavigationModel,
	OngoingGameSummary,
	context_help_report,
	continue_game_choices,
)
from .accessible_lichess.ui.nvda_speech import deliver_speech_message as _deliver_speech_message
from .accessible_lichess.ui.puzzles_dialog import PuzzlesDialog
from .accessible_lichess.ui.settings_adapter import (
	create_broadcast_preferences as _create_broadcast_preferences,
)
from .accessible_lichess.ui.settings_adapter import (
	create_engine_settings_store,
	create_notification_preferences_store,
	create_sound_preferences_store,
	register_notification_config,
	register_puzzle_config,
)
from .accessible_lichess.ui.settings_adapter import (
	create_puzzle_training_preferences as _create_puzzle_training_preferences,
)
from .accessible_lichess.ui.settings_adapter import (
	register_broadcast_config as _register_broadcast_config,
)
from .accessible_lichess.ui.settings_adapter import register_engine_config as _register_engine_config
from .accessible_lichess.ui.sound_player import NVDAWaveSoundSink
from .accessible_lichess.ui.spectator_dialogs import WatchGameDialog, WatchLiveDialog
from .accessible_lichess.ui.workspace_dialog import ChessDialog
from .infrastructure.logging_diagnostics import LoggingDiagnosticSink

__all__ = [
	"ChessDialog",
	"GlobalPlugin",
	"LichessAccountDialog",
	"MyGamesDialog",
	"OfficialBroadcastsDialog",
	"WatchGameDialog",
	"WatchLiveDialog",
]


log = logHandler.log


# Diagnostic isolation switch: True keeps the add-on fully functional but uses
# the in-memory cache so the native redb module is never imported.
_FORCE_MEMORY_STORE = False


def _engines_data_dir() -> Path:
	"""Resolve per-user engine storage outside the add-on installation folder."""
	try:
		import globalVars  # type: ignore[import-not-found]

		config_path = getattr(getattr(globalVars, "appArgs", None), "configPath", None)
		if config_path:
			return Path(config_path) / "chessbeacon" / "engines"
	except ImportError:
		pass
	base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
	return Path(base) / "ChessBeacon" / "engines"


def _offline_games_data_dir() -> Path:
	"""Resolve completed local games beside other per-user ChessBeacon data."""
	return _engines_data_dir().parent / "offline_games"


def _puzzle_training_data_dir() -> Path:
	"""Resolve account-independent local puzzle history storage."""
	return _engines_data_dir().parent / "puzzles"


def _persistent_cache_db_path() -> Path | None:
	"""Resolve per-user storage outside the add-on installation folder."""
	if _FORCE_MEMORY_STORE:
		return None
	try:
		import globalVars  # type: ignore[import-not-found]

		config_path = getattr(getattr(globalVars, "appArgs", None), "configPath", None)
		if config_path:
			return Path(config_path) / "chessbeacon" / "lichess_cache.redb"
	except ImportError:
		pass
	base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
	return Path(base) / "ChessBeacon" / "lichess_cache.redb"


_TOTAL_SHUTDOWN_BUDGET_SECONDS = 3.0


def _remaining_budget(deadline: float, *, cap: float | None = None) -> float:
	remaining = max(0.0, deadline - monotonic())
	if cap is not None:
		return min(remaining, cap)
	return remaining


def _run_bounded_teardown(name: str, close: Callable[[], object], budget_seconds: float = 2.0) -> bool:
	"""Run one teardown step and wait at most ``budget_seconds`` for it to finish.

	Returns ``True`` only when teardown ran to completion inside the budget.
	"""
	if budget_seconds <= 0.0:
		log.warning("ChessBeacon shutdown: no remaining budget for %s", name)
		return False
	finished_cleanly = False

	def _runner() -> None:
		nonlocal finished_cleanly
		try:
			close()
			finished_cleanly = True
		except Exception:
			log.exception("Could not close %s during add-on termination", name)

	try:
		thread = lifecycle.start(
			_runner,
			name=f"ChessBeaconTeardown-{name}",
			owner="nvda.terminate",
			essential=True,
		)
	except lifecycle.LifecycleClosed:
		log.warning("ChessBeacon shutdown: %s teardown could not start; lifecycle closed", name)
		return False
	except Exception:
		log.exception("Could not start teardown for %s", name)
		return False
	thread.join(timeout=budget_seconds)
	if thread.is_alive():
		log.warning("ChessBeacon shutdown: %s did not finish within %.2f seconds", name, budget_seconds)
		return False
	return finished_cleanly


def _destroy_window_quietly(window) -> None:
	"""Destroy an owned window, tolerating NVDA having destroyed it already."""
	try:
		window.Destroy()
	except RuntimeError:
		pass


def _broadcast_stream_factory(platform):
	"""Return the stream factory for a broadcast round.

	With an application runtime and an asynchronous transport, the round stream
	runs as a coroutine task on the owned loop: closing it cancels the task and
	the socket read is interrupted immediately. Without them the synchronous
	reader is used, so the add-on still works in a composition root that has no
	runtime.
	"""
	transport = getattr(platform, "async_transport", None)
	runtime = getattr(platform, "runtime", None)
	if transport is None or runtime is None:
		return lambda client, round_id: BroadcastRoundStreamService(client, round_id)

	def factory(client, round_id):
		return AsyncBroadcastRoundStreamService(
			AsyncAuthenticatedLichessClient(transport, client.token),
			round_id,
			runtime,
		)

	return factory


def _app_main_loop_running() -> bool:
	"""True while NVDA's wx main loop is alive.

	During application exit the loop has already stopped, and NVDA itself ends
	modal dialogs ("ending modal ... during exit process"). Calling EndModal from
	our own EVT_CLOSE handler then asserts "Use ScheduleExit() on not running
	loop", so the queued close is skipped in that case.
	"""
	try:
		app = wx.GetApp()
		return bool(app is not None and app.IsMainLoopRunning())
	except Exception:  # noqa: BLE001 - wx may already be torn down here
		return False


def _request_window_close(window) -> None:
	"""Close an owned window from a fresh wx event, tolerating shutdown."""
	try:
		window.Close()
	except RuntimeError:
		pass


class _BroadcastAccountPortAdapter:
	"""Adapt centralized LichessAccountService to BroadcastAccountPort."""

	def __init__(self, account_service) -> None:
		self._account = account_service

	@property
	def account_id(self) -> str | None:
		return self._account.account_id

	@property
	def account_control_state(self):
		return account_control_state_from_snapshot(self._account.state())

	def authenticated_client(self):
		return self._account.authenticated_client()

	def connect_account(self) -> None:
		self._account.sign_in()

	def disconnect_account(self) -> None:
		self._account.sign_out()

	def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
		return self._account.subscribe(lambda _snapshot: listener())


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	"""Register the ChessBeacon main menu and own shared application services."""

	_WORKSPACE_MAIN = "main"
	_WORKSPACE_REVIEW = "review"
	_WORKSPACE_PUZZLE_REVIEW = "puzzle_review"
	_WORKSPACE_OFFLINE = "offline"
	_WORKSPACE_ACTIVITIES: ClassVar[dict] = {
		Activity.OFFLINE: _WORKSPACE_OFFLINE,
		Activity.SETTINGS: _WORKSPACE_OFFLINE,
		Activity.REVIEW_ANALYZE: _WORKSPACE_REVIEW,
		Activity.PUZZLE_ANALYSIS: _WORKSPACE_PUZZLE_REVIEW,
		Activity.ONLINE: _WORKSPACE_MAIN,
	}

	def __init__(self):
		super().__init__()
		_register_engine_config()
		_register_broadcast_config()
		register_notification_config()
		register_puzzle_config()
		# The registry is the one authority for which workspace instance belongs to
		# each activity. Factories keep native construction in this composition root;
		# the application registry never imports wxPython.
		self._workspace_registry: ActivityRegistry[ChessDialog] = ActivityRegistry(
			{
				self._WORKSPACE_MAIN: lambda: self._create_workspace(self._WORKSPACE_MAIN),
				self._WORKSPACE_REVIEW: lambda: self._create_workspace(self._WORKSPACE_REVIEW),
				self._WORKSPACE_PUZZLE_REVIEW: lambda: self._create_workspace(self._WORKSPACE_PUZZLE_REVIEW),
				self._WORKSPACE_OFFLINE: lambda: self._create_workspace(self._WORKSPACE_OFFLINE),
			},
			dispose=_destroy_window_quietly,
		)
		for activity, slot in self._WORKSPACE_ACTIVITIES.items():
			self._workspace_registry.register(activity, slot)
		self._menu: MainMenuDialog | None = None
		self._puzzles_window: PuzzlesDialog | None = None
		self._opening_main_menu = False
		self._watch_live_window: WatchLiveDialog | None = None
		self._broadcast_window: OfficialBroadcastsDialog | None = None
		self._my_games_window: MyGamesDialog | None = None
		self._friends_window: FriendsDialog | None = None
		self._last_friends_selection: str | None = None
		self._account_window: LichessAccountDialog | None = None
		self._navigation = NavigationModel()
		self._speech = SpeechCoordinator(
			verbosity=lambda: self._shared_engine_settings().verbosity,
		)
		self._sound_preferences = create_sound_preferences_store()
		self._notification_preferences = create_notification_preferences_store()
		self._sound_sink = NVDAWaveSoundSink(
			Path(__file__).parent / "sounds" / "chessbeacon",
			Path(__file__).parent / "sounds" / "packs",
			preferences_provider=self._sound_preferences.current,
		)
		self._sound_feedback = SoundFeedbackService(SoundCoordinator(self._sound_sink), self._sound_preferences)
		self._diagnostics = LoggingDiagnosticSink()
		self._account_policy_service: PolicyService | None = None
		self._policy_initial_unknown_rev: int | None = None
		self._policy_marker_loaded = False
		self._engine_settings: EngineSettingsStore | None = None
		self._engine_registry: EngineRegistry | None = None
		self._engine_selection: EngineSelectionService | None = None
		self._engine_catalogue: EngineCatalogue | None = None
		self._engine_http_client: EngineHttpClient | None = None
		self._engine_worker: BlockingWorker | None = None
		self._engine_manager: EngineManagerController | None = None
		self._engine_manager_window: EngineManagerDialog | None = None
		self._analysis_job_manager = None
		self._spectator_guard: ChessController | None = None
		self._platform: LichessPlatform | None = None
		self._menu_account_unsubscribe = None
		self._storage_readiness_unsub = None
		self._runtime_readiness_unsub = None
		self._coordinator: ApplicationCoordinator | None = None
		self._terminated = False
		self._runtime = runtime_module.runtime()
		self._lifecycle_generation = 1
		self._runtime_generation = 1
		try:
			self._runtime.set_diagnostic_sink(self._diagnostics)
			self._runtime_readiness_unsub = self._runtime.subscribe_readiness(self._on_runtime_readiness)
			self._lifecycle_generation = lifecycle.begin_application_generation()
			self._runtime.start(wait=False)
			self._runtime_generation = self._runtime.begin_generation()
			log.info(
				"ChessBeacon startup: lifecycle_generation=%d runtime_generation=%d %s",
				self._lifecycle_generation,
				self._runtime_generation,
				self._runtime.describe(),
			)
		except Exception:
			log.exception("ChessBeacon startup: could not start the application runtime")
		self._ui_watchdog = MainThreadWatchdog()
		self._ui_heartbeat = None
		self._ui_watchdog.start()
		self._schedule_ui_heartbeat()
		try:
			wx.CallAfter(self._warmup_platform_on_idle)
		except RuntimeError:
			pass

	def _on_runtime_readiness(self, snap) -> None:
		if snap.phase.value == "failed" and not self._terminated:
			log.error("ChessBeacon runtime failed to start: %s", snap.error or "unknown error")

	def _schedule_ui_heartbeat(self) -> None:
		"""Prove on a wx timer that the UI thread still dispatches work."""
		if self._terminated:
			return
		try:
			self._ui_watchdog.beat()
			self._ui_heartbeat = wx.CallLater(500, self._schedule_ui_heartbeat)
		except RuntimeError:
			# wx is shutting down; the watchdog stops with the plugin.
			pass

	def _warmup_platform_on_idle(self) -> None:
		if not self._terminated:
			try:
				self._ensure_platform()
			except Exception:
				log.exception("ChessBeacon startup warm-up failed")

	def _shared_engine_settings(self) -> EngineSettingsStore:
		if self._engine_settings is None:
			self._engine_settings = create_engine_settings_store()
		return self._engine_settings

	def _shared_engine_registry(self) -> EngineRegistry:
		if self._engine_registry is None:
			registry = EngineRegistry(_engines_data_dir())
			registry.reconcile()
			self._engine_registry = registry
		return self._engine_registry

	def _shared_engine_selection(self) -> EngineSelectionService:
		if self._engine_selection is None:
			selection = EngineSelectionService(
				self._shared_engine_registry(),
				self._shared_engine_settings(),
			)
			selection.migrate_legacy_settings()
			self._engine_selection = selection
		return self._engine_selection

	def _authorize_engine_probe(self) -> None:
		policy = self._account_policy()
		if policy.active_competitive_game_ids:
			raise PolicyError("Engine probing is deferred while an active competitive game is in progress.")

	def _retire_engine_across_dialogs(self, installation_id: str, executable_path: str) -> None:
		for dialog in self._workspaces():
			if dialog is not None:
				try:
					dialog.engine_service.retire_engine(
						installation_id=installation_id,
						path=executable_path,
					)
				except Exception:
					log.debug("Could not retire engine from dialog", exc_info=True)

	def _ensure_engine_manager(self) -> EngineManagerController:
		if self._engine_manager is None:
			registry = self._shared_engine_registry()
			selection = self._shared_engine_selection()
			catalogue = EngineCatalogue(_engines_data_dir() / "catalogue_cache.json")
			http_client = EngineHttpClient()
			worker = BlockingWorker("ChessBeacon engines", capacity=8)
			worker.start()
			installer = EngineInstaller(registry)
			self._engine_catalogue = catalogue
			self._engine_http_client = http_client
			self._engine_worker = worker
			self._runtime.add_shutdown_hook("engine_http_client", http_client.aclose)
			self._runtime.add_shutdown_hook("engine_worker", worker.aclose)
			self._engine_manager = EngineManagerController(
				registry=registry,
				selection=selection,
				catalogue=catalogue,
				installer=installer,
				http_client=http_client,
				runtime=self._runtime,
				blocking_worker=worker,
				authorize_probe=self._authorize_engine_probe,
				on_retire_engine=self._retire_engine_across_dialogs,
			)
		return self._engine_manager

	def _shared_analysis_job_manager(self):
		if self._analysis_job_manager is None:
			from .accessible_lichess.application.analysis_jobs import AnalysisJobManager

			self._analysis_job_manager = AnalysisJobManager(diagnostic_sink=self._diagnostics)
		return self._analysis_job_manager

	def _spectator_guard_controller(self) -> ChessController:
		if self._spectator_guard is None:
			self._spectator_guard = ChessController(policy_service=self._account_policy())
		return self._spectator_guard

	def _can_sign_out_message(self) -> str | None:
		main_workspace = self._workspace(self._WORKSPACE_MAIN)
		if (
			main_workspace is not None
			and main_workspace._game_session is not None
			and main_workspace._game_session.state.value == "playing"
		):
			return "Finish or resign from the active game before signing out."
		return None

	async def _load_policy_marker_async(
		self,
		platform: LichessPlatform,
		policy: PolicyService,
		expected_rev: int | None,
	) -> None:
		"""Load the Windows Credential Manager active-game marker off NVDA's UI thread."""
		try:
			stored = await platform.blocking.run_credential(
				WindowsCredentialStore("ChessBeacon/Lichess/ActiveGame").load
			)
			activity = decode_protected_account_marker(stored)
		except (OSError, ValueError):
			policy.mark_account_activity_unknown()
			return
		if activity.relevant:
			policy.restore_active_games(activity.active_game_ids)
		elif expected_rev is not None:
			policy.restore_never_connected_if_unchanged(expected_rev)

	def _on_storage_readiness(self, readiness: StorageReadiness) -> None:
		platform = self._platform
		if platform is None or self._terminated:
			return
		if readiness in {StorageReadiness.READY, StorageReadiness.DEGRADED_TO_MEMORY, StorageReadiness.FAILED}:
			log.info(
				"ChessBeacon persistent storage status=%s backend=%s degraded=%s",
				readiness.value,
				platform.store.backend_kind,
				platform.store.degraded_reason is not None,
			)
		if (
			readiness is StorageReadiness.DEGRADED_TO_MEMORY
			and platform.store.degraded_reason is not None
			and not getattr(self, "_cache_degraded_announced", False)
		):
			self._cache_degraded_announced = True
			log.warning("ChessBeacon cache degraded to memory: %s", platform.store.degraded_reason)
			try:
				wx.CallAfter(
					self._announce_application,
					"Local cache is unavailable. ChessBeacon will continue without saved online data.",
				)
			except RuntimeError:
				pass

	def _ensure_platform(self) -> LichessPlatform:
		if self._platform is None:
			db_path = _persistent_cache_db_path()
			policy = self._account_policy()
			self._platform = LichessPlatform(
				db_path=db_path,
				policy_service=policy,
				dispatch=lambda callback: wx.CallAfter(callback),
				can_sign_out_check=self._can_sign_out_message,
				runtime=self._runtime,
				defer_store_open=True,
			)
			self._storage_readiness_unsub = self._platform.subscribe_storage_readiness(
				self._on_storage_readiness
			)
			if not self._policy_marker_loaded:
				self._policy_marker_loaded = True
				expected_rev = self._policy_initial_unknown_rev
				platform = self._platform
				self._runtime.submit_quietly(
					lambda: self._load_policy_marker_async(platform, policy, expected_rev),
					name="ChessBeaconPolicyMarkerLoad",
					owner="nvda.startup",
				)
			self._platform.start_background_initialization()
		return self._platform

	@script(description="Open the ChessBeacon main menu", gesture="kb:NVDA+alt+c")
	def script_openChessBoard(self, gesture) -> None:
		if self._terminated:
			return
		try:
			wx.CallAfter(self._show_main_menu)
		except Exception:
			log.exception("Could not schedule the ChessBeacon main menu")
			self._announce_application("Unable to open the ChessBeacon main menu.")

	def _workspace(self, slot: str) -> ChessDialog | None:
		registry = getattr(self, "_workspace_registry", None)
		return None if registry is None else registry.instance(slot)

	def _workspaces(self) -> tuple[ChessDialog, ...]:
		registry = getattr(self, "_workspace_registry", None)
		return () if registry is None else registry.instances()

	def _create_workspace(self, slot: str) -> ChessDialog:
		"""Construct the native workspace that belongs to one registry slot."""
		review_only = slot in {self._WORKSPACE_REVIEW, self._WORKSPACE_PUZZLE_REVIEW}
		offline_only = slot == self._WORKSPACE_OFFLINE
		platform = self._ensure_platform()
		workspace = ChessDialog(
			gui.mainFrame,
			self._on_dialog_destroy,
			self._show_main_menu,
			self._show_context_help,
			self._speech,
			diagnostic_sink=self._diagnostics,
			policy_service=None if review_only or offline_only else self._account_policy(),
			review_only=review_only,
			offline_only=offline_only,
			sound_feedback=self._sound_feedback,
			sound_preferences=self._sound_preferences,
			notification_preferences=self._notification_preferences,
			lichess_platform=platform,
			engine_settings=self._shared_engine_settings(),
			analysis_job_manager=self._shared_analysis_job_manager(),
			engine_selection=self._shared_engine_selection(),
			offline_game_archive=OfflineGameArchive(_offline_games_data_dir()),
			on_manage_engines=lambda: self._open_chess_engines_modal(workspace),
		)
		return workspace

	def _active_workspace_for_current_activity(self) -> ChessDialog | None:
		return self._workspace_registry.resolve(self._navigation.current_activity)

	def _show_main_menu(self) -> None:
		if self._terminated or self._opening_main_menu:
			return
		self._opening_main_menu = True
		try:
			modal = self._active_modal_dialog()
			if modal is not None:
				modal.Raise()
				return
			platform = self._ensure_platform()
			frame = gui.mainFrame
			frame.prePopup()
			try:
				self._present_main_menu(frame, platform)
			finally:
				frame.postPopup()
		except Exception:
			log.exception("Could not show the ChessBeacon main menu")
			self._announce_application("Unable to open the ChessBeacon main menu.")
		finally:
			self._opening_main_menu = False

	def _active_modal_dialog(self) -> wx.Dialog | None:
		"""Find the enabled modal dialog owned by this add-on, including nested dialogs."""
		registry = getattr(self, "_workspace_registry", None)
		workspaces = () if registry is None else registry.instances()
		roots = (
			self._menu, getattr(self, "_puzzles_window", None), *workspaces,
			self._account_window, self._my_games_window, getattr(self, "_friends_window", None),
			self._watch_live_window,
			self._broadcast_window, self._engine_manager_window,
		)
		for dialog in wx.GetTopLevelWindows():
			if not isinstance(dialog, wx.Dialog) or not dialog.IsModal() or not dialog.IsEnabled():
				continue
			window = dialog
			while window is not None:
				if any(window is root for root in roots):
					return dialog
				window = window.GetParent()
		return None

	def _present_main_menu(self, frame: wx.Window, platform: LichessPlatform) -> None:
		if self._menu is None:
			self._menu = MainMenuDialog(
				frame,
				self._activate_menu_item,
				self._return_from_menu,
				self._on_menu_destroy,
			)
			self._menu_account_unsubscribe = platform.account_service.subscribe(
				lambda snap: wx.CallAfter(self._update_menu_account_snapshot, snap)
			)
			self._coordinator = ApplicationCoordinator(
				self._navigation,
				self._menu,
				self._active_workspace_for_current_activity(),
			)
		if self._menu.IsShown():
			self._menu.Raise()
			self._menu.focus()
			return
		self._menu.set_account_snapshot(platform.account_service.state())
		self._coordinator.show_menu()
		self._menu.set_return_action(self._navigation.can_return_to_previous_activity)

	def _update_menu_account_snapshot(self, snapshot) -> None:
		if self._menu is not None and not self._terminated:
			self._menu.set_account_snapshot(snapshot)

	def _return_from_menu(self) -> None:
		if self._menu is None or self._coordinator is None:
			return
		if not self._navigation.can_return_to_previous_activity:
			self._menu.hide()
			return
		self._coordinator.return_to_previous_activity()

	def _activate_menu_item(self, activity: Activity) -> None:
		if activity is Activity.PUZZLES:
			self._open_puzzles()
		elif activity is Activity.CONTINUE_GAME:
			self._continue_game()
		elif activity is Activity.MY_GAMES:
			self._open_my_games()
		elif activity is Activity.FRIENDS:
			self._open_friends()
		elif activity is Activity.LICHESS_ACCOUNT:
			self._open_lichess_account()
		elif activity is Activity.WATCH_LIVE:
			self._watch_live()
		elif activity is Activity.OFFICIAL_BROADCASTS:
			self._browse_official_broadcasts()
		elif activity is Activity.CHESS_ENGINES:
			self._open_chess_engines()
		elif activity is Activity.HELP:
			self._show_context_help(Activity.MAIN_MENU)
		else:
			self._show_workspace(activity)

	def _open_puzzles(self) -> None:
		if self._terminated or self._menu is None:
			return
		if self._puzzles_window is not None:
			if self._puzzles_window.IsShown():
				self._puzzles_window.Raise()
			else:
				self._announce_application("Return to puzzle in Review & Analyze to resume the active session.")
			return
		dialog: PuzzlesDialog | None = None
		handed_off = False
		try:
			platform = self._ensure_platform()
			self._navigation.open(Activity.PUZZLES)
			self._menu.hide()
			api = PuzzleApi(LichessClient(), platform.account_service.authenticated_client())
			dialog = PuzzlesDialog(
				gui.mainFrame,
				api,
				self._announce_application,
				preferences=_create_puzzle_training_preferences(),
				offline_history=OfflinePuzzleHistory(_puzzle_training_data_dir() / "offline_history.json"),
				account_context=lambda: (
					platform.account_service.account_id,
					platform.account_service.session_generation,
				),
				verbosity=lambda: self._speech.verbosity,
				speech=self._speech,
				announce_feedback=self._announce_puzzle_feedback,
			)
			self._puzzles_window = dialog
			dialog.set_authorize_callback(lambda: self._authorize_puzzle_access(dialog))
			dialog.set_racer_callback(lambda: self._authorize_and_create_puzzle_racer(dialog))
			request = dialog.start()
			if request is not None:
				handed_off = self._show_puzzle_analysis(dialog, request)
		except Exception:
			log.exception("Could not open Puzzles")
			if not self._terminated:
				self._announce_application("Unable to open Puzzles.")
		finally:
			if not handed_off:
				self._finish_puzzle_activity(dialog)

	def _show_puzzle_analysis(self, dialog: PuzzlesDialog, request) -> bool:
		try:
			review = PGNReview.from_text(request.pgn)
		except ValueError:
			self._announce_application("Could not prepare the puzzle review.")
			return False
		if not self._show_workspace(Activity.PUZZLE_ANALYSIS, setup_new_game=False):
			return False
		workspace = self._workspace(self._WORKSPACE_PUZZLE_REVIEW)
		if workspace is None:
			self._announce_application("Could not open the puzzle analysis workspace.")
			return False
		try:
			workspace.controller.load_review(review)
			pgn_source = PGNReviewPositionSource(review, fork_review=False)
			workspace._bind_position_source(pgn_source, pgn_source)
			workspace._render_all()
			workspace.focus_selected_square()
		except (PolicyError, ValueError, RuntimeError):
			log.exception("Could not load puzzle %s in Review & Analyze", request.puzzle_id)
			workspace.set_temporary_return_action(None)
			workspace.hide()
			self._announce_application("Could not load the puzzle in Review & Analyze.")
			return False

		def return_to_puzzle() -> None:
			workspace.set_temporary_return_action(None)
			workspace.hide()
			self._navigation.back()
			request_after_review = dialog.start()
			if (
				request_after_review is not None
				and not self._terminated
				and self._show_puzzle_analysis(dialog, request_after_review)
			):
				return
			self._finish_puzzle_activity(dialog)

		workspace.set_temporary_return_action(return_to_puzzle)
		self._announce_application(
			f"Puzzle {request.puzzle_id} is open in Review & Analyze. Use Return to puzzle to resume training."
		)
		return True

	def _finish_puzzle_activity(self, dialog: PuzzlesDialog | None) -> None:
		if dialog is not None:
			self._puzzles_window = None
			_destroy_window_quietly(dialog)
		if self._navigation.current_activity is not Activity.MAIN_MENU:
			self._navigation.close_current_dialog()
		if self._menu is not None and not self._terminated:
			self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
			self._menu.show()
			wx.CallAfter(self._menu.focus)

	def _authorize_puzzle_access(self, dialog: PuzzlesDialog) -> None:
		platform = self._ensure_platform()
		account = platform.account_service
		self._announce_application("Opening Lichess to authorize puzzle training and result submission.")

		def authorized(snapshot) -> None:
			if not self._terminated and not dialog._closed:
				missing = sorted(set(PUZZLE_SCOPES) - set(snapshot.granted_scopes))
				wx.CallAfter(
					dialog.set_api,
					PuzzleApi(LichessClient(), account.authenticated_client()),
					tuple(missing),
				)

		def failed(message: str) -> None:
			if not self._terminated and not dialog._closed:
				self._announce_application(message)

		account.reauthorize(on_success=authorized, on_failure=failed)

	def _authorize_and_create_puzzle_racer(self, dialog: PuzzlesDialog) -> None:
		platform = self._ensure_platform()
		account = platform.account_service
		snapshot = account.state()
		if snapshot.is_verified and set(RACER_SCOPES) <= snapshot.granted_scopes:
			dialog.create_puzzle_racer(PuzzleApi(LichessClient(), account.authenticated_client()))
			return
		self._announce_application("Opening Lichess to authorize the optional Puzzle Racer permission.")

		def authorized(updated_snapshot) -> None:
			if self._terminated or dialog._closed:
				return
			missing = sorted(set(RACER_SCOPES) - set(updated_snapshot.granted_scopes))
			if missing:
				self._announce_application("Lichess did not grant " + ", ".join(missing) + ".")
				return
			wx.CallAfter(
				dialog.create_puzzle_racer,
				PuzzleApi(LichessClient(), account.authenticated_client()),
			)

		def failed(message: str) -> None:
			if not self._terminated and not dialog._closed:
				self._announce_application(message)

		requested = set(snapshot.granted_scopes) | set(REQUIRED_SCOPES) | set(RACER_SCOPES)
		racer_scopes = tuple(scope for scope in REQUESTABLE_SCOPES if scope in requested)
		account.reauthorize(on_success=authorized, on_failure=failed, scopes=racer_scopes)

	def _account_policy(self) -> PolicyService:
		if self._account_policy_service is None:
			policy = PolicyService(diagnostic_sink=self._diagnostics)
			# Conservative placeholder until the credential worker reads any persisted active-game marker.
			policy.mark_account_activity_unknown()
			self._policy_initial_unknown_rev = policy.revision
			self._account_policy_service = policy
		return self._account_policy_service

	def _active_analysis_engine_ids(self) -> tuple[str, ...]:
		ids: list[str] = []
		for dialog in self._workspaces():
			if dialog is not None and dialog.engine_service.active_search_id is not None:
				opts = dialog._engine_options_from_controls()
				if opts.installation_id:
					ids.append(opts.installation_id)
		return tuple(ids)

	def _active_opponent_engine_ids(self) -> tuple[str, ...]:
		ids: list[str] = []
		for dialog in (self._workspace(self._WORKSPACE_MAIN), self._workspace(self._WORKSPACE_OFFLINE)):
			if dialog is not None and dialog.engine_opponent_controller is not None:
				opts = dialog.session.settings.engine_options
				if opts is not None and opts.installation_id:
					ids.append(opts.installation_id)
		return tuple(ids)

	def _cancel_active_analyses(self) -> None:
		for dialog in self._workspaces():
			if dialog is not None:
				dialog.engine_controller.stop_analysis()
				dialog.engine_service.stop_analysis()

	def _open_chess_engines_modal(self, parent: wx.Window) -> None:
		if self._terminated:
			return
		manager = self._ensure_engine_manager()
		dialog = EngineManagerDialog(
			parent,
			manager,
			on_back=lambda: dialog.EndModal(wx.ID_CANCEL) if dialog.IsModal() else dialog.Hide(),
			announce=self._announce_application,
			active_analysis_ids=self._active_analysis_engine_ids,
			active_opponent_ids=self._active_opponent_engine_ids,
			cancel_active_analysis=self._cancel_active_analyses,
		)
		self._engine_manager_window = dialog
		try:
			dialog.ShowModal()
		finally:
			_destroy_window_quietly(dialog)
			self._engine_manager_window = None

	def _open_chess_engines(self) -> None:
		if self._terminated or self._menu is None:
			return
		try:
			self._navigation.open(Activity.CHESS_ENGINES)
			self._menu.hide()
			self._open_chess_engines_modal(gui.mainFrame)
		except Exception:
			log.exception("Could not open Chess Engines")
			if not self._terminated:
				self._announce_application("Unable to open Chess Engines.")
		finally:
			if self._navigation.current_activity is Activity.CHESS_ENGINES:
				self._navigation.close_current_dialog()
			if self._menu is not None and not self._terminated:
				self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
				self._menu.show()
				# Let the modal window finish activating before the menu reclaims focus.
				wx.CallAfter(self._menu.focus)

	def _open_lichess_account(self) -> None:
		if self._terminated or self._menu is None:
			return
		try:
			platform = self._ensure_platform()
			self._navigation.open(Activity.LICHESS_ACCOUNT)
			self._menu.hide()
			dialog = LichessAccountDialog(
				gui.mainFrame,
				platform.account_service,
				self._speech,
			)
			self._account_window = dialog
			try:
				dialog.ShowModal()
			finally:
				_destroy_window_quietly(dialog)
				self._account_window = None
		except Exception:
			log.exception("Could not open the Lichess Account dialog")
			if not self._terminated:
				self._announce_application("Unable to open Lichess Account.")
		finally:
			if self._navigation.current_activity is Activity.LICHESS_ACCOUNT:
				self._navigation.close_current_dialog()
			if self._menu is not None and not self._terminated:
				self._menu.set_account_snapshot(self._ensure_platform().account_service.state())
				self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
				self._menu.show()
				# Let the modal window finish activating before the menu reclaims focus.
				wx.CallAfter(self._menu.focus)

	def _open_my_games(self) -> None:
		if self._terminated or self._menu is None:
			return
		opened_review = False
		try:
			platform = self._ensure_platform()
			self._navigation.open(Activity.MY_GAMES)
			self._menu.hide()
			controller = MyGamesController(
				platform.account_service,
				platform.completed_games,
				platform.game_exports,
				OperationCoordinator("my-games"),
				ThreadBroadcastExecutor(lambda callback: wx.CallAfter(callback)),
				runtime=platform.runtime,
				dispatch=lambda callback: wx.CallAfter(callback),
			)

			def _open_parsed_review(review: PGNReview) -> None:
				nonlocal opened_review
				if not self._show_workspace(Activity.REVIEW_ANALYZE, setup_new_game=False):
					return
				review_workspace = self._workspace(self._WORKSPACE_REVIEW)
				if review_workspace is not None:
					try:
						review_workspace.controller.load_review(review)
					except (PolicyError, ValueError, RuntimeError) as error:
						self._announce_application(f"Could not open game in Review & Analyze: {error}")
						return
					pgn_source = PGNReviewPositionSource(review, fork_review=False)
					review_workspace._bind_position_source(pgn_source, pgn_source)
					review_workspace._render_all()
					review_workspace.focus_selected_square()
					opened_review = True

			def open_game_for_review(_game_id: str, pgn_text: str) -> None:
				try:
					review = PGNReview.from_text(pgn_text)
				except ValueError as error:
					self._announce_application(f"Could not parse game PGN: {error}")
					return
				_open_parsed_review(review)

			def open_review_for_review(_game_id: str, _pgn_text: str, review: PGNReview) -> None:
				_open_parsed_review(review)

			dialog = MyGamesDialog(
				gui.mainFrame,
				controller,
				self._speech,
				on_open_pgn=open_game_for_review,
				on_open_review=open_review_for_review,
				on_open_account=self._open_lichess_account,
			)
			self._my_games_window = dialog
			try:
				dialog.ShowModal()
			finally:
				_destroy_window_quietly(dialog)
				self._my_games_window = None
		except Exception:
			log.exception("Could not open My Games")
			if not self._terminated:
				self._announce_application("Unable to open My Games.")
		finally:
			if not opened_review:
				if self._navigation.current_activity is Activity.MY_GAMES:
					self._navigation.close_current_dialog()
				if self._menu is not None and not self._terminated:
					self._menu.set_account_snapshot(self._ensure_platform().account_service.state())
					self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
					self._menu.show()
					# Let the modal window finish activating before the menu reclaims focus.
					wx.CallAfter(self._menu.focus)

	def _open_friends(self) -> None:
		"""Open Friends modally; watching a game returns to the same selection."""
		if self._terminated or self._menu is None:
			return
		try:
			platform = self._ensure_platform()
			self._navigation.open(Activity.FRIENDS)
			self._menu.hide()
			selected_id = self._last_friends_selection
			while not self._terminated:
				controller = FriendsController(platform.account_service, platform.social)
				if selected_id:
					controller.select(selected_id)
				dialog = FriendsDialog(
					gui.mainFrame,
					controller,
					self._speech,
					on_open_account=self._open_lichess_account,
					on_authorize=self._authorize_friends,
					notification_preferences=self._notification_preferences,
					game_active=self._friends_game_active,
				)
				self._friends_window = dialog
				try:
					dialog.ShowModal()
				finally:
					selected_id = controller.state().selected_id
					self._last_friends_selection = selected_id
					dialog.dispose()
					_destroy_window_quietly(dialog)
					self._friends_window = None
				action = dialog.chosen_action
				if action is None:
					break
				if action[0] == "watch":
					if not self._watch_public_game(action[1]):
						break
					continue
				if action[0] == "challenge":
					self._open_online_challenge(action[1])
					break
		except Exception:
			log.exception("Could not open Friends and Following")
			if not self._terminated:
				self._announce_application("Unable to open Friends and Following.")
		finally:
			if self._navigation.current_activity is Activity.FRIENDS:
				self._navigation.close_current_dialog()
			if self._menu is not None and not self._terminated:
				self._menu.set_account_snapshot(self._ensure_platform().account_service.state())
				self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
				self._menu.show()
				# Let the modal window finish activating before the menu reclaims focus.
				wx.CallAfter(self._menu.focus)

	def _friends_game_active(self) -> bool:
		workspace = self._workspace_registry.instance(self._WORKSPACE_MAIN)
		return bool(getattr(workspace, "_current_game_id", None))

	def _authorize_friends(self) -> None:
		"""Request the social scopes again without disturbing existing gameplay."""
		platform = self._ensure_platform()
		account = platform.account_service
		self._announce_application(
			"Opening Lichess to request permission to read followed players and change relationships."
		)

		def failed(message: str) -> None:
			if not self._terminated:
				self._announce_application(message)

		account.reauthorize(on_failure=failed)

	def _watch_public_game(self, game_id: str) -> bool:
		"""Open one public game in the existing spectator workspace."""
		try:
			platform = self._ensure_platform()
			viewer = WatchGameDialog(
				gui.mainFrame,
				game_id,
				self._spectator_guard_controller(),
				self._shared_engine_settings(),
				self._speech,
				analysis_job_manager=self._shared_analysis_job_manager(),
				sound_feedback=self._sound_feedback,
				spectator_stream_factory=platform.spectator_stream,
				engine_selection=self._shared_engine_selection(),
				on_manage_engines=self._open_chess_engines_modal,
			)
			try:
				viewer.ShowModal()
			finally:
				_destroy_window_quietly(viewer)
			return not self._terminated
		except Exception:
			log.exception("Could not open the followed player's game")
			if not self._terminated:
				self._announce_application("That game could not be opened. It may have finished.")
			return True

	def _open_online_challenge(self, username: str) -> None:
		"""Open Play Online with the challenge editor prefilled for a known player."""
		if not self._show_workspace(Activity.ONLINE):
			return
		workspace = self._workspace_registry.instance(self._WORKSPACE_MAIN)
		if workspace is not None:
			workspace.show_challenge_for(username)

	def _watch_live(self) -> None:
		if self._terminated or self._menu is None:
			return
		try:
			platform = self._ensure_platform()
			self._navigation.open(Activity.WATCH_LIVE)
			self._menu.hide()
			browser = WatchLiveDialog(
				gui.mainFrame,
				self._spectator_guard_controller(),
				self._shared_engine_settings(),
				self._speech,
				analysis_job_manager=self._shared_analysis_job_manager(),
				cache=platform.memory_cache,
				sound_feedback=self._sound_feedback,
				arena_repository=platform.arena,
				game_exports=platform.game_exports,
				spectator_stream_factory=platform.spectator_stream,
				tournament_discovery=platform.tournament_discovery,
				engine_selection=self._shared_engine_selection(),
				on_manage_engines=self._open_chess_engines_modal,
			)
			self._watch_live_window = browser
			try:
				browser.ShowModal()
			finally:
				_destroy_window_quietly(browser)
				self._watch_live_window = None
		except Exception:
			log.exception("Could not open the Watch Live tournament browser")
			if not self._terminated:
				self._announce_application("Unable to open Watch Live.")
		finally:
			if self._navigation.current_activity is Activity.WATCH_LIVE:
				self._navigation.close_current_dialog()
			if self._menu is not None and not self._terminated:
				self._menu.set_account_snapshot(self._ensure_platform().account_service.state())
				self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
				self._menu.show()
				# Let the modal window finish activating before the menu reclaims focus.
				wx.CallAfter(self._menu.focus)

	def _browse_official_broadcasts(self) -> None:
		if self._terminated or self._menu is None:
			return
		try:
			platform = self._ensure_platform()
			self._navigation.open(Activity.OFFICIAL_BROADCASTS)
			self._menu.hide()
			public_discovery = platform.broadcasts.make_discovery_port()

			def authenticated_discovery_factory(client, account_id):
				return platform.broadcasts.make_discovery_port(client, account_id)

			def async_discovery_factory(client, account_id):
				# The coroutine client needs the token the signed-in account holds;
				# without one (or without a runtime) the browser keeps the thread
				# path, so this returning None is a supported answer.
				return platform.async_broadcast_discovery(getattr(client, "token", None), account_id)

			executor = ThreadBroadcastExecutor(lambda callback: wx.CallAfter(callback))

			def load_confirmed_round(client, account_id, round_id):
				discovery = authenticated_discovery_factory(client, account_id)
				return discovery.get_round_pgn(round_id, force_refresh=True)

			def load_round_details(client, account_id, round_id):
				# The round-detail payload carries the server's own elapsed think time
				# for the side to move, which anchors the broadcast clock without
				# guessing from the local arrival time of a PGN update.
				discovery = authenticated_discovery_factory(client, account_id)
				return discovery.get_round(round_id, force_refresh=True)

			round_session = BroadcastRoundSession(
				_broadcast_stream_factory(platform),
				pgn_loader=load_confirmed_round,
				details_loader=load_round_details,
				executor=executor,
			)
			account_port = _BroadcastAccountPortAdapter(platform.account_service)
			controller = BroadcastBrowserController(
				public_discovery,
				OperationCoordinator("official-broadcast-browser"),
				executor=executor,
				account=BroadcastAccountState(
					account_id=platform.account_service.account_id,
					client=platform.account_service.authenticated_client(),
				),
				account_port=account_port,
				authenticated_discovery_factory=authenticated_discovery_factory,
				round_session=round_session,
				runtime=platform.runtime,
				dispatch=lambda callback: wx.CallAfter(callback),
				async_discovery_factory=async_discovery_factory,
			)
			cached_index = platform.broadcasts.official_index_snapshot()
			if cached_index.has_value and cached_index.items:
				controller.set_events(cached_index.items, source=DiscoverySource.PUBLIC_INDEX)

			guard_controller = self._spectator_guard_controller()
			engine_settings = self._shared_engine_settings()
			job_manager = self._shared_analysis_job_manager()
			browser = OfficialBroadcastsDialog(
				gui.mainFrame,
				controller,
				self._speech,
				preferences=_create_broadcast_preferences(),
				viewer_factory=lambda parent, game, active_round, on_retry: WatchGameDialog(
					parent,
					game.game_id,
					guard_controller,
					engine_settings,
					self._speech,
					broadcast_game=game,
					broadcast_session=active_round,
					analysis_job_manager=job_manager,
					on_retry_broadcast=on_retry,
					sound_feedback=self._sound_feedback,
					engine_selection=self._shared_engine_selection(),
					on_manage_engines=self._open_chess_engines_modal,
				),
			)
			self._broadcast_window = browser
			try:
				browser.ShowModal()
			finally:
				_destroy_window_quietly(browser)
				self._broadcast_window = None
		except Exception:
			log.exception("Could not open the official broadcasts browser")
			if not self._terminated:
				self._announce_application("Unable to open official broadcasts.")
		finally:
			if self._navigation.current_activity is Activity.OFFICIAL_BROADCASTS:
				self._navigation.close_current_dialog()
			if self._menu is not None and not self._terminated:
				self._menu.set_account_snapshot(self._ensure_platform().account_service.state())
				self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
				self._menu.show()
				# Let the modal window finish activating before the menu reclaims focus.
				wx.CallAfter(self._menu.focus)

	def _show_workspace(self, activity: Activity, *, setup_new_game: bool = True) -> bool:
		if self._terminated:
			return False
		created_workspace = False
		workspace: ChessDialog | None = None
		try:
			slot = self._workspace_registry.slot_for(activity)
			if slot is None:
				log.error("Activity %s has no workspace slot", activity.value)
				return False
			workspace = self._workspace_registry.instance(slot)
			if workspace is not None and not getattr(workspace, "workspace_is_reusable", True):
				# A cached workspace that already retired cannot be presented again;
				# retire it and let the cache clear so this attempt builds a fresh one.
				self._workspace_registry.retire(slot)
				workspace = None
			if workspace is None:
				workspace = self._workspace_registry.get_or_create(activity)
				created_workspace = True
			if self._coordinator is None:
				if self._menu is None:
					self._show_main_menu()
				if self._menu is None:
					return False
				self._coordinator = ApplicationCoordinator(self._navigation, self._menu, workspace)
			else:
				self._coordinator.set_workspace(workspace)
			self._coordinator.open_activity(activity, setup_new_game=setup_new_game)
		except Exception:
			log.exception(f"Could not open ChessBeacon activity {activity.value}")
			# A workspace whose activation failed part-way cannot be reused, and a
			# newly created one must not be cached half-initialized. A cached
			# workspace that merely failed a non-lifecycle refresh (for example an
			# online list reload) keeps its live session for the next attempt.
			if created_workspace or getattr(workspace, "workspace_phase", None) is WorkspacePhase.FAILED:
				self._discard_failed_workspace(workspace)
				if self._coordinator is not None and self._coordinator.workspace is workspace:
					self._coordinator.set_workspace(None)
			self._navigation.close_current_dialog()
			self._show_main_menu()
			self._announce_application("Unable to open that ChessBeacon activity.")
			return False
		return True

	def _discard_failed_workspace(self, workspace: ChessDialog | None) -> None:
		"""Retire a workspace whose open sequence raised, instead of caching it.

		A dialog that fails to finish opening is already partially transitioned:
		its constructor started the clock and online timers, and ``show_activity``
		may have switched the notebook page and recorded the activity before the
		failure. Keeping it cached means every later attempt reuses that state and
		fails the same way, and letting it live means timer callbacks keep running
		against a window that is never shown.
		"""
		if workspace is None:
			return
		try:
			slot = self._workspace_registry.slot_of(workspace)
			if slot is not None:
				self._workspace_registry.retire(slot)
			else:
				_destroy_window_quietly(workspace)
		except Exception:  # closing a half-built window must not raise
			log.warning("Could not destroy a workspace that failed to open", exc_info=True)

	def _help_parent(self, activity: Activity):
		if activity is Activity.MAIN_MENU:
			return self._menu
		registry = getattr(self, "_workspace_registry", None)
		preferred_slot = getattr(self, "_WORKSPACE_ACTIVITIES", {}).get(activity)
		preferred = (
			registry.instance(preferred_slot)
			if registry is not None and preferred_slot is not None
			else None
		)
		workspaces = () if registry is None else registry.instances()
		for dialog in (preferred, *workspaces):
			if dialog is not None and dialog.IsShown():
				return dialog
		return self._menu

	def _show_context_help(self, activity: Activity) -> None:
		parent = self._help_parent(activity)
		prior_focus = wx.Window.FindFocus()
		present_text_document(context_help_report(activity), self._announce_application, parent=parent)
		if (
			activity is Activity.MAIN_MENU
			and self._menu is not None
			and self._menu.IsShown()
			and prior_focus is None
		):
			wx.CallAfter(self._menu.focus)

	def _announce_application(self, text: str) -> None:
		announce_speech_text(
			self._speech,
			text,
			lambda message: _deliver_speech_message(message, AnnouncementPriority.NORMAL),
			source="application",
			category=AnnouncementCategory.APPLICATION_STATE,
			priority=AnnouncementPriority.NORMAL,
		)

	def _announce_puzzle_feedback(self, text: str, kind: FeedbackKind, session_id: str) -> None:
		category, priority = resolve_board_feedback_levels(kind=kind)
		announce_speech_text(
			self._speech,
			text,
			lambda message: _deliver_speech_message(message, priority),
			source="chess-puzzle",
			category=category,
			priority=priority,
			session_id=session_id,
		)

	def _continue_game(self) -> None:
		platform = self._ensure_platform()
		dialog = self._workspace(self._WORKSPACE_MAIN)
		offline_workspace = self._workspace(self._WORKSPACE_OFFLINE)
		offline_session_available = False
		active_online_game_id = None
		account_connected = platform.account_service.state().is_verified
		online_games: tuple[OngoingGameSummary, ...] = ()
		if offline_workspace is not None:
			local = offline_workspace.session
			offline_session_available = (
				not local.settings.analysis_only
				and local.snapshot.status.value in ("active", "paused", "engineError")
			)
		if (
			dialog is not None
			and dialog._current_game_id is not None
			and dialog._game_session is not None
			and dialog._game_session.snapshot is not None
		):
			active_online_game_id = dialog._current_game_id
		active_snap = platform.active_games.snapshot()
		if active_snap.has_value:
			online_games = tuple(
				OngoingGameSummary(
					game.game_id,
					game.opponent,
					game.color,
					game.variant,
					game.rated,
					game.is_my_turn,
				)
				for game in active_snap.items
			)
		elif dialog is not None:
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
		if choice.source is ContinueSource.CONNECT_ACCOUNT:
			self._open_lichess_account()
			return
		activity = (
			Activity.ONLINE
			if choice.source in (
				ContinueSource.ONLINE_GAME,
				ContinueSource.CONNECT_ACCOUNT,
				ContinueSource.CHECK_ONLINE_GAMES,
			)
			else Activity.OFFLINE
		)
		if not self._show_workspace(activity, setup_new_game=False):
			return
		main_workspace = self._workspace(self._WORKSPACE_MAIN)
		offline_workspace = self._workspace(self._WORKSPACE_OFFLINE)
		if choice.source is ContinueSource.ONLINE_GAME and choice.game_id is not None and main_workspace is not None:
			main_workspace.continue_online_game(choice.game_id)
		elif choice.source is ContinueSource.SAVED_PGN and offline_workspace is not None:
			offline_workspace._resume_pgn()
		elif choice.source is ContinueSource.CHECK_ONLINE_GAMES and main_workspace is not None:
			main_workspace.refresh_account_lists()

	def _on_dialog_destroy(self, dialog: ChessDialog) -> None:
		registry = getattr(self, "_workspace_registry", None)
		slot = None if registry is None else registry.slot_of(dialog)
		if slot is not None:
			registry.drop(slot)
		if self._coordinator is not None and self._coordinator.workspace is dialog:
			self._navigation.close_current_dialog()
			self._coordinator.set_workspace(None)

	def _on_menu_destroy(self, menu: wx.Window) -> None:
		if self._menu_account_unsubscribe is not None:
			self._menu_account_unsubscribe()
			self._menu_account_unsubscribe = None
		if self._menu is menu:
			self._menu = None
			self._coordinator = None

	def terminate(self) -> None:
		"""NVDA's teardown entry point: it must never raise.

		NVDA calls this from its add-on disable/install path. An exception that
		escaped here used to reach a wx callback, and a fatal user-callback
		exception (``0xc000041d`` in ``wxmsw32u_core``) is exactly what the crash
		records show moments after an add-on was installed. Every step below is
		individually guarded so one failure cannot skip the rest; this outer guard
		exists so no *unguarded* step (or a failure in a guard itself) can leave the
		host with a half-unloaded plugin.
		"""
		try:
			self._terminate_unchecked()
		except BaseException:  # noqa: BLE001 - termination must never propagate
			# Nothing may escape into NVDA's add-on management path. If even the
			# logger is unusable (NVDA is already shutting down), there is nothing
			# left to report to.
			try:
				log.exception("ChessBeacon add-on termination failed; the plugin is unloaded anyway")
			except BaseException:  # noqa: BLE001 - a failing logger is not fatal here
				# A logger that fails while NVDA exits cannot be reported to; the
				# finally clause still releases the plugin.
				return
		finally:
			try:
				super().terminate()
			except Exception:
				log.debug("GlobalPlugin.terminate failed during add-on termination", exc_info=True)

	def _terminate_unchecked(self) -> None:
		"""The teardown steps, in dependency order; see :meth:`terminate`."""
		record_diagnostic(
			self._diagnostics,
			DiagnosticEvent(
				DiagnosticKind.ADDON_SHUTDOWN,
				operation="terminate",
				outcome="started",
			),
		)
		self._terminated = True
		deadline = monotonic() + _TOTAL_SHUTDOWN_BUDGET_SECONDS
		# Close admission first: no new background work may start while teardown is
		# stopping services that such work would depend on.
		lifecycle.close_admission("addonTerminate")
		self._runtime.close_admission("addonTerminate")
		heartbeat = self._ui_heartbeat
		self._ui_heartbeat = None
		if heartbeat is not None:
			try:
				heartbeat.Stop()
			except Exception:
				log.exception("Could not stop the UI heartbeat during add-on termination")
		try:
			self._ui_watchdog.stop()
		except Exception:
			log.exception("Could not stop the UI watchdog during add-on termination")
		for unsub_attr in ("_menu_account_unsubscribe", "_storage_readiness_unsub", "_runtime_readiness_unsub"):
			unsub = getattr(self, unsub_attr, None)
			if unsub is not None:
				setattr(self, unsub_attr, None)
				try:
					unsub()
				except Exception:
					log.exception("Could not unsubscribe %s during add-on termination", unsub_attr)
		sound_closed = _run_bounded_teardown(
			"the sound sink",
			self._sound_sink.close,
			budget_seconds=_remaining_budget(deadline, cap=0.5),
		)
		self._navigation.close_chessbeacon()
		engine_manager = getattr(self, "_engine_manager", None)
		if engine_manager is not None:
			try:
				engine_manager.shutdown()
			except Exception:
				log.exception("Could not stop the engine manager during add-on termination")
		for attribute in ("_account_window", "_my_games_window", "_friends_window", "_watch_live_window", "_broadcast_window", "_engine_manager_window"):
			window = getattr(self, attribute, None)
			if window is None:
				continue
			setattr(self, attribute, None)
			try:
				prepare = getattr(window, "prepare_for_shutdown", None)
				if prepare is not None:
					prepare()
			except Exception:
				log.exception("Could not stop a retained ChessBeacon window during add-on termination")
			try:
				if _app_main_loop_running():
					wx.CallAfter(_request_window_close, window)
			except RuntimeError:
				log.debug("wx was already shutting down; window close skipped")
		if self._menu is not None:
			menu, self._menu = self._menu, None
			try:
				wx.CallAfter(menu.Destroy)
			except RuntimeError:
				log.debug("wx was already shutting down; menu destruction skipped")
		puzzles_window = getattr(self, "_puzzles_window", None)
		self._puzzles_window = None
		if puzzles_window is not None:
			try:
				if _app_main_loop_running():
					wx.CallAfter(puzzles_window.Destroy)
			except RuntimeError:
				log.debug("wx was already shutting down; puzzle window destruction skipped")
		for dialog in self._workspaces():
			try:
				dialog._shutdown_engine()
			except Exception:
				log.exception("Could not stop the chess engine during add-on termination")
			wx.CallAfter(self._destroy_dialog, dialog)
		registry = getattr(self, "_workspace_registry", None)
		if registry is not None:
			for slot in registry.slots():
				# Destruction is scheduled above; forget every reference now so a
				# late callback cannot present a workspace being removed.
				registry.drop(slot)		# The shared job manager is owned by this plugin, never by a workspace:
		# workspaces only cancel their own jobs. Close it exactly once here, after
		# every dialog that borrows it has stopped.
		job_manager = getattr(self, "_analysis_job_manager", None)
		self._analysis_job_manager = None
		if job_manager is not None:
			_run_bounded_teardown(
				"the shared analysis job manager",
				job_manager.close,
				budget_seconds=_remaining_budget(deadline, cap=0.2),
			)
		platform = None
		platform_closed = True
		if self._platform is not None:
			platform, self._platform = self._platform, None
			platform_closed = _run_bounded_teardown(
				"the Lichess platform",
				platform.close,
				budget_seconds=_remaining_budget(deadline, cap=0.8),
			)
		lifecycle.begin_termination()
		try:
			retirement.shutdown(_remaining_budget(deadline, cap=0.4))
		except Exception:
			log.exception("Could not stop the stream retirement pool during add-on termination")
		runtime_report = self._runtime.shutdown(_remaining_budget(deadline, cap=1.5))
		db_closed = True
		if platform is not None:
			db_worker = platform.blocking.database
			stats_fn = getattr(db_worker, "stats", None) if db_worker is not None else None
			db_stats = stats_fn() if callable(stats_fn) else None
			if db_worker is not None and not (
				getattr(db_stats, "closed", False) or getattr(db_worker, "closed", False)
			):
				db_closed = False
				log.warning(
					"ChessBeacon shutdown: persistent store was not closed because its database worker remains active"
				)
			elif not platform.store.is_closed:
				db_closed = _run_bounded_teardown(
					"the Lichess store",
					platform.close_store,
					budget_seconds=_remaining_budget(deadline, cap=0.6),
				)
		lifecycle_report = lifecycle.join_all(_remaining_budget(deadline), context="addonTerminate")
		lifecycle.mark_terminated()
		budget_exhausted = _remaining_budget(deadline) <= 0.0 and not (
			runtime_report.clean and lifecycle_report.all_terminated and db_closed and sound_closed and platform_closed
		)
		runtime_report = runtime_report.with_external_outcomes(
			database_closed=db_closed,
			native_resources_closed=sound_closed and db_closed,
			deadline_exceeded=runtime_report.deadline_exceeded or budget_exhausted,
		)
		clean = (
			runtime_report.clean
			and lifecycle_report.all_terminated
			and db_closed
			and sound_closed
			and platform_closed
		)
		if clean:
			log.info(
				"ChessBeacon shutdown: add-on teardown complete; %s; %s",
				runtime_report.summary(),
				lifecycle_report.summary(),
			)
		else:
			log.warning(
				"ChessBeacon shutdown: add-on teardown incomplete; %s; %s",
				runtime_report.summary(),
				lifecycle_report.summary(),
			)
			for detail in (runtime_report.describe_survivors(), lifecycle_report.describe_remaining()):
				if detail:
					log.warning("%s", detail)

	@staticmethod
	def _destroy_dialog(dialog: ChessDialog) -> None:
		try:
			dialog._shutdown_engine()
		except Exception:
			log.exception("Could not stop the chess engine before destroying the dialog")
		_destroy_window_quietly(dialog)
