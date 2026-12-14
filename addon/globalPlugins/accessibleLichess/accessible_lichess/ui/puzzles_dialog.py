from __future__ import annotations

import threading
import webbrowser
from collections.abc import Callable
from datetime import datetime
from time import monotonic
from time import time as epoch_time
from uuid import uuid4

import chess
import wx

from ..application import lifecycle
from ..application.commands import BoardCommand, CommandKind, CommandResult
from ..application.puzzle_actions import PuzzleAction, puzzle_action_availability
from ..application.puzzle_navigation import (
	resolve_puzzle_move_command,
)
from ..application.puzzle_preferences import (
	PuzzleTrainingPreferencesStore,
	validate_puzzle_training_filter,
)
from ..application.text_document import ReadOnlyTextDocument
from ..chess_core.board import BoardState
from ..chess_core.move_line import describe_uci_line
from ..lichess.client import LichessAPIError
from ..lichess.streaming.rate_limit import rate_limit_cooldown
from ..presentation.announcements import format_legal_move_list
from ..presentation.inspection import inspect_position
from ..presentation.move_speech import Verbosity, describe_move, verbosity_from_setting
from ..presentation.puzzle_feedback import (
	describe_puzzle_completion,
	describe_puzzle_previous_move,
	first_solver_square,
	puzzle_hint_messages,
	puzzle_links,
)
from ..presentation.puzzle_insights import format_puzzle_insights, format_puzzle_storm_dashboard
from ..presentation.puzzle_navigation import (
	adjacent_visual_square,
	cycle_puzzle_piece,
	execute_puzzle_navigation_command,
)
from ..presentation.speech import FeedbackKind, SpeechCoordinator
from ..puzzles.api import PuzzleApi
from ..puzzles.models import Puzzle, PuzzleReviewRequest, PuzzleSource, PuzzleTrainingMode
from ..puzzles.offline_database import (
	OfflinePuzzleDatabase,
	OfflinePuzzleHistory,
	PuzzleDatabaseError,
	classify_offline_outcome,
)
from ..puzzles.prefetch import PuzzlePrefetchQueue, PuzzleQueueKey
from ..puzzles.review import build_puzzle_review_pgn
from ..puzzles.session import PuzzleSession, PuzzleState
from ..puzzles.theme_catalog import THEMES
from .accessibility import name_field
from .board_grid import BoardGrid
from .command_field import CommandField
from .command_result_presenter import present_command_result
from .keyboard_adapter import is_unmodified_f1
from .line_document_view import present_move_document, present_text_document

_TACTICAL_THEMES = frozenset({
	"attraction", "clearance", "deflection", "discoveredAttack", "discoveredCheck", "doubleCheck",
	"enPassant", "fork", "hangingPiece", "interference", "intermezzo", "pin", "sacrifice", "skewer",
	"trappedPiece", "xRayAttack", "zugzwang", "advancedPawn", "promotion", "underPromotion", "castling",
})
_OBJECTIVES = frozenset({"advantage", "crushing", "defensiveMove", "equality"})
_HISTORY_PERIODS = (7, 30, 90, 365)
_THEME_CATEGORY_ORDER = {
	"Training": 0,
	"Tactical motifs": 1,
	"Checkmates": 2,
	"Endgames": 3,
	"Game phases": 4,
	"Strategic objectives": 5,
	"Other themes": 6,
}


def _theme_category(slug: str) -> str:
	if slug == "mix":
		return "Training"
	if slug.endswith("Endgame") or slug == "endgame":
		return "Endgames"
	if slug.startswith("mate") or slug.endswith("Mate"):
		return "Checkmates"
	if slug in {"opening", "middlegame"}:
		return "Game phases"
	if slug in _OBJECTIVES:
		return "Strategic objectives"
	if slug in _TACTICAL_THEMES:
		return "Tactical motifs"
	return "Other themes"


_THEME_OPTIONS = tuple(
	f"{_theme_category(theme['slug'])} — {theme['label']} ({theme['slug']})"
	for theme in sorted(
		THEMES,
		key=lambda item: (
			_THEME_CATEGORY_ORDER[_theme_category(item["slug"])],
			item["label"].casefold(),
		),
	)
)
_DIFFICULTIES = ("Easiest", "Easier", "Normal", "Harder", "Hardest")


def _theme_options(recent: tuple[str, ...] = ()) -> tuple[str, ...]:
	labels = {item["slug"]: item["label"] for item in THEMES}
	recent_options = tuple(
		f"Recent — {labels.get(slug, slug)} ({slug})"
		for slug in recent
	)
	return (*recent_options, *(option for option in _THEME_OPTIONS if _option_theme_slug(option) not in recent))


def _option_theme_slug(option: str) -> str:
	return option.rsplit("(", 1)[1][:-1] if "(" in option and option.endswith(")") else option


