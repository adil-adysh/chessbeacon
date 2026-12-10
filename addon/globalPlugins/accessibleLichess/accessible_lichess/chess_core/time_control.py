"""Parse PGN clock schedules independently of observed clock balances."""

from __future__ import annotations

import re
from dataclasses import dataclass

import chess.pgn

_PGN_STAGE = re.compile(r"(?:[1-9][0-9]*/)?[0-9]+(?:\+[0-9]+(?:\.[0-9]+)?[dD]?)?")
_CHAMPIONSHIP_TAG = re.compile(
	r"([0-9]+)['’]\s*/\s*([1-9][0-9]*)m\s*\+\s*([0-9]+)['’]\s*/\s*end"
	r"\s*,\s*([0-9]+)\s*/\s*move\s+from\s+move\s+([0-9]+)",
	re.IGNORECASE,
)


@dataclass(frozen=True)
class TimeControlStage:
	seconds: int
	moves: int
	increment: float
	delay: float


@dataclass(frozen=True)
class TimeControl:
	"""The rules per player. An empty schedule without an hourglass is untimed."""

	stages: tuple[TimeControlStage, ...] = ()
	hourglass_seconds: int | None = None

	def period_index(self, move_number: int) -> int:
		"""Find the period that governs one player's numbered move."""
		for index, stage in enumerate(self.stages[:-1]):
			if move_number <= stage.moves:
				return index
			move_number -= stage.moves
		if not self.stages:
			return 0
		last = self.stages[-1]
		repeats = (move_number - 1) // last.moves if last.moves else 0
		return len(self.stages) - 1 + repeats

	@property
	def supports_countdown_estimate(self) -> bool:
		return bool(self.stages) and not any(stage.delay for stage in self.stages)

	@property
	def untimed(self) -> bool:
		return not self.stages and self.hourglass_seconds is None

def parse_pgn_time_control(tag: str | None) -> TimeControl | None:
	"""Read standard PGN descriptors and the staged championship tag used by Lichess."""
	if not tag or len(tag) > 200:
		return None
	tag = tag.strip()
	if tag == "-":
		return TimeControl()
	if re.fullmatch(r"\*[1-9][0-9]*", tag):
		return TimeControl(hourglass_seconds=int(tag[1:]))
	if match := _CHAMPIONSHIP_TAG.fullmatch(tag):
		initial_minutes, moves, final_minutes, increment, increment_starts = map(int, match.groups())
		if increment_starts != moves + 1:
			return None
		tag = f"{moves}/{initial_minutes * 60}:{final_minutes * 60}+{increment}"
	parts = tag.split(":")
	if not all(_PGN_STAGE.fullmatch(part) for part in parts):
		return None
	try:
		parsed = chess.pgn.parse_time_control(tag)
	except ValueError:
		return None
	if any(part.time == 0 and part.increment == 0 and part.delay == 0 for part in parsed.parts):
		return None
	return TimeControl(tuple(
		TimeControlStage(part.time, part.moves, part.increment, part.delay) for part in parsed.parts
	))
