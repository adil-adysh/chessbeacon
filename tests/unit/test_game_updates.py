from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.application.game_updates import (
	GameUpdateKind,
	GameUpdateState,
	classify_game_update,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import (
	PositionRef,
	SourceIdentity,
)

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
AFTER_E5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"


def state(
	*,
	revision: int = 1,
	moves: tuple[str, ...] = (),
	fen: str = START,
	cursor: str = "live:0",
	history_available: bool = True,
	clocks: tuple[int | None, int | None] = (300, 300),
	metadata: tuple[str, ...] = (),
	result: str | None = None,
	connected: bool = True,
	source: str = "game-1",
) -> GameUpdateState:
	return GameUpdateState(
		PositionRef(SourceIdentity(source), cursor, fen, revision),
		revision,
		moves,
		history_available,
		clocks,
		metadata,
		result,
		connected,
	)


def test_initial_sync_has_no_confirmed_move_feedback() -> None:
	update = classify_game_update(None, state(moves=("e2e4",), fen=AFTER_E4, cursor="live:1"))

	assert update.kinds == frozenset({GameUpdateKind.INITIAL_SYNC})
	assert update.confirmed_moves == ()


def test_clock_only_update_preserves_position_and_classifies_clock_change() -> None:
	previous = state()
	current = state(revision=2, clocks=(299, 300))

	update = classify_game_update(previous, current)

	assert update.kinds == frozenset({GameUpdateKind.CLOCK_CHANGED, GameUpdateKind.CLOCK_ONLY})
	assert update.previous_position.same_analysis_target(update.current_position)


def test_one_and_multiple_confirmed_moves_are_distinguished() -> None:
	previous = state()
	one = state(revision=2, moves=("e2e4",), fen=AFTER_E4, cursor="live:1")
	two = state(revision=3, moves=("e2e4", "e7e5"), fen=AFTER_E5, cursor="live:2")

	assert classify_game_update(previous, one).confirmed_moves == ("e2e4",)
	assert GameUpdateKind.NEW_CONFIRMED_MOVE in classify_game_update(previous, one).kinds
	assert classify_game_update(previous, two).confirmed_moves == ("e2e4", "e7e5")
	assert GameUpdateKind.MULTIPLE_CONFIRMED_MOVES in classify_game_update(previous, two).kinds


def test_metadata_result_history_and_reconnect_are_explicit_changes() -> None:
	previous = state()
	metadata = classify_game_update(previous, state(revision=2, metadata=("title:GM",)))
	result = classify_game_update(previous, state(revision=3, result="draw"))
	history = classify_game_update(previous, state(revision=4, history_available=False))
	reconnect = classify_game_update(previous, state(revision=5), reconnected=True)

	assert GameUpdateKind.METADATA_ONLY in metadata.kinds
	assert GameUpdateKind.GAME_RESULT_CHANGED in result.kinds
	assert GameUpdateKind.HISTORY_AVAILABILITY_CHANGED in history.kinds
	assert GameUpdateKind.RECONNECTED in reconnect.kinds


def test_source_replacement_correction_duplicate_and_stale_updates_are_distinct() -> None:
	previous = state(revision=5, moves=("e2e4", "e7e5"), fen=AFTER_E5, cursor="live:2")
	correction = state(revision=6, moves=("d2d4",), fen=START, cursor="live:1")
	other = state(revision=6, source="game-2")

	assert GameUpdateKind.AUTHORITATIVE_HISTORY_CORRECTION in classify_game_update(previous, correction).kinds
	assert GameUpdateKind.SOURCE_REPLACED in classify_game_update(previous, other).kinds
	assert GameUpdateKind.DUPLICATE in classify_game_update(previous, previous).kinds
	assert GameUpdateKind.STALE in classify_game_update(previous, state(revision=4)).kinds


def test_move_and_result_can_be_reported_together() -> None:
	previous = state()
	current = state(revision=2, moves=("e2e4",), fen=AFTER_E4, cursor="live:1", result="win")

	update = classify_game_update(previous, current)

	assert GameUpdateKind.NEW_CONFIRMED_MOVE in update.kinds
	assert GameUpdateKind.GAME_RESULT_CHANGED in update.kinds
