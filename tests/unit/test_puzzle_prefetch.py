from __future__ import annotations

from dataclasses import replace

from globalPlugins.accessibleLichess.accessible_lichess.puzzles.models import Puzzle, PuzzleSource
from globalPlugins.accessibleLichess.accessible_lichess.puzzles.prefetch import (
	PuzzlePrefetchQueue,
	PuzzleQueueKey,
)


def _puzzle(puzzle_id: str) -> Puzzle:
	return Puzzle(
		id=puzzle_id,
		game_id=None,
		fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		solution=("e2e4",),
		mode=PuzzleSource.TRAINING,
	)


def test_queue_is_bounded_and_deduplicates_recent_ids() -> None:
	queue = PuzzlePrefetchQueue(capacity=2)
	key = PuzzleQueueKey("alice", 3, "fork", "normal")
	ticket = queue.begin_prefetch(key)
	assert ticket is not None
	assert queue.complete(key, ticket, (_puzzle("one"), _puzzle("one"), _puzzle("two"), _puzzle("three")))

	assert queue.size == 2
	assert queue.take(key).id == "one"
	refill = queue.begin_prefetch(key, low_watermark=1)
	assert refill is not None
	queue.complete(key, refill, (_puzzle("one"), _puzzle("three"), _puzzle("four")))

	assert queue.size == 2
	assert queue.take(key).id == "two"
	assert queue.take(key).id == "three"


def test_filter_and_account_generation_change_fences_old_prefetch() -> None:
	queue = PuzzlePrefetchQueue()
	old_key = PuzzleQueueKey("alice", 3, "fork", "normal")
	old_ticket = queue.begin_prefetch(old_key)
	assert old_ticket is not None

	new_key = replace(old_key, account_id="bob")
	assert queue.take(new_key) is None
	assert not queue.complete(old_key, old_ticket, (_puzzle("old-account"),))
	new_ticket = queue.begin_prefetch(new_key)
	assert new_ticket is not None
	assert queue.complete(new_key, new_ticket, (_puzzle("new-account"),))
	assert queue.take(new_key).id == "new-account"


def test_theme_difficulty_and_mode_changes_discard_incompatible_items() -> None:
	queue = PuzzlePrefetchQueue()
	key = PuzzleQueueKey("alice", 3, "fork", "normal")
	ticket = queue.begin_prefetch(key)
	assert ticket is not None
	assert queue.complete(key, ticket, (_puzzle("fork-normal"),))

	for changed_key in (
		replace(key, angle="pin"),
		replace(key, difficulty="harder"),
		replace(key, mode="review"),
	):
		assert queue.take(changed_key) is None
		assert queue.size == 0


def test_invalidating_queue_rejects_inflight_completion() -> None:
	queue = PuzzlePrefetchQueue()
	key = PuzzleQueueKey("alice", 3, "fork", "normal")
	ticket = queue.begin_prefetch(key)
	assert ticket is not None
	queue.invalidate()

	assert not queue.complete(key, ticket, (_puzzle("stale"),))
	assert queue.size == 0
