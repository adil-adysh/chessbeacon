from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from logging import getLogger
from typing import Protocol

from ..application.lichess_platform import AccountStateSnapshot
from ..application.text_document import ReadOnlyTextDocument
from ..presentation.account_status import format_account_summary_label
from ..presentation.command_help import build_context_help_report

log = getLogger(__name__)


class Activity(str, Enum):
	MAIN_MENU = "mainMenu"
	CONTINUE_GAME = "continueGame"
	OFFLINE = "offline"
	ONLINE = "online"
	FRIENDS = "friends"
	MY_GAMES = "myGames"
	REVIEW_ANALYZE = "reviewAnalyze"
	LICHESS_ACCOUNT = "lichessAccount"
	CHESS_ENGINES = "chessEngines"
	SETTINGS = "settings"
	HELP = "help"
	WATCH_LIVE = "watchLive"
	OFFICIAL_BROADCASTS = "officialBroadcasts"
	PUZZLES = "puzzles"
	PUZZLE_ANALYSIS = "puzzleAnalysis"


class MenuKeyAction(str, Enum):
	"""The menu action owned by the key hook; PASS preserves native wx behavior."""

	ACTIVATE = "activate"
	CLOSE = "close"
	HELP = "help"
	PASS = "pass"


class MenuCloseAction(str, Enum):
	VETO_AND_HIDE = "vetoAndHide"
	DESTROY = "destroy"


def menu_close_action(*, can_veto: bool) -> MenuCloseAction:
	return MenuCloseAction.VETO_AND_HIDE if can_veto else MenuCloseAction.DESTROY


class NavigationAction(str, Enum):
	OPEN_ACTIVITY = "openActivity"
	RETURN_TO_MAIN_MENU = "returnToMainMenu"
	BACK = "back"
	CLOSE_CURRENT_DIALOG = "closeCurrentDialog"
	RETURN_TO_PREVIOUS_ACTIVITY = "returnToPreviousActivity"
	CLOSE_CHESSBEACON = "closeChessBeacon"


def menu_key_action(key: str, focus: str) -> MenuKeyAction:
	"""Map menu-level keys without stealing native button or unrelated control behavior."""
	if key == "f1":
		return MenuKeyAction.HELP
	if key == "enter" and focus == "activities":
		return MenuKeyAction.ACTIVATE
	if key == "escape":
		return MenuKeyAction.CLOSE
	return MenuKeyAction.PASS


class WorkspacePage(str, Enum):
	OFFLINE = "offline"
	ONLINE = "online"
	REVIEW_ANALYZE = "reviewAnalyze"
	SETTINGS = "settings"


@dataclass(frozen=True)
class MenuEntry:
	activity: Activity
	label: str
	description: str


class ContinueSource(str, Enum):
	OFFLINE_SESSION = "offlineSession"
	ONLINE_GAME = "onlineGame"
	SAVED_PGN = "savedPgn"
	CONNECT_ACCOUNT = "connectAccount"
	CHECK_ONLINE_GAMES = "checkOnlineGames"


@dataclass(frozen=True)
class OngoingGameSummary:
	game_id: str
	opponent: str
	color: str
	variant: str
	rated: bool
	is_my_turn: bool
	opponent_rating: int | None = None
	speed: str | None = None
	board_compatible: bool | None = None
	move_number: int | None = None
	seconds_left: int | None = None
	days_per_turn: int | None = None


@dataclass(frozen=True)
class ContinueGameChoice:
	label: str
	source: ContinueSource
	game_id: str | None = None


