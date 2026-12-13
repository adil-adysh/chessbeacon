"""Accessible native My Games dialog for browsing, filtering, and reviewing Lichess games."""

from __future__ import annotations

from collections.abc import Callable
from uuid import uuid4

import wx

from ..application.lichess_platform import (
	CompletedGameFilter,
	CompletedGameSort,
	CompletedGameSummary,
)
from ..application.my_games import MyGamesController, MyGamesState
from ..chess_core.pgn import PGNReview
from ..offline.persistence import write_pgn_atomically
from ..presentation.my_games import (
	describe_completed_game_details,
	format_completed_game_summary,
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


class MyGamesDialog(wx.Dialog):
	"""Browse completed Lichess games immediately from cache and synchronize incrementally."""

	def __init__(
		self,
		parent: wx.Window,
		controller: MyGamesController,
		speech: SpeechCoordinator | None = None,
		*,
		on_open_pgn: Callable[[str, str], None],
		on_open_review: Callable[[str, str, PGNReview], None] | None = None,
		on_open_account: Callable[[], None] | None = None,
	) -> None:
		super().__init__(parent, title="ChessBeacon — My Games", size=(860, 620))
		self._controller = controller
		self._speech = speech or SpeechCoordinator()
		self._on_open_pgn = on_open_pgn
		self._on_open_review = on_open_review
		self._on_open_account = on_open_account
		self._speech_session_id = f"my-games-{uuid4().hex}"
		self._speech.set_foreground_session(self._speech_session_id)
		self._closing = False
		self._filter_debounce_timer: wx.CallLater | None = None

		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.VERTICAL)

		heading = wx.StaticText(panel, label="Browse your downloaded Lichess games, filter locally, or open a game for review")
		heading.SetName("My Games instructions")
		layout.Add(heading, 0, wx.ALL | wx.EXPAND, 10)

		self.status_label = wx.StaticText(panel, label="")
		self.status_label.SetName("My Games synchronization and filter status")
		layout.Add(self.status_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		# Local filtering row (never performs remote requests per keystroke)
		filter_row = wx.BoxSizer(wx.HORIZONTAL)
		filter_row.Add(wx.StaticText(panel, label="Filter opponent"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		self.opponent_filter = wx.TextCtrl(panel)
		self.opponent_filter.SetName("Filter downloaded games by opponent name")
		self.opponent_filter.Bind(wx.EVT_TEXT, self._on_opponent_text)
		filter_row.Add(self.opponent_filter, 1, wx.RIGHT, 8)

		self._named_accessibles: list[wx.Accessible] = []
		self.color_choice = wx.Choice(panel, choices=["All colors", "White", "Black"])
		name_field(self.color_choice, "Filter by your color", store=self._named_accessibles)
		self.color_choice.SetSelection(0)
		self.color_choice.Bind(wx.EVT_CHOICE, self._on_filter_changed)
		filter_row.Add(self.color_choice, 0, wx.RIGHT, 6)

		self.result_choice = wx.Choice(panel, choices=["All results", "Won", "Lost", "Draw"])
		name_field(self.result_choice, "Filter by game result", store=self._named_accessibles)
		self.result_choice.SetSelection(0)
		self.result_choice.Bind(wx.EVT_CHOICE, self._on_filter_changed)
		filter_row.Add(self.result_choice, 0, wx.RIGHT, 6)

		self.rated_choice = wx.Choice(panel, choices=["Rated and casual", "Rated only", "Casual only"])
		name_field(self.rated_choice, "Filter by rated or casual", store=self._named_accessibles)
		self.rated_choice.SetSelection(0)
		self.rated_choice.Bind(wx.EVT_CHOICE, self._on_filter_changed)
		filter_row.Add(self.rated_choice, 0, wx.RIGHT, 6)

		self.sort_choice = wx.Choice(panel, choices=["Most recent", "Oldest first", "Opponent"])
		name_field(self.sort_choice, "Sort downloaded games", store=self._named_accessibles)
		self.sort_choice.SetSelection(0)
		self.sort_choice.Bind(wx.EVT_CHOICE, self._on_sort_changed)
		filter_row.Add(self.sort_choice)
		layout.Add(filter_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		self.game_list = wx.ListBox(panel, style=wx.LB_SINGLE)
		name_field(self.game_list, "Completed Lichess games", store=self._named_accessibles)
		self.game_list.Bind(wx.EVT_LISTBOX, self._on_game_selected)
		self.game_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _event: self._open_selected_game())
		self._game_rows = AccessibleListAdapter(self.game_list)
		layout.Add(self.game_list, 1, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		# Optional direct ID input
		direct_row = wx.BoxSizer(wx.HORIZONTAL)
		direct_row.Add(wx.StaticText(panel, label="Open by game ID"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		self.direct_id_input = wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER)
		self.direct_id_input.SetName("Optional 8-character Lichess game ID")
		self.direct_id_input.Bind(wx.EVT_TEXT_ENTER, lambda _event: self._open_direct_id())
		direct_row.Add(self.direct_id_input, 1, wx.RIGHT, 6)
		self.open_id_button = wx.Button(panel, label="Open ID")
		self.open_id_button.SetName("Open game by Lichess ID for review")
		self.open_id_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_direct_id())
		direct_row.Add(self.open_id_button)
		layout.Add(direct_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		buttons = wx.BoxSizer(wx.HORIZONTAL)
		self.open_button = wx.Button(panel, label="Open for review")
		self.open_button.SetName("Open selected game in Review and Analyze")
		self.open_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_selected_game())
		buttons.Add(self.open_button, 0, wx.RIGHT, 6)

		self.save_button = wx.Button(panel, label="Save PGN…")
		self.save_button.SetName("Save selected game as a PGN file")
		self.save_button.Bind(wx.EVT_BUTTON, lambda _event: self._save_selected_pgn())
		buttons.Add(self.save_button, 0, wx.RIGHT, 6)

		self.details_button = wx.Button(panel, label="Game details")
		self.details_button.SetName("Show detailed information for the selected game")
		self.details_button.Bind(wx.EVT_BUTTON, lambda _event: self._show_details())
		buttons.Add(self.details_button, 0, wx.RIGHT, 6)

		self.prev_page_button = wx.Button(panel, label="Previous page")
		self.prev_page_button.SetName("Show previous page of downloaded games")
		self.prev_page_button.Bind(wx.EVT_BUTTON, lambda _event: self._previous_page())
		buttons.Add(self.prev_page_button, 0, wx.RIGHT, 6)

		self.next_page_button = wx.Button(panel, label="Next page")
		self.next_page_button.SetName("Show next page of downloaded games")
		self.next_page_button.Bind(wx.EVT_BUTTON, lambda _event: self._next_page())
		buttons.Add(self.next_page_button, 0, wx.RIGHT, 6)

		self.older_button = wx.Button(panel, label="Load older games")
		self.older_button.SetName("Download an older batch of games from Lichess")
		self.older_button.Bind(wx.EVT_BUTTON, lambda _event: self._load_older())
		buttons.Add(self.older_button, 0, wx.RIGHT, 6)

		self.refresh_button = wx.Button(panel, label="Refresh")
		self.refresh_button.SetName("Check Lichess for newer completed games")
		self.refresh_button.Bind(wx.EVT_BUTTON, lambda _event: self._refresh())
		buttons.Add(self.refresh_button, 0, wx.RIGHT, 6)

		if self._on_open_account is not None:
			self.account_button = wx.Button(panel, label="Lichess account")
			self.account_button.SetName("Open Lichess account management")
			self.account_button.Bind(wx.EVT_BUTTON, lambda _event: self._on_open_account())
			buttons.Add(self.account_button, 0, wx.RIGHT, 6)

		self.back_button = wx.Button(panel, wx.ID_CANCEL, label="Main menu")
		self.back_button.SetName("Return to the ChessBeacon main menu")
		self.back_button.Bind(wx.EVT_BUTTON, lambda _event: self._dismiss())
		buttons.Add(self.back_button)

		layout.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, 10)
		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizer(outer)

		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)

		self._unsubscribe = self._controller.subscribe(self._on_controller_state)
		self._controller.activate()
		self._render_state(self._controller.state())
		wx.CallAfter(lambda: focus_if_available(self.game_list))

	def _on_controller_state(self, state: MyGamesState) -> None:
		if self._closing:
			return
		wx.CallAfter(self._render_state, state)

	def _render_state(self, state: MyGamesState) -> None:
		if self._closing:
			return
		focused = self.FindFocus()
		items = tuple(
			AccessibleListItem(game.game_id, format_completed_game_summary(game))
			for game in state.visible_games
		)
		self._game_rows.render(items)
		if state.selected_game_id is not None:
			self._game_rows.select(state.selected_game_id)
		self.status_label.SetLabel(
			state.status_notice or self._controller.search_completeness_message()
		)
		has_selection = self._controller.selected_game() is not None
		self.open_button.Enable(has_selection and state.opening_game_id is None)
		self.save_button.Enable(has_selection and state.opening_game_id is None)
		self.details_button.Enable(has_selection)
		self.prev_page_button.Enable(state.has_previous_page and not state.query_in_progress)
		self.next_page_button.Enable(state.has_next_page and not state.query_in_progress)
		self.older_button.Enable(
			state.account.is_verified and state.has_more_remote and not state.loading_older
		)
		self.refresh_button.Enable(state.account.is_verified and not state.refresh_in_progress)
		if focused is not None and not focused.IsEnabled():
			focus_if_available(self.game_list if self.game_list.GetCount() > 0 else self.back_button)

	def _on_opponent_text(self, _event: wx.CommandEvent) -> None:
		if self._closing:
			return
		if self._filter_debounce_timer is not None and self._filter_debounce_timer.IsRunning():
			self._filter_debounce_timer.Stop()
		self._filter_debounce_timer = wx.CallLater(180, self._apply_filter_from_controls)

	def _on_filter_changed(self, _event: wx.CommandEvent) -> None:
		if self._filter_debounce_timer is not None and self._filter_debounce_timer.IsRunning():
			self._filter_debounce_timer.Stop()
		self._apply_filter_from_controls()

	def _apply_filter_from_controls(self) -> None:
		if self._closing:
			return
		colors = ("all", "white", "black")
		results = ("all", "win", "loss", "draw")
		rated_vals = ("all", "rated", "casual")
		criteria = CompletedGameFilter(
			opponent_query=self.opponent_filter.GetValue(),
			color=colors[max(0, self.color_choice.GetSelection())],
			result=results[max(0, self.result_choice.GetSelection())],
			rated=rated_vals[max(0, self.rated_choice.GetSelection())],
		)
		self._controller.set_filter(criteria)

	def _on_sort_changed(self, _event: wx.CommandEvent) -> None:
		sorts = (CompletedGameSort.RECENT, CompletedGameSort.OLDEST, CompletedGameSort.OPPONENT)
		self._controller.set_sort(sorts[max(0, self.sort_choice.GetSelection())])

	def _on_game_selected(self, _event: wx.CommandEvent) -> None:
		selected = self._game_rows.selected_id()
		self._controller.select_game(selected)

	def _open_selected_game(self) -> None:
		game = self._controller.selected_game()
		if game is None:
			self._announce("Select a completed game first.")
			return
		self._open_game_by_id(game.game_id)

	def _open_direct_id(self) -> None:
		game_id = self.direct_id_input.GetValue().strip()
		if not game_id:
			self._announce("Enter an 8-character Lichess game ID.")
			focus_if_available(self.direct_id_input)
			return
		self._open_game_by_id(game_id)

	def _open_game_by_id(self, game_id: str) -> None:
		def loaded(resolved_id: str, pgn: str) -> None:
			if self._closing:
				return
			self._begin_close()
			dismiss_dialog(self, wx.ID_OK)
			self._on_open_pgn(resolved_id, pgn)

		def review_loaded(resolved_id: str, pgn: str, review: PGNReview) -> None:
			if self._closing:
				return
			self._begin_close()
			dismiss_dialog(self, wx.ID_OK)
			if self._on_open_review is not None:
				self._on_open_review(resolved_id, pgn, review)
			else:
				self._on_open_pgn(resolved_id, pgn)

		def failed(_gid: str, message: str) -> None:
			if not self._closing:
				self._announce(f"Could not open game. {message}")

		self._controller.open_game_pgn(
			game_id,
			on_loaded=loaded,
			on_error=failed,
			on_review_loaded=review_loaded if self._on_open_review is not None else None,
		)

	def _save_selected_pgn(self) -> None:
		game = self._controller.selected_game()
		if game is None:
			self._announce("Select a completed game first.")
			return
		dialog = wx.FileDialog(
			self,
			message="Save Lichess game as PGN",
			defaultFile=f"{game.game_id}.pgn",
			wildcard="Portable Game Notation (*.pgn)|*.pgn",
			style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
		)
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			path = dialog.GetPath()
		finally:
			dialog.Destroy()

		def loaded(_gid: str, pgn: str) -> None:
			if self._closing:
				return
			try:
				write_pgn_atomically(path, pgn)
			except OSError as error:
				self._announce(f"Could not save PGN. {error}")
				return
			self._announce("PGN saved.")

		def failed(_gid: str, message: str) -> None:
			if not self._closing:
				self._announce(f"Could not download game PGN. {message}")

		self._controller.open_game_pgn(game.game_id, on_loaded=loaded, on_error=failed)

	def _show_details(self) -> None:
		game: CompletedGameSummary | None = self._controller.selected_game()
		if game is None:
			self._announce("Select a completed game first.")
			return
		wx.MessageBox(describe_completed_game_details(game), "Game Details", wx.OK | wx.ICON_INFORMATION, self)

	def _load_older(self) -> None:
		self._controller.load_older_games()

	def _previous_page(self) -> None:
		self._controller.previous_page()

	def _next_page(self) -> None:
		self._controller.next_page()

	def _refresh(self) -> None:
		self._controller.refresh(force=True)

	def _announce(self, message: str) -> None:
		if self._closing or not message:
			return
		self._speech.announce(
			SpeechEvent(
				message,
				AnnouncementCategory.APPLICATION_STATE,
				AnnouncementPriority.NORMAL,
				"my-games",
				session_id=self._speech_session_id,
			),
			lambda text: deliver_speech_message(text, AnnouncementPriority.NORMAL),
		)

	def _on_key(self, event: wx.KeyEvent) -> None:
		if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and self.FindFocus() is self.game_list:
			self._open_selected_game()
		elif event.GetKeyCode() == wx.WXK_ESCAPE:
			self._dismiss()
		else:
			event.Skip()

	def _dismiss(self) -> None:
		self._begin_close()
		dismiss_dialog(self, wx.ID_CANCEL)

	def _begin_close(self) -> None:
		if self._closing:
			return
		self._closing = True
		if self._filter_debounce_timer is not None and self._filter_debounce_timer.IsRunning():
			self._filter_debounce_timer.Stop()
		self._filter_debounce_timer = None
		self._unsubscribe()
		self._controller.close()

	def _on_close(self, event: wx.CloseEvent) -> None:
		self._begin_close()
		if self.IsModal():
			self.EndModal(wx.ID_CANCEL)
		else:
			self.Destroy()

	def prepare_for_shutdown(self) -> None:
		"""Stop owned work; NVDA ends the modal loop during exit."""
		self._begin_close()

	def close_for_shutdown(self) -> None:
		self._begin_close()
		dismiss_dialog(self, wx.ID_CANCEL)
