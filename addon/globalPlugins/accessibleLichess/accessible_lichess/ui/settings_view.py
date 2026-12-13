"""Small, accessible view for app-wide and offline workspace preferences."""

from __future__ import annotations

from collections.abc import Callable

import wx

from ..application.notifications import NotificationPreferencesStore
from ..application.sound_preferences import SoundPreferencesStore
from ..engine.settings import EngineSettingsStore
from ..presentation.move_speech import Verbosity

_VERBOSITY_CHOICES = (Verbosity.BEGINNER, Verbosity.INTERMEDIATE, Verbosity.ADVANCED)


class SettingsView:
	"""Owns the Settings page controls; preferences remain in their existing stores."""

	def __init__(
		self,
		parent: wx.Window,
		layout: wx.BoxSizer,
		*,
		engine_settings: EngineSettingsStore,
		sound_preferences: SoundPreferencesStore | None,
		notification_preferences: NotificationPreferencesStore | None = None,
		edit_game_defaults: Callable[[], None],
		edit_engine: Callable[[], None] | None,
		choose_sound_pack: Callable[[], None],
		preview_sound: Callable[[], None],
		clear_cache: Callable[[], None],
		cache_available: bool,
		return_to_menu: Callable[[], None],
	) -> None:
		self.engine_settings = engine_settings
		self.sound_preferences = sound_preferences
		self.notification_preferences = notification_preferences
		self.notification_switches = {}
		self.sound_theme = None
		self.sound_enabled = None
		self.sound_volume = None
		self.sound_switches = {}

		speech_section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Speech")
		speech_box = speech_section.GetStaticBox()
		label = "Speech verbosity"
		speech_section.Add(wx.StaticText(speech_box, label=label), 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
		self.speech_verbosity = wx.Choice(
			speech_box, choices=[choice.value.capitalize() for choice in _VERBOSITY_CHOICES], name=label,
		)
		self.speech_verbosity.SetName(label)
		self.speech_verbosity.Bind(wx.EVT_CHOICE, self._save_verbosity)
		speech_section.Add(self.speech_verbosity, 0, wx.ALL, 5)
		layout.Add(speech_section, 0, wx.ALL | wx.EXPAND, 8)

		if sound_preferences is not None:
			sound_section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Chess sounds")
			sound_box = sound_section.GetStaticBox()
			enabled = wx.CheckBox(sound_box, label="Play chess sounds")
			enabled.SetName("Enable ChessBeacon chess sounds")
			enabled.Bind(wx.EVT_CHECKBOX, lambda event: sound_preferences.update(enabled=event.IsChecked()))
			sound_section.Add(enabled, 0, wx.ALL, 5)
			self.sound_enabled = enabled
			self.sound_volume = wx.Slider(sound_box, value=70, minValue=0, maxValue=100)
			self.sound_volume.SetName("Chess sound volume, percent")
			self.sound_volume.Bind(wx.EVT_SLIDER, lambda event: sound_preferences.update(volume=event.GetInt() / 100))
			sound_section.Add(wx.StaticText(sound_box, label="Volume"), 0, wx.LEFT | wx.RIGHT, 5)
			sound_section.Add(self.sound_volume, 0, wx.ALL | wx.EXPAND, 5)
			self.sound_theme = wx.Choice(sound_box, choices=["ChessBeacon original sounds", "Custom sound pack"])
			self.sound_theme.SetName("Chess sound pack")
			self.sound_theme.Bind(wx.EVT_CHOICE, lambda event: sound_preferences.update(
				theme="custom" if event.GetSelection() == 1 else "chessbeacon"
			))
			sound_section.Add(self.sound_theme, 0, wx.ALL | wx.EXPAND, 5)
			choose = wx.Button(sound_box, label="Choose custom sound pack folder…")
			choose.SetName("Choose a folder containing custom chess cue WAV files")
			choose.Bind(wx.EVT_BUTTON, lambda _event: choose_sound_pack())
			sound_section.Add(choose, 0, wx.ALL, 5)
			for key, label in (
				("play_history", "Play sounds while reviewing history"),
				("play_hypothetical", "Play sounds for hypothetical moves"),
				("play_variations", "Play sounds while navigating engine variations"),
				("play_results", "Play game result sounds"),
				("play_low_time", "Play low time alerts"),
			):
				control = wx.CheckBox(sound_box, label=label)
				control.SetName(label)
				control.Bind(wx.EVT_CHECKBOX, lambda event, setting=key: sound_preferences.update(**{setting: event.IsChecked()}))
				sound_section.Add(control, 0, wx.ALL, 4)
				self.sound_switches[key] = control
			preview = wx.Button(sound_box, label="Preview sound")
			preview.SetName("Preview the selected chess sound pack")
			preview.Bind(wx.EVT_BUTTON, lambda _event: preview_sound())
			sound_section.Add(preview, 0, wx.ALL, 5)
			layout.Add(sound_section, 0, wx.ALL | wx.EXPAND, 8)

		if notification_preferences is not None:
			notification_section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Lichess notifications")
			notification_box = notification_section.GetStaticBox()
			notification_section.Add(
				wx.StaticText(
					notification_box,
					label="Game-critical events always take priority. Friend presence is off by default.",
				),
				0,
				wx.ALL | wx.EXPAND,
				5,
			)
			for field, label in (
				("incoming_challenge", "Announce incoming challenges"),
				("challenge_accepted", "Announce accepted challenges"),
				("challenge_declined", "Announce declined challenges"),
				("game_start", "Announce game start"),
				("opponent_move", "Announce opponent moves"),
				("draw_offer", "Announce draw offers"),
				("takeback_offer", "Announce takeback offers"),
				("opponent_disconnect", "Announce opponent disconnect"),
				("correspondence_turn", "Announce correspondence turns"),
				("friend_online", "Announce when a followed player comes online (off by default)"),
				("friend_playing", "Announce when a followed player starts a game (off by default)"),
			):
				control = wx.CheckBox(notification_box, label=label)
				control.SetName(label)
				control.Bind(
					wx.EVT_CHECKBOX,
					lambda event, setting=field: notification_preferences.update(
						**{setting: event.IsChecked()}
					),
				)
				notification_section.Add(control, 0, wx.ALL, 4)
				self.notification_switches[field] = control
			layout.Add(notification_section, 0, wx.ALL | wx.EXPAND, 8)
		game_section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Offline game defaults")
		game_box = game_section.GetStaticBox()
		game_section.Add(wx.StaticText(game_box, label="Choose the default opponent, color, clock, increment, and board orientation."), 0, wx.ALL | wx.EXPAND, 5)
		button = wx.Button(game_box, label="Edit offline game defaults…")
		button.SetName("Edit default offline game preferences")
		button.Bind(wx.EVT_BUTTON, lambda _event: edit_game_defaults())
		game_section.Add(button, 0, wx.ALL, 5)
		layout.Add(game_section, 0, wx.ALL | wx.EXPAND, 8)

		if edit_engine is not None:
			engine_section = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Chess engines")
			engine_box = engine_section.GetStaticBox()
			button = wx.Button(engine_box, label="Open Chess engines…")
			button.SetName("Open Chess engines manager")
			button.Bind(wx.EVT_BUTTON, lambda _event: edit_engine())
			engine_section.Add(button, 0, wx.ALL, 5)
			layout.Add(engine_section, 0, wx.ALL | wx.EXPAND, 8)

		if cache_available:
			cache = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Downloaded Lichess data")
			box = cache.GetStaticBox()
			cache.Add(wx.StaticText(box, label="Clear cached Lichess lists and downloads without removing saved PGN files, preferences, or fair-play guards."), 0, wx.ALL | wx.EXPAND, 5)
			button = wx.Button(box, label="Clear downloaded cache…")
			button.SetName("Clear cached Lichess discovery and broadcast data")
			button.Bind(wx.EVT_BUTTON, lambda _event: clear_cache())
			cache.Add(button, 0, wx.ALL, 5)
			layout.Add(cache, 0, wx.ALL | wx.EXPAND, 8)
		back = wx.Button(parent, label="Back to main menu")
		back.Bind(wx.EVT_BUTTON, lambda _event: return_to_menu())
		layout.Add(back, 0, wx.ALL, 8)
		self.refresh()

	def _save_verbosity(self, _event=None) -> None:
		selection = self.speech_verbosity.GetSelection()
		if 0 <= selection < len(_VERBOSITY_CHOICES):
			self.engine_settings.set_verbosity(_VERBOSITY_CHOICES[selection].value)

	def refresh(self) -> None:
		self.speech_verbosity.SetSelection(_VERBOSITY_CHOICES.index(self.engine_settings.verbosity))
		if self.sound_preferences is not None:
			prefs = self.sound_preferences.current()
			self.sound_enabled.SetValue(prefs.enabled)
			self.sound_volume.SetValue(round(prefs.volume * 100))
			self.sound_theme.SetSelection(1 if prefs.theme == "custom" else 0)
			for key, control in self.sound_switches.items():
				control.SetValue(getattr(prefs, key))
		if self.notification_preferences is not None:
			notification = self.notification_preferences.current()
			for field, control in self.notification_switches.items():
				control.SetValue(getattr(notification, field))
