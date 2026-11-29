from __future__ import annotations

import threading
from collections.abc import Callable
from itertools import pairwise

import chess
import config
import globalPluginHandler
import gui
import logHandler
import ui
import wx
from scriptHandler import script

from .accessible_lichess.controller.commands import BoardCommand, parse_board_command
from .accessible_lichess.controller.controller import AppMode, ChessController
from .accessible_lichess.controller.keyboard import KeyGesture, map_board_gesture
from .accessible_lichess.engine.configuration import save_engine_options
from .accessible_lichess.engine.controller import EngineAnalysisController
from .accessible_lichess.engine.models import AnalysisResult, AnalysisStatus, EngineOptions
from .accessible_lichess.engine.presentation import (
	format_engine_error,
	format_evaluation,
	format_variation,
	speak_san_move,
)
from .accessible_lichess.engine.service import EngineService
from .accessible_lichess.engine.variation import (
	StaleVariationError,
	VariationNavigator,
	cycle_variation_piece,
	legal_variation_moves,
	move_variation_selection,
	scan_variation_ray,
)
from .accessible_lichess.lichess.auth import LichessAccount, LichessOAuth, OAuthError
from .accessible_lichess.lichess.challenges import ChallengeLists, LichessChallenges
from .accessible_lichess.lichess.client import AuthenticatedLichessClient, LichessAPIError
from .accessible_lichess.lichess.credentials import WindowsCredentialStore
from .accessible_lichess.lichess.game_history import LichessGameHistory
from .accessible_lichess.lichess.games import LichessGames, OngoingGame
from .accessible_lichess.lichess.models import (
	MoveSubmissionState,
	OnlineGameSnapshot,
	OnlineSessionState,
	PendingMove,
)
from .accessible_lichess.lichess.online_session import AccountRefreshFence, OnlineGameSession
from .accessible_lichess.lichess.streams import (
	AccountConnectionState,
	AccountEvent,
	AccountEventKind,
	AccountEventService,
	OnlineGameStreamService,
)
from .accessible_lichess.policies.capabilities import Capability, PolicyError
from .accessible_lichess.presentation.announcements import (
	format_move_announcement,
	format_pgn_boundary,
	format_square,
	square_accessible_name,
	summary_announcement,
)
from .accessible_lichess.presentation.board_view import BoardViewDriver

log = logHandler.log
_ENGINE_CONFIG_SECTION = "chessbeaconEngine"


def _register_engine_config() -> None:
	config.conf.spec[_ENGINE_CONFIG_SECTION] = {
		"path": 'string(default="")',
		"threads": "integer(default=1, min=1, max=128)",
		"hashMb": "integer(default=64, min=1, max=65536)",
		"multipv": "integer(default=3, min=1, max=128)",
		"timeLimit": "integer(default=2, min=1, max=600)",
		"depthLimit": "integer(default=0, min=0, max=256)",
		"pvLength": "integer(default=12, min=1, max=256)",
		"verbosity": 'option("minimal", "standard", "detailed", default="standard")',
	}
class _SquareAccessible(wx.Accessible):
	"""Expose changing square contents as the native button's MSAA name."""

	def __init__(self, window: wx.Window, name: str):
		super().__init__(window)
		self.name = name

	def GetName(self, child_id: int) -> tuple[int, str]:
		if child_id == 0:
			return wx.ACC_OK, self.name
		return wx.ACC_NOT_IMPLEMENTED, ""


