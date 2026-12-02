from __future__ import annotations

from collections.abc import Callable

import wx

from .account_control_state import (
	AccountControlPresentation,
	AccountControlState,
	account_control_presentation,
)


class LichessAccountControls:
	"""Shared account status and explicit connect/disconnect controls for wx views."""

	def __init__(self, parent: wx.Window, connect: Callable[[], None], disconnect: Callable[[], None]):
		self.status = wx.StaticText(parent, label="Not connected")
		self.status.SetName("Lichess account sign-in status")
		self.buttons = wx.BoxSizer(wx.HORIZONTAL)
		self.connect_button = wx.Button(parent, label="Connect account")
		self.connect_button.SetName("Connect ChessBeacon to Lichess using browser sign-in")
		self.connect_button.Bind(wx.EVT_BUTTON, lambda _event: connect())
		self.disconnect_button = wx.Button(parent, label="Disconnect and log out")
		self.disconnect_button.SetName("Disconnect and revoke Lichess access")
		self.disconnect_button.Bind(wx.EVT_BUTTON, lambda _event: disconnect())
		self.buttons.Add(self.connect_button, 0, wx.RIGHT, 5)
		self.buttons.Add(self.disconnect_button, 0, wx.RIGHT, 5)
		self._presentation: AccountControlPresentation | None = None

	def update(self, state: AccountControlState) -> None:
		presentation = account_control_presentation(state)
		if presentation == self._presentation:
			return
		self._presentation = presentation
		self.status.SetLabel(presentation.status)
		self.connect_button.SetLabel(presentation.connect_label)
		self.disconnect_button.SetLabel(presentation.disconnect_label)
		self.connect_button.Enable(presentation.connect_enabled)
		self.disconnect_button.Enable(presentation.disconnect_enabled)