def continue_game_choices(
	*,
	offline_session_available: bool,
	active_online_game_id: str | None,
	ongoing_games: Iterable[OngoingGameSummary],
	account_connected: bool = False,
) -> tuple[ContinueGameChoice, ...]:
	choices: list[ContinueGameChoice] = []
	games = tuple(ongoing_games)
	game_by_id = {game.game_id: game for game in games}
	if offline_session_available:
		choices.append(ContinueGameChoice("Continue the current offline game", ContinueSource.OFFLINE_SESSION))
	seen_game_ids: set[str] = set()
	if active_online_game_id:
		current_game = game_by_id.get(active_online_game_id)
		label = format_ongoing_game_label(current_game) if current_game is not None else "Continue the current Lichess game"
		choices.append(
			ContinueGameChoice(label, ContinueSource.ONLINE_GAME, active_online_game_id)
		)
		seen_game_ids.add(active_online_game_id)
	for game in games:
		if game.game_id in seen_game_ids:
			continue
		seen_game_ids.add(game.game_id)
		choices.append(ContinueGameChoice(format_ongoing_game_label(game), ContinueSource.ONLINE_GAME, game.game_id))
	choices.append(ContinueGameChoice("Choose an unfinished saved offline game…", ContinueSource.SAVED_PGN))
	if not account_connected and active_online_game_id is None and not games:
		choices.append(ContinueGameChoice("Connect to Lichess to find online games", ContinueSource.CONNECT_ACCOUNT))
	elif account_connected and active_online_game_id is None and not games:
		choices.append(ContinueGameChoice("Check Lichess for ongoing games", ContinueSource.CHECK_ONLINE_GAMES))
	return tuple(choices)


def format_ongoing_game_label(game: OngoingGameSummary) -> str:
	rating = "rated" if game.rated else "casual"
	turn = "your turn" if game.is_my_turn else "opponent turn"
	parts = [game.opponent]
	if game.opponent_rating is not None:
		parts.append(f"rating {game.opponent_rating}")
	if game.speed:
		parts.append(game.speed.capitalize())
	parts.extend((game.color, rating, game.variant, turn))
	if game.move_number is not None:
		parts.append(f"move {game.move_number}")
	if game.days_per_turn is not None:
		parts.append(f"{game.days_per_turn} days per move")
	elif game.seconds_left is not None and game.speed != "correspondence":
		parts.append(f"{_remaining_time(game.seconds_left)} remaining")
	if game.board_compatible is False:
		parts.append("unavailable in the Board API")
	return ", ".join(parts)


def _remaining_time(seconds: int) -> str:
	minutes, remainder = divmod(max(0, seconds), 60)
	if minutes and remainder:
		return f"{minutes} minutes {remainder} seconds"
	if minutes:
		return f"{minutes} minutes"
	return f"{remainder} seconds"


MAIN_MENU_ENTRIES = (
	MenuEntry(Activity.PUZZLES, "Puzzles", "Solve Lichess tactics, review mistakes, or practise offline"),
	MenuEntry(Activity.CONTINUE_GAME, "Continue a game", "Resume an unfinished local, online, or saved game"),
	MenuEntry(Activity.OFFLINE, "New offline game", "Choose settings and start a local chess game"),
	MenuEntry(Activity.ONLINE, "Play online", "Manage active Lichess games and challenges"),
	MenuEntry(
		Activity.FRIENDS,
		"Friends and following",
		"See followed players, online presence, and find Lichess players",
	),
	MenuEntry(Activity.MY_GAMES, "My games", "Browse, filter, and review your Lichess games"),
	MenuEntry(
		Activity.WATCH_LIVE,
		"Watch an Arena game",
		"Browse games currently being played in Arena tournaments",
	),
	MenuEntry(
		Activity.OFFICIAL_BROADCASTS,
		"Browse official broadcasts",
		"Find official events, rounds, and broadcast games",
	),
	MenuEntry(Activity.REVIEW_ANALYZE, "Review a game or analyze a position", "Open a PGN or explore a chess position"),
	MenuEntry(Activity.LICHESS_ACCOUNT, "Lichess account", "Sign in, view account status, or sign out"),
	MenuEntry(Activity.CHESS_ENGINES, "Chess engines", "Download, configure, and manage chess engines."),
	MenuEntry(Activity.SETTINGS, "Settings", "Change offline game, engine, sound, and cache preferences"),
	MenuEntry(Activity.HELP, "Help", "Read keyboard and navigation guidance"),
)