class PuzzlesDialog(wx.Dialog):
	"""Small keyboard-first puzzle workspace backed by local chess validation."""

	def __init__(
		self,
		parent: wx.Window,
		api: PuzzleApi,
		announce: Callable[[str], None],
		*,
		account_context: Callable[[], tuple[str | None, int]] | None = None,
		preferences: PuzzleTrainingPreferencesStore | None = None,
		verbosity: Callable[[], Verbosity] | None = None,
		speech: SpeechCoordinator | None = None,
		announce_feedback: Callable[[str, FeedbackKind, str], None] | None = None,
		offline_history: OfflinePuzzleHistory | None = None,
	):
		super().__init__(parent, title="ChessBeacon — Puzzles", size=(650, 720))
		self._api = api
		self._announce = announce
		self._account_context = account_context or (lambda: (None, 0))
		self._preferences = preferences
		self._verbosity = verbosity or (lambda: Verbosity.STANDARD)
		self._speech = speech
		self._speech_session_id = f"puzzle-{uuid4().hex}"
		self._announce_feedback = announce_feedback
		self._offline_history = offline_history
		stored_preferences = preferences.current() if preferences is not None else None
		stored_database_path = preferences.offline_database_path if preferences is not None else None
		self._offline_database = OfflinePuzzleDatabase(stored_database_path) if stored_database_path else None
		self._offline_filters = ("mix", 0, 4000)
		self._offline_mistake_ids: tuple[str, ...] = ()
		self._offline_mistake_index = -1
		self._pending_offline_mistake_index: int | None = None
		self._offline_attempt_id = uuid4().hex
		self._offline_attempt_recorded = False
		self._offline_attempt_interacted = False
		self._offline_cancel: threading.Event | None = None
		self._session_account_context: tuple[str | None, int] | None = None
		self._session: PuzzleSession | None = None
		self._selection: int | None = None
		self._white_at_bottom = True
		self._command_origin_square: str | None = None
		self._command_focus_target: str | None = None
		self._generation = 0
		self._racer_generation = 0
		self._prefetch = PuzzlePrefetchQueue(capacity=3)
		self._prefetch_worker_count = 0
		self._prefetch_worker_lock = threading.Lock()
		self._prefetch_worker_keys: dict[PuzzleQueueKey, int] = {}
		self._pending_prefetch_next: tuple[PuzzleQueueKey, tuple[str | None, int], int, PuzzleSession | None] | None = None
		self._pending_auto_next = False
		self._auto_next_enabled = stored_preferences.auto_next if stored_preferences else False
		self._submission_sent = False
		self._hint_step = 0
		self._hint_theme_given = False
		self._source = PuzzleSource.TRAINING
		self._replay_ids: tuple[str, ...] = ()
		self._replay_index = 0
		self._replay_solved = 0
		self._replay_assisted = 0
		self._replay_current_recorded = False
		self._closed = False
		self._loading = False
		self._authorization_needed = False
		self._storm_loading = False
		self._storm_cooldown_until = 0.0
		self._picker_dropdown_open = False
		self._review_request: PuzzleReviewRequest | None = None
		self._resume_focus: tuple[str, str | None] | None = None
		self._last_interaction_mode = "board"
		panel = wx.Panel(self)
		self._root_panel = panel
		layout = wx.BoxSizer(wx.VERTICAL)
		self._status = wx.StaticText(panel, label="Choose a puzzle source. Daily puzzles are public.")
		layout.Add(self._status, 0, wx.ALL | wx.EXPAND, 8)
		self._picker_panel = wx.Panel(panel)
		picker_layout = wx.BoxSizer(wx.VERTICAL)
		self._picker_page = "menu"
		self._picker_return_focus: wx.Window | None = None
		self._picker_menu = wx.Panel(self._picker_panel)
		menu_layout = wx.BoxSizer(wx.VERTICAL)
		primary_actions = wx.BoxSizer(wx.HORIZONTAL)
		self._daily_button: wx.Button | None = None
		self._continue_button: wx.Button | None = None
		for label, action in (("Continue training", self._next), ("Daily puzzle", self._daily)):
			button = wx.Button(self._picker_menu, label=label)
			button.Bind(wx.EVT_BUTTON, lambda _event, callback=action: callback())
			primary_actions.Add(button, 0, wx.RIGHT, 8)
			if label == "Continue training":
				self._continue_button = button
			else:
				self._daily_button = button
		choose_training = wx.Button(self._picker_menu, label="Choose training")
		choose_training.Bind(wx.EVT_BUTTON, lambda _event: self._show_picker_page("training", self._theme))
		primary_actions.Add(choose_training, 0, wx.RIGHT, 8)
		open_puzzle = wx.Button(self._picker_menu, label="Open puzzle")
		open_puzzle.Bind(wx.EVT_BUTTON, lambda _event: self._show_picker_page("open", self._id))
		primary_actions.Add(open_puzzle)
		menu_layout.Add(primary_actions, 0, wx.ALL | wx.EXPAND, 8)
		secondary_actions = wx.BoxSizer(wx.HORIZONTAL)
		replay = wx.Button(self._picker_menu, label="Replay mistakes")
		replay.Bind(wx.EVT_BUTTON, lambda _event: self._start_replay())
		secondary_actions.Add(replay, 0, wx.RIGHT, 8)
		insights = wx.Button(self._picker_menu, label="History and performance")
		insights.Bind(wx.EVT_BUTTON, lambda _event: self._load_insights())
		secondary_actions.Add(insights, 0, wx.RIGHT, 8)
		offline_button = wx.Button(self._picker_menu, label="Offline practice")
		offline_button.SetName("Solve a puzzle from the imported local database")
		offline_button.Bind(wx.EVT_BUTTON, lambda _event: self._start_offline_practice())
		secondary_actions.Add(offline_button, 0, wx.RIGHT, 8)
		more_options = wx.Button(self._picker_menu, label="More options")
		more_options.Bind(wx.EVT_BUTTON, lambda _event: self._show_picker_page("more", self._storm_button))
		self._more_options_button = more_options
		secondary_actions.Add(more_options)
		menu_layout.Add(secondary_actions, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
		period_row = wx.BoxSizer(wx.HORIZONTAL)
		period_row.Add(wx.StaticText(self._picker_menu, label="History and replay period"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
		self._period_choice = wx.ComboBox(
			self._picker_menu,
			choices=[f"Last {days} days" for days in _HISTORY_PERIODS],
			style=wx.CB_READONLY,
		)
		self._period_choice.SetSelection(_HISTORY_PERIODS.index(30))
		self._period_choice.SetName("Lichess puzzle history and mistake replay date range")
		self._bind_picker_dropdown(self._period_choice)
		period_row.Add(self._period_choice, 0)
		menu_layout.Add(period_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		self._picker_menu.SetSizer(menu_layout)
		picker_layout.Add(self._picker_menu, 0, wx.EXPAND)

		self._training_panel = wx.Panel(self._picker_panel)
		training_layout = wx.BoxSizer(wx.VERTICAL)
		self._open_panel = wx.Panel(self._picker_panel)
		open_layout = wx.BoxSizer(wx.VERTICAL)
		self._id = wx.TextCtrl(self._open_panel, style=wx.TE_PROCESS_ENTER)
		self._id.SetHint("Lichess puzzle ID or training URL")
		self._id.Bind(wx.EVT_TEXT_ENTER, lambda _event: self._open_id())
		name_field(self._id, "Lichess puzzle ID or training URL")
		open_row = wx.BoxSizer(wx.HORIZONTAL)
		open_row.Add(self._id, 1, wx.RIGHT, 6)
		open_button = wx.Button(self._open_panel, label="Open puzzle")
		open_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_id())
		open_row.Add(open_button, 0, wx.RIGHT, 8)
		open_back = wx.Button(self._open_panel, label="Back")
		open_back.Bind(wx.EVT_BUTTON, lambda _event: self._show_picker_page("menu", open_puzzle))
		open_row.Add(open_back)
		open_layout.Add(open_row, 0, wx.ALL | wx.EXPAND, 8)
		self._open_panel.SetSizer(open_layout)
		self._open_panel.Hide()
		picker_layout.Add(self._open_panel, 0, wx.EXPAND)
		training = wx.BoxSizer(wx.HORIZONTAL)
		training.Add(wx.StaticText(self._training_panel, label="Theme"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		theme_options = _theme_options(stored_preferences.recent_themes if stored_preferences else ())
		self._theme = wx.ComboBox(self._training_panel, choices=theme_options, style=wx.CB_DROPDOWN | wx.TE_PROCESS_ENTER)
		stored_theme = stored_preferences.theme if stored_preferences else "mix"
		self._theme.SetValue(next((option for option in theme_options if _option_theme_slug(option) == stored_theme), "Training — Mix (mix)"))
		self._theme.SetName("Lichess puzzle theme or angle")
		self._bind_picker_dropdown(self._theme)
		training.Add(self._theme, 1, wx.RIGHT, 10)
		theme_info = wx.Button(self._training_panel, label="Theme info")
		theme_info.Bind(wx.EVT_BUTTON, lambda _event: self._read_theme_info())
		training.Add(theme_info, 0, wx.RIGHT, 10)
		training.Add(wx.StaticText(self._training_panel, label="Difficulty"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		self._difficulty = wx.ComboBox(
			self._training_panel,
			choices=_DIFFICULTIES,
			style=wx.CB_READONLY,
		)
		self._difficulty.SetSelection(
			_DIFFICULTIES.index(stored_preferences.difficulty.title()) if stored_preferences else 2
		)
		self._difficulty.SetName("Lichess relative puzzle difficulty")
		self._bind_picker_dropdown(self._difficulty)
		training.Add(self._difficulty, 0)
		training_layout.Add(training, 0, wx.ALL | wx.EXPAND, 8)
		self._auto_next_checkbox = wx.CheckBox(
			self._training_panel,
			label="Automatically load next puzzle after an independent success",
		)
		self._auto_next_checkbox.SetName("Automatically load the next puzzle after an independent success")
		self._auto_next_checkbox.SetValue(self._auto_next_enabled)
		self._auto_next_checkbox.Bind(wx.EVT_CHECKBOX, self._auto_next_changed)
		training_layout.Add(self._auto_next_checkbox, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		training_actions = wx.BoxSizer(wx.HORIZONTAL)
		start_training = wx.Button(self._training_panel, label="Start training")
		start_training.Bind(wx.EVT_BUTTON, lambda _event: self._next())
		training_actions.Add(start_training, 0, wx.RIGHT, 8)
		training_back = wx.Button(self._training_panel, label="Back")
		training_back.Bind(wx.EVT_BUTTON, lambda _event: self._show_picker_page("menu", choose_training))
		training_actions.Add(training_back)
		training_layout.Add(training_actions, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		self._training_panel.SetSizer(training_layout)
		self._training_panel.Hide()
		picker_layout.Add(self._training_panel, 0, wx.EXPAND)

		self._more_panel = wx.Panel(self._picker_panel)
		more_layout = wx.BoxSizer(wx.VERTICAL)
		secondary = wx.BoxSizer(wx.HORIZONTAL)
		storm = wx.Button(self._more_panel, label="Puzzle Storm stats")
		self._storm_button = storm
		storm.SetName("Read public Lichess Puzzle Storm statistics")
		storm.Bind(wx.EVT_BUTTON, lambda _event: self._load_storm_stats())
		secondary.Add(storm, 0, wx.RIGHT, 8)
		offline_actions = wx.BoxSizer(wx.HORIZONTAL)
		self._offline_controls: list[wx.Window] = []
		import_button = wx.Button(self._more_panel, label="Import offline CSV")
		import_button.SetName("Import a decompressed Lichess puzzle database CSV")
		import_button.Bind(wx.EVT_BUTTON, lambda _event: self._import_offline_database())
		offline_actions.Add(import_button, 0, wx.RIGHT, 8)
		self._offline_controls.append(import_button)
		offline_stats = wx.Button(self._more_panel, label="Local performance and mistakes")
		offline_stats.SetName("Read local offline puzzle statistics or retry mistakes")
		offline_stats.Bind(wx.EVT_BUTTON, lambda _event: self._show_offline_history())
		offline_actions.Add(offline_stats)
		self._offline_controls.append(offline_stats)
		more_layout.Add(secondary, 0, wx.ALL | wx.EXPAND, 8)
		more_layout.Add(offline_actions, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
		self._racer_button = wx.Button(self._more_panel, label="Create Puzzle Racer")
		self._racer_button.SetName("Create a Lichess puzzle race, then open Lichess to join and start it")
		self._racer_button.Bind(wx.EVT_BUTTON, lambda _event: self._request_puzzle_racer())
		self._offline_controls.append(self._racer_button)
		more_layout.Add(self._racer_button, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		racer_site = wx.Button(self._more_panel, label="Open Puzzle Racer website")
		racer_site.SetName("Open the official Lichess Puzzle Racer website")
		racer_site.Bind(wx.EVT_BUTTON, lambda _event: self._open_puzzle_racer_website())
		self._offline_controls.append(racer_site)
		more_layout.Add(racer_site, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		more_back = wx.Button(self._more_panel, label="Back")
		more_back.Bind(wx.EVT_BUTTON, lambda _event: self._show_picker_page("menu", more_options))
		more_layout.Add(more_back, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		authorize = wx.Button(self._more_panel, label="Authorize puzzle permissions")
		authorize.SetName("Authorize Lichess puzzle permissions after a denied action")
		authorize.Bind(wx.EVT_BUTTON, lambda _event: self._authorize())
		self._authorize_button = authorize
		more_layout.Add(authorize, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		authorize.Hide()
		self._more_panel.SetSizer(more_layout)
		self._more_panel.Hide()
		picker_layout.Add(self._more_panel, 0, wx.EXPAND)
		self._picker_panel.SetSizer(picker_layout)
		layout.Add(self._picker_panel, 0, wx.LEFT | wx.RIGHT | wx.EXPAND, 8)
		self._board_panel = wx.Panel(panel)
		self._board = BoardGrid(
			self._board_panel,
			(chess.square_name(chess.square(file_index, rank)) for rank in reversed(range(8)) for file_index in range(8)),
			name_for_square=self._square_name,
			on_square=self._on_square,
			min_size=(62, 42),
		)
		self._last_board_focus_square: str | None = None
		for square, button in self._board.buttons.items():
			button.Bind(wx.EVT_SET_FOCUS, lambda event, square=square: self._remember_board_focus(event, square))
		self._board_panel.SetSizer(wx.BoxSizer(wx.VERTICAL))
		self._board_panel.GetSizer().Add(self._board.panel, 1, wx.EXPAND)
		self._board_panel.Hide()
		layout.Add(self._board_panel, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 8)
		self._command_input = wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER)
		self._command_input.Bind(wx.EVT_SET_FOCUS, self._remember_input_focus)
		self._command_field = CommandField(
			self._command_input,
			self._dispatch_puzzle_command,
			self._focus_command_board_square,
			self._present_puzzle_command,
			generic_error_message=(
				"Use b [square], p [piece], s [rank or file], status, context, last, readmoves, "
				"a SAN/UCI move, or a deterministic inspection command. Type help for details."
			),
			on_submit_text=lambda _text: self._mark_offline_interaction(),
		)
		self._command_input.SetName("Puzzle move or command")
		self._command_input.SetHint(
			"Enter a chess move in SAN or UCI, or a View board command such as b e4, p N, s 1, or value e4. "
			"Engine commands are unavailable in puzzle training."
		)
		layout.Add(self._command_input, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
		self._command_input.Hide()
		context_controls = wx.BoxSizer(wx.HORIZONTAL)
		self._context_buttons: dict[str, wx.Button] = {}
		for key, label, name, callback in (
			("open_puzzle", "Open puzzle on Lichess", "Open this puzzle on the Lichess website", self._open_puzzle_page),
			("copy_puzzle", "Copy puzzle URL", "Copy the Lichess training URL for this puzzle", self._copy_puzzle_url),
			("copy_fen", "Copy FEN", "Copy the currently displayed puzzle position as FEN", self._copy_fen),
			("open_game", "Open original game", "Open the source game on Lichess", self._open_original_game),
		):
			button = wx.Button(panel, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, callback=callback: callback())
			context_controls.Add(button, 0, wx.RIGHT, 8)
			self._context_buttons[key] = button
			button.Hide()
		layout.Add(context_controls, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
		controls = wx.BoxSizer(wx.HORIZONTAL)
		self._action_buttons: dict[PuzzleAction, wx.Button] = {}
		for label, action, callback in (
			("Hint", PuzzleAction.HINT, self._hint),
			("Show solution", PuzzleAction.REVEAL, self._reveal),
			("Retry", PuzzleAction.RETRY, self._retry_current),
			("Next", PuzzleAction.NEXT, self._next),
		):
			button = wx.Button(panel, label=label)
			button.SetName({
				PuzzleAction.HINT: "Request a progressive puzzle hint",
				PuzzleAction.REVEAL: "Reveal the remaining puzzle solution",
				PuzzleAction.RETRY: "Restart this puzzle as local practice",
				PuzzleAction.NEXT: "Load the next puzzle",
			}[action])
			button.Bind(wx.EVT_BUTTON, lambda _event, callback=callback: callback())
			controls.Add(button, 0, wx.RIGHT, 8)
			self._action_buttons[action] = button
			button.Hide()
		self._review_button = wx.Button(panel, label="Review and analyze")
		self._review_button.SetName("Analyze this completed or assisted puzzle")
		self._review_button.Bind(wx.EVT_BUTTON, lambda _event: self._request_review())
		self._review_button.Hide()
		controls.Add(self._review_button, 0, wx.RIGHT, 8)
		back = wx.Button(panel, wx.ID_CANCEL, label="Main menu")
		back.SetName("Return to the main menu or puzzle selection")
		self._back_button = back
		back.Bind(wx.EVT_BUTTON, lambda _event: self._exit_or_return())
		controls.Add(back)
		layout.Add(controls, 0, wx.ALL | wx.ALIGN_RIGHT, 8)
		panel.SetSizer(layout)
		dialog_layout = wx.BoxSizer(wx.VERTICAL)
		dialog_layout.Add(panel, 1, wx.EXPAND)
		self.SetSizer(dialog_layout)
		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)
		self.CentreOnParent()

	def start(self) -> PuzzleReviewRequest | None:
		self._review_request = None
		previous_session = self._speech.foreground_session if self._speech is not None else None
		if self._speech is not None:
			self._speech.set_foreground_session(self._speech_session_id)
		try:
			if self._resume_focus is not None:
				kind, square = self._resume_focus
				self._resume_focus = None
				if kind == "input" and self._command_input.IsShown():
					wx.CallAfter(self._command_input.SetFocus)
				elif square in self._board.buttons:
					wx.CallAfter(self._board.buttons[square].SetFocus)
			elif self._continue_button is not None:
				wx.CallAfter(self._continue_button.SetFocus)
			self.ShowModal()
		finally:
			if self._speech is not None and self._speech.foreground_session == self._speech_session_id:
				self._speech.set_foreground_session(previous_session)
		return self._review_request

	def _daily(self) -> None:
		self._load(self._api.daily, PuzzleSource.DAILY)

	def _show_picker_page(self, page: str, focus: wx.Window | None = None) -> None:
		pages = {
			"menu": self._picker_menu,
			"training": self._training_panel,
			"open": self._open_panel,
			"more": self._more_panel,
		}
		if page not in pages or self._board_panel.IsShown():
			return
		if self._picker_page == "menu" and page != "menu":
			self._picker_return_focus = self.FindFocus()
		for name, page_panel in pages.items():
			page_panel.Show(name == page)
		self._picker_page = page
		self._authorize_button.Show(page == "more" and self._authorization_needed)
		self.Layout()
		self._root_panel.Layout()
		if focus is not None:
			wx.CallAfter(focus.SetFocus)

	def _bind_picker_dropdown(self, control: wx.ComboBox) -> None:
		control.Bind(wx.EVT_COMBOBOX_DROPDOWN, self._picker_dropdown_opened)
		control.Bind(wx.EVT_COMBOBOX_CLOSEUP, self._picker_dropdown_closed)

	def _picker_dropdown_opened(self, event: wx.CommandEvent) -> None:
		self._picker_dropdown_open = True
		event.Skip()

	def _picker_dropdown_closed(self, event: wx.CommandEvent) -> None:
		self._picker_dropdown_open = False
		event.Skip()

	def _next(self) -> None:
		self._pending_auto_next = False
		if self._session is not None and not self._action_available(PuzzleAction.NEXT):
			return
		if self._source is PuzzleSource.OFFLINE and self._board_panel.IsShown():
			self._next_offline()
			return
		if self._rate_limit_waiting():
			return
		if self._loading or self._storm_loading:
			self._say("A puzzle is already loading.")
			return
		if self._source is PuzzleSource.REPLAY and self._board_panel.IsShown():
			if not self._confirm_abandon_current():
				return
			self._next_replay()
			return
		theme = self._selected_theme()
		difficulty = _DIFFICULTIES[self._difficulty.GetSelection()].casefold()
		if not self._remember_training_filter(theme, difficulty):
			self._say("Enter a valid Lichess theme slug and difficulty.")
			return
		context = self._account_context()
		key = self._training_queue_key(context, theme, difficulty)
		pending = self._pending_prefetch_next
		if (
			pending is not None
			and pending[0] == key
			and pending[1] == context
			and pending[2] == self._generation
			and pending[3] is self._session
		):
			self._say("Next puzzle is already waiting for the training batch.")
			return
		if self._board_panel.IsShown() and not self._confirm_abandon_current():
			return
		self._pending_prefetch_next = None
		if key is not None:
			puzzle = self._prefetch.take(key)
			if puzzle is not None:
				self._generation += 1
				self._loading = False
				self._loaded(self._generation, context, PuzzleSource.TRAINING, puzzle, None, key)
				return
			if self._prefetch_worker_active(key):
				pending = (key, context, self._generation, self._session)
				self._pending_prefetch_next = pending
				self._say("Next puzzle will open automatically when the current training batch finishes loading.")
				return
		self._load(
			lambda: self._api.next(angle=theme, difficulty=difficulty),
			PuzzleSource.TRAINING,
			prefetch_key=key,
			confirm_abandon=False,
		)

	def _prefetch_worker_active(self, key: PuzzleQueueKey) -> bool:
		with self._prefetch_worker_lock:
			return self._prefetch_worker_keys.get(key, 0) > 0

	def _finish_prefetch_worker(self, key: PuzzleQueueKey) -> None:
		with self._prefetch_worker_lock:
			self._prefetch_worker_count -= 1
			active_for_key = self._prefetch_worker_keys.get(key, 0) - 1
			if active_for_key > 0:
				self._prefetch_worker_keys[key] = active_for_key
			else:
				self._prefetch_worker_keys.pop(key, None)

	def _prefetch_next_ready(self, key: PuzzleQueueKey) -> None:
		pending = self._pending_prefetch_next
		if pending is None or pending[0] != key:
			return
		_, context, generation, session = pending
		if (
			self._closed
			or context != self._account_context()
			or generation != self._generation
			or session is not self._session
		):
			self._pending_prefetch_next = None
			return
		puzzle = self._prefetch.take(key)
		if puzzle is None:
			if self._prefetch_worker_active(key):
				return
			self._pending_prefetch_next = None
			self._load(
				lambda: self._api.next(angle=key.angle, difficulty=key.difficulty),
				PuzzleSource.TRAINING,
				prefetch_key=key,
				confirm_abandon=False,
			)
			return
		self._pending_prefetch_next = None
		self._generation += 1
		self._loading = False
		self._loaded(self._generation, context, PuzzleSource.TRAINING, puzzle, None, key)

	def _import_offline_database(self) -> None:
		if self._loading or self._storm_loading:
			self._say("Wait for the current puzzle operation to finish before importing a database.")
			return
		if self._board_panel.IsShown() and not self._return_to_picker(confirm_abandon=True):
			return
		picker = wx.FileDialog(
			self,
			message="Choose the uncompressed Lichess puzzle database CSV",
			wildcard="CSV files (*.csv)|*.csv",
			style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
		)
		try:
			if picker.ShowModal() != wx.ID_OK:
				return
			path = picker.GetPath()
		finally:
			picker.Destroy()
		self._loading = True
		self._generation += 1
		generation = self._generation
		cancel_event = threading.Event()
		self._offline_cancel = cancel_event
		self._status.SetLabel("Scanning the selected puzzle database…")
		self._say("Scanning the selected puzzle database in the background.")

		def worker() -> None:
			try:
				info = OfflinePuzzleDatabase.inspect(path, cancel_event=cancel_event)
				error = None
			except (OSError, UnicodeError, ValueError, RuntimeError) as caught:
				info, error = None, caught
			wx.CallAfter(self._offline_database_imported, generation, info, error)

		self._start_worker(worker, name="ChessBeaconPuzzleDatabaseImport")

	def _offline_database_imported(self, generation: int, info, error: Exception | None) -> None:
		if self._closed or generation != self._generation:
			return
		self._loading = False
		if error is not None or info is None:
			self._status.SetLabel("Offline puzzle database was not imported.")
			self._say(str(error) if isinstance(error, PuzzleDatabaseError) else "Could not import that puzzle database.")
			return
		self._offline_database = OfflinePuzzleDatabase(info.path)
		if self._preferences is not None:
			try:
				self._preferences.set_offline_database_path(str(info.path))
			except ValueError:
				self._say("The database is available for this session but its path could not be saved.")
		self._status.SetLabel(f"Offline puzzle CSV ready. {info.rows} rows with required fields found.")
		self._say(f"Offline puzzle CSV ready. {info.rows} rows with required fields found.")

	def _start_offline_practice(self) -> None:
		if self._offline_database is None:
			self._say("Import an uncompressed Lichess puzzle CSV before starting offline practice.")
			return
		if self._loading or self._storm_loading:
			self._say("A puzzle operation is already loading.")
			return
		rating_dialog = wx.TextEntryDialog(
			self,
			"Enter a minimum and maximum puzzle rating separated by a hyphen. Use 0-4000 for all ratings.",
			"Offline puzzle rating range",
			"0-4000",
		)
		rating_dialog.GetTextCtrl().SetName("Minimum and maximum local puzzle rating")
		try:
			if rating_dialog.ShowModal() != wx.ID_OK:
				return
			value = rating_dialog.GetValue().strip()
		finally:
			rating_dialog.Destroy()
		try:
			minimum, maximum = (int(part.strip()) for part in value.split("-", 1))
			if not 0 <= minimum <= maximum <= 4000:
				raise ValueError
		except ValueError:
			self._say("Enter a rating range such as 1000-1800, within 0 to 4000.")
			return
		theme = self._selected_theme()
		self._offline_filters = (theme, minimum, maximum)
		if self._board_panel.IsShown() and not self._confirm_abandon_current():
			return
		database = self._offline_database
		cancel_event = threading.Event()
		self._offline_cancel = cancel_event
		self._load(
			lambda: database.random_puzzle(
				theme=theme, minimum_rating=minimum, maximum_rating=maximum, cancel_event=cancel_event
			),
			PuzzleSource.OFFLINE,
			confirm_abandon=False,
		)

	def _next_offline(self) -> None:
		if self._loading:
			self._say("An offline puzzle is already loading.")
			return
		if not self._confirm_abandon_current():
			return
		if self._offline_mistake_ids:
			next_index = self._offline_mistake_index + 1
			if next_index >= len(self._offline_mistake_ids):
				self._offline_mistake_ids = ()
				self._offline_mistake_index = -1
				self._pending_offline_mistake_index = None
				self._say("Offline mistake replay complete.")
				self._return_to_picker()
				return
			self._pending_offline_mistake_index = next_index
			puzzle_id = self._offline_mistake_ids[next_index]
			database = self._offline_database
			if database is not None:
				cancel_event = threading.Event()
				self._offline_cancel = cancel_event
				self._load(
					lambda: database.by_id(puzzle_id, cancel_event=cancel_event),
					PuzzleSource.OFFLINE,
					confirm_abandon=False,
				)
			return
		if self._offline_database is None:
			self._say("The imported offline puzzle database is unavailable. Import it again.")
			return
		theme, minimum, maximum = self._offline_filters
		database = self._offline_database
		cancel_event = threading.Event()
		self._offline_cancel = cancel_event
		self._load(
			lambda: database.random_puzzle(
				theme=theme, minimum_rating=minimum, maximum_rating=maximum, cancel_event=cancel_event
			),
			PuzzleSource.OFFLINE,
			confirm_abandon=False,
		)

	def _show_offline_history(self) -> None:
		if self._offline_history is None or self._loading:
			self._say("Local offline puzzle history is unavailable.")
			return
		self._loading = True
		self._generation += 1
		generation = self._generation
		self._say("Reading local puzzle history.")

		def worker() -> None:
			try:
				stats = self._offline_history.summary()
				mistakes = self._offline_history.mistake_ids()
				error = None
			except (OSError, ValueError, RuntimeError) as caught:
				stats, mistakes, error = None, (), caught
			wx.CallAfter(self._offline_history_loaded, generation, stats, mistakes, error)

		self._start_worker(worker, name="ChessBeaconOfflinePuzzleHistory")

	def _offline_history_loaded(self, generation: int, stats, mistakes, error: Exception | None) -> None:
		if self._closed or generation != self._generation:
			return
		self._loading = False
		if error is not None or stats is None:
			self._say("Could not read local offline puzzle history.")
			return
		text = (
			f"Local offline practice. {stats.attempts} attempts. {stats.solved} solved. "
			f"{stats.assisted} assisted. {stats.failed} had an incorrect legal move. "
			f"{stats.completed_after_mistake} were completed after a mistake. "
			f"{stats.skipped} skipped after exploration. {stats.unattempted} opened and left without a move. "
			f"{stats.legacy_unclassified} older attempts have an unknown outcome."
		)
		if stats.by_theme:
			text += " Theme counts: " + "; ".join(
				f"{theme}: {attempts} attempts, {solved} solved" for theme, attempts, solved in stats.by_theme[:8]
			) + "."
		if not mistakes:
			wx.MessageBox(text + " No local mistakes need replay.", "Offline puzzle history", wx.OK | wx.ICON_INFORMATION, self)
			return
		choice = wx.MessageDialog(
			self,
			text + f" {len(mistakes)} puzzles need retry.",
			"Offline puzzle history",
			wx.YES_NO | wx.NO_DEFAULT | wx.ICON_INFORMATION,
		)
		choice.SetYesNoLabels("Retry mistakes", "Close")
		try:
			retry = choice.ShowModal() == wx.ID_YES
		finally:
			choice.Destroy()
		if retry and self._offline_database is None:
			self._say("Import the offline puzzle CSV before retrying local mistakes.")
		elif retry and self._offline_database is not None:
			self._offline_mistake_ids = mistakes
			self._offline_mistake_index = -1
			self._pending_offline_mistake_index = 0
			puzzle_id = mistakes[0]
			database = self._offline_database
			cancel_event = threading.Event()
			self._offline_cancel = cancel_event
			self._load(
				lambda: database.by_id(puzzle_id, cancel_event=cancel_event),
				PuzzleSource.OFFLINE,
				confirm_abandon=False,
			)

	def _start_replay(self) -> None:
		if self._rate_limit_waiting():
			return
		if self._wait_for_prefetch_worker():
			return
		if self._loading or self._storm_loading:
			self._say("A puzzle is already loading.")
			return
		days = self._selected_period_days()
		theme = self._selected_theme()
		difficulty = _DIFFICULTIES[self._difficulty.GetSelection()].casefold()
		try:
			validate_puzzle_training_filter(theme, difficulty)
		except ValueError:
			self._say("Enter a valid Lichess theme slug and difficulty.")
			return
		if self._board_panel.IsShown() and not self._return_to_picker(confirm_abandon=True):
			return
		self._replay_ids = ()
		self._replay_index = 0
		self._replay_current_recorded = False
		self._source = PuzzleSource.TRAINING
		if not self._remember_training_filter(theme, difficulty):
			self._say("Enter a valid Lichess theme slug and difficulty.")
			return
		self._status.SetLabel("Loading replay mistakes…")
		self._loading = True
		self._generation += 1
		generation = self._generation
		account_context = self._account_context()

		def worker() -> None:
			try:
				ids = self._api.replay_ids(days=days, theme=theme)
				error = None
			except (OSError, TimeoutError, PermissionError, ValueError, RuntimeError) as caught:
				if getattr(caught, "status_code", None) == 404:
					ids, error = (), None
				else:
					ids, error = (), caught
			wx.CallAfter(self._replay_loaded, generation, account_context, theme, ids, error)

		self._start_worker(worker, name="ChessBeaconPuzzleReplay")

	def _replay_loaded(self, generation, account_context, theme, ids, error) -> None:
		if self._closed or generation != self._generation:
			return
		self._loading = False
		if account_context != self._account_context():
			self._return_to_picker()
			self._say("Lichess account changed. Load replay again.")
			return
		if error is not None:
			self._status.SetLabel("Unable to load replay mistakes.")
			self._say("Unable to load replay mistakes. Check Lichess puzzle permissions or try again.")
			return
		if not ids:
			self._source = PuzzleSource.TRAINING
			self._status.SetLabel("No replay mistakes are available for this period and theme.")
			self._say("No replay mistakes are available for this period and theme.")
			return
		self._replay_ids = ids
		self._replay_index = 0
		self._replay_solved = 0
		self._replay_assisted = 0
		self._replay_current_recorded = False
		self._source = PuzzleSource.REPLAY
		self._say(f"Replay mistakes. Puzzle 1 of {len(ids)}.")
		self._load(lambda: self._api.by_id(ids[0]), PuzzleSource.REPLAY)

	def _next_replay(self) -> None:
		if self._loading:
			self._say("A replay puzzle is already loading.")
			return
		self._record_replay_attempt()
		if self._replay_index + 1 >= len(self._replay_ids):
			self._say(f"Replay complete. {self._replay_solved} solved independently. {self._replay_assisted} needed assistance or retry.")
			self._replay_ids = ()
			self._source = PuzzleSource.TRAINING
			self._return_to_picker()
			return
		self._replay_index += 1
		index = self._replay_index
		self._say(f"Replay mistakes. Puzzle {index + 1} of {len(self._replay_ids)}.")
		puzzle_id = self._replay_ids[index]
		self._load(lambda: self._api.by_id(puzzle_id), PuzzleSource.REPLAY, confirm_abandon=False)

	def _record_replay_attempt(self) -> None:
		if (
			self._source is not PuzzleSource.REPLAY
			or self._session is None
			or self._replay_current_recorded
		):
			return
		attempt = self._session.attempt
		if attempt.completed and not attempt.assisted and not attempt.failed:
			self._replay_solved += 1
		else:
			self._replay_assisted += 1
		self._replay_current_recorded = True

	def _load_insights(
		self,
		*,
		before: int | None = None,
		since: int | None = None,
		period_days: int | None = None,
		selected_theme: str | None = None,
	) -> None:
		if self._rate_limit_waiting():
			return
		if self._wait_for_prefetch_worker():
			return
		if self._loading or self._storm_loading:
			self._say("A puzzle operation is already loading.")
			return
		period_days = period_days or self._selected_period_days()
		selected_theme = selected_theme or self._selected_theme()
		if since is None:
			since = int((epoch_time() - period_days * 86_400) * 1000)
		self._loading = True
		self._status.SetLabel("Loading Lichess puzzle history and performance…")
		self._generation += 1
		generation = self._generation
		account_context = self._account_context()

		def worker() -> None:
			try:
				dashboard = self._api.dashboard(period_days)
				activity = self._api.activity(maximum=30, before=before, since=since)
				page_label = "Recent activity" if before is None else "Older activity page"
				text = format_puzzle_insights(
					dashboard,
					activity,
					activity_page_label=page_label,
					selected_theme=selected_theme,
				)
				error = None
			except (OSError, TimeoutError, PermissionError, ValueError, RuntimeError) as caught:
				text, activity, error = "", (), caught
			wx.CallAfter(
				self._insights_loaded,
				generation,
				account_context,
				text,
				activity,
				error,
				before,
				since,
				period_days,
				selected_theme,
			)

		self._start_worker(worker, name="ChessBeaconPuzzleInsights")

	def _load_storm_stats(self) -> None:
		if self._rate_limit_waiting():
			return
		if self._wait_for_prefetch_worker():
			return
		if self._loading or self._storm_loading or self._board_panel.IsShown():
			self._say("Puzzle Storm statistics are available from puzzle selection when no request is running.")
			return
		default_username = self._account_context()[0] or ""
		prompt = wx.TextEntryDialog(
			self,
			"Enter a Lichess username. Public Puzzle Storm statistics do not require sign-in.",
			"Puzzle Storm statistics",
			default_username,
		)
		prompt.GetTextCtrl().SetName("Lichess username")
		try:
			if prompt.ShowModal() != wx.ID_OK:
				return
			username = prompt.GetValue().strip()
		finally:
			prompt.Destroy()
		if not username:
			self._say("Enter a Lichess username to read Puzzle Storm statistics.")
			return
		generation = self._generation
		self._storm_loading = True
		self._storm_button.Disable()
		self._say(f"Loading Puzzle Storm statistics for {username}.")
		api = self._api

		def worker() -> None:
			try:
				dashboard = api.storm_dashboard(username, days=30)
				error = None
			except Exception as caught:  # noqa: BLE001 - async completion must release the request gate.
				dashboard, error = None, caught
			wx.CallAfter(self._storm_stats_loaded, generation, username, dashboard, error)

		self._start_worker(worker, name="ChessBeaconPuzzleStorm")

	def _storm_stats_loaded(self, generation: int, username: str, dashboard: dict | None, error: Exception | None) -> None:
		if self._closed:
			return
		self._storm_loading = False
		self._storm_button.Enable()
		if generation != self._generation:
			return
		if error is not None or dashboard is None:
			if getattr(error, "status_code", None) == 429:
				cooldown = rate_limit_cooldown(getattr(error, "retry_after", None))
				self._storm_cooldown_until = max(self._storm_cooldown_until, monotonic() + cooldown)
				self._say(f"Lichess rate limited Puzzle Storm statistics. Wait {int(cooldown + 0.999)} seconds.")
			else:
				self._say(f"Unable to load Puzzle Storm statistics for {username}.")
			return
		self._say(format_puzzle_storm_dashboard(username, dashboard))

	def _request_puzzle_racer(self) -> None:
		callback = getattr(self, "_racer_callback", None)
		if callback is None:
			self._say("Puzzle race creation is unavailable. Open the official Puzzle Racer website instead.")
			return
		callback()

	def create_puzzle_racer(self, api: PuzzleApi) -> None:
		"""Create the race on a worker, then open its documented URL."""
		if self._closed or getattr(self, "_racer_loading", False):
			return
		self._racer_loading = True
		self._racer_button.Disable()
		self._status.SetLabel("Creating a Lichess Puzzle Racer…")
		self._racer_generation += 1
		racer_generation = self._racer_generation
		account_context = self._account_context()

		def worker() -> None:
			url = None
			error = None
			opened = False
			try:
				url = api.racer_create()["url"]
			except (LichessAPIError, OSError, TimeoutError, PermissionError, ValueError) as caught:
				error = caught
			else:
				try:
					opened = webbrowser.open(url)
				except (OSError, webbrowser.Error):
					opened = False
			wx.CallAfter(self._puzzle_racer_created, racer_generation, account_context, url, opened, error)

		self._start_worker(worker, name="ChessBeaconPuzzleRacer")

	def _puzzle_racer_created(
		self,
		racer_generation: int,
		account_context,
		url: str | None,
		opened: bool,
		error: Exception | None,
	) -> None:
		if self._closed:
			return
		self._racer_loading = False
		self._racer_button.Enable()
		if racer_generation != self._racer_generation or account_context != self._account_context():
			return
		if error is not None or url is None:
			self._status.SetLabel("Unable to create a Lichess Puzzle Racer.")
			if getattr(error, "status_code", None) == 429:
				cooldown = rate_limit_cooldown(getattr(error, "retry_after", None))
				self._say(f"Lichess rate limited Puzzle Racer. Wait {int(cooldown + 0.999)} seconds, then retry.")
			else:
				self._say("Unable to create a Lichess Puzzle Racer. Check racer permission or open the Racer website.")
			return
		if opened:
			self._status.SetLabel("Puzzle race created. Join the race page and start it when ready.")
			self._say("Puzzle race created. Lichess is open; join the race and start it there when ready.")
		else:
			self._status.SetLabel("Puzzle race created. Open its Lichess race page to join and start it.")
			self._say("Puzzle race created. Open this Lichess race page to join and start: " + url)

	def _open_puzzle_racer_website(self) -> None:
		try:
			opened = webbrowser.open("https://lichess.org/racer")
		except OSError:
			opened = False
		if opened:
			self._say("Puzzle Racer opened on the Lichess website. Join a race and start it there.")
		else:
			self._say("Could not open the Lichess Puzzle Racer website. Visit lichess.org/racer in your browser.")

	def _insights_loaded(
		self,
		generation,
		account_context,
		report,
		activity,
		error,
		before=None,
		since=None,
		period_days=None,
		selected_theme=None,
	) -> None:
		if self._closed or generation != self._generation:
			return
		self._loading = False
		if account_context != self._account_context():
			self._say("Lichess account changed. Reload puzzle history.")
			return
		if error is not None:
			self._status.SetLabel("Unable to load puzzle history and performance.")
			self._say("Unable to load puzzle history and performance. Check puzzle permissions or try again.")
			return
		self._status.SetLabel("Lichess puzzle history and performance loaded.")
		ids = []
		labels = []
		timestamps = []
		for row in activity:
			puzzle = row.get("puzzle") if isinstance(row, dict) else None
			puzzle_id = puzzle.get("id") if isinstance(puzzle, dict) else None
			if not isinstance(puzzle_id, str):
				continue
			ids.append(puzzle_id)
			result = "solved" if row.get("win") is True else "not solved"
			date = row.get("date")
			if isinstance(date, int) and not isinstance(date, bool) and date >= 1_356_998_400_070:
				try:
					date_label = datetime.fromtimestamp(date / 1000).strftime("%Y-%m-%d %H:%M")
				except (OverflowError, OSError, ValueError):
					date_label = f"Timestamp {date}"
				else:
					timestamps.append(date)
				labels.append(f"{date_label} — {puzzle_id} — {result}")
			else:
				labels.append(f"{puzzle_id} — {result}")
		message = wx.Dialog(self, title=f"Puzzle history and performance — last {period_days or 30} days", size=(560, 520))
		panel = wx.Panel(message)
		layout = wx.BoxSizer(wx.VERTICAL)
		summary = wx.StaticText(panel, label=report)
		summary.Wrap(520)
		layout.Add(summary, 0, wx.ALL | wx.EXPAND, 10)
		history_list = wx.ListBox(panel, choices=labels, style=wx.LB_SINGLE)
		history_list.SetName("Recent Lichess puzzle attempts")
		history_list.SetSelection(0 if labels else wx.NOT_FOUND)
		layout.Add(history_list, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 10)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		open_button = wx.Button(panel, label="Open selected puzzle")
		open_button.Enable(bool(labels))
		open_button.Bind(wx.EVT_BUTTON, lambda _event: message.EndModal(wx.ID_OK))
		buttons.Add(open_button, 0, wx.RIGHT, 8)
		# Lichess treats `before` as an exclusive millisecond timestamp. Using
		# the oldest visible timestamp avoids skipping the preceding millisecond.
		older_cursor = min(timestamps) if len(activity) >= 30 and timestamps else None
		if older_cursor is not None and older_cursor >= 1_356_998_400_070:
			older_button = wx.Button(panel, label="Older entries")
			older_button.SetName("Load older puzzle history entries")
			older_button.Bind(wx.EVT_BUTTON, lambda _event: message.EndModal(older_button.GetId()))
			buttons.Add(older_button, 0, wx.RIGHT, 8)
			older_button_id = older_button.GetId()
		else:
			older_button_id = wx.ID_ANY
		close_button = wx.Button(panel, wx.ID_CANCEL, label="Close")
		buttons.Add(close_button)
		layout.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, 10)
		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		message.SetSizer(outer)
		try:
			result = message.ShowModal()
			index = history_list.GetSelection() if result == wx.ID_OK else wx.NOT_FOUND
		finally:
			message.Destroy()
		if result == older_button_id and older_cursor is not None:
			if not self._closed and generation == self._generation and account_context == self._account_context():
				self._load_insights(
					before=older_cursor,
					since=since,
					period_days=period_days,
					selected_theme=selected_theme,
				)
			return
		if index == wx.NOT_FOUND or not 0 <= index < len(ids):
			return
		# The account can change outside this modal while it is open. Recheck the
		# captured identity before starting a public puzzle fetch from its history.
		if self._closed or generation != self._generation:
			return
		if account_context != self._account_context():
			self._say("Lichess account changed. Reload puzzle history.")
			return
		self._load(lambda: self._api.by_id(ids[index]), PuzzleSource.ID)

	def _selected_theme(self) -> str:
		theme = self._theme.GetValue().strip()
		if "(" in theme and theme.endswith(")"):
			theme = theme.rsplit("(", 1)[1][:-1].strip()
		return theme

	def _selected_period_days(self) -> int:
		selection = self._period_choice.GetSelection()
		if 0 <= selection < len(_HISTORY_PERIODS):
			return _HISTORY_PERIODS[selection]
		return 30

	def _remember_training_filter(self, theme: str, difficulty: str) -> bool:
		if self._preferences is None:
			return True
		try:
			preferences = self._preferences.record_selection(theme, difficulty)
		except ValueError:
			return False
		options = _theme_options(preferences.recent_themes)
		self._theme.SetItems(options)
		self._theme.SetValue(next(option for option in options if _option_theme_slug(option) == preferences.theme))
		return True

	def _auto_next_changed(self, event: wx.CommandEvent) -> None:
		self._auto_next_enabled = bool(self._auto_next_checkbox.GetValue())
		if self._preferences is not None:
			self._preferences.set_auto_next(self._auto_next_enabled)
		event.Skip()

	def _read_theme_info(self) -> None:
		slug = self._selected_theme()
		theme = next((item for item in THEMES if item["slug"] == slug), None)
		if theme is None:
			self._say("No official description is available for that theme slug.")
		elif theme["description"]:
			self._say(f"{theme['label']}. {theme['description']}")
		else:
			self._say(theme["label"])

	def _open_id(self) -> None:
		puzzle_id = self._id.GetValue().strip()
		if not puzzle_id:
			self._say("Enter a Lichess puzzle ID.")
			return
		self._load(lambda: self._api.by_id(puzzle_id), PuzzleSource.ID)

	def _load(
		self,
		load: Callable[[], Puzzle],
		source: PuzzleSource,
		*,
		prefetch_key: PuzzleQueueKey | None = None,
		confirm_abandon: bool = True,
	) -> None:
		if source is not PuzzleSource.OFFLINE and self._rate_limit_waiting():
			return
		if source is not PuzzleSource.OFFLINE and self._wait_for_prefetch_worker():
			return
		if self._loading:
			self._say("A puzzle is already loading.")
			return
		if self._storm_loading:
			self._say("Wait for Puzzle Storm statistics to finish loading.")
			return
		if confirm_abandon and self._board_panel.IsShown() and not self._confirm_abandon_current():
			return
		self._pending_prefetch_next = None
		self._pending_auto_next = False
		self._generation += 1
		generation = self._generation
		self._loading = True
		account_context = self._account_context()
		self._status.SetLabel("Loading puzzle…")
		self._layout_puzzle_panel()
		self._announce("Loading puzzle.")

		def worker() -> None:
			try:
				puzzle = load()
				error = None
			except (OSError, TimeoutError, PermissionError, ValueError, RuntimeError) as caught:
				puzzle, error = None, caught
			wx.CallAfter(self._loaded, generation, account_context, source, puzzle, error, prefetch_key)

		self._start_worker(worker, name="ChessBeaconPuzzleLoad")

	def _rate_limit_waiting(self) -> bool:
		remaining = self._storm_cooldown_until - monotonic()
		if remaining <= 0:
			return False
		self._say(f"Lichess rate limit cooldown. Wait {int(remaining + 0.999)} seconds before retrying.")
		return True

	def _wait_for_prefetch_worker(self) -> bool:
		with self._prefetch_worker_lock:
			active = self._prefetch_worker_count > 0
		if not active:
			return False
		self._say("Wait for the personalized puzzle batch to finish loading.")
		return True

	def _loaded(
		self,
		generation: int,
		account_context: tuple[str | None, int],
		source: PuzzleSource,
		puzzle: Puzzle | None,
		error: Exception | None,
		prefetch_key: PuzzleQueueKey | None = None,
	) -> None:
		if self._closed or generation != self._generation:
			return
		if source is not PuzzleSource.OFFLINE and account_context != self._account_context():
			self._loading = False
			self._prefetch.invalidate()
			self._record_offline_attempt()
			if self._session is not None:
				self._session.close()
			self._session = None
			self._session_account_context = None
			self._return_to_picker()
			self._status.SetLabel("Lichess account changed. Load a puzzle again.")
			self._say("Lichess account changed. Load a puzzle again.")
			return
		if error is not None or puzzle is None:
			self._loading = False
			self._authorization_needed = isinstance(error, PermissionError) or getattr(error, "status_code", None) == 403
			self._layout_puzzle_panel()
			if source is PuzzleSource.OFFLINE:
				self._pending_offline_mistake_index = None
			if source is PuzzleSource.REPLAY and self._session is not None and self._replay_ids:
				current_id = self._session.puzzle.id
				if self._replay_index > 0 and current_id == self._replay_ids[self._replay_index - 1]:
					self._replay_index -= 1
			self._status.SetLabel("Puzzle could not be loaded. Choose another source or try again.")
			if isinstance(error, PermissionError):
				self._say(str(error))
			elif getattr(error, "status_code", None) == 403:
				self._say("Lichess denied puzzle access. Authorize puzzle permissions, then try again.")
			else:
				self._say("Unable to load that puzzle. Try again.")
			return
		self._record_offline_attempt()
		if source is PuzzleSource.OFFLINE and self._pending_offline_mistake_index is not None:
			self._offline_mistake_index = self._pending_offline_mistake_index
			self._pending_offline_mistake_index = None
		if self._session is not None:
			self._session.close()
		self._session = PuzzleSession(
			puzzle,
			PuzzleTrainingMode.PRACTICE if puzzle.mode is PuzzleSource.OFFLINE else PuzzleTrainingMode.INDEPENDENT,
		)
		self._offline_attempt_id = uuid4().hex
		self._offline_attempt_recorded = False
		self._offline_attempt_interacted = False
		self._review_request = None
		self._source = source
		if source is PuzzleSource.REPLAY:
			self._replay_current_recorded = False
		self._session_account_context = None if source is PuzzleSource.OFFLINE else account_context
		self._loading = False
		self._submission_sent = False
		self._hint_step = 0
		self._hint_theme_given = False
		self._selection = None
		self._board_panel.Show()
		self._picker_panel.Hide()
		self._review_button.Hide()
		self._back_button.SetLabel("Puzzle selection")
		self._back_button.SetName("Return to puzzle selection")
		self._command_input.Show()
		self._layout_puzzle_panel()
		self._render_board()
		color = "White" if self._session.solving_color else "Black"
		puzzle_id = puzzle.id.removeprefix("local:") if puzzle.mode is PuzzleSource.OFFLINE else puzzle.id
		self._status.SetLabel(f"Puzzle {puzzle_id}. {color} to move.")
		previous_move = describe_puzzle_previous_move(puzzle, self._current_verbosity())
		previous = f"Last move: {previous_move}. " if previous_move else ""
		self._board.buttons[first_solver_square(self._session.board)].SetFocus()
		prefix = "Offline practice. " if puzzle.mode is PuzzleSource.OFFLINE else ""
		if self._offline_mistake_ids and puzzle.mode is PuzzleSource.OFFLINE:
			prefix += f"Retry mistake {self._offline_mistake_index + 1} of {len(self._offline_mistake_ids)}. "
		self._say(f"{prefix}{color} to move. {previous}Find the best move.", kind=FeedbackKind.STATE_CHANGE)
		if prefetch_key is not None:
			self._start_training_prefetch(prefetch_key)

	@staticmethod
	def _training_queue_key(
		account_context: tuple[str | None, int], angle: str, difficulty: str
	) -> PuzzleQueueKey | None:
		account_id, generation = account_context
		if not account_id:
			return None
		return PuzzleQueueKey(account_id, generation, angle, difficulty)

	def _start_training_prefetch(self, key: PuzzleQueueKey) -> None:
		ticket = self._prefetch.begin_prefetch(key)
		if ticket is None:
			return
		with self._prefetch_worker_lock:
			self._prefetch_worker_count += 1
			self._prefetch_worker_keys[key] = self._prefetch_worker_keys.get(key, 0) + 1
		# Keep the request bound to the account client that owns this key even if
		# OAuth replaces the dialog's client before the worker gets scheduled.
		api = self._api

		def worker() -> None:
			try:
				puzzles = api.batch(angle=key.angle, count=3, difficulty=key.difficulty)
			except Exception:  # noqa: BLE001 - speculative worker failures must release the queue ticket.
				# A failed speculative request must release its ticket so a later
				# training action can refill the queue.
				self._prefetch.fail(key, ticket)
			else:
				self._prefetch.complete(key, ticket, puzzles)
			finally:
				self._finish_prefetch_worker(key)
				wx.CallAfter(self._prefetch_next_ready, key)

		self._start_worker(worker, name="ChessBeaconPuzzlePrefetch")

	def _on_square(self, name: str) -> None:
		if not self._action_available(PuzzleAction.SELECT_SQUARE):
			return
		self._mark_offline_interaction()
		square = chess.parse_square(name)
		if self._selection is None:
			piece = self._session.board.piece_at(square)
			if piece is None or piece.color != self._session.board.turn:
				self._say("Choose a piece belonging to the side to move.")
				return
			self._selection = square
			self._say(f"Selected {name}.")
			return
		origin_piece = self._session.board.piece_at(self._selection)
		if origin_piece is None or origin_piece.color != self._session.board.turn:
			self._selection = None
			self._say("That piece selection is no longer valid. Choose a piece to move.")
			return
		move = chess.Move(self._selection, square)
		self._selection = None
		promotion_moves = [
			candidate
			for candidate in self._session.board.legal_moves
			if candidate.from_square == move.from_square
			and candidate.to_square == move.to_square
			and candidate.promotion is not None
		]
		if promotion_moves:
			promotion_choices = (("Queen", chess.QUEEN), ("Rook", chess.ROOK), ("Bishop", chess.BISHOP), ("Knight", chess.KNIGHT))
			promotion_dialog = wx.SingleChoiceDialog(
				self,
				"Promote pawn to:",
				"Pawn promotion",
				[label for label, _piece_type in promotion_choices],
			)
			try:
				if promotion_dialog.ShowModal() != wx.ID_OK:
					return
				piece_type = promotion_choices[promotion_dialog.GetSelection()][1]
				move = next(candidate for candidate in promotion_moves if candidate.promotion == piece_type)
			finally:
				promotion_dialog.Destroy()
		self._play(move.uci())

	def _play(self, uci: str) -> bool:
		self._selection = None
		if self._loading or self._session is None:
			self._say("Load a puzzle first.")
			return False
		if not self._action_available(PuzzleAction.SUBMIT_MOVE):
			if self._session.state is PuzzleState.SOLVED:
				self._say("Puzzle complete. Use Review and analyze to explore alternative moves.")
			elif self._session.state is PuzzleState.REVEALED:
				self._say("Solution revealed. Use Review and analyze to explore alternative moves.")
			else:
				self._say("This puzzle is not accepting moves.")
			return False
		position_fen = self._session.position_fen
		try:
			replies = self._session.play(uci)
		except ValueError:
			self._say("Illegal move. The position has not changed.")
			return False
		self._mark_offline_interaction()
		if self._session.last_move_correct is False:
			self._submit_result(won=False)
			self._layout_puzzle_panel()
			move = describe_uci_line(position_fen, (uci,))[0]
			self._say(
				f"Incorrect. Try again. {describe_move(move, self._current_verbosity())}.",
				kind=FeedbackKind.MOVE_EVENT,
			)
			return True
		self._hint_step = 0
		self._hint_theme_given = False
		moves = describe_uci_line(position_fen, (uci, *replies))
		player_move = describe_move(moves[0], self._current_verbosity())
		self._render_board()
		if self._session.state is PuzzleState.SOLVED:
			self._review_button.Show()
			self._layout_puzzle_panel()
			self._status.SetLabel("Puzzle solved.")
			solver_moves = (len(self._session.puzzle.solution) + 1) // 2
			completion = describe_puzzle_completion(self._session.puzzle, solver_moves, self._session.attempt)
			self._say(f"Correct. {player_move}. {completion}", kind=FeedbackKind.MOVE_EVENT)
			self._record_offline_attempt()
			self._pending_auto_next = self._automatic_next_is_eligible()
			self._submit_result(won=True)
			if self._pending_auto_next and not self._submission_sent:
				self._continue_auto_next_if_pending()
		elif replies:
			opponent_moves = ", ".join(describe_move(move, self._current_verbosity()) for move in moves[1:])
			self._say(
				f"Correct. {player_move}. Opponent plays {opponent_moves}. Your move.",
				kind=FeedbackKind.MOVE_EVENT,
			)
		else:
			self._say(f"Correct. {player_move}. Your move.", kind=FeedbackKind.MOVE_EVENT)
		return True

	def _submit_result(self, *, won: bool) -> None:
		session = self._session
		if (
			session is None
			or self._submission_sent
			or session.puzzle.mode is not PuzzleSource.TRAINING
			or session.puzzle.angle is None
			or session.mode is not PuzzleTrainingMode.INDEPENDENT
			or session.attempt.assisted
		):
			return
		if self._session_account_context != self._account_context():
			session.set_submission_state("accountChanged")
			self._say("Account changed. This puzzle result was not submitted.")
			return
		self._submission_sent = True
		session.set_submission_state("pending")
		puzzle_id = session.puzzle.id
		angle = session.puzzle.angle
		session_generation = self._generation
		account_context = self._session_account_context
		self._status.SetLabel("Puzzle outcome sent. Waiting for Lichess confirmation…")

		def worker() -> None:
			try:
				response = self._api.submit(angle=angle, puzzle_id=puzzle_id, won=won, rated=True)
				error = None
			except (OSError, TimeoutError, PermissionError, ValueError, RuntimeError) as caught:
				response, error = None, caught
			wx.CallAfter(self._submission_complete, session_generation, account_context, puzzle_id, response, error)

		self._start_worker(worker, name="ChessBeaconPuzzleResult")

	def _submission_complete(
		self,
		generation: int,
		account_context: tuple[str | None, int] | None,
		puzzle_id: str,
		response: dict | None,
		error: Exception | None,
	) -> None:
		if self._closed or generation != self._generation or self._session is None or self._session.puzzle.id != puzzle_id:
			return
		if account_context != self._account_context() or account_context != self._session_account_context:
			return
		if error is not None or response is None:
			self._session.set_submission_state("outcomeUnknown")
			original = self._session.original_attempt
			if (original or self._session.attempt).completed:
				self._status.SetLabel("Puzzle solved locally. Lichess could not confirm the rating update.")
				self._say("Puzzle solved locally. The rating update could not be confirmed.")
			else:
				self._status.SetLabel("Lichess could not confirm the recorded puzzle attempt.")
				self._say("Lichess could not confirm the recorded puzzle attempt.")
			self._continue_auto_next_if_pending()
			return
		self._session.set_submission_state("confirmed")
		rounds = response.get("rounds")
		if isinstance(rounds, list):
			confirmed = next((row for row in rounds if isinstance(row, dict) and row.get("id") == puzzle_id), None)
			if confirmed is not None and isinstance(confirmed.get("ratingDiff"), int):
				diff = confirmed["ratingDiff"]
				self._say(f"Lichess confirmed the puzzle result. Rating {('up ' + str(diff)) if diff >= 0 else ('down ' + str(-diff))}.")
			else:
				self._say("Lichess confirmed the puzzle result.")
		else:
			self._say("Lichess confirmed the puzzle result.")
		self._continue_auto_next_if_pending()

	def _automatic_next_is_eligible(self) -> bool:
		session = self._session
		return bool(
			self._auto_next_enabled
			and session is not None
			and session.state is PuzzleState.SOLVED
			and session.mode is PuzzleTrainingMode.INDEPENDENT
			and not session.attempt.assisted
			and not session.attempt.failed
		)

	def _continue_auto_next_if_pending(self) -> None:
		if not self._pending_auto_next or self._closed:
			return
		self._pending_auto_next = False
		self._next()

	def _hint(self) -> None:
		if not self._action_available(PuzzleAction.HINT):
			return
		if self._rated_independent_attempt_can_be_affected():
			confirmation = wx.MessageDialog(
				self,
				"Using a hint ends independent solving. This puzzle will continue as practice and will not be submitted as an independent solve. Continue?",
				"Use a puzzle hint?",
				wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
			)
			try:
				if confirmation.ShowModal() != wx.ID_YES:
					return
			finally:
				confirmation.Destroy()
		self._session.mark_assisted()
		self._review_button.Show()
		self._layout_puzzle_panel()
		move_hints = puzzle_hint_messages(
			self._session.puzzle,
			self._session.board,
			self._session.solution_progress,
			self._current_verbosity(),
			include_theme=False,
		)
		theme_hints = puzzle_hint_messages(
			self._session.puzzle,
			self._session.board,
			self._session.solution_progress,
			self._current_verbosity(),
			include_theme=True,
		)
		if not self._hint_theme_given and len(theme_hints) > len(move_hints):
			self._hint_theme_given = True
			message = theme_hints[0]
		elif self._hint_step >= len(move_hints):
			self._say("No further hints are available. Use Show solution to reveal the line.")
			return
		else:
			message = move_hints[self._hint_step]
			self._hint_step += 1
		self._say("Practice hint. " + message)

	def _reveal(self) -> None:
		if not self._action_available(PuzzleAction.REVEAL):
			return
		if self._session.state is PuzzleState.SOLVING and self._rated_independent_attempt_can_be_affected():
			confirmation = wx.MessageDialog(
				self,
				"Revealing the solution ends independent solving and changes this puzzle to practice. Continue?",
				"Reveal the puzzle solution?",
				wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
			)
			try:
				if confirmation.ShowModal() != wx.ID_YES:
					return
			finally:
				confirmation.Destroy()
		moves = self._session.reveal_solution()
		self._selection = None
		self._review_button.Show()
		self._layout_puzzle_panel()
		self._status.SetLabel("Solution revealed. This attempt is practice.")
		self._render_board()
		self._say(
			f"Solution revealed. {len(moves)} half-moves. Page Down steps forward; Page Up steps back; "
			"Home goes to the initial position and End to the final position. L repeats the current move. "
			"Type readmoves to read the complete solution."
		)
		self._record_offline_attempt()

	def _retry_current(self) -> None:
		if not self._action_available(PuzzleAction.RETRY) or self._session is None:
			return
		self._pending_auto_next = False
		self._pending_prefetch_next = None
		if self._rated_independent_attempt_can_be_affected():
			confirmation = wx.MessageDialog(
				self,
				"Retrying restarts this puzzle as local practice. Any Lichess result already sent remains unchanged. Continue?",
				"Retry this puzzle?",
				wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
			)
			try:
				if confirmation.ShowModal() != wx.ID_YES:
					return
			finally:
				confirmation.Destroy()
		self._record_offline_attempt()
		self._session.retry_as_practice()
		if self._session.puzzle.mode is PuzzleSource.OFFLINE:
			self._offline_attempt_id = uuid4().hex
			self._offline_attempt_recorded = False
			self._offline_attempt_interacted = False
		self._hint_step = 0
		self._hint_theme_given = False
		self._selection = None
		self._render_board()
		self._layout_puzzle_panel()
		self._status.SetLabel("Puzzle restarted as local practice.")
		self._board.buttons[first_solver_square(self._session.board)].SetFocus()
		color = "White" if self._session.solving_color else "Black"
		self._say(f"Retrying as practice. {color} to move. Find the best move.")

	def _action_available(self, action: PuzzleAction) -> bool:
		return puzzle_action_availability(self._session, loading=self._loading).allows(action)

	def _record_offline_attempt(self) -> None:
		session = self._session
		if (
			self._offline_attempt_recorded
			or self._offline_history is None
			or session is None
			or session.puzzle.mode is not PuzzleSource.OFFLINE
		):
			return
		self._offline_attempt_recorded = True
		attempt = session.attempt
		history = self._offline_history
		puzzle = session.puzzle
		attempt_id = self._offline_attempt_id
		outcome = classify_offline_outcome(
			solved=attempt.completed,
			assisted=attempt.assisted,
			failed=attempt.failed,
			interacted=self._offline_attempt_interacted,
		)
		def worker() -> None:
			try:
				history.record(
					puzzle,
					attempt_id=attempt_id,
					solved=attempt.completed,
					assisted=attempt.assisted,
					failed=attempt.failed,
					outcome=outcome,
				)
			except (OSError, ValueError, RuntimeError):
				wx.CallAfter(self._offline_history_save_failed, attempt_id)
		self._start_worker(worker, name="ChessBeaconOfflinePuzzleAttempt")

	def _mark_offline_interaction(self) -> None:
		if self._session is not None and self._session.puzzle.mode is PuzzleSource.OFFLINE:
			self._offline_attempt_interacted = True

	def _rated_independent_attempt_can_be_affected(self) -> bool:
		session = self._session
		return bool(
			session is not None
			and session.state is PuzzleState.SOLVING
			and session.mode is PuzzleTrainingMode.INDEPENDENT
			and session.puzzle.mode is PuzzleSource.TRAINING
			and session.puzzle.angle is not None
			and not session.attempt.failed
			and not session.attempt.assisted
			and not session.attempt.completed
		)

	def _offline_history_save_failed(self, attempt_id: str) -> None:
		if not self._closed and self._offline_attempt_id == attempt_id:
			self._say("Could not save this offline puzzle attempt to local history.")

	def _render_board(self) -> None:
		if self._session is None:
			return
		for square in range(64):
			name = chess.square_name(square)
			piece = self._session.board.piece_at(square)
			self._board.buttons[name].SetLabel(piece.symbol() if piece else name.upper())
			accessible_name = self._square_name(name, piece)
			self._board.buttons[name].SetName(accessible_name)
			if hasattr(self._board.buttons[name], "SetAccessibleName"):
				self._board.buttons[name].SetAccessibleName(accessible_name)
			elif name in self._board.accessibility:
				self._board.accessibility[name].name = accessible_name
		self._board.panel.Layout()

	def _layout_puzzle_panel(self) -> None:
		"""Relayout the panel that owns the controls after visibility changes."""
		availability = puzzle_action_availability(self._session, loading=self._loading)
		board_is_active = self._board_panel.IsShown()
		self._picker_panel.Show(not board_is_active)
		for action, button in self._action_buttons.items():
			button.Show(board_is_active and action in availability.visible)
			button.Enable(action in availability.enabled)
		self._review_button.Show(board_is_active and PuzzleAction.REVIEW in availability.visible)
		self._review_button.Enable(PuzzleAction.REVIEW in availability.enabled)
		self._authorize_button.Show(
			not board_is_active and self._picker_page == "more" and self._authorization_needed
		)
		puzzle = self._session.puzzle if self._session is not None else None
		for name, button in self._context_buttons.items():
			button.Show(board_is_active and puzzle is not None and (name != "open_game" or puzzle.game_id is not None))
		self.Layout()
		self._root_panel.Layout()
		self._board_panel.Layout()
		self._board.panel.Layout()

	def _square_name(self, name: str, piece: chess.Piece | None = None) -> str:
		if piece is None:
			return f"{name.upper()}, empty"
		color = "white" if piece.color else "black"
		return f"{name.upper()}, {color} {chess.piece_name(piece.piece_type)}"

	def _copy_to_clipboard(self, value: str, description: str) -> None:
		clipboard = wx.TheClipboard
		try:
			if clipboard.Open():
				try:
					copied = clipboard.SetData(wx.TextDataObject(value))
				finally:
					clipboard.Close()
			else:
				copied = False
		except (OSError, RuntimeError):
			copied = False
		self._say(f"{description} copied to clipboard." if copied else "Could not open clipboard.")

	def _copy_fen(self) -> None:
		if self._session is None:
			return
		self._copy_to_clipboard(self._session.board.fen(), "Puzzle FEN")

	def _copy_puzzle_url(self) -> None:
		if self._session is None:
			return
		training_url, _ = puzzle_links(self._session.puzzle)
		self._copy_to_clipboard(training_url, "Puzzle URL")

	def _open_puzzle_page(self) -> None:
		if self._session is None:
			return
		training_url, _ = puzzle_links(self._session.puzzle)
		self._open_external_url(training_url, self._session.puzzle.id, "puzzle")

	def _open_original_game(self) -> None:
		if self._session is None or self._session.puzzle.game_id is None:
			return
		_, game_url = puzzle_links(self._session.puzzle)
		if game_url is not None:
			self._open_external_url(game_url, self._session.puzzle.id, "original game")

	def _open_external_url(self, url: str, puzzle_id: str, description: str) -> None:
		generation = self._generation

		def worker() -> None:
			try:
				opened = webbrowser.open(url)
			except (OSError, webbrowser.Error):
				opened = False
			wx.CallAfter(self._external_url_opened, generation, puzzle_id, description, opened)

		self._start_worker(worker, name="ChessBeaconPuzzleLink")

	def _external_url_opened(self, generation: int, puzzle_id: str, description: str, opened: bool) -> None:
		if self._closed or generation != self._generation or self._session is None or self._session.puzzle.id != puzzle_id:
			return
		if opened:
			self._say(f"Opened the {description} on Lichess.")
		else:
			self._say(f"Could not open the {description}. Copy its URL or open it in your browser.")

	def _current_verbosity(self) -> Verbosity:
		return verbosity_from_setting(self._verbosity())

	@staticmethod
	def _uci_words(uci: str) -> str:
		move = chess.Move.from_uci(uci)
		return f"{chess.square_name(move.from_square)} to {chess.square_name(move.to_square)}"

	def _say(self, text: str, *, kind: FeedbackKind = FeedbackKind.USER_QUERY) -> None:
		if self._announce_feedback is not None:
			self._announce_feedback(text, kind, self._speech_session_id)
		else:
			self._announce(text)

	def _read_context_help(self) -> None:
		focused = self.FindFocus()
		if focused is self._command_input:
			message = (
				"Puzzle move or command input. Enter a SAN or UCI move, or use View commands such as board, pieces, "
				"rank or file, status, context, last, readmoves, or deterministic inspections. "
				"Escape returns to the board; Alt+Up or Alt+Down recalls a command. Engine commands are unavailable."
			)
		elif focused in self._board.buttons.values():
			message = (
				"Puzzle board. Arrow keys explore squares; Space or Enter selects a piece or destination. F flips orientation. "
				"O reads the square, L the last move, C the last capture, M legal moves, and Shift+M legal captures. "
				"K, Q, R, B, N, or P cycles through that piece type. I opens move or command entry; Ctrl+F reads the FEN. "
				"H requests a hint; Shift+H reveals the solution; Ctrl+R retries; Ctrl+Enter loads the next puzzle; "
				"Ctrl+I reads puzzle information. "
				"Tab moves to move or command input; Shift+Tab moves to puzzle selection. Escape returns to puzzle selection."
			)
			if self._session is not None and self._session.state is PuzzleState.REVEALED:
				message += (
					" Revealed solution review: Page Up and Page Down step through moves; Home and End jump to the first and last positions. "
					"L repeats the move at the current position. Type readmoves in the command field to read the complete solution."
				)
		elif self._board_panel.IsShown():
			message = (
				"Puzzle actions. H requests a hint; Shift+H reveals; Ctrl+R retries; Ctrl+Enter loads the next puzzle; "
				"Ctrl+I reads puzzle information. "
				"Tab moves to the first available board action; Shift+Tab moves to puzzle selection. Escape returns to puzzle selection."
			)
		else:
			message = {
				"training": "Choose training. Select a theme and relative difficulty, read Theme info, then Start training. Back returns to puzzle selection.",
				"open": "Open puzzle. Enter a Lichess puzzle ID or training URL, then choose Open puzzle. Escape returns to puzzle selection.",
				"more": "More puzzle options include offline database management, local performance, Puzzle Storm statistics, Puzzle Racer and contextual Lichess authorization. Back returns to puzzle selection.",
			}.get(
				self._picker_page,
				"Puzzle selection. Continue training is the default action. You can also open the daily puzzle, choose training, replay mistakes, read history and performance, open a puzzle, start offline practice or open More options.",
			)
		self._say(message)

	def _read_puzzle_info(self) -> None:
		if self._session is None:
			self._say("No puzzle is loaded.")
			return
		puzzle = self._session.puzzle
		details = [f"Puzzle {puzzle.id.removeprefix('local:')}.", f"Source: {self._source.value}."]
		details.append(f"Rating {puzzle.rating}." if puzzle.rating is not None else "Puzzle rating unavailable.")
		if puzzle.themes and (self._session.attempt.assisted or self._session.attempt.completed):
			details.append("Themes: " + ", ".join(puzzle.themes) + ".")
		self._say(" ".join(details))

	def _on_key(self, event: wx.KeyEvent) -> None:
		key = event.GetKeyCode()
		focused = self.FindFocus()
		if focused is self._command_input:
			if is_unmodified_f1(event, wx):
				self._read_context_help()
				return
			self._command_field.on_key(event)
			return
		board_focused = focused in self._board.buttons.values()
		if is_unmodified_f1(event, wx):
			self._read_context_help()
			return
		if key == wx.WXK_ESCAPE and not (event.ShiftDown() or event.ControlDown() or event.AltDown()):
			if self._picker_dropdown_open:
				event.Skip()
				return
			if self._selection is not None:
				self._selection = None
				self._say("Piece selection canceled.")
				return
			if not self._board_panel.IsShown() and self._picker_page != "menu":
				self._show_picker_page("menu", self._picker_return_focus)
				return
			self._exit_or_return()
			return
		if (
			board_focused
			and key == wx.WXK_TAB
			and not (event.ControlDown() or event.AltDown())
		):
			if event.ShiftDown():
				self._back_button.SetFocus()
			else:
				self._command_input.SetFocus()
			return
		if (
			board_focused
			and key in (getattr(wx, "WXK_SPACE", -1), wx.WXK_RETURN, getattr(wx, "WXK_NUMPAD_ENTER", -2))
			and not (event.ShiftDown() or event.ControlDown() or event.AltDown())
		):
			square = self._focused_square()
			if square is not None:
				self._on_square(square)
				return
		if board_focused and key in (wx.WXK_LEFT, wx.WXK_RIGHT, wx.WXK_UP, wx.WXK_DOWN) and not (
			event.ShiftDown() or event.ControlDown() or event.AltDown()
		):
			current = next((sq for sq, button in self._board.buttons.items() if button is focused), None)
			if current is None:
				event.Skip()
				return
			direction = {
				wx.WXK_LEFT: "left",
				wx.WXK_RIGHT: "right",
				wx.WXK_UP: "up",
				wx.WXK_DOWN: "down",
			}[key]
			self._mark_offline_interaction()
			target = adjacent_visual_square(current, direction, white_at_bottom=self._white_at_bottom)
			if target is not None:
				self._board.buttons[target].SetFocus()
			return
		if (
			board_focused
			and self._session is not None
			and self._session.state is PuzzleState.REVEALED
			and not (event.ShiftDown() or event.ControlDown() or event.AltDown())
		):
			if key == wx.WXK_PAGEUP:
				self._step_solution_review(-1)
				return
			if key == wx.WXK_PAGEDOWN:
				self._step_solution_review(1)
				return
			if key == wx.WXK_HOME:
				self._jump_solution_review(end=False)
				return
			if key == wx.WXK_END:
				self._jump_solution_review(end=True)
				return
		if (
			board_focused
			and self._session is not None
			and event.ControlDown()
			and not event.AltDown()
			and not event.ShiftDown()
			and key in (ord("f"), ord("F"))
		):
			self._say("FEN: " + self._session.board.fen())
			return
		if board_focused and event.ControlDown() and not event.AltDown() and not event.ShiftDown():
			character = chr(key).lower() if 0 <= key < 128 else ""
			if character == "r":
				self._retry_current()
				return
			if character == "i":
				self._read_puzzle_info()
				return
			if key == wx.WXK_RETURN:
				self._next()
				return
		if board_focused and not (event.ControlDown() or event.AltDown()):
			character = chr(key).lower() if 0 <= key < 128 else ""
			if character == "i" and not event.ShiftDown():
				self._command_origin_square = self._focused_square() or first_solver_square(self._session.board)
				self._command_input.Show()
				self._layout_puzzle_panel()
				self._command_input.SetFocus()
				return
			if character and character in "kqrbnp" and self._session is not None:
				self._mark_offline_interaction()
				self._cycle_puzzle_piece(character, reverse=event.ShiftDown())
				return
			if character == "f" and not event.ShiftDown():
				self._mark_offline_interaction()
				self._flip_board()
				return
			if character == "h" and self._session is not None:
				if event.ShiftDown():
					self._reveal()
				else:
					self._hint()
				return
			if self._session is not None and character == "m":
				self._mark_offline_interaction()
				self._announce_board_shortcut(character, captures_only=event.ShiftDown())
				return
			if self._session is not None and not event.ShiftDown() and character in {"o", "l", "c"}:
				self._mark_offline_interaction()
				self._announce_board_shortcut(character)
				return
		event.Skip()

	def _solution_move_description(self, ply_index: int) -> str:
		assert self._session is not None
		board = chess.Board(self._session.puzzle.fen)
		for uci in self._session.puzzle.solution[:ply_index]:
			board.push_uci(uci)
		record = describe_uci_line(board.fen(), (self._session.puzzle.solution[ply_index],))[0]
		return describe_move(record, self._current_verbosity())

	def _step_solution_review(self, delta: int) -> None:
		if self._session is None or self._session.state is not PuzzleState.REVEALED:
			return
		cursor = self._session.solution_review_cursor or 0
		index = cursor if delta > 0 else cursor - 1
		if index < 0 or index >= len(self._session.puzzle.solution):
			self._say("At the beginning of the revealed solution." if delta < 0 else "At the end of the revealed solution.")
			return
		move = self._session.move_solution_review(delta)
		if move is None:
			return
		self._render_board()
		description = self._solution_move_description(index)
		self._say(
			f"Solution move {index + 1} of {len(self._session.puzzle.solution)}: {description}.",
			kind=FeedbackKind.MOVE_EVENT,
		)

	def _jump_solution_review(self, *, end: bool) -> None:
		if self._session is None or self._session.state is not PuzzleState.REVEALED:
			return
		cursor = self._session.solution_review_cursor or 0
		target = len(self._session.puzzle.solution) if end else 0
		if cursor == target:
			self._say("Already at the final solution position." if end else "Already at the initial puzzle position.")
			return
		self._session.jump_solution_review(end=end)
		self._render_board()
		if end:
			description = self._solution_move_description(target - 1)
			self._say(f"Final solution position. Last move: {description}.", kind=FeedbackKind.MOVE_EVENT)
		else:
			self._say("Initial puzzle position.", kind=FeedbackKind.MOVE_EVENT)

	def _focused_square(self) -> str | None:
		focused = self.FindFocus()
		return next((square for square, button in self._board.buttons.items() if button is focused), None)

	def _remember_board_focus(self, event: wx.FocusEvent, square: str) -> None:
		self._last_interaction_mode = "board"
		self._last_board_focus_square = square
		event.Skip()

	def _remember_input_focus(self, event: wx.FocusEvent) -> None:
		self._last_interaction_mode = "input"
		event.Skip()

	def _focus_command_board_square(self) -> None:
		square = self._command_focus_target or self._command_origin_square
		if square not in self._board.buttons:
			square = first_solver_square(self._session.board) if self._session is not None else "e4"
		self._command_focus_target = None
		self._board.buttons[square].SetFocus()

	def _dispatch_puzzle_command(self, command: BoardCommand) -> bool | CommandResult:
		if self._session is None or self._session.state is PuzzleState.CLOSED:
			return CommandResult(False, False, "Load a puzzle before using board commands.")
		board = self._session.board
		if command.kind is CommandKind.MOVE:
			try:
				move_uci, focus_square = resolve_puzzle_move_command(board, command.argument or "")
			except ValueError as error:
				self._say(str(error))
				return CommandResult(False, False)
			self._command_focus_target = focus_square
			accepted = self._play(move_uci)
			return CommandResult(accepted, accepted)
		if command.inspection is not None or command.spatial_query is not None:
			try:
				inspection = inspect_position(board.fen(), command.spatial_query or command.inspection)
			except ValueError as error:
				return CommandResult(False, False, str(error))
			if command.details or inspection.open_viewer:
				self._mark_offline_interaction()
				return CommandResult(True, True, report=inspection.to_report())
			self._mark_offline_interaction()
			return CommandResult(True, True, inspection.summary)
		if command.kind is CommandKind.READ_MOVES:
			self._mark_offline_interaction()
			return CommandResult(True, True, report=self._puzzle_move_history())
		if command.kind in {
			CommandKind.ANNOUNCE_CLOCK,
			CommandKind.ANNOUNCE_LIVE_CLOCK,
			CommandKind.ANNOUNCE_HISTORICAL_CLOCK,
			CommandKind.ANNOUNCE_CLOCK_STATUS,
		}:
			return CommandResult(True, True, "Puzzle training does not use a game clock.")
		if command.kind is CommandKind.ANNOUNCE_OPPONENT:
			return CommandResult(True, True, "Opponent profile information is unavailable for this puzzle.")
		if command.kind is CommandKind.BOARD:
			self._command_focus_target = command.argument or self._command_origin_square
		last_move = board.peek().uci() if board.move_stack else self._session.puzzle.last_move
		result = execute_puzzle_navigation_command(
			command,
			puzzle_id=self._session.puzzle.id,
			turn_white=board.turn,
			last_move=last_move,
			board=board,
			white_at_bottom=self._white_at_bottom,
		)
		if result.accepted:
			self._mark_offline_interaction()
		return result

	def _start_worker(self, worker: Callable[[], None], *, name: str) -> None:
		if self._closed:
			return
		try:
			lifecycle.start(worker, name=name, owner="ui.puzzles_dialog")
		except lifecycle.LifecycleClosed:
			if not self._closed:
				self._say("ChessBeacon is shutting down. Try again after restarting NVDA.")

	def _puzzle_move_history(self) -> ReadOnlyTextDocument:
		if self._session is None:
			return ReadOnlyTextDocument("Puzzle move history", "No puzzle is loaded.")
		if self._session.state is PuzzleState.REVEALED:
			records = describe_uci_line(self._session.puzzle.fen, self._session.puzzle.solution)
			lines = ["Complete revealed solution:"]
			lines.extend(
				f"Move {index + 1}: {describe_move(record, self._current_verbosity())}"
				for index, record in enumerate(records)
			)
			return ReadOnlyTextDocument("Complete puzzle solution", "\n".join(lines))
		board = self._session.board.root()
		lines: list[str] = []
		records = describe_uci_line(board.fen(), (move.uci() for move in self._session.board.move_stack))
		for move in self._session.board.move_stack:
			record = records[len(lines)]
			lines.append(describe_move(record, self._current_verbosity()))
			board.push(move)
		if self._session.incorrect_moves:
			lines.append("Legal failed attempts:")
			for position_fen, uci in self._session.incorrect_moves:
				record = describe_uci_line(position_fen, (uci,))[0]
				lines.append(describe_move(record, self._current_verbosity()))
		if not lines:
			lines.append("No moves have been made in this puzzle.")
		return ReadOnlyTextDocument("Puzzle move history", "\n".join(lines))

	def _present_puzzle_command(self, result: CommandResult) -> None:
		present_command_result(
			result,
			self._say,
			lambda document: present_move_document(document, self._say, parent=self),
			lambda report: present_text_document(report, self._say, parent=self),
			verbosity=self._current_verbosity(),
		)

	def _last_move_message(self) -> str:
		if self._session is None:
			return "No puzzle is loaded."
		board = self._session.board
		if board.move_stack:
			records = describe_uci_line(board.root().fen(), (move.uci() for move in board.move_stack))
			return "Last move: " + describe_move(records[-1], self._current_verbosity()) + "."
		previous = describe_puzzle_previous_move(self._session.puzzle, self._current_verbosity())
		if previous:
			return f"Last move: {previous}."
		if self._session.puzzle.last_move:
			return "Last move: " + self._uci_words(self._session.puzzle.last_move) + "."
		return "No moves have been made."

	def _capture_message(self) -> str:
		if self._session is None:
			return "No puzzle is loaded."
		board = self._session.board
		if not board.move_stack:
			return "Capture details for the preceding game move are unavailable." if self._session.puzzle.last_move else "No captures have been made."
		position = board.copy()
		move = position.pop()
		captured_square = move.to_square
		if position.is_en_passant(move):
			captured_square += -8 if position.turn else 8
		captured = position.piece_at(captured_square)
		return f"Captured {chess.COLOR_NAMES[captured.color]} {chess.piece_name(captured.piece_type)}." if captured else "No piece was captured on the last move."

	def _announce_board_shortcut(self, key: str, *, captures_only: bool = False) -> None:
		if self._session is None:
			return
		square = self._focused_square()
		if key == "o" and square is not None:
			self._say(self._square_name(square, self._session.board.piece_at(chess.parse_square(square))))
		elif key == "l":
			self._say(self._last_move_message())
		elif key == "c":
			self._say(self._capture_message())
		elif key == "m" and square is not None:
			self._say(
				format_legal_move_list(
					BoardState(self._session.board), square, captures_only=captures_only,
					verbosity=self._current_verbosity(),
				)
			)

	def _flip_board(self) -> None:
		self._white_at_bottom = not self._white_at_bottom
		files = "abcdefgh" if self._white_at_bottom else "hgfedcba"
		ranks = "87654321" if self._white_at_bottom else "12345678"
		self._board.reorder(f"{file}{rank}" for rank in ranks for file in files)
		self._say(f"{'White' if self._white_at_bottom else 'Black'} at bottom.")

	def _cycle_puzzle_piece(self, piece_symbol: str, *, reverse: bool) -> None:
		if self._session is None:
			return
		current = self._focused_square() or first_solver_square(self._session.board)
		target = cycle_puzzle_piece(
			self._session.board,
			current,
			piece_symbol,
			reverse=reverse,
			white_at_bottom=self._white_at_bottom,
		)
		if target is None:
			self._say(f"No {chess.piece_name(chess.PIECE_SYMBOLS.index(piece_symbol.lower()))}s on the board.")
			return
		if target == current:
			piece = self._session.board.piece_at(chess.parse_square(target))
			if piece is not None:
				color = "White" if piece.color else "Black"
				self._say(f"Only one {color} {chess.piece_name(piece.piece_type)} on the board: {target.upper()}.")
			return
		self._board.buttons[target].SetFocus()

	def _on_close(self, event: wx.CloseEvent) -> None:
		if self._board_panel.IsShown() and not self._confirm_abandon_current():
			if event.CanVeto():
				event.Veto()
			else:
				event.Skip()
			return
		self._record_offline_attempt()
		self._pending_auto_next = False
		self._pending_prefetch_next = None
		self._closed = True
		if self._offline_cancel is not None:
			self._offline_cancel.set()
		self._generation += 1
		self._prefetch.invalidate()
		if self._session is not None:
			self._session.close()
		if event.CanVeto():
			event.Veto()
			self.EndModal(wx.ID_CANCEL)
		else:
			event.Skip()

	def Destroy(self) -> bool:
		self._record_offline_attempt()
		self._closed = True
		if self._offline_cancel is not None:
			self._offline_cancel.set()
		if self._speech is not None:
			self._speech.invalidate_session(self._speech_session_id)
		self._generation += 1
		self._prefetch.invalidate()
		if self._session is not None:
			self._session.close()
		return super().Destroy()

	def _authorize(self) -> None:
		# The composition root owns OAuth and replaces the account-bound API after consent.
		callback = getattr(self, "_authorize_callback", None)
		if callback is None:
			self._say("Puzzle permissions are managed through the Lichess account connection.")
		else:
			callback()

	def set_authorize_callback(self, callback: Callable[[], None]) -> None:
		self._authorize_callback = callback

	def set_racer_callback(self, callback: Callable[[], None]) -> None:
		"""Install the composition-root callback for racer scope and account handling."""
		self._racer_callback = callback

	def set_api(self, api: PuzzleApi, missing_scopes: tuple[str, ...] = ()) -> None:
		self._api = api
		if (
			self._session is not None
			and self._session.puzzle.mode is not PuzzleSource.OFFLINE
			and self._session_account_context != self._account_context()
		):
			self._session.close()
			self._session = None
			self._session_account_context = None
			self._selection = None
			self._return_to_picker()
		if missing_scopes:
			self._authorization_needed = True
			self._say("Lichess did not grant " + ", ".join(missing_scopes) + ". Some puzzle actions will remain unavailable.")
		else:
			self._authorization_needed = False
			self._say("Lichess puzzle permissions are ready. Try the next training puzzle.")
		self._layout_puzzle_panel()

	def _return_to_picker(self, *, confirm_abandon: bool = False) -> bool:
		if confirm_abandon and not self._confirm_abandon_current():
			return False
		self._pending_auto_next = False
		self._pending_prefetch_next = None
		self._record_offline_attempt()
		if self._offline_cancel is not None:
			self._offline_cancel.set()
		if self._session is not None:
			self._session.close()
			self._session = None
		# Fence a pending puzzle/replay fetch before hiding its destination board.
		self._generation += 1
		self._loading = False
		self._prefetch.invalidate()
		self._session_account_context = None
		self._selection = None
		self._replay_ids = ()
		self._replay_index = 0
		self._replay_current_recorded = False
		self._offline_mistake_ids = ()
		self._offline_mistake_index = -1
		self._pending_offline_mistake_index = None
		self._source = PuzzleSource.TRAINING
		self._board_panel.Hide()
		self._review_button.Hide()
		self._review_request = None
		self._picker_page = "menu"
		self._picker_menu.Show()
		self._training_panel.Hide()
		self._open_panel.Hide()
		self._more_panel.Hide()
		self._command_input.Hide()
		self._status.SetLabel("Choose a puzzle source. Daily puzzles are public.")
		self._back_button.SetLabel("Main menu")
		self._back_button.SetName("Return to the ChessBeacon main menu")
		self._layout_puzzle_panel()
		if self._continue_button is not None and self._continue_button.IsShown():
			self._continue_button.SetFocus()
		return True

	def _confirm_abandon_current(self) -> bool:
		if not self._rated_independent_attempt_can_be_affected():
			return True
		confirmation = wx.MessageDialog(
			self,
			"Leaving this puzzle ends the current independent attempt. Continue?",
			"Leave puzzle?",
			wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
		)
		try:
			return confirmation.ShowModal() == wx.ID_YES
		finally:
			confirmation.Destroy()

	def _exit_or_return(self) -> None:
		if self._session is not None and self._board_panel.IsShown():
			if self._return_to_picker(confirm_abandon=True):
				self._say("Returned to puzzle selection.")
			return
		self.EndModal(wx.ID_CANCEL)

	def _request_review(self) -> None:
		if not self._action_available(PuzzleAction.REVIEW) or self._session is None:
			return
		try:
			pgn = build_puzzle_review_pgn(self._session.puzzle, self._session.incorrect_moves)
		except (ValueError, AssertionError):
			self._say("Could not prepare this puzzle for review. The puzzle position remains available.")
			return
		self._review_request = PuzzleReviewRequest(self._session.puzzle.id, pgn)
		self._pending_auto_next = False
		self._pending_prefetch_next = None
		self._record_offline_attempt()
		if self.FindFocus() is self._command_input or self._last_interaction_mode == "input":
			self._resume_focus = ("input", None)
		else:
			self._resume_focus = (
				"board",
				self._focused_square()
				or self._last_board_focus_square
				or first_solver_square(self._session.board),
			)
		self.EndModal(wx.ID_OK)
