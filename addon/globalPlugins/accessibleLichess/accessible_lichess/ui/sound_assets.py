from __future__ import annotations

import json
from pathlib import Path

from ..application.sound_events import SoundCue

MAX_SOUND_FILE_BYTES = 2 * 1024 * 1024
_MANIFEST_NAME = "soundpack.json"
_DIRECTIONAL_FALLBACKS = {
	SoundCue.MOVE_BACK.value: SoundCue.MOVE.value,
	SoundCue.CAPTURE_BACK.value: SoundCue.CAPTURE.value,
	SoundCue.CASTLE_BACK.value: SoundCue.CASTLE.value,
	SoundCue.PROMOTION_BACK.value: SoundCue.PROMOTION.value,
	SoundCue.CHECK_BACK.value: SoundCue.CHECK.value,
}


class SoundAssetResolver:
	"""Resolve only manifest-listed WAV files contained within a selected pack."""

	def resolve(self, root: Path, cue: SoundCue) -> Path | None:
		root = Path(root).resolve()
		manifest_path = root / _MANIFEST_NAME
		try:
			manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
		except FileNotFoundError:
			return None
		if not isinstance(manifest, dict) or manifest.get("version") != 1:
			raise ValueError("Unsupported sound pack manifest")
		events = manifest.get("events")
		if not isinstance(events, dict):
			raise TypeError("Sound pack manifest must contain an events mapping")
		event_name = SoundCue(cue).value
		filename = events.get(event_name)
		if filename is None:
			fallbacks = manifest.get("fallbacks", {})
			if not isinstance(fallbacks, dict):
				raise ValueError("Sound pack fallbacks must be an event mapping")
			fallback = fallbacks.get(event_name)
			if fallback is not None:
				filename = events.get(fallback)
		if filename is None and event_name in _DIRECTIONAL_FALLBACKS:
			filename = events.get(_DIRECTIONAL_FALLBACKS[event_name])
		if filename is None:
			return None
		if not isinstance(filename, str) or not filename or Path(filename).is_absolute():
			raise ValueError("Sound pack asset path must be relative")
		candidate = (root / filename).resolve()
		if candidate.parent != root or candidate.suffix.casefold() != ".wav":
			raise ValueError("Sound pack assets must be WAV files directly inside the selected folder")
		try:
			if not candidate.is_file():
				return None
			size = candidate.stat().st_size
		except OSError:
			return None
		if not 0 < size <= MAX_SOUND_FILE_BYTES:
			raise ValueError("Sound pack WAV file is empty or exceeds the 2 MiB limit")
		return candidate
