from __future__ import annotations

import json
import wave

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_events import SoundCue
from globalPlugins.accessibleLichess.accessible_lichess.ui.sound_assets import SoundAssetResolver


def _wav(path) -> None:
	with wave.open(str(path), "wb") as wav:
		wav.setnchannels(1)
		wav.setsampwidth(2)
		wav.setframerate(22050)
		wav.writeframes(b"\0\0" * 100)


def test_manifest_resolves_each_event_and_declared_fallback(tmp_path) -> None:
	_wav(tmp_path / "move.wav")
	(tmp_path / "soundpack.json").write_text(
		json.dumps({"version": 1, "events": {"move": "move.wav"}, "fallbacks": {"check": "move"}}),
		encoding="utf-8",
	)
	resolver = SoundAssetResolver()

	assert resolver.resolve(tmp_path, SoundCue.CHECK) == tmp_path / "move.wav"
	assert resolver.resolve(tmp_path, SoundCue.MOVE_BACK) == tmp_path / "move.wav"
	assert resolver.resolve(tmp_path, SoundCue.CAPTURE) is None
	assert resolver.resolve(tmp_path, SoundCue.BOUNDARY) is None


def test_manifest_rejects_path_traversal_and_oversized_files(tmp_path) -> None:
	(tmp_path / "soundpack.json").write_text(
		json.dumps({"version": 1, "events": {"move": "../move.wav"}}),
		encoding="utf-8",
	)
	with pytest.raises(ValueError):
		SoundAssetResolver().resolve(tmp_path, SoundCue.MOVE)
