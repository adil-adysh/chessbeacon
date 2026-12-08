from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class SoundCue(str, Enum):
	MOVE = "move"
	CAPTURE = "capture"
	CASTLE = "castle"
	PROMOTION = "promotion"
	CHECK = "check"
	GAME_START = "game_start"
	GAME_COMPLETED = "game_completed"
	VICTORY = "victory"
	DEFEAT = "defeat"
	DRAW = "draw"
	ILLEGAL_MOVE = "illegal_move"
	LOW_TIME = "low_time"


class FeedbackOrigin(str, Enum):
	LIVE = "live"
	OFFLINE = "offline"
	ENGINE_MOVE = "engine_move"
	HYPOTHETICAL = "hypothetical"
	HISTORY = "history"
	VARIATION = "variation"
	CATCH_UP = "catch_up"
	RESULT = "result"
	ALERT = "alert"


@dataclass(frozen=True)
class SoundPreferences:
	enabled: bool = True
	volume: float = 0.7
	theme: str = "chessbeacon"
	play_history: bool = False
	play_hypothetical: bool = True
	play_variations: bool = False
	play_results: bool = True
	play_low_time: bool = True
	custom_pack_path: str = ""

	def __post_init__(self) -> None:
		if not 0.0 <= self.volume <= 1.0:
			raise ValueError("Sound volume must be between 0 and 1")
		if not self.theme.strip():
			raise ValueError("Sound theme must not be empty")


@dataclass(frozen=True)
class SoundEvent:
	"""Typed cue with a stable semantic identity, independent of playback details."""

	event_id: str
	workspace_id: str
	cue: SoundCue
	theme: str = "chessbeacon"
	custom_pack_path: str = ""

	def __post_init__(self) -> None:
		if not self.event_id.strip() or not self.workspace_id.strip():
			raise ValueError("Sound event and workspace identities must not be empty")
		object.__setattr__(self, "cue", SoundCue(self.cue))
		if not self.theme.strip():
			raise ValueError("Sound theme must not be empty")
