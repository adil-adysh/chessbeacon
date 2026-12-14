from __future__ import annotations

import csv
import random

import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.puzzles.models import PuzzleSource
from globalPlugins.accessibleLichess.accessible_lichess.puzzles.offline_database import (
	CompressedPuzzleDatabaseError,
	OfflinePuzzleDatabase,
	OfflinePuzzleHistory,
	OfflinePuzzleOutcome,
	PuzzleDatabaseError,
	classify_offline_outcome,
)

FIELDS = (
	"PuzzleId", "FEN", "Moves", "Rating", "RatingDeviation", "Popularity", "NbPlays",
	"Themes", "GameUrl", "OpeningTags", "DailyDate",
)


@pytest.mark.parametrize(
	("solved", "assisted", "failed", "interacted", "expected"),
	[
		(False, False, False, False, OfflinePuzzleOutcome.UNATTEMPTED),
		(False, False, False, True, OfflinePuzzleOutcome.SKIPPED),
		(False, False, True, True, OfflinePuzzleOutcome.FAILED),
		(True, False, False, True, OfflinePuzzleOutcome.SOLVED),
		(True, False, True, True, OfflinePuzzleOutcome.COMPLETED_AFTER_MISTAKE),
		(True, True, True, True, OfflinePuzzleOutcome.ASSISTED),
	],
)
def test_offline_outcome_classification(
	solved: bool, assisted: bool, failed: bool, interacted: bool, expected: OfflinePuzzleOutcome
) -> None:
	assert classify_offline_outcome(
		solved=solved, assisted=assisted, failed=failed, interacted=interacted
	) is expected


def _write_database(path, rows) -> None:
	with path.open("w", encoding="utf-8", newline="") as stream:
		writer = csv.DictWriter(stream, fieldnames=FIELDS)
		writer.writeheader()
		writer.writerows(rows)


def _row(puzzle_id="p1", *, rating=1500, themes="fork middlegame"):
	return {
		"PuzzleId": puzzle_id,
		"FEN": chess.STARTING_FEN,
		"Moves": "e2e4 e7e5 g1f3",
		"Rating": str(rating),
		"RatingDeviation": "80",
		"Popularity": "97",
		"NbPlays": "43",
		"Themes": themes,
		"GameUrl": "https://lichess.org/game123/white#4",
		"OpeningTags": "Italian_Game",
		"DailyDate": "",
	}


def test_inspect_and_select_streaming_csv_reconstructs_solver_position(tmp_path) -> None:
	path = tmp_path / "puzzles.csv"
	_write_database(path, [_row(), _row("p2", rating=2200, themes="pin")])

	info = OfflinePuzzleDatabase.inspect(path)
	puzzle = OfflinePuzzleDatabase(path).random_puzzle(
		theme="fork", minimum_rating=1400, maximum_rating=1600, rng=random.Random(3)
	)
	board = chess.Board(puzzle.fen)
	assert info.rows == 2
	assert puzzle.id == "local:p1"
	assert puzzle.mode is PuzzleSource.OFFLINE
	assert board.turn == chess.BLACK
	assert puzzle.last_move == "e2e4"
	assert puzzle.solution == ("e7e5", "g1f3")
	assert puzzle.game_id == "game123"
	assert puzzle.popularity == 97
	assert puzzle.opening_tags == ("Italian_Game",)


def test_offline_database_filters_and_reports_missing_matches(tmp_path) -> None:
	path = tmp_path / "puzzles.csv"
	_write_database(path, [_row("a", rating=1200), _row("b", rating=1800, themes="pin")])
	database = OfflinePuzzleDatabase(path)
	assert database.random_puzzle(theme="mix", minimum_rating=1700, rng=random.Random(1)).id == "local:b"
	with pytest.raises(PuzzleDatabaseError, match="No offline puzzles"):
		database.random_puzzle(theme="fork", minimum_rating=2000)
	assert database.by_id("local:a").id == "local:a"
	with pytest.raises(ValueError, match="Candidate limit"):
		database.random_puzzle(candidate_limit=101)


def test_offline_database_skips_bad_rows_and_caches_bounded_samples(tmp_path) -> None:
	path = tmp_path / "puzzles.csv"
	bad = _row("bad")
	bad["FEN"] = "not a position"
	_write_database(path, [bad, _row("good1"), _row("good2")])
	database = OfflinePuzzleDatabase(path)
	selected = {
		database.random_puzzle(rng=random.Random(5)).id,
		database.random_puzzle(rng=random.Random(6)).id,
	}
	assert selected == {"local:good1", "local:good2"}


