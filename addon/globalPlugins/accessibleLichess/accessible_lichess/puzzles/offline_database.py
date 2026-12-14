"""Streaming access to an explicitly selected Lichess puzzle CSV export."""

from __future__ import annotations

import csv
import json
import math
import os
import random
import tempfile
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from urllib.parse import urlsplit

import chess

from .models import Puzzle, PuzzleSource

_FIELDS = (
	"PuzzleId", "FEN", "Moves", "Rating", "RatingDeviation", "Popularity", "NbPlays",
	"Themes", "GameUrl", "OpeningTags", "DailyDate",
)
_MAX_HISTORY = 10_000
_MAX_HISTORY_BYTES = 16 * 1024 * 1024
_MAX_CANDIDATES = 100
_HISTORY_LOCKS: dict[str, threading.RLock] = {}
_HISTORY_LOCKS_GUARD = threading.Lock()


class PuzzleDatabaseError(ValueError):
	"""Selected puzzle database cannot be read safely."""


class CompressedPuzzleDatabaseError(PuzzleDatabaseError):
	"""A compressed CSV needs to be decompressed before import."""


class OfflinePuzzleOutcome(str, Enum):
	UNATTEMPTED = "unattempted"
	SKIPPED = "skipped"
	SOLVED = "solved"
	COMPLETED_AFTER_MISTAKE = "completedAfterMistake"
	ASSISTED = "assisted"
	FAILED = "failed"
	LEGACY_UNCLASSIFIED = "legacyUnclassified"


@dataclass(frozen=True)
class PuzzleDatabaseInfo:
	path: Path
	rows: int


@dataclass(frozen=True)
class OfflinePuzzleStats:
	attempts: int
	solved: int
	assisted: int
	failed: int
	by_theme: tuple[tuple[str, int, int], ...]
	skipped: int = 0
	unattempted: int = 0
	completed_after_mistake: int = 0
	legacy_unclassified: int = 0


