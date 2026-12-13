"""Accessible Friends and Following activity built on the social application layer."""

from __future__ import annotations

import webbrowser
from collections.abc import Callable
from uuid import uuid4

import wx

from ..application.notifications import NotificationKind, NotificationPreferences, should_notify
from ..application.social import (
	FriendsController,
	FriendsState,
	SocialFilter,
)
from ..presentation.social import (
	format_followed_player,
	format_friends_state_summary,
	format_player_hit,
	format_profile_details,
	format_profile_summary,
)
from ..presentation.speech import (
	AnnouncementCategory,
	AnnouncementPriority,
	SpeechCoordinator,
	SpeechEvent,
)
from .accessibility import name_field
from .accessible_list import AccessibleListAdapter, AccessibleListItem
from .dialog_lifecycle import dismiss_dialog
from .focus import focus_if_available
from .nvda_speech import deliver_speech_message

_SEARCH_DEBOUNCE_MS = 350


class FriendsDialog(wx.Dialog):
	"""Show followed players immediately, then refresh presence in the background."""

	def __init__(
		self,
		parent: wx.Window,
		controller: FriendsController,
		speech: SpeechCoordinator | None = None,
		*,
		on_open_account: Callable[[], None] | None = None,
		on_authorize: Callable[[], None] | None = None,
		notification_preferences=None,
		game_active: Callable[[], bool] | None = None,
	) -> None:
		super().__init__(parent, title="ChessBeacon — Friends and Following", size=(1020, 920))
		self._controller = controller
		self._speech = speech or SpeechCoordinator()
		self._on_open_account = on_open_account
		self._on_authorize = on_authorize
		self._notification_preferences = notification_preferences
		self._game_active = game_active
		self._speech_session_id = f"friends-{uuid4().hex}"
		self._speech.set_foreground_session(self._speech_session_id)
		self._closing = False
		self._search_timer: wx.CallLater | None = None
		self._presence_baseline: dict[str, bool | None] | None = None
		self.chosen_action: tuple[str, str] | None = None

		self._panel = wx.Panel(self)
		panel = self._panel
		layout = wx.BoxSizer(wx.VERTICAL)
		heading = wx.StaticText(
			panel,
			label="Followed Lichess players, online presence, and player search",
		)
		heading.SetName("Friends and following instructions")
		heading.Wrap(960)
		layout.Add(heading, 0, wx.ALL | wx.EXPAND, 10)

		self.status_label = wx.StaticText(panel, label="")
		self.status_label.SetName("Friends status")
		self.status_label.Wrap(960)
		layout.Add(self.status_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		filter_row = wx.BoxSizer(wx.HORIZONTAL)
		filter_row.Add(wx.StaticText(panel, label="Show"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		self.presence_choice = wx.Choice(panel, choices=["All followed players", "Online only", "Playing now"])
		self.presence_choice.SetName("Filter followed players by presence")
		self.presence_choice.SetSelection(0)
		self.presence_choice.Bind(wx.EVT_CHOICE, self._on_filter_changed)
		filter_row.Add(self.presence_choice, 0, wx.RIGHT, 10)
		filter_row.Add(wx.StaticText(panel, label="Filter by name"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		self.name_filter = wx.TextCtrl(panel)
		self.name_filter.SetName("Filter followed players by username")
		self.name_filter.Bind(wx.EVT_TEXT, self._on_name_filter)
		filter_row.Add(self.name_filter, 1)
		layout.Add(filter_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		self.player_list = wx.ListBox(panel, style=wx.LB_SINGLE)
		self._named_accessibles: list[wx.Accessible] = []
		name_field(self.player_list, "Followed Lichess players", store=self._named_accessibles)
		self.player_list.Bind(wx.EVT_LISTBOX, self._on_player_selected)
		self.player_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _event: self._open_selected_profile())
		self._player_rows = AccessibleListAdapter(self.player_list)
		layout.Add(self.player_list, 1, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		actions = wx.BoxSizer(wx.HORIZONTAL)
		self.refresh_button = wx.Button(panel, label="Refresh list")
		self.refresh_button.SetName("Refresh followed players and presence; F5")
		self.refresh_button.Bind(wx.EVT_BUTTON, lambda _event: self._controller.refresh())
		actions.Add(self.refresh_button, 0, wx.RIGHT, 6)
		self.refresh_presence_button = wx.Button(panel, label="Refresh presence")
		self.refresh_presence_button.SetName("Refresh online and playing status")
		self.refresh_presence_button.Bind(wx.EVT_BUTTON, lambda _event: self._controller.refresh_presence())
		actions.Add(self.refresh_presence_button, 0, wx.RIGHT, 6)
		self.profile_button = wx.Button(panel, label="View profile")
		self.profile_button.SetName("View the selected player's profile")
		self.profile_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_selected_profile())
		actions.Add(self.profile_button, 0, wx.RIGHT, 6)
		self.unfollow_button = wx.Button(panel, label="Unfollow")
		self.unfollow_button.SetName("Unfollow the selected player")
		self.unfollow_button.Bind(wx.EVT_BUTTON, lambda _event: self._controller.unfollow())
		actions.Add(self.unfollow_button, 0, wx.RIGHT, 6)
		self.open_lichess_button = wx.Button(panel, label="Open on Lichess")
		self.open_lichess_button.SetName("Open the selected player's Lichess profile in the browser")
		self.open_lichess_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_selected_on_lichess())
		actions.Add(self.open_lichess_button)
		layout.Add(actions, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		actions2 = wx.BoxSizer(wx.HORIZONTAL)
		self.challenge_button = wx.Button(panel, label="Challenge…")
		self.challenge_button.SetName("Challenge the selected player")
		self.challenge_button.Bind(wx.EVT_BUTTON, lambda _event: self._challenge_selected())
		actions2.Add(self.challenge_button, 0, wx.RIGHT, 6)
		self.watch_button = wx.Button(panel, label="Watch game")
		self.watch_button.SetName("Watch the selected player's public game")
		self.watch_button.Bind(wx.EVT_BUTTON, lambda _event: self._watch_selected())
		actions2.Add(self.watch_button, 0, wx.RIGHT, 6)
		self.authorize_button = wx.Button(panel, label="Authorize Lichess access")
		self.authorize_button.SetName(
			"Authorize additional Lichess permissions for followed players and social actions"
		)
		self.authorize_button.Bind(wx.EVT_BUTTON, lambda _event: self._on_authorize())
		self.authorize_button.Hide()
		actions2.Add(self.authorize_button, 0, wx.RIGHT, 6)
		if self._on_open_account is not None:
			self.account_button = wx.Button(panel, label="Lichess account")
			self.account_button.SetName("Open Lichess account management")
			self.account_button.Bind(wx.EVT_BUTTON, lambda _event: self._on_open_account())
			actions2.Add(self.account_button, 0, wx.RIGHT, 6)
		self.back_button = wx.Button(panel, wx.ID_CANCEL, label="Main menu")
		self.back_button.SetName("Return to the ChessBeacon main menu")
		self.back_button.Bind(wx.EVT_BUTTON, lambda _event: self._dismiss())
		actions2.Add(self.back_button)
		layout.Add(actions2, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.ALIGN_RIGHT, 10)

		# Profile panel
		self.profile_label = wx.StaticText(panel, label="")
		self.profile_label.SetName("Selected player profile summary")
		self.profile_label.Hide()
		layout.Add(self.profile_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
		self.profile_text = wx.TextCtrl(
			panel, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2, size=(-1, 180),
		)
		self.profile_text.SetName("Player profile details")
		self.profile_text.Hide()
		layout.Add(self.profile_text, 1, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
		profile_actions = wx.BoxSizer(wx.HORIZONTAL)
		self.profile_challenge_button = wx.Button(panel, label="Challenge…")
		self.profile_challenge_button.SetName("Challenge this player")
		self.profile_challenge_button.Bind(wx.EVT_BUTTON, lambda _event: self._challenge_profile())
		self.profile_challenge_button.Hide()
		profile_actions.Add(self.profile_challenge_button, 0, wx.RIGHT, 6)
		self.profile_follow_button = wx.Button(panel, label="Follow")
		self.profile_follow_button.SetName("Follow or unfollow this player")
		self.profile_follow_button.Bind(wx.EVT_BUTTON, lambda _event: self._toggle_profile_follow())
		self.profile_follow_button.Hide()
		profile_actions.Add(self.profile_follow_button, 0, wx.RIGHT, 6)
		self.profile_games_button = wx.Button(panel, label="View games on Lichess")
		self.profile_games_button.SetName("Open this player's public games on Lichess in the browser")
		self.profile_games_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_profile_games())
		self.profile_games_button.Hide()
		profile_actions.Add(self.profile_games_button, 0, wx.RIGHT, 6)
		self.close_profile_button = wx.Button(panel, label="Close profile")
		self.close_profile_button.SetName("Close the player profile and return to the friends list")
		self.close_profile_button.Bind(wx.EVT_BUTTON, lambda _event: self._close_profile())
		self.close_profile_button.Hide()
		profile_actions.Add(self.close_profile_button)
		layout.Add(profile_actions, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.ALIGN_RIGHT, 10)

		# Player search
		search_heading = wx.StaticText(panel, label="Find a player")
		search_heading.SetName("Find a player heading")
		layout.Add(search_heading, 0, wx.LEFT | wx.RIGHT, 10)
		search_row = wx.BoxSizer(wx.HORIZONTAL)
		search_row.Add(
			wx.StaticText(panel, label="Search username, at least four characters"),
			0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6,
		)
		self.search_input = wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER)
		self.search_input.SetName("Search Lichess usernames; at least four characters")
		self.search_input.Bind(wx.EVT_TEXT, self._on_search_text)
		self.search_input.Bind(wx.EVT_TEXT_ENTER, lambda _event: self._run_search())
		search_row.Add(self.search_input, 1, wx.RIGHT, 6)
		self.search_button = wx.Button(panel, label="Search")
		self.search_button.SetName("Search Lichess for the typed username")
		self.search_button.Bind(wx.EVT_BUTTON, lambda _event: self._run_search())
		search_row.Add(self.search_button, 0, wx.RIGHT, 6)
		self.clear_search_button = wx.Button(panel, label="Clear search")
		self.clear_search_button.SetName("Clear search results and return to followed players")
		self.clear_search_button.Bind(wx.EVT_BUTTON, lambda _event: self._clear_search())
		search_row.Add(self.clear_search_button, 0, wx.RIGHT, 6)
		self.exact_profile_button = wx.Button(panel, label="Open exact username")
		self.exact_profile_button.SetName(
			"Open the typed username's profile directly, including names shorter than four characters"
		)
		self.exact_profile_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_exact_profile())
		search_row.Add(self.exact_profile_button)
		layout.Add(search_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		self.search_results = wx.ListBox(panel, style=wx.LB_SINGLE, size=(-1, 120))
		name_field(self.search_results, "Lichess player search results", store=self._named_accessibles)
		self.search_results.Bind(wx.EVT_LISTBOX, self._on_search_result_selected)
		self.search_results.Bind(wx.EVT_LISTBOX_DCLICK, lambda _event: self._open_search_profile())
		self._search_rows = AccessibleListAdapter(self.search_results)
		self.search_results.Hide()
		layout.Add(self.search_results, 1, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
		search_actions = wx.BoxSizer(wx.HORIZONTAL)
		self.follow_selected_button = wx.Button(panel, label="Follow")
		self.follow_selected_button.SetName("Follow the selected search result")
		self.follow_selected_button.Bind(wx.EVT_BUTTON, lambda _event: self._follow_search_result())
		search_actions.Add(self.follow_selected_button, 0, wx.RIGHT, 6)
		self.search_profile_button = wx.Button(panel, label="View profile")
		self.search_profile_button.SetName("View the selected search result's profile")
		self.search_profile_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_search_profile())
		search_actions.Add(self.search_profile_button, 0, wx.RIGHT, 6)
		self.search_actions_sizer = search_actions
		for control in (
			self.follow_selected_button, self.search_profile_button,
		):
			control.Hide()
		layout.Add(search_actions, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.ALIGN_RIGHT, 10)

		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizer(outer)

		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)
		self._unsubscribe = self._controller.subscribe(self._on_state)
		self._controller.activate()
		self._render(self._controller.state())
		wx.CallLater(150, self._focus_initial_control)

	def _focus_initial_control(self) -> None:
		if self._closing:
			return
		try:
			if self._controller.state().visible_players:
				self.player_list.SetFocus()
			else:
				self.presence_choice.SetFocus()
		except RuntimeError:
			self._closing = True

	def _on_state(self, state: FriendsState) -> None:
		if self._closing:
			return
		wx.CallAfter(self._render, state)

	def _render(self, state: FriendsState) -> None:
		if self._closing:
			return
		try:
			self._render_state(state)
		except RuntimeError:
			# A queued CallAfter can arrive after the host destroyed the window.
			self._closing = True

	def _render_state(self, state: FriendsState) -> None:
		focused = self.FindFocus()
		players = state.visible_players
		items = tuple(
			AccessibleListItem(player.id, format_followed_player(player)) for player in players
		)
		selected_before = self._player_rows.selected_id()
		self._player_rows.render(items)
		if state.selected_id is not None:
			self._player_rows.select(state.selected_id)
		elif selected_before is not None:
			self.player_list.SetSelection(-1)
		self.status_label.SetLabel(format_friends_state_summary(state))
		self._update_action_buttons(state)
		self._render_profile(state)
		self._render_search(state)
		self._announce_presence_transitions(state)
		if focused is not None and not focused.IsShown():
			focus_if_available(self.player_list)

	def _announce_presence_transitions(self, state: FriendsState) -> None:
		"""Announce only confirmed changes after the first baseline is established."""
		current = {player.id: (player.online, player.playing) for player in state.data.players}
		baseline, self._presence_baseline = self._presence_baseline, current
		if baseline is None:
			return
		store = self._notification_preferences
		preferences = store.current() if store is not None else NotificationPreferences()
		active = bool(self._game_active()) if self._game_active is not None else False
		names = {player.id: player.username for player in state.data.players}
		for player_id, (online, playing) in current.items():
			previous = baseline.get(player_id)
			if previous is None:
				continue
			name = names.get(player_id, player_id)
			if (
				online is not None
				and previous[0] is not None
				and online != previous[0]
				and should_notify(preferences, NotificationKind.FRIEND_ONLINE, game_active=active)
			):
				self._announce(f"{name} is now {'online' if online else 'offline'}.")
			if (
				playing
				and not previous[1]
				and should_notify(preferences, NotificationKind.FRIEND_PLAYING, game_active=active)
			):
				self._announce(f"{name} started a public game.")

	def _update_action_buttons(self, state: FriendsState) -> None:
		selected = state.selected
		self.unfollow_button.Enable(selected is not None and state.pending_relationship is None)
		self.profile_button.Enable(selected is not None)
		self.challenge_button.Enable(selected is not None)
		self.watch_button.Enable(state.can_watch)
		self.open_lichess_button.Enable(selected is not None)
		if self.authorize_button.IsShown() != state.authorization_required:
			self.authorize_button.Show(state.authorization_required)
			self._panel.Layout()
		self.authorize_button.Enable(self._on_authorize is not None)
		if selected is not None:
			self.unfollow_button.SetName(f"Unfollow {selected.username}")
			self.challenge_button.SetName(f"Challenge {selected.username}")
			if state.can_watch:
				self.watch_button.SetName(f"Watch {selected.username}'s public game")

	def _render_profile(self, state: FriendsState) -> None:
		visible = state.profile is not None or state.profile_in_progress or state.profile_error is not None
		was_visible = self.profile_text.IsShown()
		self.profile_text.Show(visible)
		self.close_profile_button.Show(visible)
		self.profile_label.Show(visible)
		loaded = state.profile is not None
		self.profile_challenge_button.Show(visible and loaded)
		self.profile_follow_button.Show(visible and loaded)
		self.profile_games_button.Show(visible and loaded)
		if visible != was_visible:
			self._panel.Layout()
			if visible:
				wx.CallLater(20, focus_if_available, self.close_profile_button)
		if not visible:
			self.profile_label.SetLabel("")
			self.profile_text.SetValue("")
			return
		if state.profile_in_progress:
			self.profile_label.SetLabel(f"Loading {state.profile_username or 'player'} profile…")
			self.profile_text.SetValue("")
			return
		if state.profile is None:
			self.profile_label.SetLabel(state.profile_error or "Profile unavailable.")
			self.profile_text.SetValue("")
			return
		following = state.profile.id in {player.id for player in state.data.players}
		self.profile_label.SetLabel(format_profile_summary(state.profile, following=following))
		self.profile_text.SetValue(format_profile_details(state.profile, following=following))
		self.profile_follow_button.SetLabel("Unfollow" if following else "Follow")
		self.profile_follow_button.SetName(
			f"Unfollow {state.profile.username}" if following else f"Follow {state.profile.username}"
		)
		self.profile_challenge_button.SetName(f"Challenge {state.profile.username}")
		pending = state.pending_relationship is not None
		self.profile_challenge_button.Enable(not pending)
		self.profile_follow_button.Enable(not pending)
		# The action row changes visibility from the loading render to the
		# loaded render without changing the panel's own visibility, so always
		# re-lay out the panel while the profile is shown.
		self._panel.Layout()

	def _render_search(self, state: FriendsState) -> None:
		profile_open = (
			state.profile is not None or state.profile_in_progress or state.profile_error is not None
		)
		visible = (
			bool(state.search_term) or bool(state.search_results) or state.search_in_progress
		) and not profile_open
		was_visible = self.search_results.IsShown()
		self.search_results.Show(visible)
		for control in (self.follow_selected_button, self.search_profile_button):
			control.Show(visible)
		if visible != was_visible:
			self._panel.Layout()
		items = tuple(
			AccessibleListItem(hit.id, format_player_hit(hit)) for hit in state.search_results
		)
		self._search_rows.render(items)
		if not visible:
			self.search_results.SetSelection(-1)
		if state.search_in_progress:
			self.search_button.SetName("Searching Lichess…")
			self.search_button.Enable(False)
		else:
			self.search_button.SetName("Search Lichess for the typed username")
			self.search_button.Enable(True)
		selected = self._selected_search_hit(state)
		self.follow_selected_button.Enable(selected is not None)
		self.search_profile_button.Enable(selected is not None)
		if selected is not None and any(player.id == selected.id for player in state.data.players):
			self.follow_selected_button.SetLabel("Following")
			self.follow_selected_button.SetName(f"Already following {selected.username}")
			self.follow_selected_button.Enable(False)
		elif selected is not None:
			self.follow_selected_button.SetLabel("Follow")
			self.follow_selected_button.SetName(f"Follow {selected.username}")
		if state.search_error:
			self.status_label.SetLabel(state.search_error)

	def _selected_search_hit(self, state: FriendsState):
		index = self.search_results.GetSelection()
		if 0 <= index < len(state.search_results):
			return state.search_results[index]
		return None

	def _on_filter_changed(self, _event: wx.CommandEvent) -> None:
		index = self.presence_choice.GetSelection()
		self._controller.set_filter(
			SocialFilter.ALL if index == 0 else SocialFilter.ONLINE if index == 1 else SocialFilter.PLAYING
		)

	def _on_name_filter(self, _event: wx.CommandEvent) -> None:
		self._controller.set_query(self.name_filter.GetValue())

	def _on_player_selected(self, _event: wx.CommandEvent) -> None:
		selected = self._player_rows.selected_id()
		self._controller.select(selected)
		if selected is not None:
			state = self._controller.state()
			player = state.selected
			if player is not None:
				self._announce(format_followed_player(player))

	def _on_search_result_selected(self, _event: wx.CommandEvent) -> None:
		self._render_search(self._controller.state())

	def _on_search_text(self, _event: wx.CommandEvent) -> None:
		if self._search_timer is not None:
			self._search_timer.Stop()
			self._search_timer = None
		term = self.search_input.GetValue().strip()
		if len(term) < 4:
			return
		self._search_timer = wx.CallLater(_SEARCH_DEBOUNCE_MS, self._run_search)

	def _run_search(self) -> None:
		self._search_timer = None
		self._controller.search(self.search_input.GetValue())

	def _open_exact_profile(self) -> None:
		"""Open the typed username through the documented profile endpoint."""
		term = self.search_input.GetValue().strip()
		if not term:
			self._announce("Type a Lichess username first.")
			focus_if_available(self.search_input)
			return
		self._controller.open_profile(term)

	def _clear_search(self) -> None:
		self._controller.clear_search()
		self.search_input.SetValue("")
		focus_if_available(self.search_input)

	def _follow_search_result(self) -> None:
		hit = self._selected_search_hit(self._controller.state())
		if hit is not None:
			self._controller.follow(hit.username)

	def _open_search_profile(self) -> None:
		hit = self._selected_search_hit(self._controller.state())
		if hit is not None:
			self._controller.open_profile(hit.username)
			focus_if_available(self.close_profile_button)

	def _open_selected_profile(self) -> None:
		player = self._controller.state().selected
		if player is None:
			self._announce("Select a player first.")
			return
		self._controller.open_profile(player.username)
		focus_if_available(self.close_profile_button)

	def _close_profile(self) -> None:
		self._controller.close_profile()
		focus_if_available(self.player_list)

	def _challenge_selected(self) -> None:
		player = self._controller.state().selected
		if player is None:
			self._announce("Select a player first.")
			return
		self.chosen_action = ("challenge", player.username)
		self.EndModal(wx.ID_OK)

	def _challenge_profile(self) -> None:
		profile = self._controller.state().profile
		if profile is None:
			return
		self.chosen_action = ("challenge", profile.username)
		self.EndModal(wx.ID_OK)

	def _open_profile_games(self) -> None:
		"""Public game history is a website route; there is no documented listing call."""
		profile = self._controller.state().profile
		if profile is None:
			return
		webbrowser.open(f"https://lichess.org/@/{profile.username}/all")
		self._announce(
			"Opening this player's public games on Lichess. "
			"Completed games can also be reviewed in My Games."
		)

	def _toggle_profile_follow(self) -> None:
		state = self._controller.state()
		profile = state.profile
		if profile is None:
			return
		if profile.id in {player.id for player in state.data.players}:
			self._controller.unfollow(profile.username)
		else:
			self._controller.follow(profile.username)

	def _watch_selected(self) -> None:
		player = self._controller.state().selected
		if player is None or not player.playing or not player.game_id:
			self._announce(f"{player.username if player else 'That player'} is not playing a public game.")
			return
		self.chosen_action = ("watch", player.game_id)
		self.EndModal(wx.ID_OK)

	def _open_selected_on_lichess(self) -> None:
		player = self._controller.state().selected
		if player is None:
			return
		webbrowser.open(f"https://lichess.org/@/{player.username}")

	def _on_key(self, event: wx.KeyEvent) -> None:
		code = event.GetKeyCode()
		if code == wx.WXK_ESCAPE:
			if self.profile_text.IsShown():
				self._close_profile()
			else:
				self._dismiss()
		elif code == wx.WXK_F5:
			self._controller.refresh()
		else:
			event.Skip()

	def _dismiss(self) -> None:
		self.chosen_action = None
		if self.IsModal():
			self.EndModal(wx.ID_CANCEL)
		else:
			self.Close()

	def dispose(self) -> None:
		"""Release resources before the host destroys this window.

		``EndModal`` only hides a dialog, so the host destroys it directly and
		no ``EVT_CLOSE`` arrives. Without this explicit disposal a queued
		``CallAfter`` render can touch a deleted ListBox.
		"""
		self._dispose_resources()

	def _dispose_resources(self) -> None:
		if self._closing:
			return
		self._closing = True
		if self._search_timer is not None:
			self._search_timer.Stop()
			self._search_timer = None
		self._unsubscribe()
		self._speech.invalidate_session(self._speech_session_id)
		self._controller.close()

	def _on_close(self, event: wx.CloseEvent) -> None:
		if self._closing:
			event.Skip()
			return
		self._dispose_resources()
		dismiss_dialog(self, event)

	def _announce(self, message: str) -> None:
		if self._closing or not message:
			return
		self._speech.announce(
			SpeechEvent(
				message,
				AnnouncementCategory.APPLICATION_STATE,
				AnnouncementPriority.NORMAL,
				"friends",
				session_id=self._speech_session_id,
			),
			lambda text: deliver_speech_message(text, AnnouncementPriority.NORMAL),
		)
