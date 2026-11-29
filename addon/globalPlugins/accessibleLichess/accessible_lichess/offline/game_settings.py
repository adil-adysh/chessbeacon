from __future__ import annotations

import math
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from ..engine.models import EngineDifficulty, EngineOptions


class OpponentKind(str, Enum):
	HUMAN = "human"
	ENGINE = "engine"


class PlayerColor(str, Enum):
	WHITE = "white"
	BLACK = "black"
	RANDOM = "random"


@dataclass(frozen=True)
class GameSettings:
	opponent: OpponentKind
	player_color: PlayerColor
	engine_options: EngineOptions | None = None
	engine_difficulty: EngineDifficulty = EngineDifficulty.MEDIUM
	initial_seconds: float | None = None
	increment_seconds: float = 0.0
	auto_flip: bool = False
	white_name: str = "White"
	black_name: str = "Black"
	analysis_only: bool = False

	def __post_init__(self) -> None:
		object.__setattr__(self, "opponent", OpponentKind(self.opponent))
		object.__setattr__(self, "player_color", PlayerColor(self.player_color))
		object.__setattr__(self, "engine_difficulty", EngineDifficulty(self.engine_difficulty))
		if not isinstance(self.analysis_only, bool):
			raise TypeError("Analysis-only mode must be true or false")
		if self.analysis_only and self.opponent is OpponentKind.ENGINE:
			raise ValueError("Analysis-only mode does not use an engine opponent")
		if self.analysis_only and (self.initial_seconds is not None or self.increment_seconds):
			raise ValueError("Analysis-only mode does not use a game clock")
		if self.opponent is OpponentKind.ENGINE and (
			self.engine_options is None or not self.engine_options.path or not self.engine_options.path.strip()
		):
			raise ValueError("Choose an engine executable before starting a computer game")
		if self.initial_seconds is not None and (
			isinstance(self.initial_seconds, bool)
			or not isinstance(self.initial_seconds, (int, float))
			or not math.isfinite(self.initial_seconds)
			or self.initial_seconds <= 0
		):
			raise ValueError("Clock initial time must be a finite number greater than zero")
		if (
			isinstance(self.increment_seconds, bool)
			or not isinstance(self.increment_seconds, (int, float))
			or not math.isfinite(self.increment_seconds)
			or self.increment_seconds < 0
		):
			raise ValueError("Clock increment must be a finite non-negative number")
		if self.increment_seconds and self.initial_seconds is None:
			raise ValueError("Clock increment requires an initial time")
		if not self.white_name.strip() or not self.black_name.strip():
			raise ValueError("Player names must not be empty")

	def resolve_human_color(self, choose_white: Callable[[], bool] | None = None) -> str:
		if self.player_color is PlayerColor.RANDOM:
			chooser = choose_white or (lambda: secrets.choice((True, False)))
			return "white" if chooser() else "black"
		return self.player_color.value