class OfflinePuzzleDatabase:
	"""Read the public CSV without retaining its millions of rows in memory.

	The user's selected file remains at its original location. Import performs a
	streaming schema and row scan; puzzle selection samples a bounded set.
	"""

	def __init__(self, path: str | Path):
		self.path = Path(path)
		self._cache_key: tuple[str, int, int, str, int, int] | None = None
		self._puzzle_cache: list[Puzzle] = []

	@staticmethod
	def inspect(path: str | Path, *, cancel_event: threading.Event | None = None) -> PuzzleDatabaseInfo:
		database_path = Path(path).expanduser()
		if database_path.suffix.casefold() == ".zst":
			raise CompressedPuzzleDatabaseError(
				"Decompress the .zst puzzle export to CSV before importing it."
			)
		if database_path.suffix.casefold() != ".csv" or not database_path.is_file():
			raise PuzzleDatabaseError("Choose an existing uncompressed Lichess puzzle CSV file.")
		try:
			with database_path.open("r", encoding="utf-8-sig", newline="") as source:
				reader = csv.DictReader(source)
				if tuple(reader.fieldnames or ()) != _FIELDS:
					raise PuzzleDatabaseError("The CSV columns do not match the Lichess puzzle database format.")
				count = 0
				for row in reader:
					if cancel_event is not None and cancel_event.is_set():
						raise PuzzleDatabaseError("Puzzle database import was cancelled.")
					if row.get("PuzzleId") and row.get("FEN") and row.get("Moves"):
						count += 1
		except (OSError, UnicodeError, csv.Error) as error:
			raise PuzzleDatabaseError(f"Could not read the puzzle CSV: {error}") from error
		if count == 0:
			raise PuzzleDatabaseError("The puzzle CSV contains no usable puzzle rows.")
		return PuzzleDatabaseInfo(database_path.resolve(), count)

	def random_puzzle(
		self,
		*,
		theme: str = "mix",
		minimum_rating: int = 0,
		maximum_rating: int = 4000,
		rng: random.Random | None = None,
		candidate_limit: int = 20,
		cancel_event: threading.Event | None = None,
	) -> Puzzle:
		if not 0 <= minimum_rating <= maximum_rating <= 4000:
			raise ValueError("Puzzle rating range must be between 0 and 4000")
		if not theme or any(character.isspace() for character in theme):
			raise ValueError("Puzzle theme must be a Lichess theme slug or mix")
		if not 1 <= candidate_limit <= _MAX_CANDIDATES:
			raise ValueError(f"Candidate limit must be from 1 to {_MAX_CANDIDATES}")
		try:
			stat = self.path.stat()
		except OSError as error:
			raise PuzzleDatabaseError(f"Could not access the puzzle CSV: {error}") from error
		cache_key = (theme, minimum_rating, maximum_rating, str(self.path.resolve()), stat.st_size, stat.st_mtime_ns)
		if self._cache_key == cache_key and self._puzzle_cache:
			return self._puzzle_cache.pop()
		random_source = rng or random.Random()
		reservoir: list[dict[str, str]] = []
		matches = 0
		try:
			with self.path.open("r", encoding="utf-8-sig", newline="") as source:
				reader = csv.DictReader(source)
				if tuple(reader.fieldnames or ()) != _FIELDS:
					raise PuzzleDatabaseError("The CSV columns do not match the Lichess puzzle database format.")
				for row in reader:
					if cancel_event is not None and cancel_event.is_set():
						raise PuzzleDatabaseError("Offline puzzle selection was cancelled.")
					if not _matches(row, theme, minimum_rating, maximum_rating):
						continue
					matches += 1
					candidate = {field: row.get(field, "") or "" for field in _FIELDS}
					if len(reservoir) < candidate_limit:
						reservoir.append(candidate)
					else:
						slot = random_source.randrange(matches)
						if slot < candidate_limit:
							reservoir[slot] = candidate
		except (OSError, UnicodeError, csv.Error) as error:
			raise PuzzleDatabaseError(f"Could not scan the puzzle CSV: {error}") from error
		if not reservoir:
			raise PuzzleDatabaseError("No offline puzzles match that theme and rating range.")
		random_source.shuffle(reservoir)
		valid_puzzles: list[Puzzle] = []
		last_error: PuzzleDatabaseError | None = None
		for row in reservoir:
			try:
				puzzle = _puzzle_from_row(row)
				if all(item.id != puzzle.id for item in valid_puzzles):
					valid_puzzles.append(puzzle)
			except PuzzleDatabaseError as error:
				last_error = error
		if not valid_puzzles:
			if last_error is not None:
				# The bounded sample can land on malformed rows. Scan only this rare
				# fallback path so a bad sample cannot hide valid puzzles elsewhere.
				try:
					with self.path.open("r", encoding="utf-8-sig", newline="") as source:
						reader = csv.DictReader(source)
						for row in reader:
							if cancel_event is not None and cancel_event.is_set():
								raise PuzzleDatabaseError("Offline puzzle selection was cancelled.")
							if _matches(row, theme, minimum_rating, maximum_rating):
								try:
									puzzle = _puzzle_from_row({field: row.get(field, "") or "" for field in _FIELDS})
								except PuzzleDatabaseError:
									continue
								self._cache_key = cache_key
								self._puzzle_cache = [puzzle]
								return self._puzzle_cache.pop()
				except (OSError, UnicodeError, csv.Error) as error:
					raise PuzzleDatabaseError(f"Could not scan the puzzle CSV: {error}") from error
				raise PuzzleDatabaseError("Matching database rows could not be reconstructed as legal puzzles.") from last_error
			raise PuzzleDatabaseError("No valid offline puzzle was found.")
		self._cache_key = cache_key
		self._puzzle_cache = valid_puzzles
		return self._puzzle_cache.pop()

	def by_id(self, puzzle_id: str, *, cancel_event: threading.Event | None = None) -> Puzzle:
		if puzzle_id.startswith("local:"):
			puzzle_id = puzzle_id.removeprefix("local:")
		if not puzzle_id or any(character in puzzle_id for character in "\\/\0"):
			raise ValueError("Invalid offline puzzle ID")
		try:
			with self.path.open("r", encoding="utf-8-sig", newline="") as source:
				reader = csv.DictReader(source)
				if tuple(reader.fieldnames or ()) != _FIELDS:
					raise PuzzleDatabaseError("The CSV columns do not match the Lichess puzzle database format.")
				for row in reader:
					if cancel_event is not None and cancel_event.is_set():
						raise PuzzleDatabaseError("Offline puzzle lookup was cancelled.")
					if row.get("PuzzleId") == puzzle_id:
						return _puzzle_from_row({field: row.get(field, "") or "" for field in _FIELDS})
		except (OSError, UnicodeError, csv.Error) as error:
			raise PuzzleDatabaseError(f"Could not search the puzzle CSV: {error}") from error
		raise PuzzleDatabaseError("That puzzle ID was not found in the imported database.")


