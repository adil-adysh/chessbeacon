"""Quick pairing presets and matchmaking configuration shared by Play Online.

The official Board API only matches rapid and classical clocks for public
seeks. The presets below cover the Lichess lobby list; presets the Board API
cannot serve are marked as browser fallbacks instead of being offered as broken
native actions.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

__all__ = [
	"PRESETS",
	"BoardSeekSupport",
	"MatchmakingConfig",
	"MatchmakingMode",
	"MatchmakingPreset",
	"board_seek_support",
	"config_from_preset",
	"format_config_summary",
	"format_preset_announcement",
	"validate_config",
]


class MatchmakingMode(str, Enum):
	REAL_TIME = "realTime"
	CORRESPONDENCE = "correspondence"


class BoardSeekSupport(str, Enum):
	NATIVE = "native"
	LOBBY_ONLY = "lobbyOnly"


#: Days-per-move values accepted by the documented seek and challenge forms.
CORRESPONDENCE_DAYS = (1, 2, 3, 5, 7, 10, 14)


@dataclass(frozen=True)
class MatchmakingPreset:
	key: str
	speed: str
	minutes: int
	increment: int

	@property
	def label(self) -> str:
		return f"{self.speed.capitalize()} {self.minutes}+{self.increment}"

	@property
	def clock_seconds(self) -> int:
		return self.minutes * 60

	@property
	def support(self) -> BoardSeekSupport:
		return board_seek_support(self.minutes, self.increment)


@dataclass(frozen=True)
class MatchmakingConfig:
	"""One validated game request, real-time or correspondence."""

	mode: MatchmakingMode = MatchmakingMode.REAL_TIME
	minutes: int = 10
	increment: int = 0
	days: int = 3
	rated: bool = True
	color: str = "random"
	rating_min: int = 0
	rating_max: int = 0

	@property
	def rating_range(self) -> tuple[int, int] | None:
		if (self.rating_min, self.rating_max) == (0, 0):
			return None
		return self.rating_min, self.rating_max


def board_seek_support(minutes: int, increment: int) -> BoardSeekSupport:
	"""Lichess Board seeks match rapid and classical clocks only."""
	if _estimated_seconds(minutes, increment) >= 480:
		return BoardSeekSupport.NATIVE
	return BoardSeekSupport.LOBBY_ONLY


def _estimated_seconds(minutes: int, increment: int) -> int:
	return minutes * 60 + increment * 40


def _build_presets() -> tuple[MatchmakingPreset, ...]:
	entries = (
		("bullet-1-0", "Bullet", 1, 0),
		("bullet-2-1", "Bullet", 2, 1),
		("blitz-3-0", "Blitz", 3, 0),
		("blitz-3-2", "Blitz", 3, 2),
		("blitz-5-0", "Blitz", 5, 0),
		("blitz-5-3", "Blitz", 5, 3),
		("rapid-10-0", "Rapid", 10, 0),
		("rapid-10-5", "Rapid", 10, 5),
		("rapid-15-10", "Rapid", 15, 10),
		("classical-30-0", "Classical", 30, 0),
		("classical-30-20", "Classical", 30, 20),
	)
	return tuple(MatchmakingPreset(*entry) for entry in entries)


PRESETS = _build_presets()


def preset_by_key(key: str) -> MatchmakingPreset | None:
	for preset in PRESETS:
		if preset.key == key:
			return preset
	return None


def config_from_preset(preset: MatchmakingPreset, *, rated: bool) -> MatchmakingConfig:
	return MatchmakingConfig(
		mode=MatchmakingMode.REAL_TIME,
		minutes=preset.minutes,
		increment=preset.increment,
		rated=rated,
	)


def validate_config(config: MatchmakingConfig) -> None:
	"""Raise ``ValueError`` with a user-safe reason for an invalid request."""
	if config.mode is MatchmakingMode.CORRESPONDENCE:
		if config.days not in CORRESPONDENCE_DAYS:
			raise ValueError("Choose 1, 2, 3, 5, 7, 10, or 14 days per move.")
	else:
		if not isinstance(config.minutes, int) or isinstance(config.minutes, bool) or not 1 <= config.minutes <= 180:
			raise ValueError("Choose an initial clock from 1 to 180 minutes.")
		if (
			not isinstance(config.increment, int)
			or isinstance(config.increment, bool)
			or not 0 <= config.increment <= 180
		):
			raise ValueError("Choose an increment from 0 to 180 seconds.")
		if config.minutes * 60 + config.increment * 40 < 480:
			raise ValueError(
				"Public Board matchmaking needs a rapid or classical clock. "
				"Use Quick pairing for a preset, or open the Lichess lobby."
			)
	if not isinstance(config.rated, bool):
		raise ValueError("Choose rated or casual.")
	if config.color not in {"random", "white", "black"}:
		raise ValueError("Choose random, white, or black.")
	minimum, maximum = config.rating_min, config.rating_max
	if (minimum, maximum) != (0, 0) and not 0 <= minimum <= maximum <= 4000:
		raise ValueError("Enter an ordered opponent rating range from 0 to 4000.")


_NUMBER_WORDS = {
	0: "zero", 1: "one", 2: "two", 3: "three", 4: "four", 5: "five",
	6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten",
	11: "eleven", 12: "twelve", 13: "thirteen", 14: "fourteen",
	15: "fifteen", 16: "sixteen", 17: "seventeen", 18: "eighteen",
	19: "nineteen", 20: "twenty", 30: "thirty", 40: "forty",
	45: "forty-five", 60: "sixty", 90: "ninety",
}


def _words(value: int) -> str:
	if value in _NUMBER_WORDS:
		return _NUMBER_WORDS[value]
	if 20 < value < 100:
		tens, ones = divmod(value, 10)
		return f"{_NUMBER_WORDS[tens * 10]}-{_NUMBER_WORDS[ones]}"
	return str(value)


def _clock_words(minutes: int, increment: int) -> str:
	clock = f"{_words(minutes)} minute{'s' if minutes != 1 else ''}"
	if increment:
		clock += f" plus {_words(increment)} second{'s' if increment != 1 else ''}"
	return clock


def format_preset_announcement(preset: MatchmakingPreset) -> str:
	"""One compact sentence for a quick pairing preset."""
	return f"{preset.speed}. {_clock_words(preset.minutes, preset.increment).capitalize()}."


def format_config_summary(config: MatchmakingConfig) -> str:
	"""Accessible summary used before starting a game search."""
	validate_config(config)
	parts = ["Standard chess", "rated" if config.rated else "casual"]
	if config.mode is MatchmakingMode.CORRESPONDENCE:
		parts.append(f"{_words(config.days)} days per move")
	else:
		parts.append(_clock_words(config.minutes, config.increment))
	parts.append(f"{config.color} color")
	rating_range = config.rating_range
	if rating_range is not None:
		parts.append(f"opponent rating {rating_range[0]} to {rating_range[1]}")
	return ". ".join(part[:1].upper() + part[1:] for part in parts) + "."
