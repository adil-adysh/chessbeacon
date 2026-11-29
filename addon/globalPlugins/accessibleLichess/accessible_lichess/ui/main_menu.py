from __future__ import annotations

from collections.abc import Callable

import wx

from .navigation import MAIN_MENU_ENTRIES, Activity, account_status_label


class MainMenuDialog(wx.Dialog):
	"""Native keyboard-first activity menu shown before opening the chess workspace."""

	def __init__(
		self,
		parent: wx.Window,
		on_activate: Callable[[Activity], None],
		on_back: Callable[[], None],
	):
		super().__init__(parent, title="ChessBeacon — Main Menu", size=(520, 540))
		self._on_activate = on_activate
		self._on_back = on_back
		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.VERTICAL)
		heading = wx.StaticText(panel, label="Choose an activity")
		heading.SetName("ChessBeacon main menu")
		layout.Add(heading, 0, wx.ALL | wx.EXPAND, 12)
		instructions = wx.StaticText(
			panel,
			label="Use the arrow keys to choose an activity, then press Enter. Escape returns to the previous screen.",
		)
		instructions.Wrap(480)
		layout.Add(instructions, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 12)
		self.account_status = wx.StaticText(panel, label=account_status_label(None))
		self.account_status.SetName("Lichess account status")
		layout.Add(self.account_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 12)
		self.activity_list = wx.ListBox(
			panel,
			choices=[entry.label for entry in MAIN_MENU_ENTRIES],
			style=wx.LB_SINGLE,
		)
		self.activity_list.SetName("ChessBeacon activities")
		self.activity_list.SetSelection(0)
		self.activity_list.Bind(wx.EVT_LISTBOX, self._on_selection_changed)
		layout.Add(self.activity_list, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 12)
		self.description = wx.StaticText(panel, label=MAIN_MENU_ENTRIES[0].description)
		self.description.SetName("Selected activity description")
		self.description.Wrap(480)
		layout.Add(self.description, 0, wx.ALL | wx.EXPAND, 12)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		open_button = wx.Button(panel, label="Open")
		open_button.SetName("Open selected ChessBeacon activity")
		open_button.Bind(wx.EVT_BUTTON, lambda _event: self._activate_selection())
		buttons.Add(open_button, 0, wx.RIGHT, 8)
		close_button = wx.Button(panel, wx.ID_CANCEL, label="Back")
		close_button.SetName("Return to the previous ChessBeacon screen")
		close_button.Bind(wx.EVT_BUTTON, lambda _event: self._on_back())
		buttons.Add(close_button)
		layout.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, 12)
		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizer(outer)
		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)

	def show(self) -> None:
		self.Show()
		self.Raise()

	def hide(self) -> None:
		self.Hide()

	def focus(self) -> None:
		self.activity_list.SetFocus()

	def set_account_status(self, username: str | None) -> None:
		self.account_status.SetLabel(account_status_label(username))

	def _on_selection_changed(self, _event: wx.CommandEvent) -> None:
		selection = self.activity_list.GetSelection()
		if selection != wx.NOT_FOUND:
			self.description.SetLabel(MAIN_MENU_ENTRIES[selection].description)

	def _activate_selection(self) -> None:
		selection = self.activity_list.GetSelection()
		if selection != wx.NOT_FOUND:
			self._on_activate(MAIN_MENU_ENTRIES[selection].activity)

	def _on_key(self, event: wx.KeyEvent) -> None:
		if event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
			self._activate_selection()
		elif event.GetKeyCode() == wx.WXK_F1:
			self._on_activate(Activity.HELP)
		elif event.GetKeyCode() == wx.WXK_ESCAPE:
			self._on_back()
		else:
			event.Skip()

	def _on_close(self, event: wx.CloseEvent) -> None:
		event.Veto()
		self._on_back()
