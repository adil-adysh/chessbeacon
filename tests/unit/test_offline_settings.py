import pytest

from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineOptions
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)


def test_game_settings_rejects_invalid_time_and_engine_mode_without_engine() -> None:
	with pytest.raises(ValueError, match="initial time"):
		GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, initial_seconds=0)
	with pytest.raises(ValueError, match="engine executable"):
		GameSettings(OpponentKind.ENGINE, PlayerColor.WHITE)
	with pytest.raises(ValueError, match="increment"):
		GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, increment_seconds=2)


def test_game_settings_random_color_uses_injected_choice_and_auto_flip_defaults_off() -> None:
	settings = GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.RANDOM,
		engine_options=EngineOptions(path="stockfish.exe"),
	)
	assert settings.resolve_human_color(lambda: False) == "black"
	assert settings.resolve_human_color(lambda: True) == "white"
	assert settings.auto_flip is False