def menu_accessible_labels() -> tuple[str, ...]:
	"""Include each short purpose in its list item so NVDA need not infer a static-text relation."""
	return tuple(f"{entry.label} — {entry.description}" for entry in MAIN_MENU_ENTRIES)


def account_status_label(username: str | None) -> str:
	if username:
		return f"Lichess: Connected as {username}. Manage sign-out in Lichess Account."
	return "Lichess: Not connected. Open Lichess Account to sign in."


def account_snapshot_status_label(snapshot: AccountStateSnapshot) -> str:
	return format_account_summary_label(snapshot)


def context_help_text(activity: Activity) -> str:
	if not isinstance(activity, Activity):
		raise TypeError("activity must be an Activity value")
	help_text = {
		Activity.MAIN_MENU: (
			"Main menu: use the arrow keys to choose an activity, Enter to open it, and Tab or Shift+Tab to move "
			"between controls. Escape closes the menu. Use Return to previous activity to resume an activity "
			"when available. NVDA+Alt+C opens this menu."
		),
		Activity.CONTINUE_GAME: (
			"Continue a game lists unfinished offline and Lichess sessions. If Lichess games have not been checked, "
			"choose Check Lichess for ongoing games. Lichess reconnects and synchronizes before moves are enabled. "
			"Choose a saved PGN to resume an offline game."
		),
		Activity.OFFLINE: (
			"New offline game always opens setup for a new local game. Choose analysis, local players, or an engine "
			"opponent. Use Continue a game to resume an existing game. Escape returns to the menu."
		),
		Activity.ONLINE: (
			"Play Online: press Enter on an ongoing game to open it; the ongoing filter narrows the list to "
			"your turn or correspondence games. Quick pairing presets run a native Board seek for rapid and "
			"classical, while bullet and blitz point to Open Lichess lobby. Choose Real-time or Correspondence "
			"in the custom editor; a correspondence seek stays active on Lichess until accepted. Browse and "
			"filter challenges, accept or decline incoming ones, create a direct challenge, a shareable link, "
			"or a Lichess computer game. Moves, draws, takebacks and claims are confirmed by the game stream; "
			"claim actions wait for the opponent-gone countdown. Completed games offer review, save, "
			"challenge the opponent again, find another opponent with the matched settings, follow the "
			"opponent, and open the game on Lichess. Manage sign-in from Lichess Account. Escape returns to "
			"the menu without resigning."
		),
		Activity.FRIENDS: (
			"Friends and Following: the list shows players you follow, with online and playing status when "
			"Lichess reports it. Filter by presence or name without leaving the dialog. View profile reads "
			"public ratings and account information and offers Challenge, Follow or Unfollow, View games on "
			"Lichess, and Close profile. Watch game opens a followed player's public game in the existing "
			"spectator viewer. Find a player searches Lichess usernames, Open exact username resolves a typed "
			"name directly, and Follow changes the relationship. Presence is refreshed when the activity "
			"opens; press F5 or Refresh to check again."
		),
		Activity.MY_GAMES: (
			"My Games: browse and filter your downloaded Lichess games locally, load older history from Lichess, "
			"open any game directly for review without typing its ID, or export its PGN. Cached games remain "
			"available while offline."
		),
		Activity.LICHESS_ACCOUNT: (
			"Lichess Account: sign in via browser OAuth, cancel a pending sign-in, view your connected username "
			"and permissions, or sign out and revoke access. Sign-out is blocked while an active game is playing."
		),
		Activity.REVIEW_ANALYZE: (
			"Review and Analyze: open a PGN or a saved offline game and navigate its move history, or explore a position on the local "
			"analysis board. Configure a local UCI engine for evaluation and candidate moves."
		),
		Activity.CHESS_ENGINES: (
			"Chess engines: download official Stockfish releases, add existing UCI engine executables, "
			"configure per-engine resources and UCI options, choose default analysis and opponent engines, "
			"test engines, check for updates, and remove engines. Escape or Back returns to the main menu."
		),
		Activity.SETTINGS: (
			"Settings: speech verbosity applies across ChessBeacon. Chess sounds, volume, and optional sound cues "
			"are saved immediately. Edit offline game defaults, open Chess engines to configure engines, or clear "
			"downloaded Lichess cache while preserving saved PGNs and preferences. "
			"Save search and exploration options in Review & Analyze. Escape returns to the main menu."
		),
		Activity.HELP: "Choose an activity from the main menu or press NVDA+Alt+C to reopen it.",
		Activity.WATCH_LIVE: (
			"Watch Live: choose a currently running Arena tournament, load its ongoing games, and open one in the "
			"read-only spectator board. Use Shift+A/D to review moves, End for latest confirmed game history, and "
			"Home to return to the latest available live position. Engine analysis on watched public games does not "
			"require a Lichess account check. Engine assistance stays disabled on your own active or correspondence game."
		),
		Activity.OFFICIAL_BROADCASTS: (
			"Official broadcasts: search Lichess official chess events, choose a tournament round and game, and follow "
			"its read-only live PGN stream. Public event discovery works while signed out; remote search and live game "
			"updates require a connected account with the study:read scope. Arena tournaments remain under Watch Live."
		),
		Activity.PUZZLES: (
			"Puzzles: load the daily puzzle, request a personalised Lichess puzzle, or enter a public puzzle ID. "
			"The board accepts square selection and typed UCI moves. Incorrect legal moves leave the position unchanged; "
			"illegal moves do not count as failures. Hints and solution reveal switch the attempt to practice."
		),
		Activity.PUZZLE_ANALYSIS: (
			"Puzzle analysis: review the puzzle position, solution and recorded legal failed attempts with the shared "
			"Review & Analyze board. Engine analysis is available in this post-attempt workspace. Use Return to puzzle "
			"to resume the same puzzle session."
		),
	}
	return help_text[activity]


