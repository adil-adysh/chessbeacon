from __future__ import annotations

from collections.abc import MutableMapping

from .game_settings import GameSettings


def save_game_preferences(
	section: MutableMapping[str, object],
	settings: GameSettings,
	*,
	clock_minutes: int,
	increment_seconds: int,
) -> None:
	"""Persist offline-game choices through NVDA's config section mapping API."""
	values = {
		"opponent": "analysis" if settings.analysis_only else settings.opponent.value,
		"playerColor": settings.player_color.value,
		"engineDifficulty": settings.engine_difficulty.value,
		"clockMinutes": clock_minutes,
		"incrementSeconds": increment_seconds,
		"autoFlip": settings.auto_flip,
		"whiteName": settings.white_name,
		"blackName": settings.black_name,
	}
	for key, value in values.items():
		section[key] = value
