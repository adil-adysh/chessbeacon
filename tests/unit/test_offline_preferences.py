from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineOptions
from globalPlugins.accessibleLichess.accessible_lichess.offline.game_settings import (
	GameSettings,
	OpponentKind,
	PlayerColor,
)
from globalPlugins.accessibleLichess.accessible_lichess.offline.preferences import save_game_preferences


class ConfigSection:
	"""The NVDA config section supports item assignment but not dict.update()."""

	def __init__(self):
		self.values = {}

	def __getitem__(self, key):
		return self.values[key]

	def __setitem__(self, key, value):
		self.values[key] = value


def test_game_preferences_persist_to_an_nvda_config_section():
	section = ConfigSection()
	settings = GameSettings(
		OpponentKind.ENGINE,
		PlayerColor.BLACK,
		engine_options=EngineOptions(path="stockfish.exe"),
		engine_difficulty="beginner",
		auto_flip=True,
		white_name="Alice",
		black_name="Stockfish",
	)

	save_game_preferences(section, settings, clock_minutes=5, increment_seconds=3)

	assert section.values == {
		"opponent": "engine",
		"playerColor": "black",
		"engineDifficulty": "beginner",
		"clockMinutes": 5,
		"incrementSeconds": 3,
		"autoFlip": True,
		"whiteName": "Alice",
		"blackName": "Stockfish",
	}