_CONTEXT_HELP_DETAILS: dict[Activity, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
	Activity.MAIN_MENU: (
		"ChessBeacon Help — Main menu",
		(
			"NVDA+Alt+C: open the main menu from anywhere",
			"Up / Down: choose an activity",
			"Enter: open the selected activity",
			"Tab / Shift+Tab: move between controls",
			"Escape: close the menu",
			"F1: open this help",
		),
		(),
	),
	Activity.OFFLINE: (
		"ChessBeacon Help — Offline game",
		(
			"Arrow keys: move around the 8x8 board",
			"Space / Enter: select a piece or destination square",
			"O, C, L, T, M, F: read square, capture, last move, clock, legal moves, flip board",
			"I: focus Command input",
			"Escape: return from Command input, leave a line preview or Analyze branch, or open the main menu",
			"F1: open this help",
		),
		("e4, Nf3, e2e4", "view, analyze, play", "help, help all"),
	),
	Activity.ONLINE: (
		"ChessBeacon Help — Play online",
		(
			"Enter in Ongoing games: open the selected game. A new public match is selected if no game is already selected.",
			"Ongoing filter: All, My turn, Correspondence, or Correspondence, my turn",
			"Quick pairing: presets fill the clock; bullet and blitz open the official Lichess lobby",
			"Game type: switch between Real-time and Correspondence (days per move)",
			"Find a public standard game: search using clock, color, rated or casual, and opponent rating",
			"Create Challenge: direct real-time or correspondence challenge, open link, or Lichess computer game",
			"Takeback and claim actions appear only when the stream state allows them",
			"Completed game: Review & Analyze, Save PGN, Open on Lichess, Follow opponent, Play again",
			"Cancel search: stop public matchmaking",
			"Arrow keys: move around the 8x8 board",
			"Space / Enter: select a piece or submit a move when following live",
			"Shift+A / Shift+D: review online game history",
			"I: focus Command input",
			"Escape: return to the main menu without resigning",
			"F1: open this help",
		),
		("e4, Nf3, e2e4", "c / clock, l / last, o", "help, help game"),
	),
	Activity.REVIEW_ANALYZE: (
		"ChessBeacon Help — Review and analyze",
		(
			"Shift+A / Shift+D: previous / next PGN move",
			"Page Up / Page Down: step through the active analysis branch or history",
			"V / G / Shift+G: evaluation, best move, apply best move to branch",
			"Z or L (on engine controls): toggle automatic local engine analysis",
			"I: focus Command input",
			"F1: open this help",
		),
		("analyze, view", "line 1(2), lines 4(4), selectline 2, readline", "help, help all"),
	),
	Activity.WATCH_LIVE: (
		"ChessBeacon Help — Watch Live",
		(
			"Enter: load games from the selected tournament or open the selected game",
			"Shift+A / Shift+D: review confirmed history",
			"Home / End: return to live / jump to latest confirmed PGN history",
			"I: focus Command input",
			"Escape: return from Command input, leave a line preview or Analyze branch, or close the viewer",
			"F1: open this help",
		),
		("readmoves", "sync, status, clock live, clock history", "help, help all"),
	),
	Activity.OFFICIAL_BROADCASTS: (
		"ChessBeacon Help — Official broadcasts",
		(
			"Enter: open the highlighted event, round, or game",
			"Escape or Alt+Left: return one browser level",
			"Ctrl+F: focus the current page filter",
			"Ctrl+R: refresh or retry the current page",
			"F1: open this help",
		),
		("events [live|upcoming|completed] [text]", "player <name> [color white|black]", "games, round, sort recent, open <Lichess URL>"),
	),
	Activity.PUZZLES: (
		"ChessBeacon Help — Puzzles",
		(
			"Arrow keys: explore puzzle squares",
			"Space / Enter: select a source square or destination square",
			"Type UCI such as e2e4: enter a move",
			"Daily puzzle: load the public daily puzzle",
			"Next puzzle: use authenticated Lichess training when puzzle permissions are available",
			"Hint or solution: assisted practice; no independent rating submission",
			"Escape: return to the main menu",
			"F1: open this help",
		),
		("e2e4",),
	),
	Activity.PUZZLE_ANALYSIS: (
		"ChessBeacon Help — Puzzle analysis",
		(
			"Use the shared Review & Analyze board to review the puzzle line and any legal failed attempts",
			"Use the configured local engine after the puzzle attempt has ended or assistance has been used",
			"Return to puzzle resumes the retained training session",
			"F1: open this help",
		),
		("context", "readmoves", "help"),
	),
}