class ChessDialog(wx.Dialog):
	"""A screen-reader-friendly, keyboard-driven offline chess board."""

	def __init__(self, parent: wx.Window, on_destroy: Callable[[ChessDialog], None]):
		display = wx.GetDisplaySize()
		size = (min(1440, max(800, display.width - 48)), min(900, max(560, display.height - 80)))
		super().__init__(parent, title="ChessBeacon", size=size, style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
		self.SetMinSize((min(size[0], 960), min(size[1], 640)))
		self.Centre()
		self.controller = ChessController()
		self.controller.select_square("e4")
		self.engine_service = EngineService(
			authorize=lambda: self.controller.require_capability(Capability.ENGINE_RECOMMENDATIONS),
		)
		self.engine_controller = EngineAnalysisController(self.controller, self.engine_service)
		self._engine_shutdown = False
		self._engine_shutdown_thread: threading.Thread | None = None
		self._analysis_result: AnalysisResult | None = None
		self._variation_navigator: VariationNavigator | None = None
		self._variation_square = "e4"
		self._selection_before_variation = self.controller.focused_square
		self._on_destroy = on_destroy
		self._last_announcement = ""
		self._ray_indexes = {True: 0, False: 0}
		self._ray_square = self.controller.focused_square
		self._online_closed = False
		self._online_oauth: LichessOAuth | None = None
		self._online_api: AuthenticatedLichessClient | None = None
		self._online_account: LichessAccount | None = None
		self._account_events: AccountEventService | None = None
		self._challenges: LichessChallenges | None = None
		self._games: LichessGames | None = None
		self._history: LichessGameHistory | None = None
		self._game_session: OnlineGameSession | None = None
		self._game_stream: OnlineGameStreamService | None = None
		self._current_game_id: str | None = None
		self._challenge_streams = []
		self._last_online_snapshot: OnlineGameSnapshot | None = None
		self._last_account_connection: AccountConnectionState | None = None
		self._last_game_connection: OnlineSessionState | None = None
		self._announced_move_states: dict[str, MoveSubmissionState] = {}
		self._challenge_ids: list[str] = []
		self._outgoing_challenge_ids: set[str] = set()
		self._ongoing_games: list[OngoingGame] = []
		self._online_timer = wx.Timer(self)
		self._online_cancel = threading.Event()
		self._online_action_lock = threading.Lock()
		self._online_connect_lock = threading.Lock()
		self._online_worker_slots = threading.BoundedSemaphore(4)
		self._online_workers_lock = threading.Lock()
		self._online_workers: set[threading.Thread] = set()
		self._account_refresh_fence = AccountRefreshFence()
		self._challenge_streams_lock = threading.Lock()
		self._active_game_guard = WindowsCredentialStore("ChessBeacon/Lichess/ActiveGame")
		stored_game_ids = self._active_game_guard.load()
		self._guarded_game_ids = set(stored_game_ids.split(",")) if stored_game_ids else set()
		self._active_game_guard_saved = bool(self._guarded_game_ids)
		for game_id in sorted(self._guarded_game_ids):
			self.controller.register_active_competitive_game(game_id)
		active_game_id = min(self._guarded_game_ids, default=None)
		if active_game_id:
			self.controller.begin_online_game(active_game_id)
		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.HORIZONTAL)
		board_container = wx.Panel(panel)
		board_layout = wx.BoxSizer(wx.VERTICAL)
		instructions = wx.StaticText(
			board_container,
			label=(
				"Arrows: move square. Space or Enter: select/move. O: square and piece. M: legal moves. F: flip. "
				"Shift+A/D: previous/next PGN move. I: commands. Ctrl+O: open PGN. "
				"Use Engine analysis controls for local analysis and PV navigation. Escape: close."
			),
		)
		instructions.Wrap(720)
		board_layout.Add(instructions, 0, wx.ALL | wx.EXPAND, 8)
		board_layout.Add(wx.StaticText(board_container, label="Current position"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
		self.position = wx.TextCtrl(board_container, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2)
		self.position.SetName("Chessboard position and selected square")
		board_layout.Add(self.position, 0, wx.ALL | wx.EXPAND, 8)
		board_layout.Add(wx.StaticText(board_container, label="Board squares"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
		self.board_panel = wx.Panel(board_container)
		self.board_panel.SetName("Chessboard squares")
		self.board_grid = wx.GridSizer(rows=8, cols=8, vgap=1, hgap=1)
		self.square_buttons: dict[str, wx.Button] = {}
		self._square_accessibility: dict[str, _SquareAccessible] = {}
		for coordinate in self.controller.ordered_squares():
			button = wx.Button(self.board_panel, label=coordinate.upper(), style=wx.BU_EXACTFIT)
			accessible_name = self._square_accessible_name(coordinate)
			if hasattr(button, "SetAccessibleName"):
				button.SetAccessibleName(accessible_name)
			else:
				accessible = _SquareAccessible(button, accessible_name)
				button.SetAccessible(accessible)
				self._square_accessibility[coordinate] = accessible
			button.SetMinSize((64, 38))
			button.Bind(wx.EVT_BUTTON, lambda _event, square=coordinate: self._on_square_button(square))
			self.square_buttons[coordinate] = button
			self.board_grid.Add(button, 1, wx.EXPAND)
		self.board_panel.SetSizer(self.board_grid)
		board_layout.Add(self.board_panel, 1, wx.ALL | wx.EXPAND, 8)
		board_layout.Add(wx.StaticText(board_container, label="Command input"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
		self.command_input = wx.TextCtrl(board_container, style=wx.TE_PROCESS_ENTER)
		self.command_input.SetName("Command input")
		self.command_input.SetHint("For example: b e4, p N, or s 1")
		self.command_input.Bind(wx.EVT_TEXT_ENTER, self._on_command_enter)
		board_layout.Add(self.command_input, 0, wx.ALL | wx.EXPAND, 8)
		board_container.SetSizer(board_layout)
		self.engine_panel = wx.ScrolledWindow(panel, style=wx.VSCROLL)
		self.engine_panel.SetScrollRate(0, 12)
		engine_layout = wx.BoxSizer(wx.VERTICAL)
		self._build_engine_controls(self.engine_panel, engine_layout)
		self._build_online_controls(self.engine_panel, engine_layout)
		self.engine_panel.SetSizer(engine_layout)
		self.engine_panel.FitInside()
		layout.Add(board_container, 3, wx.ALL | wx.EXPAND, 8)
		layout.Add(self.engine_panel, 2, wx.ALL | wx.EXPAND, 8)
		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizer(outer)
		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)
		self.Bind(wx.EVT_TIMER, self._poll_online, self._online_timer)
		self.view = BoardViewDriver(
			self._focused_button_coordinate,
			self._focus_square_button,
			self._set_square_accessible_name,
			self.position.SetValue,
			self._reorder_square_buttons,
		)
		self._render_all()
		self.focus_selected_square()
		self._online_timer.Start(250)
		if active_game_id:
			self.online_status.SetLabel("A prior online game may still be active. Connect to Lichess to restore its state.")

	def _square_accessible_name(self, coordinate: str) -> str:
		return square_accessible_name(
			self._display_board,
			coordinate,
			is_move_origin=(
				self._variation_navigator is None and coordinate == self.controller.move_origin
			),
		)

	@property
	def _display_board(self):
		if self._variation_navigator is not None:
			return type(self.controller.board)(self._variation_navigator.board)
		return self.controller.board

	@property
	def _display_square(self) -> str:
		return self._variation_square if self._variation_navigator is not None else self.controller.focused_square

	def _focused_button_coordinate(self) -> str | None:
		focused = wx.Window.FindFocus()
		return next((square for square, button in self.square_buttons.items() if button is focused), None)

	def _focus_square_button(self, coordinate: str) -> None:
		self.square_buttons[coordinate].SetFocus()

	def _set_square_accessible_name(self, coordinate: str, name: str) -> None:
		button = self.square_buttons[coordinate]
		if hasattr(button, "SetAccessibleName"):
			button.SetAccessibleName(name)
		elif coordinate in self._square_accessibility:
			self._square_accessibility[coordinate].name = name

	def _reorder_square_buttons(self, coordinates) -> None:
		self.board_grid.Clear(False)
		for coordinate in coordinates:
			self.board_grid.Add(self.square_buttons[coordinate], 1, wx.EXPAND)
		for previous, current in pairwise(coordinates):
			self.square_buttons[current].MoveAfterInTabOrder(self.square_buttons[previous])
		self.board_grid.Layout()

	def focus_selected_square(self) -> None:
		self.view.focus_square(self._display_square)

	def _on_square_button(self, coordinate: str) -> None:
		if self._variation_navigator is not None:
			self._variation_square = coordinate
			self._announce(format_square(self._display_board, coordinate), force=True)
			return
		self.controller.select_square(coordinate)
		self._reset_ray_cycle()
		self._activate_square()

	def _on_key(self, event: wx.KeyEvent) -> None:
		if self.FindFocus() is self.command_input:
			if event.GetKeyCode() == wx.WXK_ESCAPE:
				self.command_input.SetValue("")
				self.focus_selected_square()
			else:
				event.Skip()
			return
		if isinstance(self.FindFocus(), wx.TextCtrl):
			event.Skip()
			return
		if event.GetKeyCode() == wx.WXK_ESCAPE and self.FindFocus() not in self.square_buttons.values():
			self.Close()
			return
		gesture = self._gesture_from_event(event)
		board_focused = self.FindFocus() in self.square_buttons.values()
		action = map_board_gesture(gesture, board_focused=board_focused, command_focused=False)
		if action is None:
			event.Skip()
			return
		try:
			if action.name == "escape":
				self.Close()
			elif action.name == "move_focus" and action.argument == "up":
				self._move_square(0, 1)
			elif action.name == "move_focus" and action.argument == "down":
				self._move_square(0, -1)
			elif action.name == "move_focus" and action.argument == "left":
				self._move_square(-1, 0)
			elif action.name == "move_focus" and action.argument == "right":
				self._move_square(1, 0)
			elif action.name == "activate":
				self._activate_square()
			elif action.name == "open_pgn":
				self._open_pgn()
			elif action.name == "announce_fen":
				self._announce_fen()
			elif action.name == "command_input":
				self.command_input.SetFocus()
				self.command_input.SetSelection(-1, -1)
			elif action.name == "announce_square":
				self._announce_square()
			elif action.name == "announce_capture":
				self._announce_capture()
			elif action.name == "announce_last_move":
				self._announce_last_move()
			elif action.name in ("announce_legal_moves", "announce_legal_captures"):
				self._announce_legal_moves(captures_only=action.name == "announce_legal_captures")
			elif action.name == "flip":
				self._flip_board()
			elif action.name == "previous_move":
				self._navigate_pgn(forward=False)
			elif action.name == "next_move":
				self._navigate_pgn(forward=True)
			elif action.name == "previous_pgn":
				self._navigate_pgn(forward=False)
			elif action.name == "next_pgn":
				self._navigate_pgn(forward=True)
			elif action.name in {
				"announce_clock", "analysis_eval", "analysis_best", "analysis_play_best",
				"analysis_prev_line", "analysis_next_line",
			}:
				self._execute_semantic_action(action.name, action.argument)
			elif action.name in ("navigate_rank", "navigate_file"):
				self._navigate_rank_or_file(action.argument, action.name == "navigate_file")
			elif action.name in ("diagonal_ray", "reverse_diagonal_ray", "rank_file_ray", "reverse_ray"):
				self._announce_ray(diagonal=action.name in ("diagonal_ray", "reverse_diagonal_ray"), reverse=action.name in ("reverse_diagonal_ray", "reverse_ray"))
			elif action.name in ("cycle_piece", "cycle_piece_reverse"):
				self._cycle_piece(action.argument, reverse=action.name == "cycle_piece_reverse")
			elif action.name == "focus_square" and action.argument:
				if self._variation_navigator is not None:
					self._variation_square = action.argument
				else:
					self.controller.select_square(action.argument)
				self.focus_selected_square()
			else:
				event.Skip()
		except Exception:
			log.exception("Chess dialog command failed")
			self._announce("The chess command could not be completed.", force=True)

	@staticmethod
	def _gesture_from_event(event: wx.KeyEvent) -> KeyGesture:
		key_code = event.GetKeyCode()
		special = {
			wx.WXK_UP: "UP",
			wx.WXK_DOWN: "DOWN",
			wx.WXK_LEFT: "LEFT",
			wx.WXK_RIGHT: "RIGHT",
			wx.WXK_SPACE: "SPACE",
			wx.WXK_RETURN: "ENTER",
			wx.WXK_NUMPAD_ENTER: "ENTER",
			wx.WXK_ESCAPE: "ESCAPE",
			wx.WXK_PAGEUP: "PAGEUP",
			wx.WXK_PAGEDOWN: "PAGEDOWN",
		}
		key = special.get(key_code, chr(key_code).upper() if 0 <= key_code < 128 else "")
		return KeyGesture(key, event.ShiftDown(), event.ControlDown(), event.AltDown())

	def _move_square(self, file_delta: int, rank_delta: int) -> None:
		previous = self._display_square
		if self._variation_navigator is not None:
			self._variation_square = move_variation_selection(
				self._variation_square,
				file_delta,
				rank_delta,
				white_at_bottom=self.controller.white_at_bottom,
			)
		else:
			self.controller.move_selection(file_delta, rank_delta)
		self._reset_ray_cycle()
		if self._display_square != previous:
			self.focus_selected_square()

	def _activate_square(self) -> None:
		if self.controller.mode is AppMode.ONLINE_GAME and not self.controller.is_live_online_position:
			self._announce("Historical online positions are read only. Return to the live position to move.", force=True)
			return
		if self._variation_navigator is not None:
			self._announce("Engine variations are read only.", force=True)
			return
		if self.controller.mode is AppMode.PGN_REVIEW:
			self._announce("PGN review is read only.", force=True)
			return
		coordinate = self.controller.focused_square
		piece = self.controller.board.describe_square(coordinate).piece
		if self.controller.move_origin is None:
			try:
				self.controller.select_move_origin(coordinate)
			except ValueError:
				self._announce(f"No legal moves from {coordinate}.", force=True)
				return
			self.view.update_squares({coordinate: self._square_accessible_name(coordinate)})
			self._announce(f"Selected {piece} on {coordinate}. Choose a destination.", force=True)
			return
		if coordinate == self.controller.move_origin:
			self.controller.cancel_move_selection()
			self.view.update_squares({coordinate: self._square_accessible_name(coordinate)})
			self._announce("Move selection cancelled.", force=True)
			return
		if piece and self.controller.legal_moves(coordinate):
			previous_origin = self.controller.move_origin
			self.controller.select_move_origin(coordinate)
			self.view.update_squares({square: self._square_accessible_name(square) for square in {coordinate, previous_origin}})
			self._announce(f"Selected {piece} on {coordinate}. Choose a destination.", force=True)
			return
		origin = self.controller.move_origin
		promotion = None
		candidates = [
			move for move in self.controller.legal_moves(origin)
			if move.to_square == coordinate and len(move.uci) == 5
		]
		if candidates:
			choices = [("Queen", "q"), ("Rook", "r"), ("Bishop", "b"), ("Knight", "n")]
			dialog = wx.SingleChoiceDialog(self, "Promote pawn to:", "Pawn promotion", [label for label, _ in choices])
			try:
				if dialog.ShowModal() != wx.ID_OK:
					return
				promotion = choices[dialog.GetSelection()][1]
			finally:
				dialog.Destroy()
		if self.controller.mode is AppMode.ONLINE_GAME:
			uci = origin + coordinate + (promotion or "")
			self.controller.cancel_move_selection()
			self.view.update_squares({origin: self._square_accessible_name(origin)})
			self._submit_online_move(uci)
			return
		try:
			move = self.controller.play_selected_destination(coordinate, promotion=promotion)
		except ValueError:
			self._announce(f"Illegal move from {origin} to {coordinate}. Choose a legal destination or cancel selection.", force=True)
			return
		self._reset_ray_cycle()
		self._render_move(move)
		self._announce_move(move)

	def _render_all(self) -> None:
		if self._variation_navigator is not None:
			try:
				self._variation_navigator.assert_current(self.controller.position_id)
			except StaleVariationError:
				self._variation_navigator = None
		board = self._display_board
		self.view.update_squares({square: self._square_accessible_name(square) for square in self.square_buttons})
		self.view.update_summary(summary_announcement(board))

	def _render_move(self, move) -> None:
		self.view.update_squares({square: self._square_accessible_name(square) for square in move.changed_squares})
		self.view.update_summary(summary_announcement(self._display_board))

	def _announce(self, text: str, *, force: bool = False) -> None:
		if not text or (text == self._last_announcement and not force):
			return
		self._last_announcement = text
		ui.message(text)

	def _announce_square(self) -> None:
		self._announce(format_square(self._display_board, self._display_square), force=True)

	def _announce_fen(self) -> None:
		self._announce(self._display_board.fen, force=True)

	def _announce_capture(self) -> None:
		move = self._display_board.last_move
		self._announce(f"Captured {move.captured_piece}." if move and move.captured_piece else "No piece was captured on the last move.", force=True)

	def _announce_last_move(self) -> None:
		move = self._display_board.last_move
		self._announce(format_move_announcement(move, self._display_board) if move else "No moves have been made.", force=True)

	def _announce_move(self, move) -> None:
		self._announce(format_move_announcement(move, self.controller.board), force=True)

	def _announce_legal_moves(self, *, captures_only: bool = False) -> None:
		if self._variation_navigator is not None:
			moves = legal_variation_moves(
				self._variation_navigator.board,
				self._display_square,
				captures_only=captures_only,
			)
			move_names = moves
		else:
			moves = self.controller.legal_moves()
			if captures_only:
				moves = [move for move in moves if move.capture]
			move_names = tuple(move.san for move in moves)
		if not moves:
			message = "No legal captures." if captures_only else f"No legal moves from {self._display_square}."
		else:
			label = "Legal captures" if captures_only else "Legal moves"
			message = f"{label} from {self._display_square}: " + ", ".join(move_names)
		self._announce(message, force=True)

	def _flip_board(self) -> None:
		white_at_bottom = self.controller.toggle_orientation()
		self.view.reorder_squares(self.controller.ordered_squares())
		self._announce("Board flipped. White at bottom." if white_at_bottom else "Board flipped. Black at bottom.", force=True)

	def _cycle_piece(self, piece_symbol: str, *, reverse: bool) -> None:
		if self._variation_navigator is not None:
			square = cycle_variation_piece(
				self._variation_navigator.board,
				self._variation_square,
				piece_symbol,
				reverse=reverse,
				white_at_bottom=self.controller.white_at_bottom,
			)
			if square is not None:
				self._variation_square = square
		else:
			square = self.controller.cycle_piece(piece_symbol, reverse=reverse)
		if square is None:
			self._announce(f"No {piece_symbol} pieces on the board.", force=True)
			return
		self.focus_selected_square()

	def _navigate_rank_or_file(self, value: str, shift: bool) -> None:
		value = chr(ord("a") + int(value) - 1) if shift else value
		current_square = self._display_square
		if shift:
			coordinate = f"{value}{current_square[1]}"
		else:
			coordinate = f"{current_square[0]}{int(value)}"
		if self._variation_navigator is not None:
			self._variation_square = coordinate
		else:
			self.controller.select_square(coordinate)
		self._reset_ray_cycle()
		self.focus_selected_square()

	def _announce_ray(self, *, diagonal: bool, reverse: bool) -> None:
		if self._ray_square != self._display_square:
			self._reset_ray_cycle()
		self._ray_square = self._display_square
		if self._variation_navigator is not None:
			rays = scan_variation_ray(
				self._variation_square,
				diagonal=diagonal,
				reverse=reverse,
				white_at_bottom=self.controller.white_at_bottom,
			)
		else:
			rays = self.controller.scan_ray(diagonal=diagonal, reverse=reverse)
		index = self._ray_indexes[diagonal]
		self._ray_indexes[diagonal] = (index + 1) % len(rays)
		ray = rays[index]
		kind = "diagonal" if diagonal else "rank/file"
		if not ray:
			self._announce(f"No squares along this {kind} ray.", force=True)
			return
		items = [
			f"{square}, {self._display_board.describe_square(square).piece or 'empty'}"
			for square in ray
		]
		self._announce(f"{kind.capitalize()} ray: " + "; ".join(items), force=True)

	def _reset_ray_cycle(self) -> None:
		self._ray_indexes = {True: 0, False: 0}
		self._ray_square = self._display_square

	def _on_command_enter(self, _event: wx.CommandEvent) -> None:
		command_text = self.command_input.GetValue()
		try:
			command = parse_board_command(command_text)
			self._execute_command(command)
		except ValueError as error:
			self._announce(str(error), force=True)
		finally:
			self.command_input.SetValue("")
			self.focus_selected_square()

	def _execute_command(self, command: BoardCommand) -> None:
		if command.name in {
			"previous_move", "next_move", "analysis_eval", "analysis_best",
			"analysis_prev_line", "analysis_next_line", "announce_clock", "announce_last_move",
			"announce_opponent",
		}:
			self._execute_semantic_action(command.name, command.argument)
			return
		if command.name == "move":
			if self._variation_navigator is not None:
				self._announce("Engine variations are read only.", force=True)
				return
			if self.controller.mode is AppMode.ONLINE_GAME:
				try:
					move = self.controller.board.board.parse_san(command.argument)
				except ValueError:
					try:
						move = self.controller.board.board.parse_uci(command.argument.lower())
					except ValueError as error:
						raise ValueError("Enter a legal SAN or UCI move for the current server position") from error
				self._submit_online_move(move.uci())
				return
			move = self.controller.play_notation(command.argument)
			self._reset_ray_cycle()
			self._render_move(move)
			self._announce_move(move)
		elif command.name == "board":
			if command.argument is not None:
				if self._variation_navigator is not None:
					self._variation_square = command.argument
				else:
					self.controller.select_square(command.argument)
			self._reset_ray_cycle()
			self.focus_selected_square()
		elif command.name == "pieces":
			self._announce_pieces(command.argument)
		elif command.name == "scan":
			self._announce_rank_or_file(command.argument)
		elif command.name == "help":
			self._announce(
				"Commands: SAN or UCI moves, b <square>, p <piece>, s <rank or file>, "
				"c/clock, l/last, o, eval, best, prev, next, prev line, next line, or help.", force=True
			)

	def _execute_semantic_action(self, name: str, argument: str | None = None) -> None:
		if name == "previous_move":
			self._navigate_pgn(forward=False)
		elif name == "next_move":
			self._navigate_pgn(forward=True)
		elif name == "announce_clock":
			self._read_online_clock()
		elif name == "announce_last_move":
			self._announce_last_move()
		elif name == "announce_opponent":
			self._announce_opponent()
		elif name == "analysis_eval":
			self._announce_current_evaluation()
		elif name == "analysis_best":
			self._announce_best_move()
		elif name == "analysis_play_best":
			self._play_best_move()
		elif name == "analysis_prev_line":
			self._cycle_analysis_line(forward=False)
		elif name == "analysis_next_line":
			self._cycle_analysis_line(forward=True)

	def _announce_opponent(self) -> None:
		snapshot = self._game_session.snapshot if self._game_session is not None else None
		if snapshot is None:
			self._announce("Opponent information is unavailable outside an online game.", force=True)
			return
		self._announce(f"Opponent: {snapshot.opponent}. Rating is unavailable.", force=True)

	def _announce_pieces(self, prefix: str) -> None:
		color = "white" if prefix.isupper() else "black"
		all_pieces = prefix.lower() == "a"
		piece_symbol = None if all_pieces else prefix.lower()
		board = self._display_board
		squares = []
		for coordinate in board.ordered_squares(self.controller.white_at_bottom):
			piece = board.board.piece_at(chess.parse_square(coordinate))
			if piece is None or piece.color != (color == "white"):
				continue
			if piece_symbol and piece.symbol().lower() != piece_symbol:
				continue
			squares.append(coordinate)
		label = "all pieces" if all_pieces else f"{prefix} pieces"
		self._announce(f"{color.capitalize()} {label}: " + (", ".join(squares) if squares else "none"), force=True)

	def _announce_rank_or_file(self, value: str) -> None:
		board = self._display_board
		value = value.lower()
		if value.isdigit():
			squares = [s for s in board.ordered_squares(self.controller.white_at_bottom) if s[1] == value]
			label = f"Rank {value}"
		else:
			squares = [s for s in board.ordered_squares(self.controller.white_at_bottom) if s[0] == value]
			label = f"File {value}"
		items = [
			f"{square}, {board.describe_square(square).piece or 'empty'}"
			for square in squares
		]
		self._announce(f"{label}: " + "; ".join(items), force=True)

	def _open_pgn(self) -> None:
		dialog = wx.FileDialog(
			self,
			message="Open a PGN game",
			wildcard="Portable Game Notation (*.pgn)|*.pgn|All files (*.*)|*.*",
			style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
		)
		announcement: str | None = None
		load_failed = False
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			with open(dialog.GetPath(), encoding="utf-8-sig") as pgn_file:
				self.controller.load_pgn(pgn_file.read())
			self._render_all()
			announcement = "PGN loaded. Use Shift+D for the next move."
		except (OSError, UnicodeError, ValueError):
			log.warning("Unable to load PGN file")
			announcement = "Unable to load that PGN file."
			load_failed = True
		finally:
			dialog.Destroy()
		if announcement:
			if load_failed:
				wx.MessageBox(announcement, "ChessBeacon", wx.OK | wx.ICON_WARNING, self)
			else:
				self._announce(announcement, force=True)
		self.focus_selected_square()

	def _navigate_pgn(self, *, forward: bool) -> None:
		if self._variation_navigator is not None:
			self._announce("Leave engine variation mode before navigating the game.", force=True)
			return
		move = self.controller.next_move() if forward else self.controller.previous_move()
		if move is None:
			if self.controller.has_online_history:
				self._announce(
					"At the end of online game history." if forward else "At the start of online game history.",
					force=True,
				)
				return
			self._announce(format_pgn_boundary(forward=forward, has_pgn=self.controller.mode is AppMode.PGN_REVIEW), force=True)
			return
		self._reset_ray_cycle()
		self._render_move(move)
		self.focus_selected_square()
		if forward:
			self._announce_move(move)
		else:
			self._announce(format_move_announcement(move, self.controller.board, action="undone"), force=True)

	def _build_engine_controls(self, parent: wx.Window, layout: wx.BoxSizer) -> None:
		section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Engine analysis")
		box = section.GetStaticBox()
		settings = config.conf[_ENGINE_CONFIG_SECTION]
		path_row = wx.BoxSizer(wx.HORIZONTAL)
		path_row.Add(wx.StaticText(box, label="UCI executable"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		self.engine_path = wx.TextCtrl(box, value=settings["path"])
		self.engine_path.SetName("UCI engine executable path")
		path_row.Add(self.engine_path, 1, wx.RIGHT, 6)
		self.engine_browse = wx.Button(box, label="Browse…")
		self.engine_browse.SetName("Browse for UCI engine executable")
		self.engine_browse.Bind(wx.EVT_BUTTON, self._browse_engine)
		path_row.Add(self.engine_browse, 0)
		section.Add(path_row, 0, wx.ALL | wx.EXPAND, 5)
		self.engine_threads = self._add_spin(box, "Engine threads", settings["threads"], 1, 128)
		self.engine_hash = self._add_spin(box, "Engine hash memory in MB", settings["hashMb"], 1, 65536)
		self.engine_multipv = self._add_spin(box, "Number of candidate moves", settings["multipv"], 1, 128)
		self.engine_time = self._add_spin(box, "Analysis time in seconds", int(settings["timeLimit"]), 1, 600)
		self.engine_depth = self._add_spin(box, "Analysis depth; zero uses time only", settings["depthLimit"], 0, 256)
		self.engine_pv_length = self._add_spin(box, "Principal variation move limit", settings["pvLength"], 1, 256)
		settings_row = wx.FlexGridSizer(rows=3, cols=5, vgap=3, hgap=8)
		for label, control in (
			("Threads", self.engine_threads),
			("Hash MB", self.engine_hash),
			("Candidate lines", self.engine_multipv),
			("Time seconds", self.engine_time),
			("Depth, 0 = time", self.engine_depth),
			("PV moves", self.engine_pv_length),
		):
			settings_row.Add(wx.StaticText(box, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
			settings_row.Add(control, 0)
		self.engine_verbosity = wx.Choice(box, choices=["Minimal", "Standard", "Detailed"])
		self.engine_verbosity.SetName("Analysis speech verbosity")
		self.engine_verbosity.SetSelection({"minimal": 0, "standard": 1, "detailed": 2}.get(settings["verbosity"], 1))
		settings_row.Add(wx.StaticText(box, label="Speech verbosity"), 0, wx.ALIGN_CENTER_VERTICAL)
		settings_row.Add(self.engine_verbosity, 0)
		section.Add(settings_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Analyze current position", "Start engine analysis", self._start_engine_analysis),
			("Stop analysis", "Stop engine analysis", self._stop_engine_analysis),
			("Read status", "Read engine analysis status", self._read_engine_status),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, handler)
			buttons.Add(button, 0, wx.RIGHT, 6)
		section.Add(buttons, 0, wx.ALL, 5)
		self.engine_status = wx.StaticText(box, label="Engine not configured")
		self.engine_status.SetName("Engine analysis status")
		section.Add(self.engine_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 5)
		self.engine_results = wx.ListBox(box, name="Engine candidate moves")
		self.engine_results.SetName("Engine candidate moves")
		self.engine_results.Bind(wx.EVT_LISTBOX, self._select_engine_variation)
		section.Add(self.engine_results, 0, wx.ALL | wx.EXPAND, 5)
		variation_row = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Previous PV move", "Previous principal variation move", self._step_variation_backward),
			("Next PV move", "Next principal variation move", self._step_variation_forward),
			("Return to game position", "Return from temporary variation board", self._leave_variation),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=handler: action())
			variation_row.Add(button, 0, wx.RIGHT, 6)
		section.Add(variation_row, 0, wx.ALL, 5)
		layout.Add(section, 0, wx.ALL | wx.EXPAND, 8)

	def _build_online_controls(self, parent: wx.Window, layout: wx.BoxSizer) -> None:
		section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Lichess online play")
		box = section.GetStaticBox()
		self.online_status = wx.StaticText(box, label="Not connected")
		self.online_status.SetName("Lichess account and game connection status")
		section.Add(self.online_status, 0, wx.ALL | wx.EXPAND, 5)
		connection_buttons = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Connect account", "Connect ChessBeacon to Lichess", self._connect_lichess),
			("Disconnect and log out", "Disconnect and revoke Lichess access", self._disconnect_lichess),
			("Refresh games", "Refresh pending challenges and ongoing games", self._refresh_lichess_lists),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=handler: action())
			connection_buttons.Add(button, 0, wx.RIGHT, 5)
		section.Add(connection_buttons, 0, wx.ALL, 5)

		section.Add(wx.StaticText(box, label="Challenge a Lichess username"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
		self.challenge_username = wx.TextCtrl(box)
		self.challenge_username.SetName("Username to challenge")
		self.challenge_username.SetHint("Lichess username")
		section.Add(self.challenge_username, 0, wx.ALL | wx.EXPAND, 5)
		challenge_settings = wx.BoxSizer(wx.HORIZONTAL)
		self.challenge_minutes = wx.SpinCtrl(box, min=1, max=180, initial=5)
		self.challenge_minutes.SetName("Challenge initial clock in minutes")
		self.challenge_increment = wx.SpinCtrl(box, min=0, max=60, initial=0)
		self.challenge_increment.SetName("Challenge clock increment in seconds")
		self.challenge_rated = wx.CheckBox(box, label="Rated")
		self.challenge_rated.SetName("Rated challenge")
		self.challenge_color = wx.Choice(box, choices=["Random color", "White", "Black"])
		self.challenge_color.SetName("Challenge color")
		self.challenge_color.SetSelection(0)
		for label, control in (
			("Minutes", self.challenge_minutes),
			("Increment", self.challenge_increment),
			("Color", self.challenge_color),
		):
			challenge_settings.Add(wx.StaticText(box, label=label), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
			challenge_settings.Add(control, 0, wx.RIGHT, 8)
		challenge_settings.Add(self.challenge_rated, 0, wx.ALIGN_CENTER_VERTICAL)
		section.Add(challenge_settings, 0, wx.ALL | wx.EXPAND, 5)
		create_challenge = wx.Button(box, label="Send challenge")
		create_challenge.SetName("Send Lichess challenge")
		create_challenge.Bind(wx.EVT_BUTTON, lambda _event: self._create_challenge())
		section.Add(create_challenge, 0, wx.ALL, 5)

		section.Add(wx.StaticText(box, label="Pending challenges"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
		self.challenge_list = wx.ListBox(box, name="Pending Lichess challenges", size=(-1, 80))
		self.challenge_list.SetName("Pending Lichess challenges")
		section.Add(self.challenge_list, 0, wx.ALL | wx.EXPAND, 5)
		challenge_actions = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Accept", "Accept selected incoming challenge", self._accept_challenge),
			("Decline", "Decline selected incoming challenge", self._decline_challenge),
			("Cancel outgoing", "Cancel selected outgoing challenge", self._cancel_challenge),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=handler: action())
			challenge_actions.Add(button, 0, wx.RIGHT, 5)
		section.Add(challenge_actions, 0, wx.ALL, 5)

		section.Add(wx.StaticText(box, label="Your ongoing games"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
		self.ongoing_games = wx.ListBox(box, name="Ongoing Lichess games", size=(-1, 70))
		self.ongoing_games.SetName("Ongoing Lichess games")
		section.Add(self.ongoing_games, 0, wx.ALL | wx.EXPAND, 5)
		resume_game = wx.Button(box, label="Open selected game")
		resume_game.SetName("Open selected ongoing Lichess game")
		resume_game.Bind(wx.EVT_BUTTON, lambda _event: self._resume_selected_game())
		section.Add(resume_game, 0, wx.ALL, 5)
		self.online_clock = wx.StaticText(box, label="Clock: unavailable")
		self.online_clock.SetName("Online game clock")
		section.Add(self.online_clock, 0, wx.ALL, 5)
		action_row = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Read clock", "Read online game clocks", self._read_online_clock),
			("Offer draw", "Offer or accept an online draw", self._offer_draw),
			("Accept draw", "Accept opponent draw offer", self._accept_draw),
			("Decline draw", "Decline opponent draw offer", self._decline_draw),
			("Resign…", "Resign from online game with confirmation", self._resign_online_game),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=handler: action())
			action_row.Add(button, 0, wx.RIGHT, 5)
		section.Add(action_row, 0, wx.ALL, 5)
		section.Add(wx.StaticText(box, label="Import a completed game by ID"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
		self.history_game_id = wx.TextCtrl(box)
		self.history_game_id.SetName("Completed Lichess game ID")
		self.history_game_id.SetHint("Eight character game ID")
		section.Add(self.history_game_id, 0, wx.ALL | wx.EXPAND, 5)
		history_buttons = wx.BoxSizer(wx.HORIZONTAL)
		for label, name, handler in (
			("Open for review", "Import completed game into offline PGN review", self._import_history_game),
			("Save PGN…", "Save completed Lichess game as PGN", self._save_history_game),
		):
			button = wx.Button(box, label=label)
			button.SetName(name)
			button.Bind(wx.EVT_BUTTON, lambda _event, action=handler: action())
			history_buttons.Add(button, 0, wx.RIGHT, 5)
		section.Add(history_buttons, 0, wx.ALL, 5)
		layout.Add(section, 0, wx.ALL | wx.EXPAND, 8)

	def _connect_lichess(self) -> None:
		if self._online_closed:
			return
		if self._account_events is not None:
			self._refresh_lichess_lists()
			return
		if not self._online_connect_lock.acquire(blocking=False):
			self._announce("A Lichess connection is already in progress.", force=True)
			return
		self.online_status.SetLabel("Connecting to Lichess…")
		self._online_cancel = threading.Event()

		def connect() -> None:
			try:
				oauth = LichessOAuth("chessbeacon-nvda")
				try:
					try:
						account = oauth.current_account()
					except OAuthError:
						account = oauth.authorize(cancel_event=self._online_cancel)
					if self._online_cancel.is_set():
						oauth.logout()
						return
					api = oauth.authenticated_client()
				except (LichessAPIError, OAuthError, OSError, ValueError) as error:
					wx.CallAfter(self._online_connection_failed, str(error))
					return
				wx.CallAfter(self._online_connected, oauth, account, api)
			finally:
				self._online_connect_lock.release()

		if not self._start_online_worker(connect, "ChessBeaconLichessConnect"):
			self._online_connect_lock.release()

	def _online_connected(
		self,
		oauth: LichessOAuth,
		account: LichessAccount,
		api: AuthenticatedLichessClient,
	) -> None:
		if self._online_closed:
			threading.Thread(target=oauth.logout, name="ChessBeaconLichessLateLogout", daemon=True).start()
			return
		self._online_oauth = oauth
		self._online_account = account
		self._online_api = api
		self._challenges = LichessChallenges(api)
		self._games = LichessGames(api)
		self._history = LichessGameHistory(api, self.controller)
		self._account_events = AccountEventService(api, on_publish=self._note_account_activity)
		self._account_events.start()
		self.online_status.SetLabel(f"Connected as {account.username}")
		self._announce(f"Connected to Lichess as {account.username}.", force=True)
		self._refresh_lichess_lists()

	def _online_connection_failed(self, message: str) -> None:
		if self._online_closed:
			return
		self.online_status.SetLabel("Lichess connection failed")
		self._announce(f"Could not connect to Lichess. {message}", force=True)

	def _refresh_lichess_lists(self) -> None:
		challenges, games = self._challenges, self._games
		if challenges is None or games is None:
			self._announce("Connect to Lichess before refreshing challenges and games.", force=True)
			return

		refresh_token = self._account_refresh_fence.begin()

		def refresh() -> None:
			try:
				challenge_lists = challenges.list_challenges()
				ongoing_games = games.list_ongoing(limit=50)
			except (LichessAPIError, ValueError) as error:
				wx.CallAfter(self._online_list_refresh_failed, str(error))
				return
			wx.CallAfter(self._online_lists_refreshed, refresh_token, challenge_lists, ongoing_games)

		self._start_online_worker(refresh, "ChessBeaconLichessRefresh")

	def _note_account_activity(self, event: AccountEvent) -> None:
		if event.kind in {AccountEventKind.GAME_START, AccountEventKind.GAME_FINISH}:
			self._account_refresh_fence.note_activity()

	def _online_list_refresh_failed(self, message: str) -> None:
		if not self._online_closed:
			self._announce(f"Could not refresh Lichess games. {message}", force=True)

	def _online_lists_refreshed(
		self,
		refresh_token,
		challenge_lists: ChallengeLists,
		games: tuple[OngoingGame, ...],
	) -> None:
		if self._online_closed or not self._account_refresh_fence.accepts(refresh_token):
			return
		self.challenge_list.Clear()
		self._challenge_ids = []
		self._outgoing_challenge_ids = {challenge.id for challenge in challenge_lists.outgoing}
		for label, items in (("Incoming", challenge_lists.incoming), ("Outgoing", challenge_lists.outgoing)):
			for challenge in items:
				self.challenge_list.Append(f"{label}: {challenge.opponent}, {challenge.status}, {'rated' if challenge.rated else 'casual'}")
				self._challenge_ids.append(challenge.id)
		self.ongoing_games.Clear()
		self._ongoing_games = list(games)
		for game in games:
			variant = "standard" if game.variant == "standard" else game.variant
			self.ongoing_games.Append(
				f"{game.opponent}, {game.color}, {variant}, {'your turn' if game.is_my_turn else 'opponent turn'}"
			)
		removed_ids = self.controller.reconcile_active_competitive_games(game.game_id for game in games)
		if self._current_game_id in removed_ids:
			if self._game_stream is not None:
				service, self._game_stream = self._game_stream, None
				threading.Thread(target=service.close, name="ChessBeaconReconciledGameClose", daemon=True).start()
			self._game_session = None
			self._current_game_id = None
		self._guarded_game_ids = set(self.controller.active_competitive_game_ids)
		self._persist_active_game_marker()
		if games and self._current_game_id is None:
			game = next((item for item in games if item.variant == "standard"), games[0])
			if game.variant != "standard":
				self._announce(
					f"An ongoing {game.variant} game is not supported. Engine analysis stays disabled while it is active.",
					force=True,
				)
			self._start_online_game(game.game_id, announce="Reconnecting to your ongoing Lichess game.")
		elif not games and self._guarded_game_ids:
			if self._game_stream is not None:
				service, self._game_stream = self._game_stream, None
				threading.Thread(target=service.close, name="ChessBeaconStaleGameClose", daemon=True).start()
			self._game_session = None
			self._current_game_id = None
			self.controller.reconcile_active_competitive_games(())
			self._guarded_game_ids.clear()
			self._clear_active_game_marker()
			self._announce("Lichess reports no active game. Offline engine analysis is available again.", force=True)
		self._announce(
			f"Found {len(challenge_lists.incoming)} incoming challenges, {len(challenge_lists.outgoing)} outgoing challenges, and {len(games)} ongoing games.",
			force=True,
		)

	def _create_challenge(self) -> None:
		challenges = self._challenges
		username = self.challenge_username.GetValue().strip()
		if challenges is None:
			self._announce("Connect to Lichess before creating a challenge.", force=True)
			return
		if not username:
			self._announce("Enter a Lichess username to challenge.", force=True)
			self.challenge_username.SetFocus()
			return
		color = ["random", "white", "black"][self.challenge_color.GetSelection()]
		rated = self.challenge_rated.GetValue()
		initial_seconds = self.challenge_minutes.GetValue() * 60
		increment_seconds = self.challenge_increment.GetValue()
		self._announce(f"Sending challenge to {username}.", force=True)

		def keep_alive() -> None:
			try:
				stream = challenges.create(
					username,
					rated=rated,
					initial_seconds=initial_seconds,
					increment_seconds=increment_seconds,
					color=color,
				)
			except (LichessAPIError, ValueError) as error:
				wx.CallAfter(self._announce_online_action, f"Could not create challenge. {error}")
				return
			if self._online_cancel.is_set() or self._online_closed:
				stream.close()
				return
			with self._challenge_streams_lock:
				self._challenge_streams.append(stream)
			wx.CallAfter(self._announce_online_action, f"Challenge sent to {username}; waiting for a response.")
			try:
				for _event in stream.iter_events(self._online_cancel):
					if self._online_cancel.is_set():
						return
			finally:
				stream.close()
				with self._challenge_streams_lock:
					if stream in self._challenge_streams:
						self._challenge_streams.remove(stream)

		self._start_online_worker(keep_alive, "ChessBeaconChallengeKeepAlive")

	def _submit_online_move(self, uci: str) -> None:
		if not self.controller.is_live_online_position:
			self._announce("Moves cannot be submitted from a historical online position.", force=True)
			return
		session = self._game_session
		if session is None:
			self._announce("There is no active online game.", force=True)
			return
		self._run_online_action(lambda: session.submit_move(uci), None)

	def _persist_active_game_marker(self) -> None:
		game_ids = set(self.controller.active_competitive_game_ids)
		self._guarded_game_ids = game_ids
		if not game_ids:
			self._clear_active_game_marker()
			return
		try:
			self._active_game_guard.save(",".join(sorted(game_ids)))
			self._active_game_guard_saved = True
		except OSError:
			self._active_game_guard_saved = False
			self._announce("Could not save the protected active-game list. Keep ChessBeacon open until it can be reconciled.", force=True)

	def _clear_active_game_marker(self) -> None:
		try:
			self._active_game_guard.clear()
			self._active_game_guard_saved = not self._guarded_game_ids
		except OSError:
			self._active_game_guard_saved = True
			self._announce("Could not clear the protected game marker; Lichess status will be checked again.", force=True)

	def _selected_challenge_id(self) -> str | None:
		selection = self.challenge_list.GetSelection()
		if selection == wx.NOT_FOUND or not 0 <= selection < len(self._challenge_ids):
			self._announce("Select a challenge first.", force=True)
			return None
		return self._challenge_ids[selection]

	def _accept_challenge(self) -> None:
		challenge_id = self._selected_challenge_id()
		if challenge_id is None or self._challenges is None:
			return
		self._run_online_action(lambda: self._challenges.accept(challenge_id), "Challenge accepted.")

	def _decline_challenge(self) -> None:
		challenge_id = self._selected_challenge_id()
		if challenge_id is None or self._challenges is None:
			return
		self._run_online_action(lambda: self._challenges.decline(challenge_id), "Challenge declined.")

	def _cancel_challenge(self) -> None:
		selection = self.challenge_list.GetSelection()
		if selection == wx.NOT_FOUND or not 0 <= selection < len(self._challenge_ids):
			self._announce("Select an outgoing challenge first.", force=True)
			return
		challenge_id = self._challenge_ids[selection]
		if challenge_id not in self._outgoing_challenge_ids or self._challenges is None:
			self._announce("Select one of your outgoing challenges.", force=True)
			return
		self._run_online_action(lambda: self._challenges.cancel(challenge_id), "Challenge canceled.")

	def _resume_selected_game(self) -> None:
		selection = self.ongoing_games.GetSelection()
		if selection == wx.NOT_FOUND or not 0 <= selection < len(self._ongoing_games):
			self._announce("Select an ongoing game first.", force=True)
			return
		game = self._ongoing_games[selection]
		if game.variant != "standard":
			self._announce(
				f"This game uses the unsupported {game.variant} variant. Engine analysis stays disabled while it is active.",
				force=True,
			)
		self._start_online_game(game.game_id, announce=f"Reconnecting to your game with {game.opponent}.")

	def _history_id(self) -> str | None:
		game_id = self.history_game_id.GetValue().strip()
		if len(game_id) != 8 or not game_id.isalnum():
			self._announce("Enter the eight character ID of a completed Lichess game.", force=True)
			self.history_game_id.SetFocus()
			return None
		return game_id

	def _import_history_game(self) -> None:
		game_id = self._history_id()
		if game_id is None or self._history is None:
			return
		history = self._history
		self._announce("Importing completed game.", force=True)

		def fetch() -> None:
			try:
				pgn = history.fetch_game(game_id)
			except (LichessAPIError, OSError, ValueError) as error:
				wx.CallAfter(self._announce_online_action, f"Could not import game. {error}")
				return
			wx.CallAfter(self._load_history_pgn, pgn)

		self._start_online_worker(fetch, "ChessBeaconHistoryImport")

	def _load_history_pgn(self, pgn: str) -> None:
		if self._online_closed:
			return
		try:
			self.controller.load_pgn(pgn)
		except ValueError as error:
			self._announce(f"Could not open imported game. {error}", force=True)
			return
		self._render_all()
		self._announce("Completed game imported for offline review.", force=True)

	def _save_history_game(self) -> None:
		game_id = self._history_id()
		if game_id is None or self._history is None:
			return
		dialog = wx.FileDialog(
			self,
			message="Save Lichess game as PGN",
			defaultFile=f"{game_id}.pgn",
			wildcard="Portable Game Notation (*.pgn)|*.pgn",
			style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
		)
		try:
			if dialog.ShowModal() != wx.ID_OK:
				return
			path = dialog.GetPath()
		finally:
			dialog.Destroy()
		history = self._history
		self._run_online_action(lambda: history.save_game(game_id, path), "PGN saved.")

	def _start_online_game(self, game_id: str, *, announce: str | None = None) -> None:
		if self._online_api is None or self._online_account is None:
			return
		if self._current_game_id == game_id and self._game_stream is not None:
			return
		if self._current_game_id is not None and self._current_game_id != game_id:
			self._announce("Another online game session is still active.", force=True)
			return
		try:
			self.controller.begin_online_game(game_id)
		except ValueError as error:
			self._announce(str(error), force=True)
			return
		try:
			self._persist_active_game_marker()
		except OSError:
			self._active_game_guard_saved = False
		self._current_game_id = game_id
		self._last_online_snapshot = None
		self._game_session = OnlineGameSession(self._online_api, self._online_account.id, self.controller)
		self._game_stream = OnlineGameStreamService(self._online_api, self._game_session, game_id)
		self._game_stream.start()
		self.online_status.SetLabel(f"Connected to game {game_id}")
		if announce:
			self._announce(announce, force=True)

	def _poll_online(self, _event: wx.TimerEvent) -> None:
		if self._online_closed:
			return
		if self._account_events is not None:
			account_state = self._account_events.state
			if account_state is AccountConnectionState.RECONNECTING and self._last_account_connection is not account_state:
				self._announce("Lichess account stream disconnected. Reconnecting.", force=True)
			elif account_state is AccountConnectionState.CONNECTED and self._last_account_connection is AccountConnectionState.RECONNECTING:
				self._announce("Lichess account stream reconnected.", force=True)
			elif account_state is AccountConnectionState.FAILED and self._last_account_connection is not account_state:
				self._announce("Lichess account stream could not reconnect. Refresh challenges and games manually.", force=True)
			self._last_account_connection = account_state
		if self._game_session is not None:
			game_state = self._game_session.state
			if game_state is OnlineSessionState.RECONNECTING and self._last_game_connection is not game_state:
				self._announce("Game connection lost. Waiting to reconnect; the server position is preserved.", force=True)
			elif game_state is OnlineSessionState.PLAYING and self._last_game_connection is OnlineSessionState.RECONNECTING:
				self._announce("Game connection restored.", force=True)
			elif game_state is OnlineSessionState.ERROR and self._last_game_connection is not game_state:
				self._announce("Could not reconnect to the Lichess game stream. Refresh games to retry.", force=True)
			self._last_game_connection = game_state
			pending = self._game_session.pending_move
			if pending is not None:
				self._announce_pending_move(pending)
		for _ in range(16):
			event = self._account_events.get_event(timeout=0) if self._account_events is not None else None
			if event is None:
				break
			self._handle_account_event(event)
		if self._game_stream is None:
			return
		for _ in range(16):
			snapshot = self._game_stream.get_snapshot(timeout=0)
			if snapshot is None:
				break
			if not self.controller.apply_online_snapshot(snapshot):
				continue
			previous = self._last_online_snapshot
			self._last_online_snapshot = snapshot
			self._render_all()
			self.online_clock.SetLabel(self._format_online_clock())
			if previous is not None and snapshot.moves != previous.moves:
				self._announce_online_moves(previous, snapshot)
			if (
				previous is not None
				and snapshot.draw_offered_by is not None
				and snapshot.draw_offered_by != previous.draw_offered_by
				and snapshot.draw_offered_by != snapshot.player_color
			):
				self._announce("Your opponent offered a draw. Choose Accept draw or Decline draw.", force=True)
			if snapshot.status != "started":
				self.controller.finish_online_game(snapshot.game_id, snapshot.status)
				self._persist_active_game_marker()
				self._announce(f"Online game finished with status {snapshot.status}.", force=True)
				self.online_status.SetLabel(f"Game finished: {snapshot.status}")
				service, self._game_stream = self._game_stream, None
				threading.Thread(target=service.close, name="ChessBeaconGameClose", daemon=True).start()
				self._current_game_id = None
				break

	def _handle_account_event(self, event: AccountEvent) -> None:
		if event.kind is AccountEventKind.CHALLENGE:
			self._announce("You received a Lichess challenge.", force=True)
			self._refresh_lichess_lists()
		elif event.kind in {AccountEventKind.CHALLENGE_CANCELED, AccountEventKind.CHALLENGE_DECLINED}:
			self._announce("A Lichess challenge was canceled or declined.", force=True)
			self._refresh_lichess_lists()
		elif event.kind is AccountEventKind.GAME_START:
			self.controller.register_active_competitive_game(event.entity_id)
			self._persist_active_game_marker()
			game = event.payload.get("game", {})
			opponent = game.get("opponent", {}).get("username", "opponent") if isinstance(game, dict) else "opponent"
			self._start_online_game(event.entity_id, announce=f"Game started against {opponent}.")
			self._refresh_lichess_lists()
		elif event.kind is AccountEventKind.GAME_FINISH:
			self._announce("A Lichess game has finished; synchronizing its final position.", force=True)
			self._refresh_lichess_lists()

	def _announce_online_moves(self, previous: OnlineGameSnapshot, current: OnlineGameSnapshot) -> None:
		try:
			board = chess.Board(previous.fen)
			for uci in current.moves[len(previous.moves):]:
				move = chess.Move.from_uci(uci)
				actor = "white" if board.turn else "black"
				san = board.san(move)
				board.push(move)
				if actor != current.player_color:
					detail = " Checkmate." if board.is_checkmate() else " Check." if board.is_check() else ""
					self._announce(f"Opponent moved {san}.{detail}", force=True)
		except ValueError:
			self._announce("The server position changed. The board is synchronized.", force=True)

	def _format_online_clock(self) -> str:
		if self._game_session is None:
			return "Clock: unavailable"
		white, black = self._game_session.clock.remaining_white, self._game_session.clock.remaining_black
		if white is None or black is None:
			return "Clock: waiting for server"
		return f"White {self._format_seconds(white)}, Black {self._format_seconds(black)}"

	@staticmethod
	def _format_seconds(seconds: float) -> str:
		whole_seconds = max(0, int(seconds))
		return f"{whole_seconds // 60}:{whole_seconds % 60:02d}"

	def _read_online_clock(self) -> None:
		self._announce(self._format_online_clock(), force=True)

	def _offer_draw(self) -> None:
		if self._game_session is None:
			self._announce("There is no active online game.", force=True)
			return
		self._run_online_action(self._game_session.offer_draw, "Draw offer sent.")

	def _accept_draw(self) -> None:
		if self._game_session is None:
			self._announce("There is no active online game.", force=True)
			return
		self._run_online_action(self._game_session.accept_draw, "Draw accepted.")

	def _decline_draw(self) -> None:
		if self._game_session is None:
			self._announce("There is no active online game.", force=True)
			return
		self._run_online_action(self._game_session.decline_draw, "Draw offer declined.")

	def _resign_online_game(self) -> None:
		if self._game_session is None:
			self._announce("There is no active online game.", force=True)
			return
		dialog = wx.MessageDialog(self, "Resign this Lichess game?", "Confirm resignation", wx.YES_NO | wx.ICON_WARNING)
		try:
			if dialog.ShowModal() != wx.ID_YES:
				return
		finally:
			dialog.Destroy()
		self._run_online_action(lambda: self._game_session.resign(confirm=True), "Resignation sent to Lichess.")

	def _run_online_action(self, action: Callable[[], object], success_message: str | None) -> None:
		if not self._online_action_lock.acquire(blocking=False):
			self._announce("An online action is still in progress. Wait for it to finish.", force=True)
			return
		if self._online_closed:
			self._online_action_lock.release()
			return

		def run() -> None:
			try:
				result = action()
			except (LichessAPIError, OSError, PolicyError, ValueError) as error:
				pending = self._game_session.pending_move if self._game_session is not None else None
				if pending is not None and pending.state is MoveSubmissionState.REJECTED:
					wx.CallAfter(self._announce_pending_move, pending)
				else:
					wx.CallAfter(self._announce_online_action, f"Online action failed. {error}")
			else:
				if isinstance(result, PendingMove):
					wx.CallAfter(self._announce_pending_move, result)
				elif success_message is not None:
					wx.CallAfter(self._announce_online_action, success_message)
			finally:
				self._online_action_lock.release()

		if not self._start_online_worker(run, "ChessBeaconOnlineAction"):
			self._online_action_lock.release()

	def _announce_pending_move(self, pending: PendingMove) -> None:
		if self._online_closed or not pending.request_id:
			return
		previous = self._announced_move_states.get(pending.request_id)
		progress = {
			MoveSubmissionState.SUBMITTING: 0,
			MoveSubmissionState.PENDING_CONFIRMATION: 1,
			MoveSubmissionState.CONFIRMED: 2,
			MoveSubmissionState.REJECTED: 2,
		}
		if previous is not None and progress[previous] >= progress[pending.state]:
			return
		self._announced_move_states[pending.request_id] = pending.state
		if len(self._announced_move_states) > 128:
			self._announced_move_states.pop(next(iter(self._announced_move_states)))
		if pending.state is MoveSubmissionState.CONFIRMED:
			self._announce(f"Lichess confirmed move {pending.uci}.", force=True)
		elif pending.state is MoveSubmissionState.REJECTED:
			self._announce(f"Lichess did not accept move {pending.uci}.", force=True)
		elif pending.state is MoveSubmissionState.PENDING_CONFIRMATION:
			self._announce(f"Move {pending.uci} submitted; waiting for Lichess to confirm it.", force=True)

	def _start_online_worker(self, target: Callable[[], None], name: str) -> bool:
		if self._online_closed:
			return False
		if not self._online_worker_slots.acquire(blocking=False):
			self._announce("Online requests are busy. Wait for one to finish, then retry.", force=True)
			return False

		def run() -> None:
			try:
				target()
			finally:
				current = threading.current_thread()
				with self._online_workers_lock:
					self._online_workers.discard(current)
				self._online_worker_slots.release()

		worker = threading.Thread(target=run, name=name, daemon=True)
		with self._online_workers_lock:
			self._online_workers.add(worker)
		try:
			worker.start()
		except RuntimeError:
			with self._online_workers_lock:
				self._online_workers.discard(worker)
			self._online_worker_slots.release()
			raise
		return True

	def _announce_online_action(self, message: str) -> None:
		if not self._online_closed:
			self._announce(message, force=True)

	def _disconnect_lichess(self) -> None:
		if self._game_session is not None and self._game_session.state.value == "playing":
			self._announce("Finish or resign from the active game before disconnecting.", force=True)
			return
		oauth = self._online_oauth
		self._close_online_connections()
		if oauth is None:
			self._announce("Disconnected from Lichess.", force=True)
			return

		def logout() -> None:
			try:
				oauth.logout()
			except (LichessAPIError, OAuthError, OSError) as error:
				wx.CallAfter(self._online_connection_failed, str(error))
			else:
				wx.CallAfter(self._online_logged_out)

		self._start_online_worker(logout, "ChessBeaconLichessLogout")

	def _close_online_connections(self) -> None:
		self._online_cancel.set()
		account, self._account_events = self._account_events, None
		game, self._game_stream = self._game_stream, None
		with self._challenge_streams_lock:
			streams, self._challenge_streams = self._challenge_streams, []
		self._online_api = None
		self._online_account = None
		self._challenges = None
		self._games = None
		self._game_session = None
		self._online_oauth = None

		def close_streams() -> None:
			if account is not None:
				account.close()
			if game is not None:
				game.close()
			for stream in streams:
				stream.close()

		threading.Thread(target=close_streams, name="ChessBeaconOnlineShutdown", daemon=True).start()

	def _online_logged_out(self) -> None:
		if self._online_closed:
			return
		self.online_status.SetLabel("Not connected")
		self.challenge_list.Clear()
		self.ongoing_games.Clear()
		self._challenge_ids.clear()
		self._ongoing_games.clear()
		self._announce("Disconnected from Lichess and revoked the access token.", force=True)

	@staticmethod
	def _add_spin(parent: wx.Window, name: str, value: int, minimum: int, maximum: int) -> wx.SpinCtrl:
		control = wx.SpinCtrl(parent, min=minimum, max=maximum, initial=value)
		control.SetName(name)
		return control

	def _browse_engine(self, _event: wx.CommandEvent) -> None:
		dialog = wx.FileDialog(
			self,
			message="Choose an installed UCI chess engine",
			wildcard="Executable files (*.exe)|*.exe|All files (*.*)|*.*",
			style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
		)
		try:
			if dialog.ShowModal() == wx.ID_OK:
				self.engine_path.SetValue(dialog.GetPath())
		finally:
			dialog.Destroy()

	def _engine_options(self) -> EngineOptions:
		depth_limit = self.engine_depth.GetValue() or None
		verbosity = ("minimal", "standard", "detailed")[self.engine_verbosity.GetSelection()]
		return EngineOptions(
			path=self.engine_path.GetValue().strip() or None,
			threads=self.engine_threads.GetValue(),
			hash_mb=self.engine_hash.GetValue(),
			multipv=self.engine_multipv.GetValue(),
			time_limit=self.engine_time.GetValue(),
			depth_limit=depth_limit,
			pv_length=self.engine_pv_length.GetValue(),
			verbosity=verbosity,
		)

	@staticmethod
	def _save_engine_options(options: EngineOptions) -> None:
		save_engine_options(config.conf[_ENGINE_CONFIG_SECTION], options)

	def _start_engine_analysis(self, _event: wx.CommandEvent) -> None:
		try:
			options = self._engine_options()
			if options.path is None:
				self._announce("Choose an installed UCI engine executable first.", force=True)
				return
			self._save_engine_options(options)
			self.engine_results.Clear()
			self._analysis_result = None
			if self._variation_navigator is not None:
				self._leave_variation()
			self.engine_status.SetLabel("Starting engine analysis")
			self.engine_controller.start_analysis(
				options,
				callback=lambda result: wx.CallAfter(self._on_engine_result, result, options.verbosity),
			)
		except PolicyError:
			self._announce("Engine analysis is disabled during an active competitive game.", force=True)
		except (OSError, RuntimeError, ValueError):
			log.exception("Could not start engine analysis")
			self._announce("Unable to start engine analysis. Check the engine path and settings.", force=True)

	def _stop_engine_analysis(self, _event: wx.CommandEvent) -> None:
		stopped = self.engine_controller.stop_analysis()
		self.engine_status.SetLabel("Stopping analysis" if stopped else "No analysis is running")
		self._announce("Stopping engine analysis." if stopped else "No engine analysis is running.", force=True)

	def _read_engine_status(self, _event: wx.CommandEvent) -> None:
		status = self.engine_service.get_analysis_status().value.replace("_", " ")
		self._announce(f"Engine analysis status: {status}.", force=True)

	def _current_engine_result(self, *, require_base_position: bool = True) -> AnalysisResult | None:
		try:
			self.controller.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		except PolicyError:
			self._announce("Engine information is disabled during an active competitive game.", force=True)
			return None
		result = self._analysis_result
		if (
			result is None
			or result.status is not AnalysisStatus.COMPLETE
			or not self.engine_controller.is_result_current(result)
		):
			self._announce("No current engine analysis is available.", force=True)
			return None
		if require_base_position and self._variation_navigator is not None and self._variation_navigator.current_ply:
			self._announce("No engine evaluation is available for this inspected variation position.", force=True)
			return None
		return result

	def _announce_current_evaluation(self) -> None:
		result = self._current_engine_result()
		if result is None:
			return
		if not result.variations:
			self._announce("Evaluation unavailable.", force=True)
			return
		self._announce(format_evaluation(result.variations[0]), force=True)

	def _announce_best_move(self) -> None:
		result = self._current_engine_result()
		if result is None:
			return
		if not result.variations or not result.variations[0].san_moves:
			self._announce("No best move is available from the current analysis.", force=True)
			return
		self._announce(f"Best move: {speak_san_move(result.variations[0].san_moves[0])}.", force=True)

	def _play_best_move(self) -> None:
		if self.controller.mode is AppMode.PGN_REVIEW:
			self._announce("Playing the best move is unavailable in an archived game. Start an analysis branch first.", force=True)
			return
		result = self._current_engine_result()
		if result is None:
			return
		if not result.variations or not result.variations[0].uci_moves:
			self._announce("No best move is available from the current analysis.", force=True)
			return
		if self._variation_navigator is not None:
			if self._variation_navigator.current_ply:
				self._announce("The best move is unavailable at this inspected variation position.", force=True)
				return
			self._step_variation_forward()
			return
		try:
			move = self.controller.play_notation(result.variations[0].uci_moves[0])
		except (PolicyError, ValueError):
			self._announce("Playing the best move is unavailable in this position.", force=True)
			return
		self._render_move(move)
		self._announce_move(move)

	def _cycle_analysis_line(self, *, forward: bool) -> None:
		result = self._current_engine_result(require_base_position=False)
		if result is None:
			return
		if len(result.variations) < 2:
			self._announce("Only one engine variation is available.", force=True)
			return
		selection = self.engine_results.GetSelection()
		if selection == wx.NOT_FOUND:
			selection = 0
		selection = (selection + (1 if forward else -1)) % len(result.variations)
		self.engine_results.SetSelection(selection)
		self._select_engine_variation(None)

	def _on_engine_result(self, result: AnalysisResult, verbosity: str) -> None:
		if self._engine_shutdown or not self.engine_controller.is_result_current(result):
			return
		self.engine_status.SetLabel(result.status.value.replace("_", " ").capitalize())
		if result.status is AnalysisStatus.ERROR:
			self._announce(format_engine_error(result.error.code) if result.error else "Engine analysis failed.", force=True)
			return
		if result.status is AnalysisStatus.CANCELLED:
			self._announce("Engine analysis cancelled.", force=True)
			return
		self._analysis_result = result
		self.engine_results.Set([format_variation(variation, "standard") for variation in result.variations])
		if not result.variations:
			self._announce("Analysis complete, but the engine returned no candidate line.", force=True)
			return
		depth = result.depth if result.depth is not None else "unavailable"
		self._announce(
			f"Analysis complete. Depth {depth}. {len(result.variations)} candidate moves. "
			f"{format_variation(result.variations[0], verbosity)}",
			force=True,
		)

	def _select_engine_variation(self, _event: wx.CommandEvent) -> None:
		result = self._analysis_result
		if result is None or not self.engine_controller.is_result_current(result):
			return
		selection = self.engine_results.GetSelection()
		if selection == wx.NOT_FOUND:
			return
		try:
			self._variation_navigator = VariationNavigator(result.fen, result.variations, result.position_id)
			variation = self._variation_navigator.select_variation(result.variations[selection].rank)
			self._selection_before_variation = self.controller.focused_square
			self._variation_square = self._selection_before_variation
			self._render_all()
			self._announce(format_variation(variation, "detailed"), force=True)
		except StaleVariationError:
			self._announce("This engine variation is no longer available.", force=True)
		except ValueError:
			log.exception("Could not select the engine variation")
			self._announce("Unable to open this engine variation.", force=True)

	def _step_variation_forward(self) -> None:
		if self._variation_navigator is None:
			self._announce("Select an engine candidate first.", force=True)
			return
		try:
			self._variation_navigator.assert_current(self.controller.position_id)
			move = self._variation_navigator.move_forward()
			if move is None:
				self._announce("End of this principal variation.", force=True)
				return
			self._render_all()
			self._announce(f"Variation move: {move}.", force=True)
		except StaleVariationError:
			self._variation_navigator = None
			self._render_all()
			self._announce("The board changed. This variation is no longer available.", force=True)

	def _step_variation_backward(self) -> None:
		if self._variation_navigator is None:
			self._announce("Select an engine candidate first.", force=True)
			return
		try:
			self._variation_navigator.assert_current(self.controller.position_id)
			move = self._variation_navigator.move_backward()
			if move is None:
				self._announce("At the start of this principal variation.", force=True)
				return
			self._render_all()
			self._announce(f"Back one move: {move}.", force=True)
		except StaleVariationError:
			self._variation_navigator = None
			self._render_all()
			self._announce("The board changed. This variation is no longer available.", force=True)

	def _leave_variation(self) -> None:
		if self._variation_navigator is None:
			return
		self._variation_navigator = None
		self.controller.select_square(self._selection_before_variation)
		self._render_all()
		self._announce("Returned to the game position.", force=True)

	def _shutdown_engine(self) -> None:
		if self._engine_shutdown:
			return
		self._engine_shutdown = True
		def shutdown_engine() -> None:
			try:
				self.engine_controller.shutdown()
			except Exception:
				log.exception("Could not shut down the chess engine")

		self._engine_shutdown_thread = threading.Thread(
			target=shutdown_engine,
			name="ChessBeaconEngineShutdown",
			daemon=True,
		)
		self._engine_shutdown_thread.start()
		self._shutdown_online()

	def _shutdown_online(self) -> None:
		if self._online_closed:
			return
		self._online_closed = True
		self._online_timer.Stop()
		self._close_online_connections()

	def _on_close(self, event: wx.CloseEvent) -> None:
		if self.controller.active_competitive_game_ids and not self._active_game_guard_saved:
			self._announce(
				"Keep ChessBeacon open until this online game finishes because its protected active-game marker could not be saved.",
				force=True,
			)
			return
		try:
			self._shutdown_engine()
			self._on_destroy(self)
			self.Destroy()
		except Exception:
			log.exception("Could not close the chess dialog")
			event.Skip()


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	"""Register one gesture to open the chess dialog; other keys stay untouched."""

	def __init__(self):
		super().__init__()
		_register_engine_config()
		self._dialog: ChessDialog | None = None
		self._terminated = False

	@script(description="Open the ChessBeacon chess board", gesture="kb:NVDA+alt+c")
	def script_openChessBoard(self, gesture) -> None:
		if self._terminated:
			return
		try:
			wx.CallAfter(self._show_dialog)
		except Exception:
			log.exception("Could not schedule the chess dialog")
			ui.message("Unable to open the chess board.")

	def _show_dialog(self) -> None:
		if self._terminated:
			return
		try:
			if self._dialog is not None and self._dialog.IsShown():
				self._dialog.Raise()
				self._dialog.focus_selected_square()
				return
			self._dialog = ChessDialog(gui.mainFrame, self._on_dialog_destroy)
			self._dialog.Show()
			self._dialog.Raise()
			self._dialog.focus_selected_square()
		except Exception:
			log.exception("Could not create the chess dialog")
			ui.message("Unable to open the chess board.")

	def _on_dialog_destroy(self, dialog: ChessDialog) -> None:
		if self._dialog is dialog:
			self._dialog = None

	def terminate(self) -> None:
		self._terminated = True
		if self._dialog is not None:
			dialog = self._dialog
			try:
				dialog._shutdown_engine()
			except Exception:
				log.exception("Could not stop the chess engine during add-on termination")
			wx.CallAfter(self._destroy_dialog, dialog)
			self._dialog = None
		super().terminate()

	@staticmethod
	def _destroy_dialog(dialog: ChessDialog) -> None:
		try:
			dialog._shutdown_engine()
			dialog.Destroy()
		except Exception:
			log.exception("Could not close the chess dialog during plugin termination")
