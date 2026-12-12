from __future__ import annotations

from dataclasses import replace

import wx

from ..engine.models import (
	EngineAnnouncementMode,
	EngineAnnouncementPolicy,
	EngineAnnouncementTrigger,
	ExplorationBudgets,
)
from ..engine.settings import EngineSettingsSnapshot, EngineSettingsStore
from ..presentation.engine_announcements import ANNOUNCEMENT_MODE_LABELS, ANNOUNCEMENT_TRIGGER_LABELS
from .accessibility import name_field


class EnginePreferencesDialog(wx.Dialog):
	"""Edit the shared analysis defaults from the Chess engines activity."""

	def __init__(self, parent: wx.Window, settings: EngineSettingsStore, announce):
		super().__init__(parent, title="ChessBeacon — Analysis Preferences", size=(560, 590))
		self._settings = settings
		self._announce = announce
		current = settings.current()
		options = current.options
		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.VERTICAL)
		intro = wx.StaticText(
			panel,
			label="These defaults apply to engine analysis throughout ChessBeacon. Configure engine resources and UCI options per engine.",
		)
		intro.Wrap(510)
		layout.Add(intro, 0, wx.ALL | wx.EXPAND, 10)

		search = wx.StaticBoxSizer(wx.VERTICAL, panel, label="Search defaults")
		search_box = search.GetStaticBox()
		grid = wx.FlexGridSizer(rows=0, cols=2, vgap=6, hgap=12)
		grid.AddGrowableCol(1, 1)
		for attribute, label, value, minimum, maximum in (
			("multipv", "Candidate lines", options.multipv, 1, 128),
			("time", "Analysis time in seconds", round(options.time_limit), 1, 600),
			("depth", "Analysis depth (0 for none)", options.depth_limit or 0, 0, 256),
			("nodes", "Analysis nodes (0 for none)", options.node_limit or 0, 0, 100_000_000),
			("pv_length", "Principal variation length in plies", options.pv_length, 1, 256),
		):
			grid.Add(wx.StaticText(search_box, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
			control = wx.SpinCtrl(search_box, min=minimum, max=maximum, initial=value, name=label)
			name_field(control, label)
			setattr(self, attribute, control)
			grid.Add(control, 0)
		search.Add(grid, 0, wx.ALL | wx.EXPAND, 8)
		layout.Add(search, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		exploration = wx.StaticBoxSizer(wx.VERTICAL, panel, label="Exploration limits")
		exploration_box = exploration.GetStaticBox()
		exploration_grid = wx.FlexGridSizer(rows=0, cols=2, vgap=6, hgap=12)
		exploration_grid.AddGrowableCol(1, 1)
		for attribute, label, value, maximum in (
			("stage_seconds", "Seconds per calculation", round(current.exploration_budgets.per_stage_seconds), 600),
			("overall_seconds", "Total exploration seconds", round(current.exploration_budgets.overall_seconds), 3600),
		):
			exploration_grid.Add(wx.StaticText(exploration_box, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
			control = wx.SpinCtrl(exploration_box, min=1, max=maximum, initial=value, name=label)
			name_field(control, label)
			setattr(self, attribute, control)
			exploration_grid.Add(control, 0)
		exploration.Add(exploration_grid, 0, wx.ALL | wx.EXPAND, 8)
		layout.Add(exploration, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		speech = wx.StaticBoxSizer(wx.VERTICAL, panel, label="Automatic engine announcements")
		speech_box = speech.GetStaticBox()
		for attribute, label, choices, selected in (
			("announce_mode", "Announcement detail", ANNOUNCEMENT_MODE_LABELS, current.announcements.mode),
			("announce_trigger", "Announcement timing", ANNOUNCEMENT_TRIGGER_LABELS, current.announcements.trigger),
		):
			speech.Add(wx.StaticText(speech_box, label=label), 0, wx.LEFT | wx.RIGHT | wx.TOP, 6)
			control = wx.Choice(speech_box, choices=[text for _value, text in choices], name=label)
			name_field(control, label)
			control.SetSelection(next((i for i, (value, _text) in enumerate(choices) if value is selected), 0))
			setattr(self, attribute, control)
			speech.Add(control, 0, wx.ALL | wx.EXPAND, 6)
		self.prefetch = wx.CheckBox(speech_box, label="Prefetch one likely reply after exploration")
		self.prefetch.SetName("Prefetch one likely reply after exploration")
		self.prefetch.SetValue(options.prefetch)
		speech.Add(self.prefetch, 0, wx.ALL, 6)
		layout.Add(speech, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 10)

		buttons = wx.BoxSizer(wx.HORIZONTAL)
		save = wx.Button(panel, wx.ID_OK, label="Save analysis preferences")
		cancel = wx.Button(panel, wx.ID_CANCEL, label="Cancel")
		save.Bind(wx.EVT_BUTTON, self._save)
		buttons.Add(save, 0, wx.RIGHT, 8)
		buttons.Add(cancel, 0)
		layout.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, 10)
		panel.SetSizer(layout)
		outer = wx.BoxSizer(wx.VERTICAL)
		outer.Add(panel, 1, wx.EXPAND)
		self.SetSizer(outer)
		wx.CallAfter(self.multipv.SetFocus)

	def _save(self, _event: wx.CommandEvent) -> None:
		current = self._settings.current()
		options = replace(
			current.options,
			multipv=self.multipv.GetValue(),
			time_limit=float(self.time.GetValue()),
			depth_limit=self.depth.GetValue() or None,
			node_limit=self.nodes.GetValue() or None,
			pv_length=self.pv_length.GetValue(),
			prefetch=self.prefetch.GetValue(),
		)
		mode_index = self.announce_mode.GetSelection()
		trigger_index = self.announce_trigger.GetSelection()
		if not 0 <= mode_index < len(ANNOUNCEMENT_MODE_LABELS):
			mode_index = 0
		if not 0 <= trigger_index < len(ANNOUNCEMENT_TRIGGER_LABELS):
			trigger_index = 0
		try:
			self._settings.save(
				EngineSettingsSnapshot(
					options=options,
					exploration_budgets=ExplorationBudgets(
						per_stage_seconds=float(self.stage_seconds.GetValue()),
						overall_seconds=float(self.overall_seconds.GetValue()),
					),
					announcements=EngineAnnouncementPolicy(
						EngineAnnouncementMode(ANNOUNCEMENT_MODE_LABELS[mode_index][0]),
						EngineAnnouncementTrigger(ANNOUNCEMENT_TRIGGER_LABELS[trigger_index][0]),
					),
				)
			)
		except ValueError as error:
			self._announce(f"Analysis preferences could not be saved: {error}")
			return
		self._announce("Shared analysis preferences saved.")
		self.EndModal(wx.ID_OK)
