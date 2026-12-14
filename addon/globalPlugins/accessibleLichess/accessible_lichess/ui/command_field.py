"""Shared wx event handling for the board command field."""

from collections.abc import Callable

import wx

from ..application.command_history import CommandHistory
from ..application.commands import BoardCommand, CommandResult, execute_board_command


class CommandField:
	def __init__(
		self,
		control: wx.TextCtrl,
		dispatch: Callable[[BoardCommand], bool | CommandResult],
		focus_board: Callable[[], None],
		present: Callable[[CommandResult], None],
		*,
		generic_error_message: str | None = None,
		on_submit_text: Callable[[str], None] | None = None,
	):
		self.control = control
		self._dispatch = dispatch
		self._focus_board = focus_board
		self._present = present
		self._generic_error_message = generic_error_message
		self._on_submit_text = on_submit_text
		self._history = CommandHistory()
		control.SetName("Command input")
		control.SetHint("Enter a board command. Type help for commands.")
		control.Bind(wx.EVT_TEXT_ENTER, self._on_enter)

	def on_key(self, event: wx.KeyEvent) -> None:
		key = event.GetKeyCode()
		if (
			event.AltDown() and not event.ControlDown() and not event.ShiftDown()
			and key in (wx.WXK_UP, wx.WXK_DOWN)
		):
			text = self._history.recall(self.control.GetValue(), previous=key == wx.WXK_UP)
			self.control.ChangeValue(text)
			self.control.SetInsertionPointEnd()
		elif key == wx.WXK_ESCAPE:
			self._history.reset_navigation()
			self.control.ChangeValue("")
			self._focus_board()
		else:
			event.Skip()

	def _on_enter(self, event: wx.CommandEvent) -> None:
		event.StopPropagation()
		text = self.control.GetValue()
		self._history.reset_navigation()
		result = CommandResult(False, False)
		try:
			if text.strip() and self._on_submit_text is not None:
				self._on_submit_text(text)
			result = execute_board_command(text, self._dispatch)
			if (
				self._generic_error_message is not None
				and not result.accepted
				and result.message is not None
				and result.message.startswith("Use b <square>")
			):
				result = CommandResult(False, False, self._generic_error_message)
			if result.accepted:
				self._history.remember(text)
		finally:
			self.control.ChangeValue("")
			if result.accepted and result.focus_target == "board":
				self._focus_board()
			else:
				self.control.SetFocus()
		# The presenter owns the decision: it speaks a message, a move description or a document.
		self._present(result)
