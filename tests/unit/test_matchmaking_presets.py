"""Quick pairing presets and custom matchmaking validation."""
from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.matchmaking import (
	PRESETS,
	BoardSeekSupport,
	MatchmakingConfig,
	MatchmakingMode,
	board_seek_support,
	config_from_preset,
	format_config_summary,
	format_preset_announcement,
	preset_by_key,
	validate_config,
)


def test_lobby_presets_map_board_api_support_honestly():
	assert [(p.speed, p.minutes, p.increment) for p in PRESETS] == [
		("Bullet", 1, 0), ("Bullet", 2, 1),
		("Blitz", 3, 0), ("Blitz", 3, 2), ("Blitz", 5, 0), ("Blitz", 5, 3),
		("Rapid", 10, 0), ("Rapid", 10, 5), ("Rapid", 15, 10),
		("Classical", 30, 0), ("Classical", 30, 20),
	]
	assert board_seek_support(10, 5) is BoardSeekSupport.NATIVE
	assert board_seek_support(5, 3) is BoardSeekSupport.LOBBY_ONLY
	assert board_seek_support(3, 2) is BoardSeekSupport.LOBBY_ONLY
	assert preset_by_key("rapid-10-5").support is BoardSeekSupport.NATIVE
	assert preset_by_key("missing") is None


def test_preset_announcements_use_official_clock_wording():
	assert format_preset_announcement(preset_by_key("rapid-10-5")) == (
		"Rapid. Ten minutes plus five seconds."
	)
	assert format_preset_announcement(preset_by_key("classical-30-20")) == (
		"Classical. Thirty minutes plus twenty seconds."
	)
	assert format_preset_announcement(preset_by_key("blitz-3-0")) == "Blitz. Three minutes."


def test_custom_real_time_config_accepts_supported_clock_and_rejects_blitz():
	config = MatchmakingConfig(
		minutes=20, increment=15, rated=True, color="random", rating_min=1200, rating_max=1500,
	)
	validate_config(config)
	assert config.rating_range == (1200, 1500)
	assert format_config_summary(config) == (
		"Standard chess. Rated. Twenty minutes plus fifteen seconds. Random color. "
		"Opponent rating 1200 to 1500."
	)
	with pytest.raises(ValueError, match="rapid or classical"):
		validate_config(MatchmakingConfig(minutes=5, increment=3))
	with pytest.raises(ValueError, match="rating range"):
		validate_config(MatchmakingConfig(minutes=20, increment=15, rating_min=1600, rating_max=1500))


def test_correspondence_config_requires_a_documented_day_value():
	config = MatchmakingConfig(
		mode=MatchmakingMode.CORRESPONDENCE, days=3, rated=False, color="white",
	)
	validate_config(config)
	assert format_config_summary(config) == (
		"Standard chess. Casual. Three days per move. White color."
	)
	with pytest.raises(ValueError, match="days per move"):
		validate_config(MatchmakingConfig(mode=MatchmakingMode.CORRESPONDENCE, days=4))


def test_config_from_preset_keeps_rated_choice():
	config = config_from_preset(preset_by_key("rapid-10-5"), rated=False)
	assert config.mode is MatchmakingMode.REAL_TIME
	assert (config.minutes, config.increment, config.rated) == (10, 5, False)
