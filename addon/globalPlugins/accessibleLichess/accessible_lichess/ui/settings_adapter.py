from __future__ import annotations

import config

from ..application.broadcast_preferences import BroadcastPreferences
from ..engine.settings import EngineSettingsStore

ENGINE_CONFIG_SECTION = "chessbeaconEngine"
GAME_CONFIG_SECTION = "chessbeaconOfflineGame"
BROADCAST_CONFIG_SECTION = "chessbeaconBroadcast"


def create_engine_settings_store() -> EngineSettingsStore:
	"""Build the one saved-settings authority shared by workspace and spectators."""
	return EngineSettingsStore(config.conf[ENGINE_CONFIG_SECTION])


def register_engine_config() -> None:
	config.conf.spec[ENGINE_CONFIG_SECTION] = {
		"path": 'string(default="")',
		"threads": "integer(default=1, min=1, max=128)",
		"hashMb": "integer(default=64, min=1, max=65536)",
		"multipv": "integer(default=3, min=1, max=128)",
		"timeLimit": "integer(default=2, min=1, max=600)",
		"depthLimit": "integer(default=0, min=0, max=256)",
		"nodeLimit": "integer(default=0, min=0, max=100000000)",
		"prefetch": "boolean(default=False)",
		"pvLength": "integer(default=12, min=1, max=256)",
		"verbosity": 'option("minimal", "standard", "detailed", default="standard")',
		"explorationStageSeconds": "integer(default=10, min=1, max=600)",
		"explorationOverallSeconds": "integer(default=60, min=1, max=3600)",
	}
	config.conf.spec[GAME_CONFIG_SECTION] = {
		"opponent": 'option("analysis", "human", "engine", default="analysis")',
		"playerColor": 'option("white", "black", "random", default="white")',
		"engineDifficulty": 'option("beginner", "easy", "medium", "hard", "maximum", default="medium")',
		"clockMinutes": "integer(default=0, min=0, max=240)",
		"incrementSeconds": "integer(default=0, min=0, max=120)",
		"autoFlip": "boolean(default=False)",
		"whiteName": 'string(default="White")',
		"blackName": 'string(default="Black")',
	}


def register_broadcast_config() -> None:
	config.conf.spec[BROADCAST_CONFIG_SECTION] = {"recentlyWatched": 'string(default="")'}


def create_broadcast_preferences() -> BroadcastPreferences:
	"""Bind recent broadcast history to the user's existing NVDA preferences."""
	return BroadcastPreferences(config.conf[BROADCAST_CONFIG_SECTION])
