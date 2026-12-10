from __future__ import annotations

from collections.abc import Callable

import wx

from ..application.lichess_platform import AccountStateSnapshot
from .navigation import (
	MAIN_MENU_ENTRIES,
	Activity,
	MenuCloseAction,
	MenuKeyAction,
	account_snapshot_status_label,
	account_status_label,
	menu_accessible_labels,
	menu_close_action,
	menu_key_action,
)


class MainMenuDialog(wx.Dialog):
	"""Native keyboard-first activity menu shown before opening the chess workspace."""

	def __init__(
		self,
		parent: wx.Window,
		on_activate: Callable[[Activity], None],
		on_back: Callable[[], None],
		on_destroy: Callable[[wx.Window], None] | None = None,
	):
		super().__init__(parent, title="ChessBeacon — Main Menu", size=(520, 540))
		self._on_activate = on_activate
		self._on_back = on_back
		self._on_destroy_callback = on_destroy
		self._back_invoked = False
		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.VERTICAL)
		heading = wx.StaticText(panel, label="Choose an activity")
		heading.SetName("ChessBeacon main menu")
		layout.Add(heading, 0, wx.ALL | wx.EXPAND, 12)
		self.instructions = wx.StaticText(
			panel,
			label="Use the arrow keys to choose an activity, then press Enter. Escape closes this menu.",
		)
		self.instructions.Wrap(480)
		layout.Add(self.instructions, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 12)
		self.account_status = wx.StaticText(panel, label=account_status_label(None))
		self.account_status.SetName("Lichess account status")
		layout.Add(self.account_status, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 12)
		self.activity_list = wx.ListBox(
			panel,
			choices=menu_accessible_labels(),
			style=wx.LB_SINGLE,
		)
		self.activity_list.SetName("ChessBeacon activities")
		self.activity_list.SetSelection(0)
		layout.Add(self.activity_list, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 12)
		buttons = wx.BoxSizer(wx.HORIZONTAL)
		self.open_button = wx.Button(panel, label="Open")
		self.open_button.SetName("Open selected ChessBeacon activity")
		self.open_button.Bind(wx.EVT_BUTTON, lambda _event: self._activate_selection())
		buttons.Add(self.open_button, 0, wx.RIGHT, 8)
		self.back_button = wx.Button(panel, wx.ID_CANCEL, label="Close menu")
		self.back_button.SetName("Close the ChessBeacon main menu")
		self.back_button.Bind(wx.EVT_BUTTON, lambda _event: self._back_once())
		buttons.Add(self.back_button)
		layout.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, 12)
		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizer(outer)
		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)
		self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)

	def show(self) -> None:
		self._back_invoked = False
		self.Show()
		self.Raise()

	def hide(self) -> None:
		self.Hide()

	def focus(self) -> None:
		self.activity_list.SetFocus()

	def set_account_status(self, username: str | None) -> None:
		self.account_status.SetLabel(account_status_label(username))

	def set_account_snapshot(self, snapshot: AccountStateSnapshot) -> None:
		self.account_status.SetLabel(account_snapshot_status_label(snapshot))

	def set_return_action(self, can_return: bool) -> None:
		if can_return:
			self.back_button.SetLabel("Return to previous activity")
			self.back_button.SetName("Return to the previous ChessBeacon activity")
			self.instructions.SetLabel(
				"Use the arrow keys to choose an activity, then press Enter. Escape or Return to previous activity "
				"goes back to the last ChessBeacon activity."
			)
		else:
			self.back_button.SetLabel("Close menu")
			self.back_button.SetName("Close the ChessBeacon main menu")
			self.instructions.SetLabel(
				"Use the arrow keys to choose an activity, then press Enter. Escape or Close menu hides this menu."
			)
		self.instructions.Wrap(480)
		self.Layout()

	def _activate_selection(self) -> None:
		selection = self.activity_list.GetSelection()
		if selection != wx.NOT_FOUND:
			self._on_activate(MAIN_MENU_ENTRIES[selection].activity)

	def _on_key(self, event: wx.KeyEvent) -> None:
		focused = self.FindFocus()
		focus = (
			"activities" if focused is self.activity_list else
			"open" if focused is self.open_button else
			"back" if focused is self.back_button else
			"other"
		)
		key_code = event.GetKeyCode()
		key = "enter" if key_code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) else (
			"f1" if key_code == wx.WXK_F1 else "escape" if key_code == wx.WXK_ESCAPE else "other"
		)
		action = menu_key_action(key, focus)
		if action is MenuKeyAction.ACTIVATE:
			self._activate_selection()
		elif action is MenuKeyAction.HELP:
			self._on_activate(Activity.HELP)
		elif action is MenuKeyAction.BACK:
			self._back_once()
		else:
			event.Skip()

	def _back_once(self) -> None:
		if self._back_invoked:
			return
		self._back_invoked = True
		self._on_back()

	def _on_close(self, event: wx.CloseEvent) -> None:
		action = menu_close_action(can_veto=event.CanVeto())
		if action is MenuCloseAction.VETO_AND_BACK:
			event.Veto()
			self._back_once()
		else:
			self.Destroy()

	def _on_destroy(self, event: wx.WindowDestroyEvent) -> None:
		if event.GetEventObject() is self and self._on_destroy_callback is not None:
			self._on_destroy_callback(self)
		event.Skip()
