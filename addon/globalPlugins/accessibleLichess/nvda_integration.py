from __future__ import annotations

from collections.abc import Callable

import chess
import globalPluginHandler
import gui
import logHandler
import ui
import wx
from scriptHandler import script

from .accessible_lichess.controller.commands import BoardCommand, parse_board_command
from .accessible_lichess.controller.controller import AppMode, ChessController
from .accessible_lichess.controller.keyboard import KeyGesture, map_board_gesture
from .accessible_lichess.presentation.announcements import (
	format_move_announcement,
	format_pgn_boundary,
	format_square,
	square_accessible_name,
	summary_announcement,
)
from .accessible_lichess.presentation.board_view import BoardViewDriver

log = logHandler.log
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
		super().__init__(parent, title="ChessBeacon", size=(660, 630), style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
		self.controller = ChessController()
		self.controller.select_square("e4")
		self._on_destroy = on_destroy
		self._last_announcement = ""
		self._ray_indexes = {True: 0, False: 0}
		self._ray_square = self.controller.focused_square
		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.VERTICAL)
		instructions = wx.StaticText(
			panel,
			label=(
				"Arrows: move square. Space or Enter: select/move. O: square and piece. M: legal moves. F: flip. "
				"Shift+A/D: previous/next PGN move. I: commands. Ctrl+O: open PGN. Escape: close."
			),
		)
		layout.Add(instructions, 0, wx.ALL | wx.EXPAND, 8)
		layout.Add(wx.StaticText(panel, label="Current position"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
		self.position = wx.TextCtrl(panel, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2)
		self.position.SetName("Chessboard position and selected square")
		layout.Add(self.position, 0, wx.ALL | wx.EXPAND, 8)
		layout.Add(wx.StaticText(panel, label="Board squares"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
		self.board_panel = wx.Panel(panel)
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
		layout.Add(self.board_panel, 1, wx.ALL | wx.EXPAND, 8)
		layout.Add(wx.StaticText(panel, label="Command input"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
		self.command_input = wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER)
		self.command_input.SetName("Command input")
		self.command_input.SetHint("For example: b e4, p N, or s 1")
		self.command_input.Bind(wx.EVT_TEXT_ENTER, self._on_command_enter)
		layout.Add(self.command_input, 0, wx.ALL | wx.EXPAND, 8)
		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizer(outer)
		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)
		self.view = BoardViewDriver(
			self._focused_button_coordinate,
			self._focus_square_button,
			self._set_square_accessible_name,
			self.position.SetValue,
			self._reorder_square_buttons,
		)
		self._render_all()
		self.focus_selected_square()

	def _square_accessible_name(self, coordinate: str) -> str:
		return square_accessible_name(self.controller.board, coordinate, is_move_origin=coordinate == self.controller.move_origin)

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
		for previous, current in zip(coordinates, coordinates[1:]):
			self.square_buttons[current].MoveAfterInTabOrder(self.square_buttons[previous])
		self.board_grid.Layout()

	def focus_selected_square(self) -> None:
		self.view.focus_square(self.controller.focused_square)

	def _on_square_button(self, coordinate: str) -> None:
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
				self._announce(self.controller.fen, force=True)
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
			elif action.name == "previous_pgn":
				self._navigate_pgn(forward=False)
			elif action.name == "next_pgn":
				self._navigate_pgn(forward=True)
			elif action.name in ("navigate_rank", "navigate_file"):
				self._navigate_rank_or_file(action.argument, action.name == "navigate_file")
			elif action.name in ("diagonal_ray", "reverse_diagonal_ray", "rank_file_ray", "reverse_ray"):
				self._announce_ray(diagonal=action.name in ("diagonal_ray", "reverse_diagonal_ray"), reverse=action.name in ("reverse_diagonal_ray", "reverse_ray"))
			elif action.name in ("cycle_piece", "cycle_piece_reverse"):
				self._cycle_piece(action.argument, reverse=action.name == "cycle_piece_reverse")
			elif action.name == "focus_square" and action.argument:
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
		previous = self.controller.focused_square
		self.controller.move_selection(file_delta, rank_delta)
		self._reset_ray_cycle()
		if self.controller.focused_square != previous:
			self.focus_selected_square()

	def _activate_square(self) -> None:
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
		try:
			move = self.controller.play_selected_destination(coordinate, promotion=promotion)
		except ValueError:
			self._announce(f"Illegal move from {origin} to {coordinate}. Choose a legal destination or cancel selection.", force=True)
			return
		self._reset_ray_cycle()
		self._render_move(move)
		self._announce_move(move)

	def _render_all(self) -> None:
		self.view.update_squares({square: self._square_accessible_name(square) for square in self.square_buttons})
		self.view.update_summary(summary_announcement(self.controller.board))

	def _render_move(self, move) -> None:
		self.view.update_squares({square: self._square_accessible_name(square) for square in move.changed_squares})
		self.view.update_summary(summary_announcement(self.controller.board))

	def _announce(self, text: str, *, force: bool = False) -> None:
		if not text or (text == self._last_announcement and not force):
			return
		self._last_announcement = text
		ui.message(text)

	def _announce_square(self) -> None:
		self._announce(format_square(self.controller.board, self.controller.focused_square), force=True)

	def _announce_capture(self) -> None:
		move = self.controller.last_move
		self._announce(f"Captured {move.captured_piece}." if move and move.captured_piece else "No piece was captured on the last move.", force=True)

	def _announce_last_move(self) -> None:
		move = self.controller.last_move
		self._announce(format_move_announcement(move, self.controller.board) if move else "No moves have been made.", force=True)

	def _announce_move(self, move) -> None:
		self._announce(format_move_announcement(move, self.controller.board), force=True)

	def _announce_legal_moves(self, *, captures_only: bool = False) -> None:
		moves = self.controller.legal_moves()
		if captures_only:
			moves = [move for move in moves if move.capture]
		if not moves:
			message = "No legal captures." if captures_only else f"No legal moves from {self.controller.focused_square}."
		else:
			label = "Legal captures" if captures_only else "Legal moves"
			message = f"{label} from {self.controller.focused_square}: " + ", ".join(move.san for move in moves)
		self._announce(message, force=True)

	def _flip_board(self) -> None:
		white_at_bottom = self.controller.toggle_orientation()
		self.view.reorder_squares(self.controller.ordered_squares())
		self._announce("Board flipped. White at bottom." if white_at_bottom else "Board flipped. Black at bottom.", force=True)

	def _cycle_piece(self, piece_symbol: str, *, reverse: bool) -> None:
		square = self.controller.cycle_piece(piece_symbol, reverse=reverse)
		if square is None:
			self._announce(f"No {piece_symbol} pieces on the board.", force=True)
			return
		self.focus_selected_square()

	def _navigate_rank_or_file(self, value: str, shift: bool) -> None:
		value = chr(ord("a") + int(value) - 1) if shift else value
		if shift:
			coordinate = f"{value}{self.controller.focused_square[1]}"
		else:
			coordinate = f"{self.controller.focused_square[0]}{int(value)}"
		self.controller.select_square(coordinate)
		self._reset_ray_cycle()
		self.focus_selected_square()

	def _announce_ray(self, *, diagonal: bool, reverse: bool) -> None:
		if self._ray_square != self.controller.focused_square:
			self._reset_ray_cycle()
		self._ray_square = self.controller.focused_square
		rays = self.controller.scan_ray(diagonal=diagonal, reverse=reverse)
		index = self._ray_indexes[diagonal]
		self._ray_indexes[diagonal] = (index + 1) % len(rays)
		ray = rays[index]
		kind = "diagonal" if diagonal else "rank/file"
		if not ray:
			self._announce(f"No squares along this {kind} ray.", force=True)
			return
		items = [
			f"{square}, {self.controller.board.describe_square(square).piece or 'empty'}"
			for square in ray
		]
		self._announce(f"{kind.capitalize()} ray: " + "; ".join(items), force=True)

	def _reset_ray_cycle(self) -> None:
		self._ray_indexes = {True: 0, False: 0}
		self._ray_square = self.controller.focused_square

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
		if command.name == "move":
			move = self.controller.play_notation(command.argument)
			self._reset_ray_cycle()
			self._render_move(move)
			self._announce_move(move)
		elif command.name == "board":
			self.controller.select_square(command.argument)
			self._reset_ray_cycle()
			self.focus_selected_square()
		elif command.name == "pieces":
			self._announce_pieces(command.argument)
		elif command.name == "scan":
			self._announce_rank_or_file(command.argument)
		elif command.name == "help":
			self._announce("Commands: type a SAN move such as e4 or Nf3, a UCI move such as e2e4, b e4 to go to a square, p N or p n to list knights, s 1 to read a rank, or s a to read a file.", force=True)

	def _announce_pieces(self, prefix: str) -> None:
		color = "white" if prefix.isupper() else "black"
		all_pieces = prefix.lower() == "a"
		piece_symbol = None if all_pieces else prefix.lower()
		squares = []
		for coordinate in self.controller.ordered_squares():
			piece = self.controller.board.board.piece_at(chess.parse_square(coordinate))
			if piece is None or piece.color != (color == "white"):
				continue
			if piece_symbol and piece.symbol().lower() != piece_symbol:
				continue
			squares.append(coordinate)
		label = "all pieces" if all_pieces else f"{prefix} pieces"
		self._announce(f"{color.capitalize()} {label}: " + (", ".join(squares) if squares else "none"), force=True)

	def _announce_rank_or_file(self, value: str) -> None:
		if value.isdigit():
			squares = self.controller.squares_on_rank(int(value))
			label = f"Rank {value}"
		else:
			squares = self.controller.squares_on_file(value)
			label = f"File {value}"
		items = [
			f"{square}, {self.controller.board.describe_square(square).piece or 'empty'}"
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
		move = self.controller.next_move() if forward else self.controller.previous_move()
		if move is None:
			self._announce(format_pgn_boundary(forward=forward, has_pgn=self.controller.mode is AppMode.PGN_REVIEW), force=True)
			return
		self._reset_ray_cycle()
		self._render_move(move)
		self.focus_selected_square()
		if forward:
			self._announce_move(move)
		else:
			self._announce(format_move_announcement(move, self.controller.board, action="undone"), force=True)

	def _on_close(self, event: wx.CloseEvent) -> None:
		try:
			self._on_destroy(self)
			self.Destroy()
		except Exception:
			log.exception("Could not close the chess dialog")
			event.Skip()


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
	"""Register one gesture to open the chess dialog; other keys stay untouched."""

	def __init__(self):
		super().__init__()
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
			wx.CallAfter(self._destroy_dialog, dialog)
			self._dialog = None
		super().terminate()

	@staticmethod
	def _destroy_dialog(dialog: ChessDialog) -> None:
		try:
			dialog.Destroy()
		except Exception:
			log.exception("Could not close the chess dialog during plugin termination")
