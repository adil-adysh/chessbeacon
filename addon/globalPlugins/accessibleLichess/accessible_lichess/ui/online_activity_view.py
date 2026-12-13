"""Apply a projected online activity state to the existing wx workspace controls."""

from __future__ import annotations

import wx

from ..presentation.online_activity import OnlineActivityView as OnlineActivityProjection
from .focus import focus_if_available, focus_is_within
from .navigation import Activity


class OnlineActivityView:
	"""Render online sections and preserve focus when their projected state changes."""

	def __init__(self, workspace) -> None:
		self._workspace = workspace

	def render(
		self,
		activity: OnlineActivityProjection,
		*,
		has_games: bool,
		has_challenges: bool,
		challenge_filter_active: bool = False,
	) -> None:
		workspace = self._workspace
		if not hasattr(workspace, "_online_games_box"):
			return
		lobby_visible = activity.lobby_visible
		challenge_visible = activity.challenge_panel_visible
		challenge_filters_available = challenge_visible and (
			has_challenges or challenge_filter_active
		)
		visibility_controls = (
			workspace._online_account_box, workspace._online_games_box, workspace._challenge_box,
			workspace.refresh_lichess_button, workspace.online_lists_status, workspace.ongoing_games,
			workspace.ongoing_games_label, workspace.ongoing_filter, workspace.resume_game_button,
			workspace.challenge_status,
			workspace.challenge_list, workspace.create_challenge_button, workspace.find_public_game_button,
			workspace.seek_button, workspace.cancel_seek_configuration_button,
			workspace.cancel_seek_button, workspace.seek_status,
			workspace.review_finished_game_button, workspace.save_finished_game_button,
			workspace.play_another_game_button, workspace.open_game_page_button,
			workspace.follow_opponent_button, workspace.play_again_button,
			workspace.challenge_again_button,
			workspace.retry_final_sync_button,
			*workspace._seek_configuration_controls, *workspace._challenge_form_controls,
			*workspace._challenge_filter_controls, workspace.accept_challenge_button,
			workspace.decline_challenge_button, workspace.cancel_challenge_button,
		)
		visibility_before = tuple(control.IsShown() for control in visibility_controls)
		focus = workspace.FindFocus()
		if focus is not None and (
			(not activity.account_section_visible or activity.game_present)
			and focus_is_within(focus, workspace._online_account_box)
			or not activity.lobby_section_visible and focus_is_within(focus, workspace._online_games_box)
			or not activity.board_visible and activity.game_present
			and focus_is_within(focus, workspace._online_games_box)
			or not challenge_visible and focus_is_within(focus, workspace._challenge_box)
		):
			if activity.board_visible:
				workspace.focus_selected_square()
			elif activity.game_present:
				focus_if_available(workspace.activity_notebook)
			elif workspace.connect_account_button.IsShown() and workspace.connect_account_button.IsEnabled():
				focus_if_available(workspace.connect_account_button)
			elif workspace.refresh_lichess_button.IsShown() and workspace.refresh_lichess_button.IsEnabled():
				focus_if_available(workspace.refresh_lichess_button)
			else:
				focus_if_available(workspace.activity_notebook)

		workspace._online_account_box.Show(activity.account_panel_visible)
		workspace._online_games_box.Show(activity.games_panel_visible)
		workspace._challenge_box.Show(challenge_visible)
		workspace.refresh_lichess_button.Show(lobby_visible)
		workspace.online_lists_status.Show(lobby_visible)
		workspace._set_control_visibility(
			workspace.ongoing_games, lobby_visible and has_games, workspace.refresh_lichess_button,
		)
		workspace._set_control_visibility(
			workspace.ongoing_games_label, lobby_visible and has_games, workspace.refresh_lichess_button,
		)
		workspace._set_control_visibility(
			workspace.ongoing_filter, lobby_visible and has_games, workspace.refresh_lichess_button,
		)
		workspace._set_control_visibility(
			workspace.resume_game_button,
			lobby_visible and has_games and workspace.ongoing_games.GetSelection() != wx.NOT_FOUND,
			workspace.refresh_lichess_button,
		)
		workspace.challenge_status.Show(challenge_visible)
		workspace._set_control_visibility(
			workspace.challenge_list, challenge_visible and has_challenges, workspace.create_challenge_button,
		)
		for control in workspace._challenge_filter_controls:
			workspace._set_control_visibility(
				control, challenge_filters_available, workspace.create_challenge_button,
			)

		if lobby_visible:
			result_fallback = workspace.refresh_lichess_button
		elif activity.game_present:
			result_fallback = workspace.activity_notebook
		else:
			result_fallback = workspace.connect_account_button
		workspace.review_finished_game_button.SetLabel(
			"Review & Analyze" if activity.analysis_allowed else "Review Game"
		)
		workspace.review_finished_game_button.SetName(
			"Review and analyze the completed Lichess game"
			if activity.analysis_allowed
			else "Review the completed Lichess game; engine analysis is unavailable"
		)
		workspace._set_control_visibility(
			workspace.review_finished_game_button, activity.review_visible, result_fallback,
		)
		workspace._set_control_visibility(
			workspace.save_finished_game_button, activity.save_pgn_visible, result_fallback,
		)
		workspace.save_finished_game_button.Enable(activity.save_pgn_enabled)
		workspace.save_finished_game_button.SetName(
			"Save the completed Lichess game as PGN"
			if activity.save_pgn_enabled
			else "Save completed PGN, unavailable while an export is in progress"
		)
		workspace._set_control_visibility(
			workspace.play_another_game_button, activity.result_actions_visible, result_fallback,
		)
		workspace._set_control_visibility(
			workspace.open_game_page_button, activity.open_game_page_visible, result_fallback,
		)
		workspace._set_control_visibility(
			workspace.follow_opponent_button, activity.follow_opponent_visible, result_fallback,
		)
		workspace.play_again_button.SetLabel("Find another opponent with these settings")
		workspace.play_again_button.SetName(
			"Start another public game search with the settings this game was matched with"
		)
		workspace._set_control_visibility(
			workspace.play_again_button, activity.find_another_visible, result_fallback,
		)
		workspace.challenge_again_button.SetLabel("Challenge opponent again")
		workspace.challenge_again_button.SetName(
			"Open the direct challenge form for the opponent from the completed game"
		)
		workspace._set_control_visibility(
			workspace.challenge_again_button, activity.rematch_visible, result_fallback,
		)
		workspace._set_control_visibility(
			workspace.retry_final_sync_button, activity.retry_sync_visible, result_fallback,
		)
		workspace.retry_final_sync_button.Enable(activity.retry_sync_enabled)
		workspace.retry_final_sync_button.SetName(
			"Retry the online game connection or synchronization"
			if activity.retry_sync_enabled
			else "Retry online game connection or synchronization, unavailable while synchronization is in progress"
		)
		if workspace._activity is Activity.ONLINE:
			workspace._apply_board_visibility(activity.board_visible)

		if not lobby_visible:
			for control in (
				workspace.refresh_lichess_button, workspace.online_lists_status, workspace.ongoing_games,
				workspace.ongoing_games_label, workspace.ongoing_filter, workspace.resume_game_button,
				workspace.find_public_game_button, workspace.seek_button, workspace.cancel_seek_button,
				workspace.cancel_seek_configuration_button,
				workspace.seek_status, *workspace._seek_configuration_controls,
				workspace.challenge_list, workspace.create_challenge_button,
				*workspace._challenge_form_controls, workspace.accept_challenge_button,
				workspace.decline_challenge_button, workspace.cancel_challenge_button,
				*workspace._challenge_filter_controls,
			):
				control.Hide()
		if visibility_before != tuple(control.IsShown() for control in visibility_controls):
			workspace.online_panel.Layout()
