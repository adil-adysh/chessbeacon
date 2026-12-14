from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class PuzzleSource(str, Enum):
	DAILY = "daily"
	TRAINING = "training"
	REPLAY = "replay"
	ID = "id"
	OFFLINE = "offline"


class PuzzleTrainingMode(str, Enum):
	INDEPENDENT = "independent"
	PRACTICE = "practice"


@dataclass(frozen=True)
class Puzzle:
	"""Validated puzzle definition. None means the API omitted metadata."""

	id: str
	game_id: str | None
	fen: str
	solution: tuple[str, ...]
	rating: int | None = None
	rating_deviation: float | None = None
	plays: int | None = None
	themes: tuple[str, ...] = ()
	initial_ply: int | None = None
	last_move: str | None = None
	game_pgn: str | None = None
	mode: PuzzleSource = PuzzleSource.TRAINING
	angle: str | None = None
	popularity: int | None = None
	opening_tags: tuple[str, ...] = ()
	daily_date: str | None = None

@dataclass(frozen=True)
class PuzzleAttempt:
	"""Outcome facts for a single attempt; never contains speculative rating."""

	puzzle_id: str
	mode: PuzzleTrainingMode
	assisted: bool = False
	failed: bool = False
	completed: bool = False
	submission_state: str = "notSubmitted"


@dataclass(frozen=True)
class PuzzleReviewRequest:
	"""A reviewed puzzle position transferred to the shared analysis workspace."""

	puzzle_id: str
	pgn: str
