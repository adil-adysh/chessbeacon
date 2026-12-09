from __future__ import annotations

from pathlib import Path

import globalPluginHandler
import gui
import logHandler
import wx
from scriptHandler import script

from .accessible_lichess.application.diagnostics import DiagnosticEvent, DiagnosticKind, record_diagnostic
from .accessible_lichess.application.sound_coordinator import SoundCoordinator
from .accessible_lichess.lichess.credentials import WindowsCredentialStore
from .accessible_lichess.policies.service import PolicyService, decode_protected_account_marker
from .accessible_lichess.presentation.sound_feedback_service import SoundFeedbackService
from .accessible_lichess.presentation.speech import (
	AnnouncementCategory,
	AnnouncementPriority,
	SpeechCoordinator,
	SpeechEvent,
)
from .accessible_lichess.ui.broadcast_dialog import OfficialBroadcastsDialog
from .accessible_lichess.ui.main_menu import MainMenuDialog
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
from .accessible_lichess.ui.settings_adapter import create_sound_preferences_store
from .accessible_lichess.ui.settings_adapter import (
	register_broadcast_config as _register_broadcast_config,
)
from .accessible_lichess.ui.settings_adapter import register_engine_config as _register_engine_config
from .accessible_lichess.ui.sound_player import NVDAWaveSoundSink
from .accessible_lichess.ui.spectator_dialogs import WatchGameDialog, WatchLiveDialog
from .accessible_lichess.ui.workspace_dialog import ChessDialog
from .infrastructure.logging_diagnostics import LoggingDiagnosticSink

__all__ = ["ChessDialog", "GlobalPlugin", "OfficialBroadcastsDialog", "WatchGameDialog", "WatchLiveDialog"]


log = logHandler.log
class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	"""Register the ChessBeacon main menu and retain one workspace across navigation."""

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
				self._coordinator = ApplicationCoordinator(
					self._navigation, self._menu,
					self._review_dialog if self._navigation.current_activity is Activity.REVIEW_ANALYZE else self._dialog,
				)
			if self._menu.IsShown():
				self._menu.Raise()
				self._menu.focus()
				return
			self._menu.set_account_status(self._dialog.account_username if self._dialog is not None else None)
			self._coordinator.show_menu()
			self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
		except Exception:
			log.exception("Could not create the ChessBeacon main menu")
			self._announce_application("Unable to open the ChessBeacon main menu.")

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
					diagnostic_sink=self._diagnostics,
					policy_service=self._account_policy(),
					sound_feedback=self._sound_feedback,
					sound_preferences=self._sound_preferences,
				)
			self._navigation.open(Activity.WATCH_LIVE)
			self._menu.hide()
			browser = WatchLiveDialog(
				gui.mainFrame,
				self._dialog.controller,
				self._dialog.engine_settings,
				self._speech,
				analysis_job_manager=self._dialog.analysis_job_manager,
				cache=self._dialog.lichess_data_cache,
				sound_feedback=self._sound_feedback,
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
				self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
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
					diagnostic_sink=self._diagnostics,
					policy_service=self._account_policy(),
				)
			self._navigation.open(Activity.OFFICIAL_BROADCASTS)
			self._menu.hide()
			from .accessible_lichess.application.broadcast_browser import (
				BroadcastAccountState,
				BroadcastBrowserController,
			)
			from .accessible_lichess.application.broadcast_ports import ThreadBroadcastExecutor
			from .accessible_lichess.application.operations import OperationCoordinator
			from .accessible_lichess.lichess.broadcast_stream import BroadcastRoundStreamService
			from .accessible_lichess.lichess.broadcasts import LichessBroadcastClient
			from .accessible_lichess.lichess.client import LichessClient
			from .accessible_lichess.sessions.broadcast_round import BroadcastRoundSession

			public_client = LichessClient()
			cache = self._dialog.lichess_data_cache
			public_discovery = LichessBroadcastClient(public_client, cache=cache)

			def authenticated_discovery_factory(client, account_id):
				return LichessBroadcastClient(
					public_client,
					client,
					cache=cache,
					account_id=account_id,
				)

			executor = ThreadBroadcastExecutor(lambda callback: wx.CallAfter(callback))
			def load_confirmed_round(client, account_id, round_id):
				discovery = authenticated_discovery_factory(client, account_id)
				return discovery.get_round_pgn(round_id, force_refresh=True)

			round_session = BroadcastRoundSession(
				lambda client, round_id: BroadcastRoundStreamService(client, round_id),
				pgn_loader=load_confirmed_round,
				executor=executor,
			)
			controller = BroadcastBrowserController(
				public_discovery,
				OperationCoordinator("official-broadcast-browser"),
				executor=executor,
				account=BroadcastAccountState(
					account_id=self._dialog.account_id,
					client=self._dialog.authenticated_client(),
				),
				account_port=self._dialog,
				authenticated_discovery_factory=authenticated_discovery_factory,
				round_session=round_session,
			)
			browser = OfficialBroadcastsDialog(
				gui.mainFrame,
				controller,
				self._speech,
				preferences=_create_broadcast_preferences(),
				viewer_factory=lambda parent, game, round_session, on_retry: WatchGameDialog(
					parent,
					game.game_id,
					self._dialog.controller,
					self._dialog.engine_settings,
					self._speech,
					broadcast_game=game,
					broadcast_session=round_session,
					analysis_job_manager=self._dialog.analysis_job_manager,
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
				self._menu.set_account_status(self._dialog.account_username if self._dialog is not None else None)
				self._menu.set_return_action(self._navigation.can_return_to_previous_activity)
				self._menu.show()
				self._menu.focus()

	def _show_workspace(self, activity: Activity, *, setup_new_game: bool = True) -> bool:
		if self._terminated:
			return False
		try:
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
		dialog = self._dialog
		offline_session_available = False
		active_online_game_id = None
		account_connected = False
		online_games: tuple[OngoingGameSummary, ...] = ()
		if self._offline_dialog is not None:
			local = self._offline_dialog.session
			offline_session_available = (
				not local.settings.analysis_only
				and local.snapshot.status.value in ("active", "paused", "engineError")
			)
		if dialog is not None:
			account_connected = dialog.account_username is not None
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
		self._sound_sink.close()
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
		for dialog in (self._dialog, self._review_dialog, self._offline_dialog):
			if dialog is not None:
				try:
					dialog._shutdown_engine()
				except Exception:
					log.exception("Could not stop the chess engine during add-on termination")
				wx.CallAfter(self._destroy_dialog, dialog)
		self._dialog = None
		self._review_dialog = None
		super().terminate()

	@staticmethod
	def _destroy_dialog(dialog: ChessDialog) -> None:
		try:
			dialog._shutdown_engine()
			dialog.Destroy()
		except Exception:
			log.exception("Could not close the chess dialog during plugin termination")