def context_help_report(activity: Activity) -> ReadOnlyTextDocument:
	"""Build a line-navigable read-only help report for the requested activity."""
	summary = context_help_text(activity)
	entry = next((item for item in MAIN_MENU_ENTRIES if item.activity is activity), None)
	default_title = f"ChessBeacon Help — {entry.label}" if entry is not None else "ChessBeacon Help"
	title, keys, commands = _CONTEXT_HELP_DETAILS.get(activity, (default_title, ("Escape or Back: return",), ()))
	return build_context_help_report(
		title,
		summary,
		keys=keys,
		commands=(*commands, "context (or where): read the displayed analysis position and mode"),
	)


def broadcast_watcher_help_report(game_id: str | None = None) -> ReadOnlyTextDocument:
	"""Build contextual help specific to the official broadcast game watcher."""
	title = f"ChessBeacon Help — Official broadcast game {game_id}" if game_id else "ChessBeacon Help — Official broadcast game"
	summary = (
		"Official broadcast game watcher: follow confirmed live PGN updates from the selected round game on a read-only board. "
		"Use Shift+A and Shift+D to step through confirmed moves, End for the latest confirmed history position, and Home to return to live. "
		"Activate Retry broadcast if the round stream disconnects."
	)
	return build_context_help_report(
		title,
		summary,
		keys=(
			"Shift+A / Shift+D: review confirmed moves",
			"Home / End: return to live / jump to latest confirmed history",
			"I: focus Command input",
			"F1: open this help",
			"Escape: leave a line preview or Analyze branch, or close the viewer",
		),
		commands=("readmoves", "sync, status, clock live, clock history", "help, help all"),
	)


