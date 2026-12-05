from __future__ import annotations

import config

ENGINE_CONFIG_SECTION = "chessbeaconEngine"
GAME_CONFIG_SECTION = "chessbeaconOfflineGame"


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
