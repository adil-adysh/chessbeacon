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


def test_analysis_only_mode_requires_local_players_and_a_boolean_flag() -> None:
	with pytest.raises(ValueError):
		GameSettings(
			OpponentKind.ENGINE,
			PlayerColor.WHITE,
			engine_options=EngineOptions(path="stockfish.exe"),
			analysis_only=True,
		)
	with pytest.raises(TypeError):
		GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, analysis_only=1)
	with pytest.raises(ValueError, match="game clock"):
		GameSettings(OpponentKind.HUMAN, PlayerColor.WHITE, initial_seconds=60, analysis_only=True)

