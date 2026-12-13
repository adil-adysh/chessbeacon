from __future__ import annotations

from importlib import import_module
from sys import modules
from types import SimpleNamespace

from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import InteractionMode
from globalPlugins.accessibleLichess.accessible_lichess.application.online_activity import (
	AccountActivityState,
	GameLifecycle,
	MatchmakingState,
	OnlineActivitySnapshot,
	OnlineSurface,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.models import OnlineSessionState
from globalPlugins.accessibleLichess.accessible_lichess.presentation.online_activity import (
	project_online_activity,
)
from globalPlugins.accessibleLichess.accessible_lichess.ui.navigation import Activity


class _Control:
	def __init__(self) -> None:
		self.shown = True
		self.enabled = True
		self.selection = -1

	def IsShown(self):
		return self.shown

	def IsEnabled(self):
		return self.enabled

	def Enable(self, enabled=True):
		self.enabled = enabled

	def Show(self, visible=True):
		self.shown = visible

	def Hide(self):
		self.shown = False

	def GetSelection(self):
		return self.selection

	def SetLabel(self, label):
		self.label = label

	def SetName(self, name):
		self.name = name

	def Layout(self):
		self.layout_count = getattr(self, "layout_count", 0) + 1


class _Workspace:
	def __init__(self) -> None:
		controls = (
			"_online_account_box", "_online_games_box", "_challenge_box",
			"refresh_lichess_button", "online_lists_status", "ongoing_games",
			"ongoing_games_label", "ongoing_filter", "resume_game_button", "challenge_status",
			"challenge_list", "create_challenge_button", "find_public_game_button",
			"seek_button", "cancel_seek_configuration_button", "cancel_seek_button", "seek_status",
			"review_finished_game_button", "save_finished_game_button",
			"play_another_game_button", "open_game_page_button", "follow_opponent_button",
			"play_again_button", "challenge_again_button", "retry_final_sync_button",
			"accept_challenge_button", "decline_challenge_button", "cancel_challenge_button",
			"connect_account_button", "activity_notebook",
		)
		for name in controls:
			setattr(self, name, _Control())
		self._seek_configuration_controls = []
		self._challenge_form_controls = []
		self._challenge_filter_controls = [_Control(), _Control()]
		self.online_panel = _Control()
		self._activity = Activity.ONLINE
		self.board_visible = None

	def FindFocus(self):
		return None

	def _set_control_visibility(self, control, visible, _fallback):
		previous = control.IsShown()
		control.Show(visible)
		return previous != visible

	def _apply_board_visibility(self, visible):
		self.board_visible = visible


def _state(
	game=GameLifecycle.NONE,
	*,
	export=False,
	analysis=False,
	export_pending=False,
	sync_pending=False,
	review=False,
	rematch=False,
	find_another=False,
	follow=False,
	open_page=False,
):
	game_present = game is not GameLifecycle.NONE
	return OnlineActivitySnapshot(
		account=AccountActivityState.READY,
		authenticated=True,
		current_activity=OnlineSurface.PLAY_ONLINE,
		game=game,
		selected_game_id=None,
		current_game_id="game-1" if game_present else None,
		position_source_id="lichess:online:game-1" if game in {GameLifecycle.ACTIVE, GameLifecycle.COMPLETED} else None,
		game_connection=(
			OnlineSessionState.PLAYING if game is GameLifecycle.ACTIVE
			else OnlineSessionState.FINALIZING if game is GameLifecycle.FINALIZING
			else None
		),
		matchmaking=MatchmakingState.IDLE,
		has_position_source=game in {GameLifecycle.ACTIVE, GameLifecycle.COMPLETED},
		historical_position=False,
		interaction_mode=InteractionMode.VIEW,
		player_color="white",
		turn="black",
		pending_move=None,
		pending_action=None,
		draw_offer_by=None,
		challenge_repository_fresh=True,
		active_games_fresh=True,
		policy_allows_move=False,
		game_result="White wins. You played white against Opponent." if game is GameLifecycle.COMPLETED else None,
		can_export_completed_game=export,
		policy_allows_analysis=analysis,
		completed_export_pending=export_pending,
		final_sync_pending=sync_pending,
		review_available=review,
		rematch_available=rematch,
		find_another_available=find_another,
		follow_opponent_available=follow,
		open_game_page_available=open_page,
	)


def test_online_activity_view_renders_projected_lobby_and_completed_actions(monkeypatch):
	monkeypatch.setitem(modules, "wx", SimpleNamespace(NOT_FOUND=-1))
	module_name = "globalPlugins.accessibleLichess.accessible_lichess.ui.online_activity_view"
	modules.pop(module_name, None)
	view_module = import_module(module_name)
	try:
		workspace = _Workspace()
		view = view_module.OnlineActivityView(workspace)
		view.render(project_online_activity(_state()), has_games=False, has_challenges=False)
		assert workspace._online_account_box.IsShown()
		assert workspace._online_games_box.IsShown()
		assert workspace._challenge_box.IsShown()
		assert workspace.refresh_lichess_button.IsShown()
		assert not workspace.ongoing_games.IsShown()
		assert not workspace.challenge_list.IsShown()
		assert workspace.board_visible is False

		assert not hasattr(workspace, "open_found_game_button")

		completed = project_online_activity(
			_state(
				GameLifecycle.COMPLETED,
				export=True,
				analysis=True,
				review=True,
				rematch=True,
				find_another=True,
				follow=True,
				open_page=True,
			)
		)
		view.render(completed, has_games=False, has_challenges=False)
		assert not workspace._online_account_box.IsShown()
		assert workspace._online_games_box.IsShown()
		assert not workspace._challenge_box.IsShown()
		assert workspace.review_finished_game_button.IsShown()
		assert workspace.review_finished_game_button.label == "Review & Analyze"
		assert workspace.save_finished_game_button.IsShown()
		assert workspace.save_finished_game_button.IsEnabled()
		assert workspace.play_another_game_button.IsShown()
		assert workspace.open_game_page_button.IsShown()
		assert workspace.follow_opponent_button.IsShown()
		assert workspace.play_again_button.IsShown()
		assert workspace.challenge_again_button.IsShown()
		assert not workspace.retry_final_sync_button.IsShown()
		assert workspace.board_visible is True

		bare = project_online_activity(_state(GameLifecycle.COMPLETED))
		view.render(bare, has_games=False, has_challenges=False)
		assert not workspace.review_finished_game_button.IsShown()
		assert not workspace.save_finished_game_button.IsShown()
		assert workspace.play_another_game_button.IsShown()
		assert not workspace.open_game_page_button.IsShown()
		assert not workspace.follow_opponent_button.IsShown()
		assert not workspace.play_again_button.IsShown()
		assert not workspace.challenge_again_button.IsShown()

		finalizing = project_online_activity(_state(
			GameLifecycle.FINALIZING, sync_pending=True,
		))
		view.render(finalizing, has_games=False, has_challenges=False)
		assert workspace.retry_final_sync_button.IsShown()
		assert not workspace.retry_final_sync_button.IsEnabled()
	finally:
		modules.pop(module_name, None)


def test_returning_to_the_lobby_restores_the_ongoing_filter(monkeypatch):
	monkeypatch.setitem(modules, "wx", SimpleNamespace(NOT_FOUND=-1))
	module_name = "globalPlugins.accessibleLichess.accessible_lichess.ui.online_activity_view"
	modules.pop(module_name, None)
	view_module = import_module(module_name)
	try:
		workspace = _Workspace()
		view = view_module.OnlineActivityView(workspace)
		lobby = project_online_activity(_state())
		view.render(lobby, has_games=True, has_challenges=False)
		assert workspace.ongoing_filter.IsShown()

		completed = project_online_activity(_state(GameLifecycle.COMPLETED))
		view.render(completed, has_games=True, has_challenges=False)
		assert not workspace.ongoing_filter.IsShown()

		view.render(lobby, has_games=True, has_challenges=False)
		assert workspace.ongoing_filter.IsShown(), "the filter must be restored with the lobby"
	finally:
		modules.pop(module_name, None)


def test_an_active_filter_remains_visible_when_no_game_matches(monkeypatch):
	monkeypatch.setitem(modules, "wx", SimpleNamespace(NOT_FOUND=-1))
	module_name = "globalPlugins.accessibleLichess.accessible_lichess.ui.online_activity_view"
	modules.pop(module_name, None)
	view_module = import_module(module_name)
	try:
		workspace = _Workspace()
		view = view_module.OnlineActivityView(workspace)
		lobby = project_online_activity(_state())
		# has_games counts all games; a filter that hides them all must not hide
		# the control that can clear it.
		view.render(lobby, has_games=True, has_challenges=False)
		assert workspace.ongoing_filter.IsShown()
		assert workspace.ongoing_games.IsShown()
	finally:
		modules.pop(module_name, None)


def test_challenge_filters_survive_a_zero_result_filter(monkeypatch):
	monkeypatch.setitem(modules, "wx", SimpleNamespace(NOT_FOUND=-1))
	module_name = "globalPlugins.accessibleLichess.accessible_lichess.ui.online_activity_view"
	modules.pop(module_name, None)
	view_module = import_module(module_name)
	try:
		workspace = _Workspace()
		view = view_module.OnlineActivityView(workspace)
		lobby = project_online_activity(_state())
		view.render(
			lobby,
			has_games=False,
			has_challenges=False,
			challenge_filter_active=True,
		)
		assert all(control.IsShown() for control in workspace._challenge_filter_controls)
		assert not workspace.challenge_list.IsShown()

		view.render(lobby, has_games=False, has_challenges=False)
		assert not any(control.IsShown() for control in workspace._challenge_filter_controls)
	finally:
		modules.pop(module_name, None)