def workspace_page_for(activity: Activity) -> WorkspacePage:
	if not isinstance(activity, Activity):
		raise TypeError("activity must be an Activity value")
	pages = {
		Activity.OFFLINE: WorkspacePage.OFFLINE,
		Activity.ONLINE: WorkspacePage.ONLINE,
		Activity.REVIEW_ANALYZE: WorkspacePage.REVIEW_ANALYZE,
		Activity.PUZZLE_ANALYSIS: WorkspacePage.REVIEW_ANALYZE,
		Activity.SETTINGS: WorkspacePage.SETTINGS,
	}
	try:
		return pages[activity]
	except KeyError as error:
		raise ValueError(f"activity {activity.value} has no workspace page") from error


class NavigationModel:
	"""Track visible application activities and the last logical board square."""

	def __init__(self):
		self._current = Activity.MAIN_MENU
		self._history: list[Activity] = []
		self._menu_return_activity: Activity | None = None
		self._remembered_square = "e4"

	@property
	def current_activity(self) -> Activity:
		return self._current

	@property
	def remembered_square(self) -> str:
		return self._remembered_square

	@property
	def history(self) -> tuple[Activity, ...]:
		return tuple(self._history)

	@property
	def can_return_to_previous_activity(self) -> bool:
		return self._menu_return_activity is not None

	def open(self, activity: Activity) -> Activity:
		if not isinstance(activity, Activity):
			raise TypeError("activity must be an Activity value")
		if activity is Activity.MAIN_MENU:
			return self.return_to_main_menu()
		if activity is self._current:
			return self._current
		if (
			self._current is not Activity.MAIN_MENU
			and (not self._history or self._history[-1] is not self._current)
		):
			self._history.append(self._current)
		self._current = activity
		return self._current

	def return_to_main_menu(self) -> Activity:
		if self._current is not Activity.MAIN_MENU:
			self._menu_return_activity = self._current
			self._current = Activity.MAIN_MENU
		return self._current

	def return_to_previous_activity(self) -> Activity:
		if self._current is Activity.MAIN_MENU and self._menu_return_activity is not None:
			self._current = self._menu_return_activity
			self._menu_return_activity = None
		elif self._history:
			self._current = self._history.pop()
		return self._current

	def close_current_dialog(self) -> Activity:
		"""Close a transient modal activity without reopening an older workspace."""
		self._current = Activity.MAIN_MENU
		self._menu_return_activity = None
		self._history.clear()
		return self._current

	def close_chessbeacon(self) -> None:
		"""Clear transient navigation state during final add-on termination."""
		self._current = Activity.MAIN_MENU
		self._menu_return_activity = None
		self._history.clear()

	def back(self) -> Activity:
		if self._current is Activity.MAIN_MENU:
			return self.return_to_previous_activity()
		if self._history:
			self._current = self._history.pop()
		else:
			self._current = Activity.MAIN_MENU
		return self._current

	def remember_square(self, coordinate: str) -> None:
		if (
			not isinstance(coordinate, str)
			or len(coordinate) != 2
			or coordinate[0] not in "abcdefgh"
			or coordinate[1] not in "12345678"
		):
			raise ValueError("square must be a coordinate from a1 through h8")
		self._remembered_square = coordinate