class OfflinePuzzleHistory:
	"""Account-independent, bounded local attempt history stored as JSON."""

	def __init__(self, path: str | Path):
		self.path = Path(path).resolve()
		with _HISTORY_LOCKS_GUARD:
			self._lock = _HISTORY_LOCKS.setdefault(str(self.path), threading.RLock())

	def record(
		self,
		puzzle: Puzzle,
		*,
		attempt_id: str,
		solved: bool,
		assisted: bool,
		failed: bool,
		outcome: OfflinePuzzleOutcome | None = None,
	) -> bool:
		if puzzle.mode is not PuzzleSource.OFFLINE:
			raise ValueError("Only offline puzzle attempts belong in local history")
		if not attempt_id or len(attempt_id) > 128:
			raise ValueError("Offline attempt ID is invalid")
		if len(puzzle.themes) > 64 or any(len(theme) > 100 for theme in puzzle.themes):
			raise ValueError("Offline puzzle metadata exceeds the local history limit")
		if outcome is None:
			outcome = _outcome_from_flags(solved=solved, assisted=assisted, failed=failed)
		if not isinstance(outcome, OfflinePuzzleOutcome):
			try:
				outcome = OfflinePuzzleOutcome(outcome)
			except ValueError as error:
				raise ValueError("Offline puzzle outcome is invalid") from error
		with self._lock:
			rows = list(self._read())
			if any(row.get("attemptId") == attempt_id for row in rows):
				return False
			rows.append({
				"attemptId": attempt_id,
				"puzzleId": puzzle.id,
				"themes": list(puzzle.themes),
				"rating": puzzle.rating,
				"solved": bool(solved),
				"assisted": bool(assisted),
				"failed": bool(failed),
				"outcome": outcome.value,
				"recordedAt": int(time.time() * 1000),
			})
			self._write(rows[-_MAX_HISTORY:])
			return True

	def summary(self) -> OfflinePuzzleStats:
		with self._lock:
			rows = tuple(self._read())
		outcomes = tuple(_history_outcome(row) for row in rows)
		solved = sum(row["solved"] for row in rows)
		assisted = sum(row["assisted"] for row in rows)
		failed = sum(
			row["failed"] and outcome is not OfflinePuzzleOutcome.LEGACY_UNCLASSIFIED
			for row, outcome in zip(rows, outcomes, strict=True)
		)
		attempts = sum(outcome is not OfflinePuzzleOutcome.UNATTEMPTED for outcome in outcomes)
		skipped = sum(outcome is OfflinePuzzleOutcome.SKIPPED for outcome in outcomes)
		unattempted = sum(outcome is OfflinePuzzleOutcome.UNATTEMPTED for outcome in outcomes)
		completed_after_mistake = sum(
			outcome is OfflinePuzzleOutcome.COMPLETED_AFTER_MISTAKE for outcome in outcomes
		)
		legacy_unclassified = sum(outcome is OfflinePuzzleOutcome.LEGACY_UNCLASSIFIED for outcome in outcomes)
		themes: dict[str, list[int]] = {}
		for row, outcome in zip(rows, outcomes, strict=True):
			if outcome is OfflinePuzzleOutcome.UNATTEMPTED:
				continue
			for theme in row["themes"]:
				values = themes.setdefault(theme, [0, 0])
				values[0] += 1
				values[1] += int(row["solved"] and not row["assisted"] and not row["failed"])
		return OfflinePuzzleStats(attempts, solved, assisted, failed, tuple(
			(sorted_theme, values[0], values[1])
			for sorted_theme, values in sorted(themes.items(), key=lambda item: item[0].casefold())
		), skipped, unattempted, completed_after_mistake, legacy_unclassified)

	def mistake_ids(self) -> tuple[str, ...]:
		with self._lock:
			rows = reversed(tuple(self._read()))
			seen: set[str] = set()
			result: list[str] = []
			for row in rows:
				puzzle_id = row["puzzleId"]
				if puzzle_id in seen:
					continue
				outcome = _history_outcome(row)
				if outcome in {OfflinePuzzleOutcome.UNATTEMPTED, OfflinePuzzleOutcome.SKIPPED}:
					continue
				seen.add(puzzle_id)
				if outcome in {
					OfflinePuzzleOutcome.FAILED,
					OfflinePuzzleOutcome.COMPLETED_AFTER_MISTAKE,
					OfflinePuzzleOutcome.ASSISTED,
				}:
					result.append(puzzle_id)
		return tuple(result)

	def _read(self) -> Iterable[dict]:
		if not self.path.exists():
			return ()
		try:
			with self.path.open("rb") as stream:
				encoded = stream.read(_MAX_HISTORY_BYTES + 1)
			if len(encoded) > _MAX_HISTORY_BYTES:
				raise PuzzleDatabaseError("Local puzzle history exceeds the supported size limit.")
			data = json.loads(encoded.decode("utf-8"))
		except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as error:
			raise PuzzleDatabaseError("Local puzzle history could not be read.") from error
		if not isinstance(data, list):
			raise PuzzleDatabaseError("Local puzzle history has an invalid format.")
		rows: list[dict] = []
		for row in data[-_MAX_HISTORY:]:
			if not _valid_history_row(row):
				continue
			if "outcome" not in row:
				row = dict(row)
				row["outcome"] = _legacy_outcome_from_flags(
					solved=row["solved"], assisted=row["assisted"], failed=row["failed"]
				).value
			rows.append(row)
		return tuple(rows)

	def _write(self, rows: list[dict]) -> None:
		encoded = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
		if len(encoded.encode("utf-8")) > _MAX_HISTORY_BYTES:
			raise PuzzleDatabaseError("Local puzzle history exceeds the supported size limit.")
		self.path.parent.mkdir(parents=True, exist_ok=True)
		fd, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent)
		try:
			with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
				stream.write(encoded)
				stream.flush()
				os.fsync(stream.fileno())
			os.replace(temporary, self.path)
		except BaseException:
			try:
				os.unlink(temporary)
			except OSError:
				pass
			raise


