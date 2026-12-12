"""Native controls for configuring one direct Lichess challenge."""

from __future__ import annotations

from collections.abc import Callable

import wx

from .accessibility import name_field


class ChallengeCreationForm:
	"""A collapsed, non-modal challenge editor embedded in the lobby section."""

	def __init__(self, parent: wx.Window, on_submit: Callable[[], None]) -> None:
		self.sizer = wx.BoxSizer(wx.VERTICAL)
		self.controls: list[wx.Window] = []
		self._accessibles: list[wx.Accessible] = []
		prompt = wx.StaticText(parent, label="Challenge a Lichess username")
		self.controls.append(prompt)
		self.sizer.Add(prompt, 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)

		self.username = wx.TextCtrl(parent)
		name_field(self.username, "Username to challenge", store=self._accessibles)
		self.username.SetHint("Lichess username")
		self.controls.append(self.username)
		self.sizer.Add(self.username, 0, wx.ALL | wx.EXPAND, 5)

		settings = wx.BoxSizer(wx.HORIZONTAL)
		self.minutes = wx.SpinCtrl(parent, min=1, max=180, initial=5)
		name_field(self.minutes, "Challenge initial clock in minutes", store=self._accessibles)
		self.increment = wx.SpinCtrl(parent, min=0, max=60, initial=0)
		name_field(self.increment, "Challenge clock increment in seconds", store=self._accessibles)
		self.rated = wx.CheckBox(parent, label="Rated")
		name_field(self.rated, "Rated challenge", store=self._accessibles)
		self.color = wx.Choice(parent, choices=["Random color", "White", "Black"])
		name_field(self.color, "Challenge color", store=self._accessibles)
		self.color.SetSelection(0)
		for label, control in (
			("Minutes", self.minutes),
			("Increment", self.increment),
			("Color", self.color),
		):
			label_control = wx.StaticText(parent, label=label)
			self.controls.extend((label_control, control))
			settings.Add(label_control, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
			settings.Add(control, 0, wx.RIGHT, 8)
		settings.Add(self.rated, 0, wx.ALIGN_CENTER_VERTICAL)
		self.controls.append(self.rated)
		self.sizer.Add(settings, 0, wx.ALL | wx.EXPAND, 5)

		self.send_button = wx.Button(parent, label="Send challenge")
		self.send_button.SetName("Send Lichess challenge")
		self.send_button.Bind(wx.EVT_BUTTON, lambda _event: on_submit())
		self.controls.append(self.send_button)
		self.sizer.Add(self.send_button, 0, wx.ALL, 5)
		for control in self.controls:
			control.Hide()
