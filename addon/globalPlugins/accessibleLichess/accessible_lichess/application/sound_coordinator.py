from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import replace
from typing import Protocol

from .sound_events import SoundEvent, SoundPreferences


class SoundSink(Protocol):
	"""Playback adapter; implementations own their queue and audio resource lifecycle."""

	def play(self, event: SoundEvent, volume: float) -> bool | None: ...

	def cancel_workspace(self, workspace_id: str) -> None: ...


class SoundCoordinator:
	"""Deduplicate stable sound events before handing them to a playback adapter."""

	def __init__(self, sink: SoundSink, *, history_limit: int = 512):
		if history_limit < 1:
			raise ValueError("Sound event history limit must be positive")
		self._sink = sink
		self._history_limit = history_limit
		self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()
		self._cancelled_workspaces: set[str] = set()
		self._lock = threading.RLock()

	def emit(self, event: SoundEvent, preferences: SoundPreferences) -> bool:
		"""Queue one cue once; muted or unavailable events are not remembered so fallback/retry works."""
		if not preferences.enabled or preferences.volume == 0:
			return False
		resolved = replace(event, theme=preferences.theme, custom_pack_path=preferences.custom_pack_path)
		with self._lock:
			if resolved.workspace_id in self._cancelled_workspaces:
				return False
			key = (resolved.workspace_id, resolved.event_id)
			if key in self._seen:
				return False
			if self._sink.play(resolved, preferences.volume) is False:
				return False
			self._seen[key] = None
			while len(self._seen) > self._history_limit:
				self._seen.popitem(last=False)
			return True

	def cancel_workspace(self, workspace_id: str) -> None:
		"""Discard queued effects and reject later events from a closed workspace."""
		with self._lock:
			self._cancelled_workspaces.add(workspace_id)
			for key in tuple(self._seen):
				if key[0] == workspace_id:
					del self._seen[key]
			cancel = getattr(self._sink, "cancel_workspace", None)
			if cancel is not None:
				cancel(workspace_id)
