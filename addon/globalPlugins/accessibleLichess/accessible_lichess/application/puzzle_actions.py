"""One state-based policy for puzzle action visibility and availability."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ..puzzles.session import PuzzleSession, PuzzleState


class PuzzleAction(str, Enum):
	SUBMIT_MOVE = "submitMove"
	SELECT_SQUARE = "selectSquare"
	HINT = "hint"
	REVEAL = "reveal"
	RETRY = "retry"
	NEXT = "next"
	REVIEW = "review"


@dataclass(frozen=True)
class PuzzleActionAvailability:
	visible: frozenset[PuzzleAction]
	enabled: frozenset[PuzzleAction]

	def allows(self, action: PuzzleAction) -> bool:
		return action in self.enabled


def puzzle_action_availability(
	session: PuzzleSession | None,
	*,
	loading: bool,
) -> PuzzleActionAvailability:
	"""Project the meaningful puzzle controls for the current attempt state."""
	if session is None or session.state is PuzzleState.CLOSED:
		return PuzzleActionAvailability(frozenset(), frozenset())
	visible = {PuzzleAction.RETRY, PuzzleAction.NEXT}
	if session.state is PuzzleState.SOLVING:
		visible.update((
			PuzzleAction.SUBMIT_MOVE,
			PuzzleAction.SELECT_SQUARE,
			PuzzleAction.HINT,
			PuzzleAction.REVEAL,
		))
	if (
		session.state in (PuzzleState.SOLVED, PuzzleState.REVEALED)
		or session.attempt.assisted
		or session.attempt.failed
	):
		visible.add(PuzzleAction.REVIEW)
	enabled = set() if loading else set(visible)
	return PuzzleActionAvailability(frozenset(visible), frozenset(enabled))
