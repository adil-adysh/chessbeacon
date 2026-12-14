from __future__ import annotations

import config

from ..application.broadcast_preferences import BroadcastPreferences
from ..application.notifications import NotificationPreferencesStore
from ..application.puzzle_preferences import PuzzleTrainingPreferencesStore
from ..application.sound_preferences import SoundPreferencesStore
from ..engine.settings import EngineSettingsStore

ENGINE_CONFIG_SECTION = "chessbeaconEngine"
GAME_CONFIG_SECTION = "chessbeaconOfflineGame"
BROADCAST_CONFIG_SECTION = "chessbeaconBroadcast"
SOUND_CONFIG_SECTION = "chessbeaconSounds"
NOTIFICATION_CONFIG_SECTION = "chessbeaconNotifications"
PUZZLE_CONFIG_SECTION = "chessbeaconPuzzles"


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
		"verbosity": 'option("beginner", "intermediate", "advanced", "minimal", "standard", "detailed", default="intermediate")',
		"announceMode": 'option("off", "bestMove", "evaluation", "line", default="line")',
		"announceTrigger": 'option("everyResult", "positionChange", default="everyResult")',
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
	config.conf.spec[SOUND_CONFIG_SECTION] = {
		"enabled": "boolean(default=True)",
		"volume": "integer(default=70, min=0, max=100)",
		"theme": 'option("chessbeacon", "custom", default="chessbeacon")',
		"customPackPath": 'string(default="")',
		"playHistory": "boolean(default=True)",
		"playHypothetical": "boolean(default=True)",
		"playVariations": "boolean(default=False)",
		"playResults": "boolean(default=True)",
		"playLowTime": "boolean(default=True)",
	}


def create_sound_preferences_store() -> SoundPreferencesStore:
	return SoundPreferencesStore(config.conf[SOUND_CONFIG_SECTION])


def register_broadcast_config() -> None:
	config.conf.spec[BROADCAST_CONFIG_SECTION] = {"recentlyWatched": 'string(default="")'}


def create_broadcast_preferences() -> BroadcastPreferences:
	"""Bind recent broadcast history to the user's existing NVDA preferences."""
	return BroadcastPreferences(config.conf[BROADCAST_CONFIG_SECTION])


def register_puzzle_config() -> None:
	config.conf.spec[PUZZLE_CONFIG_SECTION] = {
		"theme": 'string(default="mix")',
		"difficulty": 'option("easiest", "easier", "normal", "harder", "hardest", default="normal")',
		"recentThemes": 'string(default="")',
		"offlineDatabasePath": 'string(default="")',
	}


def create_puzzle_training_preferences() -> PuzzleTrainingPreferencesStore:
	return PuzzleTrainingPreferencesStore(config.conf[PUZZLE_CONFIG_SECTION])


def register_notification_config() -> None:
	config.conf.spec[NOTIFICATION_CONFIG_SECTION] = {
		"incomingChallenge": "boolean(default=True)",
		"challengeAccepted": "boolean(default=True)",
		"challengeDeclined": "boolean(default=True)",
		"gameStart": "boolean(default=True)",
		"opponentMove": "boolean(default=True)",
		"opponentDisconnect": "boolean(default=True)",
		"drawOffer": "boolean(default=True)",
		"takebackOffer": "boolean(default=True)",
		"rematchRequest": "boolean(default=True)",
		"correspondenceTurn": "boolean(default=True)",
		"friendOnline": "boolean(default=False)",
		"friendPlaying": "boolean(default=False)",
	}


def create_notification_preferences_store() -> NotificationPreferencesStore:
	return NotificationPreferencesStore(config.conf[NOTIFICATION_CONFIG_SECTION])
