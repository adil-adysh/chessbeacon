from __future__ import annotations

import os
from pathlib import Path

import globalPluginHandler
import gui
import logHandler
import wx
from scriptHandler import script

from .accessible_lichess.application.broadcast_browser import (
	BroadcastAccountState,
	BroadcastBrowserController,
	DiscoverySource,
)
from .accessible_lichess.application.broadcast_ports import ThreadBroadcastExecutor
from .accessible_lichess.application.diagnostics import DiagnosticEvent, DiagnosticKind, record_diagnostic
from .accessible_lichess.application.my_games import MyGamesController
from .accessible_lichess.application.operations import OperationCoordinator
from .accessible_lichess.application.position_sources import PGNReviewPositionSource
from .accessible_lichess.application.sound_coordinator import SoundCoordinator
from .accessible_lichess.chess_core.pgn import PGNReview
from .accessible_lichess.controller.controller import ChessController
from .accessible_lichess.engine.settings import EngineSettingsStore
from .accessible_lichess.lichess.broadcast_stream import BroadcastRoundStreamService
from .accessible_lichess.lichess.credentials import WindowsCredentialStore
from .accessible_lichess.lichess.sync_service import LichessPlatform
from .accessible_lichess.policies.capabilities import PolicyError
from .accessible_lichess.policies.service import PolicyService, decode_protected_account_marker
from .accessible_lichess.presentation.sound_feedback_service import SoundFeedbackService
from .accessible_lichess.presentation.speech import (
	AnnouncementCategory,
	AnnouncementPriority,
	SpeechCoordinator,
	SpeechEvent,
)
from .accessible_lichess.sessions.broadcast_round import BroadcastRoundSession
from .accessible_lichess.ui.account_control_state import account_control_state_from_snapshot
from .accessible_lichess.ui.account_dialog import LichessAccountDialog
from .accessible_lichess.ui.broadcast_dialog import OfficialBroadcastsDialog
from .accessible_lichess.ui.main_menu import MainMenuDialog
from .accessible_lichess.ui.my_games_dialog import MyGamesDialog
from .accessible_lichess.ui.navigation import (
	Activity,
	ApplicationCoordinator,
	ContinueSource,
	NavigationModel,
	OngoingGameSummary,
	context_help_text,
	continue_game_choices,
)
from .accessible_lichess.ui.nvda_speech import deliver_speech_message as _deliver_speech_message
from .accessible_lichess.ui.settings_adapter import (
	create_broadcast_preferences as _create_broadcast_preferences,
)
from .accessible_lichess.ui.settings_adapter import (
	create_engine_settings_store,
	create_sound_preferences_store,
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


def _persistent_cache_db_path() -> Path:
	"""Resolve per-user storage outside the add-on installation folder."""
	try:
		import globalVars  # type: ignore[import-not-found]

		config_path = getattr(getattr(globalVars, "appArgs", None), "configPath", None)
		if config_path:
			return Path(config_path) / "chessbeacon" / "lichess_cache.redb"
	except ImportError:
		pass
	base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
	return Path(base) / "ChessBeacon" / "lichess_cache.redb"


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


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	"""Register the ChessBeacon main menu and own shared application services."""

	def __init__(self):
		super().__init__()
		_register_engine_config()
		_register_broadcast_config()
		self._dialog: ChessDialog | None = None
		self._review_dialog: ChessDialog | None = None
		self._offline_dialog: ChessDialog | None = None
		self._menu: MainMenuDialog | None = None
		self._watch_live_window: WatchLiveDialog | None = None
		self._broadcast_window: OfficialBroadcastsDialog | None = None
		self._my_games_window: MyGamesDialog | None = None
		self._account_window: LichessAccountDialog | None = None
		self._navigation = NavigationModel()
		self._speech = SpeechCoordinator()
		self._sound_preferences = create_sound_preferences_store()
		self._sound_sink = NVDAWaveSoundSink(
			Path(__file__).parent / "sounds" / "chessbeacon",
			Path(__file__).parent / "sounds" / "packs",
			preferences_provider=self._sound_preferences.current,
		)
		self._sound_feedback = SoundFeedbackService(SoundCoordinator(self._sound_sink), self._sound_preferences)
		self._diagnostics = LoggingDiagnosticSink()
		self._account_policy_service: PolicyService | None = None
		self._engine_settings: EngineSettingsStore | None = None
		self._analysis_job_manager = None
		self._spectator_guard: ChessController | None = None
		self._platform: LichessPlatform | None = None
		self._menu_account_unsubscribe = None
		self._coordinator: ApplicationCoordinator | None = None
		self._terminated = False
		try:
			wx.CallAfter(self._warmup_platform_on_idle)
		except RuntimeError:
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
		if (
			self._dialog is not None
			and self._dialog._game_session is not None
			and self._dialog._game_session.state.value == "playing"
		):
			return "Finish or resign from the active game before signing out."
		return None

	def _ensure_platform(self) -> LichessPlatform:
		if self._platform is None:
			db_path = _persistent_cache_db_path()
			self._platform = LichessPlatform(
				db_path=db_path,
				policy_service=self._account_policy(),
				dispatch=lambda callback: wx.CallAfter(callback),
				can_sign_out_check=self._can_sign_out_message,
			)
			log.info(
				"ChessBeacon persistent storage initialized: backend=%s degraded=%s path=%s",
				self._platform.store.backend_kind,
				self._platform.store.degraded_reason is not None,
				str(db_path),
			)
			if (
				self._platform.store.degraded_reason is not None
				and not getattr(self, "_cache_degraded_announced", False)
			):
				self._cache_degraded_announced = True
				log.warning("ChessBeacon cache degraded to memory: %s", self._platform.store.degraded_reason)
				self._announce_application(
					"Local cache is unavailable. ChessBeacon will continue without saved online data."
				)
			self._platform.sync_service.warm_up_startup()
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

	def _active_workspace_for_current_activity(self) -> ChessDialog | None:
		current = self._navigation.current_activity
		if current is Activity.REVIEW_ANALYZE:
			return self._review_dialog
		if current in {Activity.OFFLINE, Activity.SETTINGS}:
			return self._offline_dialog
		return self._dialog

	def _show_main_menu(self) -> None:
		if self._terminated:
			return
		try:
			platform = self._ensure_platform()
			if self._menu is None:
				self._menu = MainMenuDialog(
					gui.mainFrame,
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
		except Exception:
			log.exception("Could not create the ChessBeacon main menu")
			self._announce_application("Unable to open the ChessBeacon main menu.")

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
		if activity is Activity.CONTINUE_GAME:
			self._continue_game()
		elif activity is Activity.MY_GAMES:
			self._open_my_games()
		elif activity is Activity.LICHESS_ACCOUNT:
			self._open_lichess_account()
		elif activity is Activity.WATCH_LIVE:
			self._watch_live()
		elif activity is Activity.OFFICIAL_BROADCASTS:
			self._browse_official_broadcasts()
		elif activity is Activity.HELP:
			self._show_context_help(Activity.MAIN_MENU)
		else:
			self._show_workspace(activity)

	def _account_policy(self) -> PolicyService:
		if self._account_policy_service is None:
			policy = PolicyService(diagnostic_sink=self._diagnostics)
			try:
				stored = WindowsCredentialStore("ChessBeacon/Lichess/ActiveGame").load()
				activity = decode_protected_account_marker(stored)
			except (OSError, ValueError):
				policy.mark_account_activity_unknown()
			else:
				if activity.relevant:
					policy.restore_active_games(activity.active_game_ids)
			self._account_policy_service = policy
		return self._account_policy_service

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
				dialog.Destroy()
				self._account_window = None
		except Exception:
			log.exception("Could not open the Lichess Account dialog")
			self._announce_application("Unable to open Lichess Account.")
		finally:
			if self._navigation.current_activity is Activity.LICHESS_ACCOUNT:
				self._navigation.close_current_dialog()
			if self._menu is not None and not self._terminated:
				self._menu.set_account_snapshot(self._ensure_platform().account_service.state())
				self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
				self._menu.show()
				self._menu.focus()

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
			)

			def open_game_for_review(_game_id: str, pgn_text: str) -> None:
				nonlocal opened_review
				try:
					review = PGNReview.from_text(pgn_text)
				except ValueError as error:
					self._announce_application(f"Could not parse game PGN: {error}")
					return
				if not self._show_workspace(Activity.REVIEW_ANALYZE, setup_new_game=False):
					return
				if self._review_dialog is not None:
					try:
						self._review_dialog.controller.load_review(review)
					except (PolicyError, ValueError, RuntimeError) as error:
						self._announce_application(f"Could not open game in Review & Analyze: {error}")
						return
					pgn_source = PGNReviewPositionSource(review, fork_review=False)
					self._review_dialog._bind_position_source(pgn_source, pgn_source)
					self._review_dialog._render_all()
					self._review_dialog.focus_selected_square()
					opened_review = True

			dialog = MyGamesDialog(
				gui.mainFrame,
				controller,
				self._speech,
				on_open_pgn=open_game_for_review,
				on_open_account=self._open_lichess_account,
			)
			self._my_games_window = dialog
			try:
				dialog.ShowModal()
			finally:
				dialog.Destroy()
				self._my_games_window = None
		except Exception:
			log.exception("Could not open My Games")
			self._announce_application("Unable to open My Games.")
		finally:
			if not opened_review:
				if self._navigation.current_activity is Activity.MY_GAMES:
					self._navigation.close_current_dialog()
				if self._menu is not None and not self._terminated:
					self._menu.set_account_snapshot(self._ensure_platform().account_service.state())
					self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
					self._menu.show()
					self._menu.focus()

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
				self._menu.set_account_snapshot(self._ensure_platform().account_service.state())
				self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
				self._menu.show()
				self._menu.focus()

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

			executor = ThreadBroadcastExecutor(lambda callback: wx.CallAfter(callback))

			def load_confirmed_round(client, account_id, round_id):
				discovery = authenticated_discovery_factory(client, account_id)
				return discovery.get_round_pgn(round_id, force_refresh=True)

			round_session = BroadcastRoundSession(
				lambda client, round_id: BroadcastRoundStreamService(client, round_id),
				pgn_loader=load_confirmed_round,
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
				),
			)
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
				self._menu.set_account_snapshot(self._ensure_platform().account_service.state())
				self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
				self._menu.show()
				self._menu.focus()

	def _show_workspace(self, activity: Activity, *, setup_new_game: bool = True) -> bool:
		if self._terminated:
			return False
		try:
			platform = self._ensure_platform()
			review_only = activity is Activity.REVIEW_ANALYZE
			offline_only = activity in {Activity.OFFLINE, Activity.SETTINGS}
			workspace = self._offline_dialog if offline_only else self._review_dialog if review_only else self._dialog
			if workspace is None:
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
					lichess_platform=platform,
					on_open_account=self._open_lichess_account,
					on_open_my_games=self._open_my_games,
					engine_settings=self._shared_engine_settings(),
					analysis_job_manager=self._shared_analysis_job_manager(),
				)
				if offline_only:
					self._offline_dialog = workspace
				elif review_only:
					self._review_dialog = workspace
				else:
					self._dialog = workspace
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
			self._navigation.close_current_dialog()
			self._show_main_menu()
			self._announce_application("Unable to open that ChessBeacon activity.")
			return False
		return True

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
		platform = self._ensure_platform()
		dialog = self._dialog
		offline_session_available = False
		active_online_game_id = None
		account_connected = platform.account_service.state().is_verified
		online_games: tuple[OngoingGameSummary, ...] = ()
		if self._offline_dialog is not None:
			local = self._offline_dialog.session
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
		if choice.source is ContinueSource.ONLINE_GAME and choice.game_id is not None and self._dialog is not None:
			self._dialog.continue_online_game(choice.game_id)
		elif choice.source is ContinueSource.SAVED_PGN and self._offline_dialog is not None:
			self._offline_dialog._resume_pgn()
		elif choice.source is ContinueSource.CHECK_ONLINE_GAMES and self._dialog is not None:
			self._dialog.refresh_account_lists()

	def _on_dialog_destroy(self, dialog: ChessDialog) -> None:
		if self._dialog is dialog:
			self._dialog = None
		elif self._review_dialog is dialog:
			self._review_dialog = None
		elif self._offline_dialog is dialog:
			self._offline_dialog = None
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
		record_diagnostic(
			self._diagnostics,
			DiagnosticEvent(
				DiagnosticKind.ADDON_SHUTDOWN,
				operation="terminate",
				outcome="started",
			),
		)
		self._terminated = True
		if self._menu_account_unsubscribe is not None:
			self._menu_account_unsubscribe()
			self._menu_account_unsubscribe = None
		self._sound_sink.close()
		self._navigation.close_chessbeacon()
		if self._account_window is not None:
			account_window, self._account_window = self._account_window, None
			wx.CallAfter(account_window.close_for_shutdown)
		if self._my_games_window is not None:
			my_games_window, self._my_games_window = self._my_games_window, None
			wx.CallAfter(my_games_window.close_for_shutdown)
		if self._watch_live_window is not None:
			watch_live, self._watch_live_window = self._watch_live_window, None
			wx.CallAfter(watch_live.close_for_shutdown)
		if self._broadcast_window is not None:
			broadcast_window, self._broadcast_window = self._broadcast_window, None
			wx.CallAfter(broadcast_window.close_for_shutdown)
		if self._menu is not None:
			menu, self._menu = self._menu, None
			wx.CallAfter(menu.Destroy)
		for dialog in (self._dialog, self._review_dialog, self._offline_dialog):
			if dialog is not None:
				try:
					dialog._shutdown_engine()
				except Exception:
					log.exception("Could not stop the chess engine during add-on termination")
				wx.CallAfter(self._destroy_dialog, dialog)
		self._dialog = None
		self._review_dialog = None
		self._offline_dialog = None
		if self._platform is not None:
			platform, self._platform = self._platform, None
			try:
				platform.close()
			except Exception:
				log.exception("Could not close the Lichess platform during add-on termination")
		super().terminate()

	@staticmethod
	def _destroy_dialog(dialog: ChessDialog) -> None:
		try:
			dialog._shutdown_engine()
		except Exception:
			log.exception("Could not stop the chess engine before destroying the dialog")
		dialog.Destroy()