def _matches(row: dict[str, str], theme: str, minimum_rating: int, maximum_rating: int) -> bool:
	try:
		rating = int(row.get("Rating", ""))
	except (TypeError, ValueError):
		return False
	if not minimum_rating <= rating <= maximum_rating:
		return False
	themes = (row.get("Themes") or "").split()
	return theme == "mix" or theme in themes


def _puzzle_from_row(row: dict[str, str]) -> Puzzle:
	try:
		puzzle_id = row["PuzzleId"].strip()
		board = chess.Board(row["FEN"].strip())
		moves = row["Moves"].split()
		if not puzzle_id or len(moves) < 2 or not board.is_valid():
			raise ValueError("missing puzzle data")
		parsed_moves = tuple(chess.Move.from_uci(move) for move in moves)
		if any(move not in board.legal_moves for move in parsed_moves[:1]):
			raise ValueError("illegal opponent move")
		opponent_move = parsed_moves[0]
		board.push(opponent_move)
		solver_fen = board.fen()
		for move in parsed_moves[1:]:
			if move not in board.legal_moves:
				raise ValueError("illegal solution move")
			board.push(move)
		solution = tuple(move.uci() for move in parsed_moves[1:])
		game_url = urlsplit(row["GameUrl"].strip())
		game_id = next((part for part in game_url.path.split("/") if part), None)
		rating = _optional_int(row["Rating"])
		deviation = _optional_float(row["RatingDeviation"])
		plays = _optional_int(row["NbPlays"])
		return Puzzle(
			id=f"local:{puzzle_id}",
			game_id=game_id,
			fen=solver_fen,
			solution=solution,
			rating=rating,
			rating_deviation=deviation,
			plays=plays,
			themes=tuple(row["Themes"].split()),
			last_move=opponent_move.uci(),
			mode=PuzzleSource.OFFLINE,
			popularity=_optional_int(row["Popularity"]),
			opening_tags=tuple(row["OpeningTags"].split()),
			daily_date=row["DailyDate"].strip() or None,
		)
	except (KeyError, TypeError, ValueError, AssertionError) as error:
		raise PuzzleDatabaseError("Puzzle database row is malformed or illegal.") from error