def test_offline_database_rejects_compressed_or_wrong_format_inputs(tmp_path) -> None:
	with pytest.raises(CompressedPuzzleDatabaseError, match="Decompress"):
		OfflinePuzzleDatabase.inspect(tmp_path / "lichess_db_puzzle.csv.zst")
	path = tmp_path / "wrong.csv"
	path.write_text("PuzzleId,FEN\np1,fen\n", encoding="utf-8")
	with pytest.raises(PuzzleDatabaseError, match="columns"):
		OfflinePuzzleDatabase.inspect(path)


def test_offline_history_keeps_stats_and_mistake_ids_separate(tmp_path) -> None:
	path = tmp_path / "history.json"
	# Use a validated puzzle built through the reader so the history only sees a
	# real offline source definition.
	database = tmp_path / "puzzles.csv"
	_write_database(database, [_row("p1"), _row("p2", themes="pin")])
	first_puzzle = OfflinePuzzleDatabase(database).by_id("p1")
	second_puzzle = OfflinePuzzleDatabase(database).by_id("p2")
	history = OfflinePuzzleHistory(path)
	assert history.record(first_puzzle, attempt_id="attempt-1", solved=True, assisted=False, failed=True)
	assert not OfflinePuzzleHistory(path).record(
		first_puzzle, attempt_id="attempt-1", solved=True, assisted=False, failed=True
	)
	history.record(second_puzzle, attempt_id="attempt-2", solved=False, assisted=True, failed=True)

	stats = history.summary()
	assert (stats.attempts, stats.solved, stats.assisted, stats.failed) == (2, 1, 1, 2)
	assert stats.completed_after_mistake == 1
	assert history.mistake_ids() == ("local:p2", "local:p1")
	assert OfflinePuzzleHistory(path).summary() == stats


def test_offline_history_distinguishes_unattempted_skipped_and_failed(tmp_path) -> None:
	database = tmp_path / "puzzles.csv"
	_write_database(database, [_row("untouched"), _row("explored"), _row("wrong")])
	puzzles = OfflinePuzzleDatabase(database)
	history = OfflinePuzzleHistory(tmp_path / "history.json")
	history.record(
		puzzles.by_id("untouched"), attempt_id="untouched", solved=False, assisted=False, failed=False,
		outcome=OfflinePuzzleOutcome.UNATTEMPTED,
	)
	history.record(
		puzzles.by_id("explored"), attempt_id="explored", solved=False, assisted=False, failed=False,
		outcome=OfflinePuzzleOutcome.SKIPPED,
	)
	history.record(
		puzzles.by_id("wrong"), attempt_id="wrong", solved=False, assisted=False, failed=True,
		outcome=OfflinePuzzleOutcome.FAILED,
	)
	history.record(
		puzzles.by_id("wrong"), attempt_id="skip-after-wrong", solved=False, assisted=False, failed=False,
		outcome=OfflinePuzzleOutcome.SKIPPED,
	)

	stats = history.summary()
	assert (stats.attempts, stats.skipped, stats.unattempted, stats.failed) == (3, 2, 1, 1)
	assert history.mistake_ids() == ("local:wrong",)


def test_legacy_incomplete_history_is_unclassified_instead_of_a_verified_mistake(tmp_path) -> None:
	path = tmp_path / "history.json"
	path.write_text(
		'[{"attemptId":"old","puzzleId":"local:opened","themes":["fork"],"rating":1500,'
		'"solved":false,"assisted":false,"failed":true,"recordedAt":1}]',
		encoding="utf-8",
	)

	stats = OfflinePuzzleHistory(path).summary()
	assert stats.attempts == 1
	assert stats.legacy_unclassified == 1
	assert stats.failed == 0
	assert OfflinePuzzleHistory(path).mistake_ids() == ()


def test_offline_history_rejects_unbounded_corrupt_file(tmp_path) -> None:
	path = tmp_path / "history.json"
	path.write_text(" " * (16 * 1024 * 1024 + 1), encoding="utf-8")
	with pytest.raises(PuzzleDatabaseError, match="size limit"):
		OfflinePuzzleHistory(path).summary()
