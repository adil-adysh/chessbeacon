from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class SoundCue(str, Enum):
	MOVE = "move"
	CAPTURE = "capture"
	CASTLE = "castle"
	PROMOTION = "promotion"
	CHECK = "check"
	MOVE_BACK = "move_back"
	CAPTURE_BACK = "capture_back"
	CASTLE_BACK = "castle_back"
	PROMOTION_BACK = "promotion_back"
	CHECK_BACK = "check_back"
	BOUNDARY = "boundary"
	GAME_START = "game_start"
	GAME_COMPLETED = "game_completed"
	VICTORY = "victory"
	DEFEAT = "defeat"
	DRAW = "draw"
	ILLEGAL_MOVE = "illegal_move"
	LOW_TIME = "low_time"


class NavigationDirection(str, Enum):
	FORWARD = "forward"
	BACKWARD = "backward"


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


def online_result_cue(status: str, winner: str | None, player_color: str) -> SoundCue:
	"""Map a terminal online result to the player's outcome without calling aborts draws."""
	if player_color not in {"white", "black"}:
		raise ValueError("Player color must be white or black")
	if status in {"aborted", "noStart"}:
		return SoundCue.GAME_COMPLETED
	if winner in {"white", "black"}:
		return SoundCue.VICTORY if winner == player_color else SoundCue.DEFEAT
	if status in {"draw", "stalemate", "timeout", "outoftime", "variantEnd"}:
		return SoundCue.DRAW
	return SoundCue.GAME_COMPLETED


def offline_result_cue(result: str, winner: str | None, human_color: str | None) -> SoundCue:
	"""Map a local result to the human player's outcome when one is identified."""
	if result == "1/2-1/2":
		return SoundCue.DRAW
	if winner not in {"white", "black"}:
		return SoundCue.GAME_COMPLETED
	if human_color in {"white", "black"}:
		return SoundCue.VICTORY if winner == human_color else SoundCue.DEFEAT
	return SoundCue.GAME_COMPLETED


def spectator_result_cue(
	status: str | None,
	winner: str | None = None,
	*,
	result: str | None = None,
) -> SoundCue:
	"""Map a watched spectator or broadcast termination to draw vs completed."""
	if result == "1/2-1/2":
		return SoundCue.DRAW
	if status in {"aborted", "noStart"}:
		return SoundCue.GAME_COMPLETED
	if winner in {"white", "black"}:
		return SoundCue.GAME_COMPLETED
	if status in {"draw", "stalemate", "timeout", "outoftime", "variantEnd"}:
		return SoundCue.DRAW
	return SoundCue.GAME_COMPLETED


@dataclass(frozen=True)
class SoundPreferences:
	enabled: bool = True
	volume: float = 0.7
	theme: str = "chessbeacon"
	play_history: bool = True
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
	fallback_to_bundled: bool = False

	def __post_init__(self) -> None:
		if not self.event_id.strip() or not self.workspace_id.strip():
			raise ValueError("Sound event and workspace identities must not be empty")
		object.__setattr__(self, "cue", SoundCue(self.cue))
		if not self.theme.strip():
			raise ValueError("Sound theme must not be empty")