class FocusPolicy:
	"""Remember logical focus targets by activity and use a valid fallback on restore."""

	def __init__(self):
		self._targets: dict[Activity, str] = {}

	def remember(self, activity: Activity, target: str) -> None:
		if not isinstance(activity, Activity):
			raise TypeError("activity must be an Activity value")
		if not isinstance(target, str) or not target:
			raise ValueError("focus target must be a non-empty string")
		self._targets[activity] = target

	def target(self, activity: Activity, is_valid: Callable[[str], bool], fallback: str | None) -> str | None:
		remembered = self._targets.get(activity)
		return remembered if remembered is not None and is_valid(remembered) else fallback


class MenuSurface(Protocol):
	def show(self) -> None: ...

	def hide(self) -> None: ...

	def focus(self) -> None: ...


class WorkspaceSurface(Protocol):
	def show(self, *, focus_after_show: bool = True) -> None: ...

	def hide(self) -> None: ...

	def focus(self) -> None: ...

	def show_activity(self, activity: Activity) -> None: ...

	def open_new_game_dialog(self) -> None: ...


class ApplicationCoordinator:
	"""Switch visible surfaces while leaving game and worker ownership untouched."""

	def __init__(self, navigation: NavigationModel, menu: MenuSurface, workspace: WorkspaceSurface | None = None):
		self.navigation = navigation
		self.menu = menu
		self.workspace = workspace

	def set_workspace(self, workspace: WorkspaceSurface | None) -> None:
		self.workspace = workspace

	def show_menu(self) -> None:
		self.navigation.return_to_main_menu()
		if self.workspace is not None:
			self.workspace.hide()
		self.menu.show()
		self.menu.focus()

	def open_activity(self, activity: Activity, *, setup_new_game: bool = True) -> None:
		if activity is Activity.MAIN_MENU:
			self.show_menu()
			return
		if self.workspace is None:
			raise RuntimeError("workspace must be created before opening an activity")
		self.navigation.open(activity)
		self.menu.hide()
		self.workspace.show_activity(activity)
		open_setup = activity is Activity.OFFLINE and setup_new_game
		self.workspace.show(focus_after_show=not open_setup)
		if open_setup:
			self.workspace.open_new_game_dialog()
		self.workspace.focus()

	def back(self) -> Activity:
		if self.navigation.current_activity is Activity.MAIN_MENU:
			return self.return_to_previous_activity()
		activity = self.navigation.back()
		if activity is Activity.MAIN_MENU or self.workspace is None:
			self._return_to_menu()
		elif not self._present_workspace(activity):
			activity = self.navigation.current_activity
		return activity

	def return_to_previous_activity(self) -> Activity:
		activity = self.navigation.return_to_previous_activity()
		if activity is Activity.MAIN_MENU or self.workspace is None:
			self._return_to_menu()
		elif not self._present_workspace(activity):
			activity = self.navigation.current_activity
		return activity

	def _present_workspace(self, activity: Activity) -> bool:
		"""Present a restored activity, falling back to the menu if it has no workspace surface.

		A transient activity (Watch Live, broadcasts, help, engines) can remain on
		the navigation history after its modal has closed. Presenting it must not
		hide the menu without showing anything, which left the add-on with no
		visible window; recover to the menu instead.
		"""
		try:
			self.menu.hide()
			self.workspace.show_activity(activity)
			self.workspace.show()
			self.workspace.focus()
		except (ValueError, RuntimeError):
			log.exception("Could not restore activity %s; returning to the menu", activity.value)
			try:
				self.workspace.hide()
			finally:
				self.navigation.close_current_dialog()
				self.menu.show()
				self.menu.focus()
			return False
		return True

	def _return_to_menu(self) -> None:
		if self.workspace is not None:
			self.workspace.hide()
		self.menu.show()
		self.menu.focus()
