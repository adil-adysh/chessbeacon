"""Native controls for configuring one direct Lichess challenge."""

from __future__ import annotations

from collections.abc import Callable

import wx

from .accessibility import name_field


class ChallengeCreationForm:
	"""A collapsed, non-modal challenge editor embedded in the lobby section."""

	def __init__(
		self,
		parent: wx.Window,
		on_submit: Callable[[], None],
		*,
		on_create_link: Callable[[], None] | None = None,
		on_play_computer: Callable[[], None] | None = None,
	) -> None:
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

		mode_row = wx.BoxSizer(wx.HORIZONTAL)
		self.mode = wx.Choice(parent, choices=["Real-time", "Correspondence"])
		name_field(self.mode, "Challenge game type", store=self._accessibles)
		self.mode.SetSelection(0)
		self.mode.Bind(wx.EVT_CHOICE, self._on_mode_changed)
		self.days = wx.SpinCtrl(parent, min=1, max=14, initial=3)
		name_field(self.days, "Challenge days per move", store=self._accessibles)
		for label, control in (("Game type", self.mode), ("Days per move", self.days)):
			label_control = wx.StaticText(parent, label=label)
			self.controls.extend((label_control, control))
			mode_row.Add(label_control, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
			mode_row.Add(control, 0, wx.RIGHT, 10)
		self.controls.append(self.mode)
		self.sizer.Add(mode_row, 0, wx.ALL | wx.EXPAND, 5)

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
		self.minutes_label = wx.StaticText(parent, label="Minutes")
		self.increment_label = wx.StaticText(parent, label="Increment")
		for label_control, control in (
			(self.minutes_label, self.minutes),
			(self.increment_label, self.increment),
		):
			self.controls.extend((label_control, control))
			settings.Add(label_control, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
			settings.Add(control, 0, wx.RIGHT, 8)
		color_label = wx.StaticText(parent, label="Color")
		self.controls.extend((color_label, self.color))
		settings.Add(color_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
		settings.Add(self.color, 0, wx.RIGHT, 8)
		settings.Add(self.rated, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
		self.controls.append(self.rated)
		level_label = wx.StaticText(parent, label="Computer level")
		self.ai_level = wx.SpinCtrl(parent, min=1, max=8, initial=3)
		name_field(self.ai_level, "Lichess computer level from 1 to 8", store=self._accessibles)
		self.controls.extend((level_label, self.ai_level))
		settings.Add(level_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
		settings.Add(self.ai_level, 0, wx.ALIGN_CENTER_VERTICAL)
		self.sizer.Add(settings, 0, wx.ALL | wx.EXPAND, 5)

		buttons = wx.BoxSizer(wx.HORIZONTAL)
		self.send_button = wx.Button(parent, label="Send challenge")
		self.send_button.SetName("Send Lichess challenge")
		self.send_button.Bind(wx.EVT_BUTTON, lambda _event: on_submit())
		buttons.Add(self.send_button, 0, wx.RIGHT, 5)
		self.controls.append(self.send_button)
		self.create_link_button = wx.Button(parent, label="Create challenge link")
		self.create_link_button.SetName("Create a shareable open challenge link")
		self.create_link_button.Bind(
			wx.EVT_BUTTON, lambda _event: on_create_link() if on_create_link is not None else None,
		)
		self.create_link_button.Enable(on_create_link is not None)
		self.controls.append(self.create_link_button)
		buttons.Add(self.create_link_button, 0, wx.RIGHT, 5)
		self.play_computer_button = wx.Button(parent, label="Play Lichess computer")
		self.play_computer_button.SetName("Start a game against the Lichess computer")
		self.play_computer_button.Bind(
			wx.EVT_BUTTON, lambda _event: on_play_computer() if on_play_computer is not None else None,
		)
		self.play_computer_button.Enable(on_play_computer is not None)
		self.controls.append(self.play_computer_button)
		buttons.Add(self.play_computer_button)
		self.sizer.Add(buttons, 0, wx.ALL, 5)

		for control in self.controls:
			control.Hide()
		self.apply_mode_visibility()

	@property
	def correspondence(self) -> bool:
		return self.mode.GetSelection() == 1

	def _on_mode_changed(self, event: wx.CommandEvent) -> None:
		self.apply_mode_visibility()
		event.Skip()

	def apply_mode_visibility(self) -> None:
		correspondence = self.correspondence
		for control in (self.minutes_label, self.minutes, self.increment_label, self.increment):
			control.Show(not correspondence)
		self.days.Show(correspondence)
		parent = self.sizer.GetContainingWindow()
		if parent is not None:
			parent.Layout()
