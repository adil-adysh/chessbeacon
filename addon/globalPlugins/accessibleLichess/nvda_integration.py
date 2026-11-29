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
from .accessible_lichess.presentation.announcements import (
	format_position,
	format_square,
	position_announcement,
)

log = logHandler.log
_PIECE_KEYS = "kqrbnp"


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
		self._move_origin: str | None = None
		self._ray_indexes = {True: 0, False: 0}
		self._ray_square = self.controller.selected_square
		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.VERTICAL)
		instructions = wx.StaticText(
			panel,
			label=(
				"Arrows: move square. Space: select/move. O: square and piece. M: legal moves. F: flip. "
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
		self._refresh()
		self.focus_selected_square()

	def _square_accessible_name(self, coordinate: str) -> str:
		piece = self.controller.board.describe_square(coordinate).piece
		selected = " selected" if coordinate == self.controller.selected_square else ""
		return f"{coordinate[0].upper()}{coordinate[1]} {piece or 'empty'}{selected}"

	def focus_selected_square(self) -> None:
		self.square_buttons[self.controller.selected_square].SetFocus()

	def _on_square_button(self, coordinate: str) -> None:
		self.controller.select_square(coordinate)
		self._reset_ray_cycle()
		self._refresh()

	def _on_key(self, event: wx.KeyEvent) -> None:
		if self.FindFocus() is self.command_input:
			if event.GetKeyCode() == wx.WXK_ESCAPE:
				self.command_input.SetValue("")
				self.focus_selected_square()
			else:
				event.Skip()
			return
		key = event.GetKeyCode()
		if event.ControlDown() and key in (ord("O"), ord("o")):
			self._open_pgn()
			return
		if event.ControlDown() and key in (ord("F"), ord("f")):
			self._announce(self.controller.fen, force=True)
			return
		if self.FindFocus() not in self.square_buttons.values():
			if key == wx.WXK_ESCAPE:
				self.Close()
			else:
				event.Skip()
			return
		if (event.ControlDown() or event.AltDown()) and not (
			event.AltDown() and not event.ControlDown() and key in (ord("X"), ord("x"))
		):
			event.Skip()
			return
		try:
			if key == wx.WXK_ESCAPE:
				self.Close()
			elif key == wx.WXK_UP:
				self._move_square(0, 1)
			elif key == wx.WXK_DOWN:
				self._move_square(0, -1)
			elif key == wx.WXK_LEFT:
				self._move_square(-1, 0)
			elif key == wx.WXK_RIGHT:
				self._move_square(1, 0)
			elif key == wx.WXK_SPACE:
				self._activate_square()
			elif event.ControlDown() and key in (ord("O"), ord("o")):
				self._open_pgn()
			elif event.ControlDown() and key in (ord("F"), ord("f")):
				self._announce(self.controller.fen, force=True)
			elif key in (ord("I"), ord("i")):
				self.command_input.SetFocus()
				self.command_input.SetSelection(-1, -1)
			elif key in (ord("O"), ord("o")):
				self._announce_square()
			elif key in (ord("C"), ord("c")):
				self._announce_capture()
			elif key in (ord("L"), ord("l")):
				self._announce_last_move()
			elif key in (ord("M"), ord("m")):
				self._announce_legal_moves(captures_only=event.ShiftDown())
			elif key in (ord("F"), ord("f")):
				self._flip_board()
			elif event.ShiftDown() and key in (ord("A"), ord("a")):
				self._navigate_pgn(forward=False)
			elif event.ShiftDown() and key in (ord("D"), ord("d")):
				self._navigate_pgn(forward=True)
			elif key == wx.WXK_PAGEUP:
				self._navigate_pgn(forward=False)
			elif key == wx.WXK_PAGEDOWN:
				self._navigate_pgn(forward=True)
			elif ord("1") <= key <= ord("8"):
				self._navigate_rank_or_file(key, event.ShiftDown())
			elif key in (ord("X"), ord("x")):
				self._announce_ray(diagonal=not event.AltDown(), reverse=event.ShiftDown())
			elif key < 128 and chr(key).lower() in _PIECE_KEYS:
				self._cycle_piece(chr(key).lower(), reverse=event.ShiftDown())
			else:
				event.Skip()
		except Exception:
			log.exception("Chess dialog command failed")
			self._announce("The chess command could not be completed.", force=True)

	def _move_square(self, file_delta: int, rank_delta: int) -> None:
		self.controller.move_selection(file_delta, rank_delta)
		self._reset_ray_cycle()
		self._refresh()

	def _activate_square(self) -> None:
		if self.controller.mode is AppMode.PGN_REVIEW:
			self._announce("PGN review is read only.", force=True)
			return
		coordinate = self.controller.selected_square
		piece = self.controller.board.describe_square(coordinate).piece
		if self._move_origin is None:
			moves = self.controller.legal_moves(coordinate)
			if not moves:
				self._announce(f"No legal moves from {coordinate}.", force=True)
				return
			self._move_origin = coordinate
			self._announce(f"Selected {piece} on {coordinate}. Choose a destination.", force=True)
			return
		if piece and self.controller.legal_moves(coordinate):
			self._move_origin = coordinate
			self._announce(f"Selected {piece} on {coordinate}. Choose a destination.", force=True)
			return
		origin = self._move_origin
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
					self.focus_selected_square()
					return
				promotion = choices[dialog.GetSelection()][1]
			finally:
				dialog.Destroy()
		try:
			move = self.controller.play_move(origin, coordinate, promotion=promotion)
		except ValueError:
			self._move_origin = None
			self._announce(f"Illegal move from {origin} to {coordinate}.", force=True)
			return
		self._move_origin = None
		self._reset_ray_cycle()
		self._refresh()
		self._announce_move(move)

	def _refresh(self) -> None:
		text = format_position(position_announcement(self.controller.board, self.controller.selected_square))
		self.position.SetValue(text)
		for coordinate, button in self.square_buttons.items():
			accessible_name = self._square_accessible_name(coordinate)
			if hasattr(button, "SetAccessibleName"):
				button.SetAccessibleName(accessible_name)
			elif coordinate in self._square_accessibility:
				self._square_accessibility[coordinate].name = accessible_name
			else:
				button.SetLabel(accessible_name)
			button.SetLabel(coordinate.upper())
		self.board_grid.Layout()
		self.focus_selected_square()

	def _announce(self, text: str, *, force: bool = False) -> None:
		if not text or (text == self._last_announcement and not force):
			return
		self._last_announcement = text
		ui.message(text)

	def _announce_square(self) -> None:
		self._announce(format_square(self.controller.board, self.controller.selected_square), force=True)

	def _announce_capture(self) -> None:
		move = self.controller.last_move
		self._announce(f"Captured {move.captured_piece}." if move and move.captured_piece else "No piece was captured on the last move.", force=True)

	def _announce_last_move(self) -> None:
		move = self.controller.last_move
		self._announce(self._move_text(move) if move else "No moves have been made.", force=True)

	@staticmethod
	def _move_text(move) -> str:
		if move.capture:
			return f"{move.color.capitalize()} captures on {move.to_square}: {move.san}."
		return f"{move.color.capitalize()} played {move.san}."

	def _announce_move(self, move) -> None:
		self._announce(self._move_text(move), force=True)

	def _announce_legal_moves(self, *, captures_only: bool = False) -> None:
		moves = self.controller.legal_moves()
		if captures_only:
			moves = [move for move in moves if move.capture]
		if not moves:
			message = "No legal captures." if captures_only else f"No legal moves from {self.controller.selected_square}."
		else:
			label = "Legal captures" if captures_only else "Legal moves"
			message = f"{label} from {self.controller.selected_square}: " + ", ".join(move.san for move in moves)
		self._announce(message, force=True)

	def _flip_board(self) -> None:
		white_at_bottom = self.controller.toggle_orientation()
		self._refresh()
		self.focus_selected_square()
		self._announce("Board flipped. White at bottom." if white_at_bottom else "Board flipped. Black at bottom.", force=True)

	def _cycle_piece(self, piece_symbol: str, *, reverse: bool) -> None:
		square = self.controller.cycle_piece(piece_symbol, reverse=reverse)
		if square is None:
			self._announce(f"No {piece_symbol} pieces on the board.", force=True)
			return
		self._refresh()

	def _navigate_rank_or_file(self, key: int, shift: bool) -> None:
		value = chr(ord("a") + key - ord("1")) if shift else chr(key)
		if shift:
			coordinate = f"{value}{self.controller.selected_square[1]}"
		else:
			coordinate = f"{self.controller.selected_square[0]}{value}"
		self.controller.select_square(coordinate)
		self._reset_ray_cycle()
		self._refresh()

	def _announce_ray(self, *, diagonal: bool, reverse: bool) -> None:
		if self._ray_square != self.controller.selected_square:
			self._reset_ray_cycle()
		self._ray_square = self.controller.selected_square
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
		self._ray_square = self.controller.selected_square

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
			self._move_origin = None
			self._reset_ray_cycle()
			self._refresh()
			self._announce_move(move)
		elif command.name == "board":
			self.controller.select_square(command.argument)
			self._reset_ray_cycle()
			self._refresh()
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
			self._move_origin = None
			self._refresh()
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
			self._announce("End of game." if forward and self.controller.mode is AppMode.PGN_REVIEW else "No PGN move to review.", force=True)
			return
		self._move_origin = None
		self._reset_ray_cycle()
		self._refresh()
		self.focus_selected_square()
		if forward:
			self._announce_move(move)
		else:
			self._announce(f"Undid {move.san}.", force=True)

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
