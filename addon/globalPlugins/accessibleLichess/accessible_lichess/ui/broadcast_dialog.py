"""Native official broadcast browser dialog."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import wx

from ..application.broadcast_browser import BroadcastBrowserController, DiscoverySource
from ..application.broadcast_commands import (
	BroadcastCommandKind,
	parse_broadcast_command,
	resolve_broadcast_round,
)
from ..application.broadcast_filters import (
	EventFilter,
	EventSortOrder,
	GameFilter,
	GameSortOrder,
	RoundFilter,
	RoundSortOrder,
)
from ..application.broadcast_models import (
	BroadcastGame,
	BroadcastLink,
	BroadcastLinkKind,
	BroadcastRound,
	BroadcastRoundDetails,
	BroadcastTournament,
	MetadataCompleteness,
)
from ..application.broadcast_navigation import BroadcastPage, adjacent_visible_identity
from ..application.broadcast_preferences import BroadcastPreferences, RecentlyWatchedBroadcast
from ..offline.persistence import write_pgn_atomically
from ..presentation.broadcast_browser import (
	BroadcastAction,
	BroadcastBrowserPresentation,
	project_broadcast_browser,
)
from ..presentation.broadcast_labels import (
	describe_broadcast_game_details,
	describe_broadcast_tournament_details,
	format_broadcast_game,
	format_broadcast_round,
	format_broadcast_tournament,
)
from ..presentation.speech import SpeechCoordinator
from ..sessions.broadcast_round import BroadcastRoundSession
from ..ui.account_control_state import account_control_presentation
from ..ui.dialog_lifecycle import dismiss_dialog
from .accessibility import NamedAccessible as _NamedAccessible
from .accessible_list import AccessibleListAdapter, AccessibleListItem
from .dialog_lifecycle import safe_end_modal
from .keyboard_adapter import is_unmodified_f1
from .line_document_view import present_text_document
from .navigation import Activity, context_help_report
from .spectator_dialogs import (
	WatchGameDialog,
	_announce_browser_status,
	_restore_modal_focus,
)

BroadcastViewerFactory = Callable[
	[wx.Window, BroadcastGame, BroadcastRoundSession, Callable[[], None]], WatchGameDialog
]


@dataclass(frozen=True)
class DirectNavigationIntent:
	"""Generation-fenced target captured for deferred direct broadcast navigation."""

	navigation_generation: int
	account_id: str | None
	round_id: str
	game_id: str
	request_id: int


class OfficialBroadcastsDialog(wx.Dialog):
	"""Discover official Lichess broadcasts and follow one round's live PGN updates."""

	def __init__(
		self,
		parent,
		controller: BroadcastBrowserController,
		speech: SpeechCoordinator,
		viewer_factory: BroadcastViewerFactory,
		*,
		preferences: BroadcastPreferences | None = None,
	):
		super().__init__(parent, title="ChessBeacon — Official broadcasts", size=(980, 680))
		self._controller = controller
		self._speech = speech
		self._viewer_factory = viewer_factory
		self._preferences = preferences
		self._round_session = controller.round_session
		self._executor = controller.executor
		if self._round_session is None or self._executor is None:
			raise RuntimeError("The broadcast controller is missing session or executor services")
		self._speech_session_id = f"official-broadcast-browser-{uuid4().hex}"
		self._speech.set_foreground_session(self._speech_session_id)
		self._all_tournaments: tuple[BroadcastTournament, ...] = ()
		self._tournaments: tuple[BroadcastTournament, ...] = ()
		self._rounds: tuple[BroadcastRound, ...] = ()
		self._all_rounds: tuple[BroadcastRound, ...] = ()
		self._games: dict[str, BroadcastGame] = {}
		self._visible_games: tuple[BroadcastGame, ...] = ()
		self._round_filter = RoundFilter()
		self._game_filter = GameFilter()
		self._event_filter = EventFilter()
		self._search_page = 1
		self._search_query = ""
		self._event_detail_generation = 0
		self._event_details_loading = False
		self._search_generation = 0
		self._loading = False
		self._pending_after_auth: Callable[[], None] | None = None
		self._list_accessibility: list[wx.Accessible] = []
		self._active_round_id: str | None = None
		self._completed_round_generation = 0
		self._round_export_generation = 0
		self._direct_url_generation = 0
		self._nav_generation = 0
		self._direct_game_id: str | None = None
		self._pending_navigation_intent: DirectNavigationIntent | None = None
		self._round_connection_status = "Waiting for live updates."
		self._round_retry_available = False
		self._round_retry_connecting = False
		self._watcher: WatchGameDialog | None = None
		self._closing = False
		self._list_cancel = threading.Event()
		self._result_source = "public list"
		self._browser_page = "events"
		self._opened_event_id: str | None = None
		self._loaded_round_id: str | None = None
		self._suppress_controller_sync = False
		self._filter_announcement_timer: wx.CallLater | None = None
		self._last_account_control_state = controller.account_control_state
		self._last_account_id = controller.account.account_id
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
		initial_account_text = (
			account_control_presentation(controller.account_control_state).status
			if controller.account_control_state is not None
			else "Lichess: Not connected"
		)
		self.account_status = wx.StaticText(self, label=initial_account_text)
		self.account_status.SetName("Lichess account sign-in status")
		root.Add(self.account_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)
		event_filter_row = wx.BoxSizer(wx.HORIZONTAL)
		self.event_filter_input = wx.TextCtrl(self)
		self.event_filter_input.SetName("Filter events already loaded in ChessBeacon")
		self.event_filter_input.SetHint("Filter loaded events")
		self._event_filter_accessibility = _NamedAccessible(self.event_filter_input, "Filter loaded broadcast events")
		self.event_filter_input.SetAccessible(self._event_filter_accessibility)
		self.event_filter_input.Bind(wx.EVT_TEXT, self._on_local_filter)
		filter_label = wx.StaticText(self, label="Filter events:")
		filter_label.SetName("Local event filter label")
		event_filter_row.Add(filter_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		event_filter_row.Add(self.event_filter_input, 1, wx.RIGHT, 8)
		self.event_status_choice = wx.Choice(self, choices=["All event statuses", "Live", "Upcoming", "Completed"])
		self.event_status_choice.SetName("Filter events by live, upcoming or completed status")
		self.event_status_choice.SetSelection(0)
		self.event_status_choice.Bind(wx.EVT_CHOICE, self._on_event_options)
		event_filter_row.Add(self.event_status_choice, 0, wx.RIGHT, 8)
		self.event_sort_choice = wx.Choice(self, choices=["Live first", "Date ascending", "Date descending", "Name"])
		self.event_sort_choice.SetName("Sort official broadcasts")
		self.event_sort_choice.SetSelection(0)
		self.event_sort_choice.Bind(wx.EVT_CHOICE, self._on_event_options)
		event_filter_row.Add(self.event_sort_choice)
		self._event_filter_row = event_filter_row
		root.Add(event_filter_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
		search_row = wx.BoxSizer(wx.HORIZONTAL)
		self.search_query_input = wx.TextCtrl(self, style=wx.TE_PROCESS_ENTER)
		self.search_query_input.SetName("Search all official broadcasts on Lichess")
		self.search_query_input.SetHint("Search Lichess broadcasts")
		self._remote_search_accessibility = _NamedAccessible(
			self.search_query_input, "Event name to search on Lichess"
		)
		self.search_query_input.SetAccessible(self._remote_search_accessibility)
		self.search_query_input.Bind(wx.EVT_TEXT_ENTER, self._search_all)
		search_label = wx.StaticText(self, label="Search Lichess:")
		search_label.SetName("Remote official broadcast search label")
		search_row.Add(search_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		search_row.Add(self.search_query_input, 1, wx.RIGHT, 6)
		search_button = wx.Button(self, label="Search all broadcasts")
		search_button.SetName("Search recent official broadcasts on Lichess using study:read")
		search_button.Bind(wx.EVT_BUTTON, lambda _event: self.dispatch(BroadcastAction.SEARCH))
		search_row.Add(search_button, 0, wx.RIGHT, 6)
		open_url_button = wx.Button(self, label="Open broadcast URL")
		open_url_button.SetName("Open a validated Lichess broadcast, round or game URL")
		open_url_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_broadcast_url())
		search_row.Add(open_url_button, 0, wx.RIGHT, 6)
		recent_button = wx.Button(self, label="Recently watched")
		recent_button.SetName("Open one of the recently watched broadcast games")
		recent_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_recently_watched())
		search_row.Add(recent_button, 0, wx.RIGHT, 6)
		refresh_button = wx.Button(self, label="Refresh official list")
		refresh_button.SetName("Refresh the public official broadcasts list")
		refresh_button.Bind(wx.EVT_BUTTON, lambda _event: self.dispatch(BroadcastAction.REFRESH))
		search_row.Add(refresh_button)
		self._event_search_row = search_row
		root.Add(search_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
		command_row = wx.BoxSizer(wx.HORIZONTAL)
		command_label = wx.StaticText(self, label="Broadcast command:")
		command_label.SetName("Keyboard command input for broadcast browsing")
		self.command_input = wx.TextCtrl(self, style=wx.TE_PROCESS_ENTER)
		self.command_input.SetName("Type an event, player, round, game status, sort or open URL command")
		self.command_input.SetHint('Try events live championship, player gukesh, round latest, or open <URL>')
		self.command_input.Bind(wx.EVT_TEXT_ENTER, self._run_broadcast_command)
		command_button = wx.Button(self, label="Run command")
		command_button.SetName("Run the typed broadcast browser command")
		command_button.Bind(wx.EVT_BUTTON, self._run_broadcast_command)
		command_row.Add(command_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		command_row.Add(self.command_input, 1, wx.RIGHT, 6)
		command_row.Add(command_button)
		root.Add(command_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
		page_row = wx.BoxSizer(wx.HORIZONTAL)
		self.previous_page_button = wx.Button(self, label="Previous search results")
		self.previous_page_button.SetName("Show the previous page of remote broadcast search results")
		self.previous_page_button.Disable()
		self.previous_page_button.Bind(wx.EVT_BUTTON, lambda _event: self.dispatch(BroadcastAction.PREVIOUS_PAGE))
		page_row.Add(self.previous_page_button, 0, wx.RIGHT, 6)
		self.next_page_button = wx.Button(self, label="Next search results")
		self.next_page_button.SetName("Show the next page of remote broadcast search results")
		self.next_page_button.Disable()
		self.next_page_button.Bind(wx.EVT_BUTTON, lambda _event: self.dispatch(BroadcastAction.NEXT_PAGE))
		page_row.Add(self.next_page_button)
		self._event_page_row = page_row
		root.Add(page_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		columns = wx.BoxSizer(wx.HORIZONTAL)
		self.tournament_list = wx.ListBox(self, choices=[])
		self.tournament_list.SetName("Official Lichess broadcast tournaments")
		self.tournament_list.Bind(wx.EVT_LISTBOX, self._on_tournament_selected)
		self.tournament_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _event: self._open_selected_event())
		self._event_rows = AccessibleListAdapter(self.tournament_list)
		self._event_column = self._labeled_column("Events", self.tournament_list)
		columns.Add(self._event_column, 2, wx.ALL | wx.EXPAND, 6)
		round_column = wx.BoxSizer(wx.VERTICAL)
		round_heading = wx.StaticText(self, label="Step 2: Rounds")
		round_heading.SetName("Rounds list")
		round_column.Add(round_heading, 0, wx.BOTTOM, 4)
		self.round_filter_input = wx.TextCtrl(self)
		self.round_filter_input.SetName("Filter rounds in the opened event")
		self.round_filter_input.SetHint("Filter rounds")
		self.round_filter_input.Bind(wx.EVT_TEXT, self._on_round_filter)
		round_column.Add(self.round_filter_input, 0, wx.BOTTOM | wx.EXPAND, 4)
		round_options = wx.BoxSizer(wx.HORIZONTAL)
		self.round_status_choice = wx.Choice(
			self, choices=["All round statuses", "Live", "Upcoming", "Awaiting previous", "Completed"]
		)
		self.round_status_choice.SetName("Filter rounds by status")
		self.round_status_choice.SetSelection(0)
		self.round_status_choice.Bind(wx.EVT_CHOICE, self._on_round_options)
		round_options.Add(self.round_status_choice, 1, wx.RIGHT, 6)
		self.round_sort_choice = wx.Choice(self, choices=["Round number", "Date ascending", "Date descending"])
		self.round_sort_choice.SetName("Sort broadcast rounds")
		self.round_sort_choice.SetSelection(0)
		self.round_sort_choice.Bind(wx.EVT_CHOICE, self._on_round_options)
		round_options.Add(self.round_sort_choice, 1)
		round_column.Add(round_options, 0, wx.BOTTOM | wx.EXPAND, 4)
		self.round_list = wx.ListBox(self, choices=[])
		self.round_list.SetName("Rounds in the selected official broadcast")
		self.round_list.Bind(wx.EVT_LISTBOX, self._on_round_selected)
		self._round_rows = AccessibleListAdapter(self.round_list)
		accessible = _NamedAccessible(self.round_list, "Rounds in the selected official broadcast")
		self.round_list.SetAccessible(accessible)
		self._list_accessibility.append(accessible)
		round_column.Add(self.round_list, 1, wx.EXPAND)
		self._round_column = round_column
		columns.Add(self._round_column, 1, wx.ALL | wx.EXPAND, 6)
		game_column = wx.BoxSizer(wx.VERTICAL)
		game_heading = wx.StaticText(self, label="Step 3: Games")
		game_heading.SetName("Games list")
		game_column.Add(game_heading, 0, wx.BOTTOM, 4)
		self.game_filter_input = wx.TextCtrl(self)
		self.game_filter_input.SetName("Filter games by player name")
		self.game_filter_input.SetHint("Filter by player")
		self.game_filter_input.Bind(wx.EVT_TEXT, self._on_game_filter)
		game_column.Add(self.game_filter_input, 0, wx.BOTTOM | wx.EXPAND, 4)
		game_options = wx.BoxSizer(wx.HORIZONTAL)
		self.game_status_choice = wx.Choice(
			self, choices=["All game statuses", "Unfinished", "White won", "Black won", "Draw"]
		)
		self.game_status_choice.SetName("Filter broadcast games by result")
		self.game_status_choice.SetSelection(0)
		self.game_status_choice.Bind(wx.EVT_CHOICE, self._on_game_options)
		game_options.Add(self.game_status_choice, 1, wx.RIGHT, 6)
		self.game_color_choice = wx.Choice(self, choices=["Both colors", "Playing White", "Playing Black"])
		self.game_color_choice.SetName("Filter player query by piece color")
		self.game_color_choice.SetSelection(0)
		self.game_color_choice.Bind(wx.EVT_CHOICE, self._on_game_options)
		game_options.Add(self.game_color_choice, 1, wx.RIGHT, 6)
		self.game_sort_choice = wx.Choice(self, choices=["Round order", "Player", "Result"])
		self.game_sort_choice.SetName("Sort broadcast games")
		self.game_sort_choice.SetSelection(0)
		self.game_sort_choice.Bind(wx.EVT_CHOICE, self._on_game_options)
		game_options.Add(self.game_sort_choice, 1)
		game_column.Add(game_options, 0, wx.BOTTOM | wx.EXPAND, 4)
		self.game_list = wx.ListBox(self, choices=[])
		self.game_list.SetName("Games in the selected broadcast round")
		self.game_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda _event: self._watch_selected_game())
		self.game_list.Bind(wx.EVT_LISTBOX, self._on_game_selected)
		self._game_rows = AccessibleListAdapter(self.game_list)
		accessible = _NamedAccessible(self.game_list, "Games in the selected broadcast round")
		self.game_list.SetAccessible(accessible)
		self._list_accessibility.append(accessible)
		game_column.Add(self.game_list, 1, wx.EXPAND)
		self._game_column = game_column
		columns.Add(self._game_column, 2, wx.ALL | wx.EXPAND, 6)
		self._browser_columns = columns
		root.Add(columns, 1, wx.EXPAND)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		self.open_event_button = wx.Button(self, label="Open selected event")
		self.open_event_button.SetName("Load the complete round list for the selected official broadcast")
		self.open_event_button.Disable()
		self.open_event_button.Bind(wx.EVT_BUTTON, lambda _event: self.dispatch(BroadcastAction.OPEN_EVENT))
		buttons.Add(self.open_event_button, 0, wx.RIGHT, 8)
		self.event_details_button = wx.Button(self, label="Event details")
		self.event_details_button.SetName("Read the selected broadcast tournament description and schedule")
		self.event_details_button.Disable()
		self.event_details_button.Bind(wx.EVT_BUTTON, lambda _event: self._show_selected_event_details())
		buttons.Add(self.event_details_button, 0, wx.RIGHT, 8)
		self.load_round_button = wx.Button(self, label="Load selected round games")
		self.load_round_button.SetName("Open the authenticated live PGN stream for the selected round")
		self.load_round_button.Disable()
		self.load_round_button.Bind(wx.EVT_BUTTON, lambda _event: self.dispatch(BroadcastAction.OPEN_ROUND))
		buttons.Add(self.load_round_button, 0, wx.RIGHT, 8)
		self.export_round_button = wx.Button(self, label="Export round PGN")
		self.export_round_button.SetName("Save all available games in the selected round as a PGN file")
		self.export_round_button.Disable()
		self.export_round_button.Bind(wx.EVT_BUTTON, lambda _event: self._export_selected_round())
		buttons.Add(self.export_round_button, 0, wx.RIGHT, 8)
		self.watch_button = wx.Button(self, label="Watch selected game")
		self.watch_button.SetName("Open the selected broadcast game in a read-only chess board")
		self.watch_button.Disable()
		self.watch_button.Bind(wx.EVT_BUTTON, lambda _event: self.dispatch(BroadcastAction.OPEN_GAME))
		buttons.Add(self.watch_button, 0, wx.RIGHT, 8)
		self.game_details_button = wx.Button(self, label="Game details")
		self.game_details_button.SetName("Read player titles, ratings, federation, clocks and result for the selected game")
		self.game_details_button.Disable()
		self.game_details_button.Bind(wx.EVT_BUTTON, lambda _event: self._show_selected_game_details())
		buttons.Add(self.game_details_button, 0, wx.RIGHT, 8)
		self.previous_game_button = wx.Button(self, label="Previous game")
		self.previous_game_button.SetName("Select the previous visible game in this round")
		self.previous_game_button.Disable()
		self.previous_game_button.Bind(wx.EVT_BUTTON, lambda _event: self._select_adjacent_game(-1))
		buttons.Add(self.previous_game_button, 0, wx.RIGHT, 8)
		self.next_game_button = wx.Button(self, label="Next game")
		self.next_game_button.SetName("Select the next visible game in this round")
		self.next_game_button.Disable()
		self.next_game_button.Bind(wx.EVT_BUTTON, lambda _event: self._select_adjacent_game(1))
		buttons.Add(self.next_game_button, 0, wx.RIGHT, 8)
		self.clear_filters_button = wx.Button(self, label="Clear filters")
		self.clear_filters_button.SetName("Clear active broadcast filters and sorting")
		self.clear_filters_button.Disable()
		self.clear_filters_button.Bind(wx.EVT_BUTTON, lambda _event: self.dispatch(BroadcastAction.CLEAR_FILTERS))
		buttons.Add(self.clear_filters_button, 0, wx.RIGHT, 8)
		self.back_button = wx.Button(self, label="Main menu")
		self.back_button.SetName("Return to the previous official broadcast page or the ChessBeacon main menu")
		self.back_button.Bind(wx.EVT_BUTTON, lambda _event: self.dispatch(BroadcastAction.BACK))
		buttons.Add(self.back_button)
		self._browser_buttons = (
			self.open_event_button,
			self.event_details_button,
			self.load_round_button,
			self.export_round_button,
			self.watch_button,
			self.game_details_button,
			self.previous_game_button,
			self.next_game_button,
		)
		root.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, 10)
		self.SetSizer(root)
		self._update_browser_page_layout()
		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)
		self._timer = wx.Timer(self)
		self.Bind(wx.EVT_TIMER, self._poll_round_stream, self._timer)
		self._timer.Start(250)
		self._unsubscribe_browser_controller = self._controller.subscribe(self._on_browser_controller_changed)
		if self._controller.state.all_events:
			self._on_browser_controller_changed(self._controller.state)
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

	def _auth_client(self) -> object | None:
		if getattr(self._controller, "has_account_subscription", False):
			return self._controller.account.client
		return self._controller.refresh_account().client

	def _invalidate_navigation_intent(self) -> None:
		self._nav_generation = getattr(self, "_nav_generation", 0) + 1
		self._pending_navigation_intent = None
		self._direct_game_id = None

	def _sync_account_projection(self) -> None:
		account = self._controller.account
		state = self._controller.account_control_state
		account_id = account.account_id
		account_changed = account_id != self._last_account_id
		if account_changed:
			was_round_active = self._active_round_id is not None
			self._last_account_id = account_id
			self._invalidate_account_bound_work()
		else:
			was_round_active = False
		if state != self._last_account_control_state:
			self._cancel_filter_announcement()
			self._last_account_control_state = state
			if state is not None:
				if hasattr(self, "account_status"):
					self.account_status.SetLabel(account_control_presentation(state).status)
				_announce_browser_status(
					self._speech,
					f"Lichess account: {account_control_presentation(state).status}.",
					source="official-broadcast-account",
					session_id=self._speech_session_id,
				)
		if account_changed and was_round_active:
			self._set_status(
				"The Lichess account changed. The previous round stream was closed; open a round again to continue.",
				announce=True,
			)
		pending = getattr(self, "_pending_after_auth", None)
		if account.client is not None and pending is not None:
			self._pending_after_auth = None
			pending()

	def _request_auth_and_resume(self, description: str, continuation: Callable[[], None]) -> None:
		self._pending_after_auth = continuation
		self._set_status(
			f"{description} requires a connected Lichess account with study:read. "
			"Starting sign-in; this action will continue automatically once connected.",
			announce=True,
		)
		self._controller.connect_account()

	def _on_browser_controller_changed(self, state) -> None:
		if self._closing or getattr(self, "_suppress_controller_sync", False):
			return
		self._sync_account_projection()
		self._all_tournaments = state.all_events
		self._tournaments = state.events
		self._all_rounds = state.all_rounds
		self._rounds = state.rounds
		self._games = {item.game_id: item for item in state.all_games}
		self._visible_games = state.games
		if state.discovery_source is DiscoverySource.REMOTE_SEARCH and state.search_page is not None:
			self._search_query = state.submitted_query
			self._search_page = state.search_page.current_page
			self._result_source = f"Lichess search results page {state.search_page.current_page}"
		else:
			self._search_query = ""
			self._search_page = 1
			self._result_source = "public list"
		if hasattr(self, "_event_rows"):
			self._event_rows.render(tuple(
				AccessibleListItem(item.id, format_broadcast_tournament(item)) for item in self._tournaments
			))
			selected_event_id = state.event_selection.highlighted_id
			if selected_event_id is None and self._tournaments:
				selected_event_id = self._tournaments[0].id
			self._event_rows.select(selected_event_id)
			if hasattr(self, "open_event_button"):
				has_event = self.tournament_list.GetSelection() != wx.NOT_FOUND
				self.open_event_button.Enable(has_event)
				self.event_details_button.Enable(has_event)
			self._round_rows.render(tuple(
				AccessibleListItem(item.id, format_broadcast_round(item)) for item in self._rounds
			))
			selected_round_id = state.round_selection.highlighted_id
			if selected_round_id is None and self._rounds:
				selected_round_id = self._rounds[0].id
			self._round_rows.select(selected_round_id)
			self._game_rows.render(tuple(
				AccessibleListItem(item.game_id, format_broadcast_game(item)) for item in self._visible_games
			))
			selected_game_id = state.game_selection.highlighted_id
			if selected_game_id is None and self._visible_games:
				selected_game_id = self._visible_games[0].game_id
			self._game_rows.select(selected_game_id)
		page = getattr(state.navigation, "page", BroadcastPage.EVENTS)
		if page is BroadcastPage.ROUNDS:
			self.status.SetLabel(self._format_round_filter_status())
		elif page is BroadcastPage.GAMES:
			self.status.SetLabel(self._format_game_filter_status())
		elif state.loading:
			if state.all_events:
				self.status.SetLabel(
					f"Showing {len(state.events)} of {len(state.all_events)} cached events from {self._result_source}. "
					"Updating in the background…"
				)
			else:
				self.status.SetLabel("Loading broadcast discovery in the background…")
		elif state.error:
			if state.all_events:
				self.status.SetLabel(
					f"Showing {len(state.events)} of {len(state.all_events)} cached events. "
					f"Background update failed: {state.error}"
				)
			else:
				self.status.SetLabel(f"Broadcast discovery failed: {state.error}")
		elif state.all_events:
			self.status.SetLabel(self._format_event_filter_status())
		else:
			self.status.SetLabel(f"No official broadcasts found in {self._result_source}.")
		self._update_browser_page_layout()

	@staticmethod
	def _set_text_silently(control: object | None, value: str) -> None:
		if control is None:
			return
		change = getattr(control, "ChangeValue", None)
		if callable(change):
			change(value)
		else:
			set_val = getattr(control, "SetValue", None)
			if callable(set_val):
				set_val(value)

	def _sync_event_controls(self, criteria: EventFilter) -> None:
		self._set_text_silently(getattr(self, "event_filter_input", None), criteria.text)
		status_choice = getattr(self, "event_status_choice", None)
		if status_choice is not None:
			status_choice.SetSelection({None: 0, "live": 1, "upcoming": 2, "completed": 3}.get(criteria.status, 0))
		sort_choice = getattr(self, "event_sort_choice", None)
		if sort_choice is not None:
			sort_choice.SetSelection({
				EventSortOrder.LIVE_FIRST: 0,
				EventSortOrder.DATE_ASCENDING: 1,
				EventSortOrder.DATE_DESCENDING: 2,
				EventSortOrder.NAME: 3,
			}.get(criteria.sort_order, 0))

	def _sync_round_controls(self, criteria: RoundFilter) -> None:
		self._set_text_silently(getattr(self, "round_filter_input", None), criteria.text)
		status_choice = getattr(self, "round_status_choice", None)
		if status_choice is not None:
			status_choice.SetSelection({
				None: 0,
				"live": 1,
				"upcoming": 2,
				"awaiting_previous_round": 3,
				"completed": 4,
			}.get(criteria.status, 0))
		sort_choice = getattr(self, "round_sort_choice", None)
		if sort_choice is not None:
			sort_choice.SetSelection({
				RoundSortOrder.NATURAL: 0,
				RoundSortOrder.DATE_ASCENDING: 1,
				RoundSortOrder.DATE_DESCENDING: 2,
			}.get(criteria.sort_order, 0))

	def _sync_game_controls(self, criteria: GameFilter) -> None:
		self._set_text_silently(getattr(self, "game_filter_input", None), criteria.player)
		status_choice = getattr(self, "game_status_choice", None)
		if status_choice is not None:
			status_choice.SetSelection({
				None: 0,
				"unfinished": 1,
				"white_won": 2,
				"black_won": 3,
				"draw": 4,
			}.get(criteria.status, 0))
		color_choice = getattr(self, "game_color_choice", None)
		if color_choice is not None:
			color_choice.SetSelection({None: 0, "white": 1, "black": 2}.get(criteria.color, 0))
		sort_choice = getattr(self, "game_sort_choice", None)
		if sort_choice is not None:
			sort_choice.SetSelection({
				GameSortOrder.DEFAULT: 0,
				GameSortOrder.PLAYER: 1,
				GameSortOrder.RESULT: 2,
			}.get(criteria.sort_order, 0))

	def _schedule_filter_announcement(self, message: str) -> None:
		self._cancel_filter_announcement()
		call_later = getattr(wx, "CallLater", None)
		if callable(call_later) and call_later is not object:
			self._filter_announcement_timer = call_later(500, self._announce_filter_status, message)

	def _format_event_filter_status(self) -> str:
		source = getattr(self, "_result_source", "public list")
		all_events = getattr(self, "_all_tournaments", ())
		visible_events = getattr(self, "_tournaments", ())
		if not all_events:
			if source == "public list":
				return "The public list contains no official broadcasts. Refresh the public list or search all broadcasts."
			return "Lichess returned no broadcasts for this search. Try another event name or search page."
		if not visible_events:
			return (
				f"No events in the {source} match the filter. "
				"Clear the filter to show the loaded events or search all broadcasts on Lichess."
			)
		visible = len(visible_events)
		total = len(all_events)
		count = f"Showing {visible} of {total}" if visible != total else f"Showing {total}"
		return (
			f"{count} events from the {source}. "
			"Typing filters loaded events; Search all broadcasts searches Lichess."
		)

	def _format_round_filter_status(self) -> str:
		all_rounds = getattr(self, "_all_rounds", ())
		visible_rounds = getattr(self, "_rounds", ())
		if not all_rounds:
			return "This broadcast event currently has no loaded rounds."
		if not visible_rounds:
			return "No rounds match the active filter. Clear the filter to show all rounds."
		visible = len(visible_rounds)
		total = len(all_rounds)
		if visible != total:
			return f"Showing {visible} of {total} rounds matching the filter."
		return f"Showing {total} {'round' if total == 1 else 'rounds'}."

	def _format_game_filter_status(self) -> str:
		total = len(getattr(self, "_games", {}))
		visible = len(getattr(self, "_visible_games", ()))
		if total == 0:
			return "No games loaded in the selected broadcast round yet."
		if visible == 0:
			return "No games match the active filter. Clear the filter to show all games in this round."
		if visible != total:
			return f"Showing {visible} of {total} games matching the filter."
		return f"Showing {total} {'game' if total == 1 else 'games'}."

	def _load_official(self, *, force_refresh: bool = False) -> None:
		if self._closing or self._controller.state.loading:
			return
		self._cancel_filter_announcement()
		self._controller.load_public_index(force_refresh=force_refresh)

	def _on_local_filter(self, _event: wx.CommandEvent | None) -> None:
		self._cancel_filter_announcement()
		status = {1: "live", 2: "upcoming", 3: "completed"}.get(self.event_status_choice.GetSelection())
		sort_order = (
			EventSortOrder.LIVE_FIRST,
			EventSortOrder.DATE_ASCENDING,
			EventSortOrder.DATE_DESCENDING,
			EventSortOrder.NAME,
		)[self.event_sort_choice.GetSelection()]
		criteria = EventFilter(
			text=self.event_filter_input.GetValue().strip(), status=status, sort_order=sort_order
		)
		self._event_filter = criteria
		message = self._apply_local_filter()
		self._schedule_filter_announcement(message)

	def _on_event_options(self, event: wx.CommandEvent) -> None:
		self._on_local_filter(event)

	def _apply_local_filter(self) -> str:
		selected_id = self._event_rows.selected_id()
		self._suppress_controller_sync = True
		try:
			self._controller.set_event_filter(self._event_filter)
			state = self._controller.state
			self._all_tournaments = state.all_events
			self._tournaments = state.events
			self._event_rows.render(tuple(
				AccessibleListItem(tournament.id, format_broadcast_tournament(tournament))
				for tournament in self._tournaments
			))
			target_id = selected_id
			if not self._event_rows.select(target_id):
				fallback_id = state.event_selection.highlighted_id or (
					self._tournaments[0].id if self._tournaments else None
				)
				if fallback_id is not None and self._event_rows.select(fallback_id):
					self._controller.highlight_event(fallback_id)
		finally:
			self._suppress_controller_sync = False
		has_selection = self.tournament_list.GetSelection() != wx.NOT_FOUND
		open_event_button = getattr(self, "open_event_button", None)
		if open_event_button is not None:
			open_event_button.Enable(has_selection)
		event_details_button = getattr(self, "event_details_button", None)
		if event_details_button is not None:
			event_details_button.Enable(has_selection)
		message = self._format_event_filter_status()
		if getattr(self, "_browser_page", "events") == "events":
			self.status.SetLabel(message)
		self._update_browser_page_layout()
		return message

	def _announce_filter_status(self, message: str) -> None:
		self._filter_announcement_timer = None
		if not self._closing and self.status.GetLabel() == message:
			_announce_browser_status(
				self._speech, message, source="official-broadcast-filter", session_id=self._speech_session_id
			)

	def _cancel_filter_announcement(self) -> None:
		if self._filter_announcement_timer is not None:
			self._filter_announcement_timer.Stop()
			self._filter_announcement_timer = None

	def _set_status(self, text: str, *, announce: bool = False) -> None:
		self._cancel_filter_announcement()
		self.status.SetLabel(text)
		if announce:
			_announce_browser_status(
				self._speech, text, source="official-broadcast-browser", session_id=self._speech_session_id
			)

	def _search_all(self, _event: wx.CommandEvent) -> None:
		query = self.search_query_input.GetValue().strip()
		if not query:
			self._set_status("Enter an event name to search recent official broadcasts.", announce=True)
			return
		self._search_page = 1
		self._search_query = query
		self._controller.set_editable_query(query)
		self._request_search(query, self._search_page)

	def _search_page_by(self, increment: int) -> None:
		search_page = self._controller.state.search_page
		if search_page is None:
			return
		page = search_page.next_page if increment > 0 else search_page.previous_page
		if page is None:
			return
		query = self._controller.state.submitted_query
		self._request_search(query, page)

	def _open_broadcast_url(self) -> None:
		entry = wx.TextEntryDialog(
			self,
			"Paste a Lichess broadcast, round or game URL.",
			"Open Lichess broadcast URL",
		)
		try:
			if entry.ShowModal() != wx.ID_OK:
				return
			try:
				link = self._controller.parse_broadcast_url(entry.GetValue())
			except ValueError as error:
				self._set_status(str(error), announce=True)
				return
		finally:
			entry.Destroy()
		self._open_broadcast_link(link)

	def _open_broadcast_link(self, link: BroadcastLink) -> None:
		if link.kind is BroadcastLinkKind.EVENT:
			self._open_direct_event(link)
		else:
			self._open_direct_round(link)

	def _run_broadcast_command(self, _event: wx.CommandEvent | None = None) -> None:
		try:
			try:
				command = parse_broadcast_command(self.command_input.GetValue())
			except ValueError as error:
				self._set_status(str(error), announce=True)
				return
			if command.kind is BroadcastCommandKind.EVENT_FILTER and command.event_filter is not None:
				self._event_filter = command.event_filter
				self._sync_event_controls(command.event_filter)
				message = self._apply_local_filter()
				if message:
					self._set_status(message, announce=True)
			elif command.kind is BroadcastCommandKind.GAME_FILTER and command.game_filter is not None:
				self._game_filter = command.game_filter
				self._sync_game_controls(command.game_filter)
				self._suppress_controller_sync = True
				try:
					self._controller.set_game_filter(command.game_filter)
				finally:
					self._suppress_controller_sync = False
				self._render_game_projection()
				self._set_status(self._format_game_filter_status(), announce=True)
			elif command.kind is BroadcastCommandKind.OPEN_URL:
				try:
					self._open_broadcast_link(self._controller.parse_broadcast_url(command.value))
				except ValueError as error:
					self._set_status(str(error), announce=True)
			elif command.kind is BroadcastCommandKind.OPEN_ROUND:
				self._open_round_command(command.value)
		finally:
			self.command_input.ChangeValue("")

	def _open_round_command(self, value: str) -> None:
		index = resolve_broadcast_round(self._rounds, value)
		if not self._rounds:
			self._set_status("Open a broadcast event before choosing one of its rounds.", announce=True)
			return
		if index < 0:
			self._set_status(f"No loaded broadcast round matches {value}.", announce=True)
			return
		self.round_list.SetSelection(index)
		self._load_selected_round()

	def _open_recently_watched(self) -> None:
		if self._preferences is None:
			self._set_status("Recently watched broadcasts are unavailable in this session.", announce=True)
			return
		items = self._preferences.recently_watched()
		if not items:
			self._set_status("No broadcast games have been watched on this device yet.", announce=True)
			return
		choices = tuple(
			f"{item.game_name} — {item.round_name} — {item.tournament_name}"
			for item in items
		)
		choice = wx.SingleChoiceDialog(self, "Choose a recently watched game.", "Recently watched broadcasts", choices)
		try:
			if choice.ShowModal() != wx.ID_OK:
				return
			item = items[choice.GetSelection()]
		finally:
			choice.Destroy()
		self._open_direct_round(
			BroadcastLink(
				BroadcastLinkKind.GAME,
				item.tournament_slug or "",
				item.tournament_id,
				round_id=item.round_id,
				game_id=item.game_id,
			)
		)

	def _open_direct_event(self, link: BroadcastLink) -> None:
		if link.tournament_id is None:
			return
		events = list(self._controller.state.all_events)
		if not any(item.id == link.tournament_id for item in events):
			events.append(
				BroadcastTournament(
					link.tournament_id,
					link.tournament_slug.replace("-", " "),
					link.tournament_slug,
					f"https://lichess.org/broadcast/{link.tournament_slug}/{link.tournament_id}",
					(),
					metadata_completeness=MetadataCompleteness.PREVIEW,
				)
			)
		self._event_filter = EventFilter()
		self.event_filter_input.ChangeValue("")
		self.event_status_choice.SetSelection(0)
		self.event_sort_choice.SetSelection(0)
		self._controller.set_event_filter(self._event_filter)
		self._controller.set_events(tuple(events), source=DiscoverySource.PUBLIC_INDEX)
		self._all_tournaments = tuple(events)
		self._result_source = "public list"
		self._tournaments = self._controller.state.events
		self._event_rows.render(tuple(
			AccessibleListItem(event.id, format_broadcast_tournament(event)) for event in self._tournaments
		))
		if not self._event_rows.select(link.tournament_id):
			self._set_status("The broadcast event is hidden by the current event list.", announce=True)
			return
		self._open_selected_event()

	def _open_direct_round(self, link: BroadcastLink) -> None:
		if link.round_id is None:
			return
		client = self._auth_client()
		if client is None:
			self._request_auth_and_resume(
				"Opening a broadcast round URL",
				lambda target=link: self._open_direct_round(target),
			)
			return
		account_id = self._controller.account.account_id
		self._direct_url_generation += 1
		self._invalidate_navigation_intent()
		generation = self._direct_url_generation
		self._set_status("Loading the linked broadcast round in the background…", announce=True)

		def complete(result, error) -> None:
			self._direct_round_loaded(
				generation,
				account_id,
				link.round_id,
				link.game_id,
				result if isinstance(result, BroadcastRoundDetails) else None,
				str(error) if error is not None else None,
			)

		# The detail read is a runtime task when the composition has one; the
		# thread executor is the fallback for a runtime-less composition, and only
		# then is the synchronous discovery port built.
		if self._controller.submit_round_load(link.round_id, complete) is None:
			discovery = self._controller.authenticated_discovery(client, account_id)
			self._executor.submit(lambda: discovery.get_round(link.round_id), complete)

	def _direct_round_loaded(
		self,
		generation: int,
		account_id: str | None,
		round_id: str,
		game_id: str | None,
		details: object | None,
		error: str | None,
	) -> None:
		if self._closing or generation != self._direct_url_generation:
			return
		if account_id != self._controller.account.account_id:
			return
		if error or details is None or details.round.id != round_id:
			self._set_status(error or "Lichess returned no data for the linked round.", announce=True)
			return
		self._rounds = (details.round,)
		self._all_rounds = self._rounds
		self._round_filter = RoundFilter()
		self._sync_round_controls(self._round_filter)
		self._suppress_controller_sync = True
		try:
			self._controller.set_round_filter(self._round_filter)
			self._controller.set_rounds(self._rounds)
		finally:
			self._suppress_controller_sync = False
		self._round_rows.render((AccessibleListItem(details.round.id, format_broadcast_round(details.round)),))
		self._round_rows.select(round_id)
		self._game_filter = GameFilter()
		self._sync_game_controls(self._game_filter)
		self._suppress_controller_sync = True
		try:
			self._controller.set_game_filter(self._game_filter)
		finally:
			self._suppress_controller_sync = False
		self._invalidate_navigation_intent()
		self._direct_game_id = game_id
		if game_id is not None:
			self._pending_navigation_intent = DirectNavigationIntent(
				navigation_generation=self._nav_generation,
				account_id=account_id,
				round_id=round_id,
				game_id=game_id,
				request_id=generation,
			)
		self._load_selected_round(preserve_direct_intent=True)

	def _request_search(self, query: str, page: int) -> None:
		if not getattr(self._controller, "has_account_subscription", False):
			self._controller.refresh_account()
		if self._controller.account.client is None:
			self._request_auth_and_resume(
				"Remote broadcast search",
				lambda q=query, p=page: self._request_search(q, p),
			)
			return
		if self._controller.state.loading:
			self._set_status("Wait for the current broadcast request to finish.", announce=True)
			return
		self._cancel_filter_announcement()
		self._set_status("Searching recent official broadcasts in the background…", announce=True)
		self._controller.submit_search(query, page)

	def _show_selected_event_details(self) -> None:
		index = self.tournament_list.GetSelection()
		if index == wx.NOT_FOUND or index >= len(self._tournaments):
			self._set_status("Choose a broadcast event first.", announce=True)
			return
		self._set_status(describe_broadcast_tournament_details(self._tournaments[index]), announce=True)

	def _open_selected_event(self) -> None:
		index = self.tournament_list.GetSelection()
		if index == wx.NOT_FOUND or index >= len(self._tournaments):
			self._set_status("Choose an official broadcast event first.", announce=True)
			return
		tournament = self._tournaments[index]
		if tournament.rounds_complete:
			self._show_event_rounds(tournament, focus=True)
			return
		client = self._auth_client()
		if client is None:
			self._request_auth_and_resume(
				"Loading complete event details",
				self._open_selected_event,
			)
			return
		if self._event_details_loading:
			self._set_status("Wait for the current event details request to finish.", announce=True)
			return
		self._event_details_loading = True
		self._event_detail_generation += 1
		generation = self._event_detail_generation
		initiating_control = wx.Window.FindFocus()
		tournament_id = tournament.id
		account_id = self._controller.account.account_id
		self._set_status(f"Loading all rounds for {tournament.name} in the background…", announce=True)

		def complete(result, error) -> None:
			self._event_details_loaded(
				tournament_id,
				account_id,
				generation,
				initiating_control,
				result if isinstance(result, BroadcastTournament) else None,
				str(error) if error is not None else None,
			)

		if self._controller.submit_tournament_load(tournament_id, complete) is None:
			discovery = self._controller.authenticated_discovery(client, account_id)
			self._executor.submit(lambda: discovery.get_tournament(tournament_id), complete)

	def _event_details_loaded(
		self,
		tournament_id: str,
		account_id: str | None,
		generation: int,
		initiating_control: wx.Window | None,
		result: BroadcastTournament | None,
		error: str | None,
	) -> None:
		if generation != self._event_detail_generation:
			return
		self._event_details_loading = False
		if self._closing or account_id != self._controller.account.account_id:
			return
		index = self.tournament_list.GetSelection()
		if index == wx.NOT_FOUND or index >= len(self._tournaments) or self._tournaments[index].id != tournament_id:
			return
		if error:
			self._set_status(f"Could not load broadcast event details: {error} Open the event again to retry.", announce=True)
			return
		if result is None:
			self._set_status("Broadcast event details returned no data. Open the event again to retry.", announce=True)
			return
		self._all_tournaments = tuple(
			result if item.id == tournament_id else item
			for item in self._all_tournaments
		)
		self._controller.set_events(
			self._all_tournaments,
			source=self._controller.state.discovery_source,
			search_page=self._controller.state.search_page,
		)
		self._controller.highlight_event(tournament_id)
		self._apply_local_filter()
		should_focus = wx.Window.FindFocus() is initiating_control and (
			initiating_control is self.tournament_list or initiating_control is self.open_event_button
		)
		self._show_event_rounds(result, focus=should_focus)

	def _show_event_rounds(self, tournament: BroadcastTournament, *, focus: bool = False) -> None:
		event_changed = tournament.id != getattr(self, "_opened_event_id", None)
		self._opened_event_id = tournament.id
		self._suppress_controller_sync = True
		try:
			self._controller.highlight_event(tournament.id)
			self._controller.commit_event()
			if event_changed:
				self._round_filter = RoundFilter()
				self._sync_round_controls(self._round_filter)
				self._controller.set_round_filter(self._round_filter)
			self._controller.set_rounds(tournament.rounds)
		finally:
			self._suppress_controller_sync = False
		self._browser_page = "rounds"
		self._update_back_control()
		self._all_rounds = tournament.rounds
		self._apply_round_filter()
		self.load_round_button.Disable()
		target_round_id = tournament.default_round_id
		if target_round_id is None and self._rounds:
			target_round_id = self._rounds[0].id
		if target_round_id is not None:
			default_index = next(
				(index for index, round_item in enumerate(self._rounds) if round_item.id == target_round_id),
				wx.NOT_FOUND,
			)
			if default_index != wx.NOT_FOUND:
				default_round_id = self._rounds[default_index].id
				self._round_rows.select(default_round_id)
				self._controller.highlight_round(default_round_id)
				self.load_round_button.Enable()
		is_signed_in = self._auth_client() is not None
		self.export_round_button.Enable(
			self.round_list.GetSelection() != wx.NOT_FOUND and is_signed_in
		)
		self._update_browser_page_layout()
		self._set_status(f"Opened {tournament.name}. Choose a round, then load its games.")
		if focus:
			self.round_list.SetFocus()

	def _on_tournament_selected(self, _event: wx.CommandEvent) -> None:
		self._cancel_filter_announcement()
		self._event_detail_generation = getattr(self, "_event_detail_generation", 0) + 1
		self._event_details_loading = False
		index = self.tournament_list.GetSelection()
		tournament = self._tournaments[index] if 0 <= index < len(self._tournaments) else None
		self._controller.highlight_event(tournament.id if tournament is not None else None)
		self.open_event_button.Enable(tournament is not None)
		self.event_details_button.Enable(tournament is not None)
		self.load_round_button.Disable()
		if tournament is None:
			return
		if tournament.rounds_complete:
			self._all_rounds = tournament.rounds
			self._apply_round_filter()
			self._set_status(f"Highlighted {tournament.name}. Activate Open selected event to commit this event.")
		else:
			self._all_rounds = ()
			self._rounds = ()
			self._round_rows.clear()
			self._set_status(f"Highlighted {tournament.name}. Open the event to load its complete round list.")

	def _on_round_selected(self, _event: wx.CommandEvent) -> None:
		self._cancel_filter_announcement()
		index = self.round_list.GetSelection()
		self._controller.highlight_round(self._rounds[index].id if 0 <= index < len(self._rounds) else None)
		selected = self.round_list.GetSelection() != wx.NOT_FOUND
		self.load_round_button.Enable(selected)
		self.export_round_button.Enable(selected and self._auth_client() is not None)

	def _export_selected_round(self) -> None:
		index = self.round_list.GetSelection()
		if index == wx.NOT_FOUND or index >= len(self._rounds):
			self._set_status("Choose a broadcast round to export.", announce=True)
			return
		client = self._auth_client()
		if client is None:
			self._request_auth_and_resume(
				"Exporting broadcast PGN",
				self._export_selected_round,
			)
			return
		round_item = self._rounds[index]
		dialog = wx.FileDialog(
			self,
			"Export broadcast round PGN",
			defaultFile=f"{Path(round_item.slug).name or round_item.id}.pgn",
			wildcard="PGN files (*.pgn)|*.pgn",
			style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
		)
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			destination = Path(dialog.GetPath())
		finally:
			dialog.Destroy()
		self._round_export_generation += 1
		generation = self._round_export_generation
		account_id = self._controller.account.account_id
		self._set_status(f"Exporting {round_item.name} in the background…", announce=True)

		def export() -> None:
			discovery = self._controller.authenticated_discovery(client, account_id)
			games = discovery.get_round_pgn(round_item.id)
			if not games:
				raise ValueError("Lichess returned no PGN games for this round")
			write_pgn_atomically(destination, "\n\n".join(game.pgn.rstrip() for game in games) + "\n")

		def complete(result, error) -> None:
			self._round_export_complete(
				round_item.name,
				destination,
				account_id,
				generation,
				str(error) if error is not None else None,
			)

		# A runtime task fetches on the loop and writes the file off it; the
		# thread executor stays for a runtime-less composition.
		if self._controller.submit_round_export(round_item.id, destination, complete) is None:
			self._executor.submit(export, complete)

	def _round_export_complete(
		self,
		round_name: str,
		destination: Path,
		account_id: str | None,
		generation: int,
		error: str | None,
	) -> None:
		if self._closing or generation != self._round_export_generation or account_id != self._controller.account.account_id:
			return
		if error:
			self._set_status(f"Could not export {round_name}: {error}", announce=True)
		else:
			self._set_status(f"Exported {round_name} PGN to {destination}.", announce=True)

	def _on_round_filter(self, _event: wx.CommandEvent | None) -> None:
		self._cancel_filter_announcement()
		status = {1: "live", 2: "upcoming", 3: "awaiting_previous_round", 4: "completed"}.get(
			self.round_status_choice.GetSelection()
		)
		sort_order = (
			RoundSortOrder.NATURAL,
			RoundSortOrder.DATE_ASCENDING,
			RoundSortOrder.DATE_DESCENDING,
		)[self.round_sort_choice.GetSelection()]
		self._round_filter = RoundFilter(
			text=self.round_filter_input.GetValue().strip(),
			status=status,
			sort_order=sort_order,
		)
		message = self._apply_round_filter()
		self._schedule_filter_announcement(message)

	def _on_round_options(self, _event: wx.CommandEvent) -> None:
		self._on_round_filter(_event)

	def _apply_round_filter(self) -> str:
		selected_id = self._round_rows.selected_id()
		self._suppress_controller_sync = True
		try:
			self._controller.set_round_filter(self._round_filter)
			self._controller.set_rounds(self._all_rounds)
			state = self._controller.state
			self._rounds = state.rounds
			self._round_rows.render(tuple(
				AccessibleListItem(item.id, format_broadcast_round(item)) for item in self._rounds
			))
			if not self._round_rows.select(selected_id):
				fallback_id = state.round_selection.highlighted_id or (
					self._rounds[0].id if self._rounds else None
				)
				if fallback_id is not None and self._round_rows.select(fallback_id):
					self._controller.highlight_round(fallback_id)
		finally:
			self._suppress_controller_sync = False
		has_selection = self.round_list.GetSelection() != wx.NOT_FOUND
		self.load_round_button.Enable(has_selection)
		self.export_round_button.Enable(has_selection and self._auth_client() is not None)
		message = self._format_round_filter_status()
		if getattr(self, "_browser_page", "events") == "rounds":
			self.status.SetLabel(message)
		self._update_browser_page_layout()
		return message

	def _on_game_filter(self, _event: wx.CommandEvent | None) -> None:
		self._cancel_filter_announcement()
		color_choice = getattr(self, "game_color_choice", None)
		if color_choice is not None:
			color = {0: None, 1: "white", 2: "black"}.get(color_choice.GetSelection())
		else:
			color = self._game_filter.color
		self._game_filter = GameFilter(
			player=self.game_filter_input.GetValue().strip(),
			status={1: "unfinished", 2: "white_won", 3: "black_won", 4: "draw"}.get(
				self.game_status_choice.GetSelection()
			),
			color=color,
			sort_order=(GameSortOrder.DEFAULT, GameSortOrder.PLAYER, GameSortOrder.RESULT)[
				self.game_sort_choice.GetSelection()
			],
		)
		self._render_game_projection()
		message = self._format_game_filter_status()
		if getattr(self, "_browser_page", "events") == "games":
			self.status.SetLabel(message)
			self._schedule_filter_announcement(message)

	def _on_game_options(self, _event: wx.CommandEvent) -> None:
		self._on_game_filter(_event)

	def _render_game_projection(self, *, selected_id: str | None = None) -> None:
		if selected_id is None:
			selected_id = self._game_id_at(self.game_list.GetSelection())
		self._suppress_controller_sync = True
		try:
			self._controller.set_game_filter(self._game_filter)
			self._controller.set_games(tuple(self._games.values()))
			state = self._controller.state
			self._visible_games = state.games
			self._game_rows.render(tuple(
				AccessibleListItem(game.game_id, format_broadcast_game(game)) for game in self._visible_games
			))
			pending_intent = getattr(self, "_pending_navigation_intent", None)
			target_game_id = pending_intent.game_id if pending_intent is not None else self._direct_game_id
			if target_game_id is not None:
				self._invalidate_navigation_intent()
				if self._game_rows.select(target_game_id):
					self._watch_selected_game(game_id=target_game_id)
				else:
					self._set_status("The linked game is not present in the completed round PGN.", announce=True)
			if not self._game_rows.select(selected_id):
				fallback_id = state.game_selection.highlighted_id or (
					self._visible_games[0].game_id if self._visible_games else None
				)
				if fallback_id is not None and self._game_rows.select(fallback_id):
					self._controller.highlight_game(fallback_id)
			elif self.game_list.GetSelection() == wx.NOT_FOUND and len(self._visible_games) == 1:
				self.game_list.SetSelection(0)
		finally:
			self._suppress_controller_sync = False
		self.watch_button.Enable(self.game_list.GetSelection() != wx.NOT_FOUND)
		self.game_details_button.Enable(self.game_list.GetSelection() != wx.NOT_FOUND)
		self._update_game_navigation_buttons()
		if getattr(self, "_browser_page", "events") == "games":
			self.status.SetLabel(self._format_game_filter_status())
		self._update_browser_page_layout()

	def _on_game_selected(self, _event: wx.CommandEvent) -> None:
		self._cancel_filter_announcement()
		self._invalidate_navigation_intent()
		self._controller.highlight_game(self._game_id_at(self.game_list.GetSelection()))
		selected = self.game_list.GetSelection() != wx.NOT_FOUND
		self.watch_button.Enable(selected)
		self.game_details_button.Enable(selected)
		self._update_game_navigation_buttons()
		self._update_browser_page_layout()

	def _select_adjacent_game(self, delta: int) -> None:
		visible_ids = tuple(game.game_id for game in self._visible_games)
		identity = adjacent_visible_identity(visible_ids, self._game_rows.selected_id(), delta)
		if identity is not None:
			self._game_rows.select(identity)
			self._on_game_selected(None)

	def _update_game_navigation_buttons(self) -> None:
		visible_ids = tuple(game.game_id for game in getattr(self, "_visible_games", ()))
		selected_id = self._game_rows.selected_id() if hasattr(self, "_game_rows") else None
		self.previous_game_button.Enable(adjacent_visible_identity(visible_ids, selected_id, -1) is not None)
		self.next_game_button.Enable(adjacent_visible_identity(visible_ids, selected_id, 1) is not None)

	def _show_selected_game_details(self) -> None:
		game_id = self._game_id_at(self.game_list.GetSelection())
		game = self._games.get(game_id) if game_id is not None else None
		if game is None:
			self._set_status("Choose a broadcast game to read its details.", announce=True)
			return
		self._set_status(describe_broadcast_game_details(game), announce=True)

	def _load_selected_round(self, *, preserve_direct_intent: bool = False) -> None:
		index = self.round_list.GetSelection()
		if index == wx.NOT_FOUND or index >= len(self._rounds):
			self._set_status("Choose a broadcast round first.", announce=True)
			return
		client = self._auth_client()
		if client is None:
			self._request_auth_and_resume(
				"Loading round games",
				self._load_selected_round,
			)
			return
		if not preserve_direct_intent:
			self._invalidate_navigation_intent()
		round_item = self._rounds[index]
		if round_item.id != getattr(self, "_loaded_round_id", None):
			self._loaded_round_id = round_item.id
			self._game_filter = GameFilter()
			self._sync_game_controls(self._game_filter)
			self._suppress_controller_sync = True
			try:
				self._controller.set_game_filter(self._game_filter)
			finally:
				self._suppress_controller_sync = False
		initiating_control = wx.Window.FindFocus()
		if round_item.status.value == "completed":
			self._load_completed_round(client, round_item, initiating_control)
			return
		self._games.clear()
		self._visible_games = ()
		self._game_rows.clear()
		self.watch_button.Disable()
		self.game_details_button.Disable()
		if not self._start_round_stream(client, round_item.id):
			return
		self._controller.highlight_round(round_item.id)
		self._controller.open_round(round_item.id)
		self._browser_page = "games"
		self._update_back_control()
		if initiating_control is self.round_list or initiating_control is self.load_round_button:
			self.game_list.SetFocus()
		self._set_status(f"Following live PGN updates for {round_item.name}…", announce=True)

	def _load_completed_round(
		self,
		client: object,
		round_item: BroadcastRound,
		initiating_control: wx.Window | None,
	) -> None:
		self._completed_round_generation += 1
		generation = self._completed_round_generation
		account_id = self._controller.account.account_id
		self._set_status(f"Loading completed games for {round_item.name} in the background…", announce=True)

		def complete(result, error) -> None:
			self._completed_round_loaded(
				round_item.id,
				account_id,
				generation,
				initiating_control,
				result if isinstance(result, tuple) else (),
				str(error) if error is not None else None,
			)

		if self._controller.submit_round_pgn(round_item.id, complete) is None:
			discovery = self._controller.authenticated_discovery(client, account_id)
			self._executor.submit(lambda: discovery.get_round_pgn(round_item.id), complete)

	def _completed_round_loaded(
		self,
		round_id: str,
		account_id: str | None,
		generation: int,
		initiating_control: wx.Window | None,
		games: tuple[BroadcastGame, ...],
		error: str | None,
	) -> None:
		if self._closing or generation != self._completed_round_generation or account_id != self._controller.account.account_id:
			return
		index = self.round_list.GetSelection()
		if index == wx.NOT_FOUND or index >= len(self._rounds) or self._rounds[index].id != round_id:
			return
		if error:
			self._set_status(f"Could not load completed round PGN: {error} Load the round again to retry.", announce=True)
			return
		should_focus = wx.Window.FindFocus() is initiating_control and (
			initiating_control is self.round_list or initiating_control is self.load_round_button
		)
		self._round_session.install_completed_games(round_id, games)
		snapshot = self._round_session.snapshot()
		self._games = dict(snapshot.games)
		self._controller.highlight_round(round_id)
		self._controller.open_round(round_id)
		self._controller.set_games(tuple(self._games.values()))
		self._active_round_id = round_id
		self._browser_page = "games"
		self._update_back_control()
		if should_focus:
			self.game_list.SetFocus()
		self._visible_games = self._controller.state.games
		self._render_game_projection()
		self._set_round_connection_status("Completed round. All available PGN games are loaded.", retry_available=False,
			retry_connecting=False)
		self._set_status(f"Loaded {len(self._games)} completed games for {self._rounds[index].name}.", announce=True)

	def _retire_round_stream(
		self,
		*,
		clear_active_round: bool = False,
		thread_name: str = "ChessBeaconBroadcastRoundClose",
	) -> None:
		round_session = getattr(self, "_round_session", None)
		if round_session is not None:
			if clear_active_round:
				round_session.deactivate()
			else:
				round_session.close()
		if clear_active_round:
			self._active_round_id = None
			self._games.clear()
			self._visible_games = ()
			self._game_rows.clear()
			self.watch_button.Disable()
			self.game_details_button.Disable()
			self._set_round_connection_status(
				"Waiting for live updates.",
				retry_available=False,
				retry_connecting=False,
			)

	def _start_round_stream(self, client: object, round_id: str) -> bool:
		self._active_round_id = round_id
		self._round_session.open_round(client, round_id, account_id=self._controller.account.account_id)
		self._set_round_connection_status(
			"Waiting for live updates.",
			retry_available=False,
			retry_connecting=True,
		)
		if self._round_session.snapshot().state.value == "failed":
			self._set_round_connection_status(
				"Could not start the broadcast stream.",
				retry_available=True,
				retry_connecting=False,
			)
			self._set_status("The broadcast round stream could not be started.", announce=True)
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
			self._request_auth_and_resume(
				"Retrying the broadcast stream",
				self._retry_round_stream,
			)
			return
		if not self._round_session.retry(client):
			return
		self._set_round_connection_status(
			"Reconnecting. Last confirmed position is available.",
		retry_available=False,
		retry_connecting=True,
		)
		self._set_status("Reconnecting to the official broadcast round stream…", announce=True)

	def _poll_round_stream(self, _event: wx.TimerEvent) -> None:
		if not getattr(self._controller, "has_account_subscription", False):
			self._controller.refresh_account()
			self._sync_account_projection()
		service = self._round_session.active_service
		if service is None:
			return
		if (
			not self._games
			and getattr(service, "connected", False)
			and self._round_connection_status == "Waiting for live updates."
		):
			self._set_round_connection_status(
				"Connected. Waiting for round games.",
				retry_available=False,
				retry_connecting=False,
			)
		events = self._round_session.drain_events()
		self._on_round_session_snapshot(self._round_session.snapshot())
		for event in events:
			if self._closing or self._round_session.active_service is not service:
				return
			if event.kind == "game" and event.game is not None:
				continue
			elif event.kind in {"connected", "reconnected"}:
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

	def _invalidate_account_bound_work(self) -> None:
		"""Fence requests and streams that were authorized by the previous account."""
		self._search_generation += 1
		self._event_detail_generation += 1
		self._completed_round_generation += 1
		self._round_export_generation += 1
		self._direct_url_generation += 1
		self._invalidate_navigation_intent()
		self._list_cancel.set()
		self._list_cancel = threading.Event()
		self._loading = False
		self._event_details_loading = False
		self._retire_round_stream(clear_active_round=True)

	def _on_round_session_snapshot(self, snapshot: object) -> None:
		if (
			self._closing
			or getattr(snapshot, "round_id", None) != self._active_round_id
			or not hasattr(self, "_game_rows")
		):
			return
		games = dict(snapshot.games)
		if {game_id: game.revision for game_id, game in games.items()} == {
			game_id: game.revision for game_id, game in self._games.items()
		}:
			return
		self._games = games
		selected_id = self._game_rows.selected_id()
		self._controller.set_games(tuple(games.values()))
		self._visible_games = self._controller.state.games
		visible_ids = tuple(item.game_id for item in self._visible_games)
		self._game_rows.render(tuple(
			AccessibleListItem(item.game_id, format_broadcast_game(item)) for item in self._visible_games
		))
		if selected_id not in visible_ids:
			selected_id = visible_ids[0] if visible_ids else None
		if selected_id is not None:
			self._game_rows.select(selected_id)
			self._controller.highlight_game(selected_id)
		self.watch_button.Enable(self.game_list.GetSelection() != wx.NOT_FOUND)
		self.game_details_button.Enable(self.game_list.GetSelection() != wx.NOT_FOUND)
		self._update_game_navigation_buttons()
		intent = getattr(self, "_pending_navigation_intent", None)
		if intent is not None:
			if (
				intent.navigation_generation == getattr(self, "_nav_generation", 0)
				and intent.round_id == self._active_round_id
				and intent.account_id == self._controller.account.account_id
				and intent.game_id in visible_ids
			):
				self._game_rows.select(intent.game_id)
				self._pending_navigation_intent = None
				self._direct_game_id = None
				wx.CallAfter(self._open_direct_game_intent, intent)
		elif self._direct_game_id is not None and self._direct_game_id in visible_ids:
			legacy_intent = DirectNavigationIntent(
				navigation_generation=getattr(self, "_nav_generation", 0),
				account_id=self._controller.account.account_id,
				round_id=self._active_round_id or "",
				game_id=self._direct_game_id,
				request_id=self._direct_url_generation,
			)
			self._game_rows.select(self._direct_game_id)
			self._direct_game_id = None
			# Never open a modal viewer from a timer/snapshot callback: finish this
			# dispatch first, then run the modal loop from a fresh UI event.
			wx.CallAfter(self._open_direct_game_intent, legacy_intent)
		if snapshot.state.value == "connected":
			self._set_round_connection_status("Connected.", retry_available=False, retry_connecting=False)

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
		return self._visible_games[index].game_id if 0 <= index < len(self._visible_games) else None

	def _open_direct_game_if_open(self) -> None:
		intent = getattr(self, "_pending_navigation_intent", None)
		if intent is not None:
			self._open_direct_game_intent(intent)
			return
		if not self._closing and self._browser_page == "games" and self._watcher is None:
			self._watch_selected_game()

	def _open_direct_game_intent(self, intent: DirectNavigationIntent) -> None:
		if (
			self._closing
			or self._controller.state.closed
			or intent.navigation_generation != getattr(self, "_nav_generation", 0)
			or self._browser_page != "games"
			or self._active_round_id != intent.round_id
			or self._controller.account.account_id != intent.account_id
			or self._watcher is not None
		):
			return
		if intent.game_id not in self._games:
			return
		self._game_rows.select(intent.game_id)
		self._watch_selected_game(game_id=intent.game_id)

	def _watch_selected_game(self, *, game_id: str | None = None) -> None:
		self._invalidate_navigation_intent()
		resolved_game_id = self._game_id_at(self.game_list.GetSelection()) if game_id is None else game_id
		game = self._games.get(resolved_game_id) if resolved_game_id is not None else None
		if game is None:
			self._set_status("Choose a game from the selected broadcast round.", announce=True)
			return
		self._controller.highlight_game(game.game_id)
		self._record_recent_game(game)
		initiating_control = wx.Window.FindFocus()
		watcher = self._viewer_factory(self, game, self._round_session, self._retry_round_stream)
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
			set_foreground = getattr(self._speech, "set_foreground_session", None)
			if set_foreground is not None:
				set_foreground(self._speech_session_id)
			_restore_modal_focus(self, initiating_control, self.game_list)

	def _record_recent_game(self, game: BroadcastGame) -> None:
		if self._preferences is None or self._active_round_id is None:
			return
		state = self._controller.state
		round_item = next(
			(item for item in (*self._all_rounds, *self._rounds) if item.id == self._active_round_id),
			None,
		)
		event = next(
			(
				item
				for item in self._all_tournaments
				if item.id == state.selected_event_id
				and any(round_item.id == self._active_round_id for round_item in item.rounds)
			),
			None,
		)
		try:
			self._preferences.record(
				RecentlyWatchedBroadcast(
					event.id if event is not None else None,
					event.name if event is not None else "Official broadcast",
					event.slug if event is not None else None,
					self._active_round_id,
					round_item.name if round_item is not None else f"Round {self._active_round_id}",
					game.game_id,
					f"{game.white} versus {game.black}",
					0,
				)
			)
		except ValueError as error:
			self._set_status(f"Could not save recently watched broadcast: {error}")

	def _begin_close(self, *, end_viewer: bool = True) -> None:
		if self._closing:
			return
		self._closing = True
		self._invalidate_navigation_intent()
		invalidate = getattr(self._speech, "invalidate_session", None)
		if invalidate is not None:
			invalidate(self._speech_session_id)
		if getattr(self._speech, "foreground_session", None) == self._speech_session_id:
			self._speech.set_foreground_session(None)
		self._list_cancel.set()
		self._timer.Stop()
		self._cancel_filter_announcement()
		self._pending_after_auth = None
		unsubscribe = getattr(self, "_unsubscribe_browser_controller", None)
		if unsubscribe is not None:
			unsubscribe()
			self._unsubscribe_browser_controller = None
		self._controller.close()
		if self._watcher is not None:
			if end_viewer:
				self._watcher.Close()
			else:
				prepare_viewer = getattr(self._watcher, "prepare_for_shutdown", None)
				if prepare_viewer is not None:
					prepare_viewer()
		self._retire_round_stream(
			clear_active_round=False,
			thread_name="ChessBeaconBroadcastShutdown",
		)

	def _dismiss(self) -> None:
		self._begin_close()
		dismiss_dialog(self, wx.ID_CANCEL)

	def _update_back_control(self) -> None:
		if not hasattr(self, "back_button"):
			return
		labels = {"events": "Main menu", "rounds": "Back to events", "games": "Back to rounds"}
		self.back_button.SetLabel(labels[self._browser_page])
		self._update_browser_page_layout()

	def render(self, presentation: BroadcastBrowserPresentation) -> None:
		"""Render the already-projected browser state into native wx controls."""
		if not hasattr(self, "_browser_columns"):
			return
		page = self._controller.state.navigation.page
		self._browser_page = page.value
		show = getattr(self._browser_columns, "Show", None)
		if show is not None:
			show(self._event_column, page is BroadcastPage.EVENTS)
			show(self._round_column, page is BroadcastPage.ROUNDS)
			show(self._game_column, page is BroadcastPage.GAMES)
			show(self._event_filter_row, presentation.controls.event_filter)
			show(self._event_search_row, presentation.controls.remote_search)
			show(self._event_page_row, presentation.controls.previous_page.visible or presentation.controls.next_page.visible)
		for control, visible in zip(self._browser_buttons, (
			presentation.controls.primary.visible and page is BroadcastPage.EVENTS,
			page is BroadcastPage.EVENTS,
			presentation.controls.primary.visible and page is BroadcastPage.ROUNDS,
			page is BroadcastPage.ROUNDS,
			presentation.controls.primary.visible and page is BroadcastPage.GAMES,
			page is BroadcastPage.GAMES,
			page is BroadcastPage.GAMES,
			page is BroadcastPage.GAMES,
		)):
			control.Show(visible)
		self.open_event_button.Enable(
			page is BroadcastPage.EVENTS and presentation.controls.primary.enabled
		)
		self.event_details_button.Enable(
			page is BroadcastPage.EVENTS and self.tournament_list.GetSelection() != wx.NOT_FOUND
		)
		self.load_round_button.Enable(
			page is BroadcastPage.ROUNDS and presentation.controls.primary.enabled
		)
		self.watch_button.Enable(
			page is BroadcastPage.GAMES and presentation.controls.primary.enabled
		)
		self.previous_page_button.Enable(presentation.controls.previous_page.enabled)
		self.next_page_button.Enable(presentation.controls.next_page.enabled)
		clear_button = getattr(self, "clear_filters_button", None)
		if clear_button is not None:
			clear_button.Show(presentation.controls.clear_filters.visible)
			clear_button.Enable(presentation.controls.clear_filters.enabled)
		self.back_button.Enable(presentation.controls.back.enabled)
		self.Layout()

	def dispatch(self, action: BroadcastAction) -> None:
		"""Translate a semantic broadcast action into the corresponding browser operation."""
		action = BroadcastAction(action)
		if action is BroadcastAction.OPEN_EVENT:
			self._open_selected_event()
		elif action is BroadcastAction.OPEN_ROUND:
			self._load_selected_round()
		elif action is BroadcastAction.OPEN_GAME:
			self._watch_selected_game()
		elif action is BroadcastAction.SEARCH:
			self._search_all(None)
		elif action is BroadcastAction.PREVIOUS_PAGE:
			self._search_page_by(-1)
		elif action is BroadcastAction.NEXT_PAGE:
			self._search_page_by(1)
		elif action is BroadcastAction.RETURN_PUBLIC:
			self._return_to_official()
		elif action is BroadcastAction.REFRESH:
			self._load_official(force_refresh=True)
		elif action is BroadcastAction.RETRY:
			self._retry_round_stream()
		elif action is BroadcastAction.SIGN_IN:
			self._controller.connect_account()
		elif action is BroadcastAction.CLEAR_FILTERS:
			self._clear_filters()
		elif action is BroadcastAction.BACK:
			self._navigate_back()

	def _clear_filters(self) -> None:
		self._cancel_filter_announcement()
		focused = wx.Window.FindFocus()
		clear_button = getattr(self, "clear_filters_button", None)
		self._event_filter = EventFilter()
		self._round_filter = RoundFilter()
		self._game_filter = GameFilter()
		self._sync_event_controls(self._event_filter)
		self._sync_round_controls(self._round_filter)
		self._sync_game_controls(self._game_filter)
		self._apply_local_filter()
		self._apply_round_filter()
		self._render_game_projection()
		page_summary = {
			"events": self._format_event_filter_status(),
			"rounds": self._format_round_filter_status(),
			"games": self._format_game_filter_status(),
		}.get(self._browser_page, self._format_event_filter_status())
		if clear_button is not None and focused is clear_button:
			active_list = {
				"events": getattr(self, "tournament_list", None),
				"rounds": getattr(self, "round_list", None),
				"games": getattr(self, "game_list", None),
			}.get(self._browser_page)
			if active_list is not None:
				active_list.SetFocus()
		self._set_status(f"Filters cleared. {page_summary}", announce=True)

	def _return_to_official(self) -> None:
		self._set_text_silently(getattr(self, "search_query_input", None), "")
		self._search_query = ""
		self._search_page = 1
		self._result_source = "public list"
		self._controller.load_public_index()

	def _update_browser_page_layout(self) -> None:
		if not hasattr(self, "_browser_columns"):
			return
		self.render(project_broadcast_browser(self._controller.state))

	def _navigate_back(self) -> None:
		self._invalidate_navigation_intent()
		self._event_detail_generation = getattr(self, "_event_detail_generation", 0) + 1
		self._event_details_loading = False
		self._completed_round_generation = getattr(self, "_completed_round_generation", 0) + 1
		cancel_pending = getattr(self._controller, "_cancel_pending", None)
		if callable(cancel_pending):
			cancel_pending("tournament")
			cancel_pending("round-pgn")
		if not self._controller.state.navigation.can_go_back:
			self._dismiss()
			return
		previous_page = self._controller.state.navigation.page
		self._controller.back()
		target_page = self._controller.state.navigation.page
		self._browser_page = target_page.value
		if previous_page is BroadcastPage.GAMES:
			self._retire_round_stream(clear_active_round=True)
		self._update_back_control()
		if target_page is BroadcastPage.ROUNDS:
			self.round_list.SetFocus()
			if hasattr(self, "status"):
				self.status.SetLabel(self._format_round_filter_status())
		elif target_page is BroadcastPage.EVENTS:
			self.tournament_list.SetFocus()
			if hasattr(self, "status"):
				self.status.SetLabel(self._format_event_filter_status())
		else:
			self._dismiss()

	def _on_key(self, event: wx.KeyEvent) -> None:
		key_code = event.GetKeyCode()
		focused = wx.Window.FindFocus()
		if key_code == wx.WXK_ESCAPE or (
			key_code == wx.WXK_LEFT and getattr(event, "AltDown", lambda: False)()
		):
			self._navigate_back()
		elif is_unmodified_f1(event, wx):
			present_text_document(
				context_help_report(Activity.OFFICIAL_BROADCASTS),
				lambda text: _announce_browser_status(
					self._speech, text, source="official-broadcast-browser", session_id=self._speech_session_id
				),
				parent=self,
			)
		elif getattr(event, "ControlDown", lambda: False)() and key_code in {ord("f"), ord("F")}:
			filter_control = {
				"events": self.event_filter_input,
				"rounds": self.round_filter_input,
				"games": self.game_filter_input,
			}.get(self._browser_page)
			if filter_control is not None:
				filter_control.SetFocus()
			else:
				event.Skip()
		elif getattr(event, "ControlDown", lambda: False)() and key_code in {ord("r"), ord("R")}:
			filter_controls = (
				self.event_filter_input,
				self.search_query_input,
				self.round_filter_input,
				self.game_filter_input,
			)
			if any(focused is control for control in filter_controls):
				event.Skip()
			elif self._browser_page == "games":
				if self._round_retry_available:
					self._retry_round_stream()
				else:
					self._load_selected_round()
			elif self._browser_page == "rounds":
				self._open_selected_event()
			elif self._search_query:
				self._request_search(self._search_query, self._search_page)
			elif self._result_source == "public list":
				self._load_official(force_refresh=True)
			else:
				event.Skip()
		elif key_code in {wx.WXK_RETURN, getattr(wx, "WXK_NUMPAD_ENTER", wx.WXK_RETURN)}:
			if focused is self.tournament_list:
				self._open_selected_event()
			elif focused is self.round_list:
				self._load_selected_round()
			elif focused is self.game_list:
				self._watch_selected_game()
			else:
				event.Skip()
		else:
			event.Skip()

	def _on_close(self, event: wx.CloseEvent) -> None:
		self._begin_close()
		if not safe_end_modal(self, wx.ID_CANCEL):
			event.Skip()

	def prepare_for_shutdown(self) -> None:
		"""Stop browser work and the viewer's timers without ending a modal loop."""
		self._begin_close(end_viewer=False)

	def close_for_shutdown(self) -> None:
		self._dismiss()

