from __future__ import annotations

from collections import OrderedDict
from dataclasses import replace
from typing import Protocol

from .sound_events import SoundEvent, SoundPreferences


class SoundSink(Protocol):
	"""Playback adapter; implementations own their queue and audio resource lifecycle."""

	def play(self, event: SoundEvent, volume: float) -> None: ...


class SoundCoordinator:
	"""Deduplicate stable sound events before handing them to a playback adapter."""

	def __init__(self, sink: SoundSink, *, history_limit: int = 512):
		if history_limit < 1:
			raise ValueError("Sound event history limit must be positive")
		self._sink = sink
		self._history_limit = history_limit
		self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()

	def emit(self, event: SoundEvent, preferences: SoundPreferences) -> bool:
		"""Queue one cue once; muted events are not remembered so preview can retry later."""
		if not preferences.enabled or preferences.volume == 0:
			return False
		key = (event.workspace_id, event.event_id)
		if key in self._seen:
			return False
		self._seen[key] = None
		while len(self._seen) > self._history_limit:
			self._seen.popitem(last=False)
		self._sink.play(
			replace(event, theme=preferences.theme, custom_pack_path=preferences.custom_pack_path),
			preferences.volume,
		)
		return True
