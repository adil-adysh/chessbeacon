from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_preferences import (
	SoundPreferencesStore,
)


def _values() -> dict[str, object]:
	return {
		"enabled": True,
		"volume": 70,
		"theme": "chessbeacon",
		"customPackPath": "",
		"playHistory": False,
		"playHypothetical": True,
		"playVariations": False,
		"playResults": True,
		"playLowTime": True,
	}


def test_preferences_are_shared_through_mutable_store() -> None:
	values = _values()
	first = SoundPreferencesStore(values)
	second = SoundPreferencesStore(values)

	first.update(enabled=False, volume=0.25, theme="custom", custom_pack_path="C:/sounds")

	assert second.current().enabled is False
	assert second.current().volume == 0.25
	assert second.current().theme == "custom"
	assert second.current().custom_pack_path == "C:/sounds"


def test_preference_store_rejects_invalid_volume_and_theme() -> None:
	store = SoundPreferencesStore(_values())

	with pytest.raises(ValueError):
		store.update(volume=1.1)
	with pytest.raises(ValueError):
		store.update(theme="../escape")