def _optional_int(value: str) -> int | None:
	try:
		return int(value)
	except (TypeError, ValueError):
		return None


def _optional_float(value: str) -> float | None:
	try:
		result = float(value)
		return result if math.isfinite(result) else None
	except (TypeError, ValueError):
		return None


def _valid_history_row(row: object) -> bool:
	return (
		isinstance(row, dict)
		and isinstance(row.get("attemptId"), str)
		and isinstance(row.get("puzzleId"), str)
		and isinstance(row.get("themes"), list)
		and all(isinstance(theme, str) for theme in row["themes"])
		and isinstance(row.get("solved"), bool)
		and isinstance(row.get("assisted"), bool)
		and isinstance(row.get("failed"), bool)
		and isinstance(row.get("recordedAt"), int)
		and (
			"outcome" not in row
			or isinstance(row.get("outcome"), str)
			and row["outcome"] in {outcome.value for outcome in OfflinePuzzleOutcome}
		)
	)


def _outcome_from_flags(*, solved: bool, assisted: bool, failed: bool) -> OfflinePuzzleOutcome:
	if assisted:
		return OfflinePuzzleOutcome.ASSISTED
	if solved and failed:
		return OfflinePuzzleOutcome.COMPLETED_AFTER_MISTAKE
	if solved:
		return OfflinePuzzleOutcome.SOLVED
	if failed:
		return OfflinePuzzleOutcome.FAILED
	return OfflinePuzzleOutcome.UNATTEMPTED


def classify_offline_outcome(
	*, solved: bool, assisted: bool, failed: bool, interacted: bool
) -> OfflinePuzzleOutcome:
	"""Classify one local attempt without turning an opened puzzle into a failure."""
	if assisted:
		return OfflinePuzzleOutcome.ASSISTED
	if solved and failed:
		return OfflinePuzzleOutcome.COMPLETED_AFTER_MISTAKE
	if solved:
		return OfflinePuzzleOutcome.SOLVED
	if failed:
		return OfflinePuzzleOutcome.FAILED
	return OfflinePuzzleOutcome.SKIPPED if interacted else OfflinePuzzleOutcome.UNATTEMPTED


def _history_outcome(row: dict) -> OfflinePuzzleOutcome:
	try:
		return OfflinePuzzleOutcome(row.get("outcome"))
	except ValueError:
		return _legacy_outcome_from_flags(
			solved=row["solved"], assisted=row["assisted"], failed=row["failed"]
		)


def _legacy_outcome_from_flags(*, solved: bool, assisted: bool, failed: bool) -> OfflinePuzzleOutcome:
	if assisted:
		return OfflinePuzzleOutcome.ASSISTED
	if solved and failed:
		return OfflinePuzzleOutcome.COMPLETED_AFTER_MISTAKE
	if solved:
		return OfflinePuzzleOutcome.SOLVED
	if failed:
		# Earlier builds marked every unfinished exit failed, including untouched opens.
		return OfflinePuzzleOutcome.LEGACY_UNCLASSIFIED
	return OfflinePuzzleOutcome.UNATTEMPTED
