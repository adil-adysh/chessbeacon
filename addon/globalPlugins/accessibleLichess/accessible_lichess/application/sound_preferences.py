from __future__ import annotations

from collections.abc import MutableMapping

from .sound_events import SoundPreferences


class SoundPreferencesStore:
	"""Shared preferences backed by a mutable NVDA config subsection."""

	def __init__(self, values: MutableMapping[str, object]):
		self._values = values

	def current(self) -> SoundPreferences:
		volume = self._values["volume"]
		volume_percent = volume if isinstance(volume, int) else 70
		return SoundPreferences(
			enabled=bool(self._values["enabled"]),
			volume=volume_percent / 100,
			theme=str(self._values["theme"]),
			play_history=bool(self._values["playHistory"]),
			play_hypothetical=bool(self._values["playHypothetical"]),
			play_variations=bool(self._values["playVariations"]),
			play_results=bool(self._values["playResults"]),
			play_low_time=bool(self._values["playLowTime"]),
			custom_pack_path=str(self._values["customPackPath"]),
		)

	def update(self, **changes: object) -> SoundPreferences:
		allowed = {
			"enabled", "volume", "theme", "play_history", "play_hypothetical",
			"play_variations", "play_results", "play_low_time", "custom_pack_path",
		}
		if changes.keys() - allowed:
			raise ValueError("Unknown sound preference")
		for key, value in changes.items():
			if key == "volume":
				if not isinstance(value, (int, float)) or not 0 <= value <= 1:
					raise ValueError("Sound volume must be between 0 and 1")
				self._values["volume"] = round(value * 100)
			elif key == "theme":
				if value not in {"chessbeacon", "custom"}:
					raise ValueError("Unsupported sound theme")
				self._values["theme"] = value
			elif key == "custom_pack_path":
				self._values["customPackPath"] = str(value)
			else:
				self._values[_CONFIG_KEYS[key]] = bool(value)
		return self.current()


_CONFIG_KEYS = {
	"enabled": "enabled",
	"play_history": "playHistory",
	"play_hypothetical": "playHypothetical",
	"play_variations": "playVariations",
	"play_results": "playResults",
	"play_low_time": "playLowTime",
}
