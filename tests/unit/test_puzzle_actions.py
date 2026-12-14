from __future__ import annotations

import chess
from globalPlugins.accessibleLichess.accessible_lichess.application.puzzle_actions import (
	PuzzleAction,
	puzzle_action_availability,
)
from globalPlugins.accessibleLichess.accessible_lichess.puzzles.models import Puzzle
from globalPlugins.accessibleLichess.accessible_lichess.puzzles.session import PuzzleSession


def test_solving_action_projection_exposes_only_relevant_controls() -> None:
	session = PuzzleSession(Puzzle("p1", None, chess.STARTING_FEN, ("e2e4",)))
	projection = puzzle_action_availability(session, loading=False)
	assert projection.visible == frozenset({
		PuzzleAction.SUBMIT_MOVE,
		PuzzleAction.SELECT_SQUARE,
		PuzzleAction.HINT,
		PuzzleAction.REVEAL,
		PuzzleAction.RETRY,
		PuzzleAction.NEXT,
	})
	assert projection.enabled == projection.visible
	assert projection.allows(PuzzleAction.SUBMIT_MOVE)


def test_loading_disables_visible_actions_and_failed_attempt_enables_review() -> None:
	session = PuzzleSession(Puzzle("p1", None, chess.STARTING_FEN, ("e2e4",)))
	session.play("d2d4")
	projection = puzzle_action_availability(session, loading=True)
	assert PuzzleAction.REVIEW in projection.visible
	assert not projection.enabled


def test_solved_and_closed_states_have_state_appropriate_actions() -> None:
	session = PuzzleSession(Puzzle("p1", None, chess.STARTING_FEN, ("e2e4",)))
	session.play("e2e4")
	projection = puzzle_action_availability(session, loading=False)
	assert PuzzleAction.REVIEW in projection.visible
	assert PuzzleAction.NEXT in projection.visible
	assert PuzzleAction.RETRY in projection.visible
	assert PuzzleAction.HINT not in projection.visible
	assert PuzzleAction.REVEAL not in projection.visible
	assert not projection.allows(PuzzleAction.SUBMIT_MOVE)
	assert not projection.allows(PuzzleAction.SELECT_SQUARE)
	session.close()
	assert not puzzle_action_availability(session, loading=False).visible
