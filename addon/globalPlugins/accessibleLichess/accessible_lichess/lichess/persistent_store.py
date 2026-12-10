"""redb-backed persistent local storage with safe in-memory fallback for ChessBeacon."""

from __future__ import annotations

import copy
import json
import os
import struct
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from ..application.broadcast_models import (
	BroadcastGameStatus,
	BroadcastGameSummary,
	BroadcastPlayer,
	BroadcastRound,
	BroadcastRoundDetails,
	BroadcastSearchPage,
	BroadcastTournament,
	MetadataCompleteness,
)
from ..application.lichess_platform import (
	CompletedGameFilter,
	CompletedGameSort,
	CompletedGameSummary,
	CompletedGameSyncCursor,
	filter_and_sort_completed_games,
)

SCHEMA_VERSION = 1
_DEFAULT_MAX_BYTES = 32 * 1024 * 1024
_EXPORT_HEADER = struct.Struct(">ddQ")
_TS_MAX = (1 << 63) - 1


@dataclass(frozen=True)
class StoredDatasetRecord:
	"""Persisted dataset envelope returned by PersistentLichessStore."""

	namespace: str
	dataset_key: str
	dataset_kind: str
	payload: object
	revision: int
	fetched_at: float
	expires_at: float
	max_retain_until: float | None


@dataclass(frozen=True)
class StoredAccountProfile:
	"""Non-secret cached Lichess account profile (never stores tokens)."""

	account_id: str
	username: str
	granted_scopes: frozenset[str]
	last_verified_at: float | None


class _SchemaVersionMismatchError(RuntimeError):
	"""Raised when an existing redb file declares a newer unsupported schema version."""


class StorageNotReadyError(RuntimeError):
	"""Raised when storage is accessed before initialization completes."""


class StorageReadiness(str, Enum):
	"""Explicit initialization and shutdown readiness states for persistent storage."""

	NOT_INITIALIZED = "notInitialized"
	INITIALIZING = "initializing"
	READY = "ready"
	DEGRADED_TO_MEMORY = "degradedToMemory"
	FAILED = "failed"
	CLOSING = "closing"
	CLOSED = "closed"


@dataclass(frozen=True)
class GamePageCursor:
	"""Stable keyset boundary for local completed-game pagination."""

	sort: CompletedGameSort
	last_move_at_ms: int
	created_at_ms: int
	opponent_name: str
	game_id: str


@dataclass(frozen=True)
class CompletedGamesPage:
	"""Bounded local query page from PersistentLichessStore."""

	items: tuple[CompletedGameSummary, ...]
	total_downloaded: int
	has_more_local: bool
	next_cursor: GamePageCursor | None = None
	offset: int = 0


def _account_namespace(account_id: str | None) -> str:
	if account_id is None or not account_id.strip():
		return "public"
	return f"account:{account_id.strip()}"


def _len_prefix(value: str) -> str:
	return f"{len(value):04x}:{value}"


def _ns_key(scope: str, item_id: str) -> str:
	return f"{_len_prefix(scope)}\x00{item_id}"


def _scope_prefix_bounds(scope: str) -> tuple[str, str]:
	prefix = f"{_len_prefix(scope)}\x00"
	end = f"{_len_prefix(scope)}\x01"
	return prefix, end


def _ts_hex(ms: int) -> str:
	clamped = max(0, min(_TS_MAX, int(ms)))
	return f"{clamped:016x}"


def _lru_key(accessed_at: float, kind: str, item_key: str) -> str:
	ts_ms = _ts_hex(int(max(0.0, accessed_at) * 1000.0))
	return f"{ts_ms}\x00{kind}\x00{item_key}"


def _inv_ts_hex(ms: int) -> str:
	clamped = max(0, min(_TS_MAX, int(ms)))
	return f"{(_TS_MAX - clamped):016x}"


def _date_index_key(account_id: str, game: CompletedGameSummary) -> str:
	# Invert timestamps so forward B-tree range order yields most-recent-first with ascending game_id tie-break.
	return (
		f"{_len_prefix(account_id)}\x00"
		f"{_inv_ts_hex(game.last_move_at_ms)}\x00"
		f"{_inv_ts_hex(game.created_at_ms)}\x00"
		f"{game.game_id}"
	)


def _opponent_index_key(account_id: str, game: CompletedGameSummary) -> str:
	return (
		f"{_len_prefix(account_id)}\x00"
		f"{game.opponent_name.casefold()}\x00"
		f"{_ts_hex(game.last_move_at_ms)}\x00"
		f"{game.game_id}"
	)


def _serialize_tournament(event: BroadcastTournament) -> dict[str, object]:
	return {
		"id": event.id,
		"name": event.name,
		"slug": event.slug,
		"url": event.url,
		"description": event.description,
		"dates": list(event.dates),
		"default_round_id": event.default_round_id,
		"metadata_completeness": event.metadata_completeness.value,
		"rounds": [
			{
				"id": r.id,
				"name": r.name,
				"slug": r.slug,
				"url": r.url,
				"ongoing": r.ongoing,
				"starts_at": r.starts_at,
				"finished_at": r.finished_at,
				"awaiting_previous_round": r.awaiting_previous_round,
			}
			for r in event.rounds
		],
	}


def _deserialize_round(data: dict[str, object]) -> BroadcastRound:
	return BroadcastRound(
		id=str(data["id"]),
		name=str(data["name"]),
		slug=str(data.get("slug") or ""),
		url=str(data.get("url") or ""),
		ongoing=bool(data.get("ongoing", False)),
		starts_at=int(data["starts_at"]) if data.get("starts_at") is not None else None,
		finished_at=int(data["finished_at"]) if data.get("finished_at") is not None else None,
		awaiting_previous_round=bool(data.get("awaiting_previous_round", False)),
	)


def _deserialize_tournament(data: dict[str, object]) -> BroadcastTournament:
	rounds_raw = data.get("rounds") or ()
	rounds = tuple(_deserialize_round(item) for item in rounds_raw if isinstance(item, dict))
	dates_raw = data.get("dates") or ()
	dates = tuple(int(item) for item in dates_raw if item is not None)
	completeness_raw = str(data.get("metadata_completeness") or MetadataCompleteness.COMPLETE.value)
	return BroadcastTournament(
		id=str(data["id"]),
		name=str(data["name"]),
		slug=str(data.get("slug") or ""),
		url=str(data.get("url") or ""),
		rounds=rounds,
		dates=dates,
		description=str(data["description"]) if data.get("description") is not None else None,
		default_round_id=str(data["default_round_id"]) if data.get("default_round_id") is not None else None,
		metadata_completeness=MetadataCompleteness(completeness_raw),
	)


def _serialize_player(player: BroadcastPlayer) -> dict[str, object]:
	return {
		"name": player.name,
		"title": player.title,
		"rating": player.rating,
		"fide_id": player.fide_id,
		"federation": player.federation,
	}


def _deserialize_player(data: dict[str, object]) -> BroadcastPlayer:
	return BroadcastPlayer(
		name=str(data["name"]) if data.get("name") is not None else None,
		title=str(data["title"]) if data.get("title") is not None else None,
		rating=int(data["rating"]) if data.get("rating") is not None else None,
		fide_id=int(data["fide_id"]) if data.get("fide_id") is not None else None,
		federation=str(data["federation"]) if data.get("federation") is not None else None,
	)


def _serialize_round_details(details: BroadcastRoundDetails) -> dict[str, object]:
	return {
		"round": {
			"id": details.round.id,
			"name": details.round.name,
			"slug": details.round.slug,
			"url": details.round.url,
			"ongoing": details.round.ongoing,
			"starts_at": details.round.starts_at,
			"finished_at": details.round.finished_at,
			"awaiting_previous_round": details.round.awaiting_previous_round,
		},
		"metadata_completeness": details.metadata_completeness.value,
		"games": [
			{
				"game_id": game.game_id,
				"white": _serialize_player(game.white),
				"black": _serialize_player(game.black),
				"status": game.status.value,
				"board_number": game.board_number,
				"white_clock_centiseconds": game.white_clock_centiseconds,
				"black_clock_centiseconds": game.black_clock_centiseconds,
				"think_time_raw": game.think_time_raw,
				"last_move": game.last_move,
				"fen": game.fen,
				"metadata_completeness": game.metadata_completeness.value,
			}
			for game in details.games
		],
	}


def _deserialize_round_details(data: dict[str, object]) -> BroadcastRoundDetails:
	round_info = _deserialize_round(dict(data["round"]))  # type: ignore[arg-type]
	games: list[BroadcastGameSummary] = []
	for item in data.get("games") or ():  # type: ignore[union-attr]
		if not isinstance(item, dict):
			continue
		white = _deserialize_player(dict(item["white"])) if isinstance(item.get("white"), dict) else BroadcastPlayer()
		black = _deserialize_player(dict(item["black"])) if isinstance(item.get("black"), dict) else BroadcastPlayer()
		games.append(
			BroadcastGameSummary(
				game_id=str(item["game_id"]),
				white=white,
				black=black,
				status=BroadcastGameStatus(str(item.get("status") or BroadcastGameStatus.UNKNOWN.value)),
				board_number=int(item["board_number"]) if item.get("board_number") is not None else None,
				white_clock_centiseconds=int(item["white_clock_centiseconds"]) if item.get("white_clock_centiseconds") is not None else None,
				black_clock_centiseconds=int(item["black_clock_centiseconds"]) if item.get("black_clock_centiseconds") is not None else None,
				think_time_raw=item.get("think_time_raw"),  # type: ignore[arg-type]
				last_move=item.get("last_move") if isinstance(item.get("last_move"), str) else None,
				fen=item.get("fen") if isinstance(item.get("fen"), str) else None,
				metadata_completeness=MetadataCompleteness(str(item.get("metadata_completeness") or MetadataCompleteness.PREVIEW.value)),
			)
		)
	completeness = MetadataCompleteness(str(data.get("metadata_completeness") or MetadataCompleteness.COMPLETE.value))
	return BroadcastRoundDetails(round=round_info, games=tuple(games), metadata_completeness=completeness)


def _serialize_completed_game(game: CompletedGameSummary, *, has_pgn: bool, updated_at: float) -> bytes:
	payload = {
		"game_id": game.game_id,
		"created_at_ms": game.created_at_ms,
		"last_move_at_ms": game.last_move_at_ms,
		"rated": game.rated,
		"variant": game.variant,
		"speed": game.speed,
		"perf": game.perf,
		"status": game.status,
		"winner": game.winner,
		"user_color": game.user_color,
		"user_result": game.user_result,
		"white_name": game.white_name,
		"black_name": game.black_name,
		"white_rating": game.white_rating,
		"black_rating": game.black_rating,
		"opponent_name": game.opponent_name,
		"opponent_rating": game.opponent_rating,
		"opening_eco": game.opening_eco,
		"opening_name": game.opening_name,
		"clock_initial_seconds": game.clock_initial_seconds,
		"clock_increment_seconds": game.clock_increment_seconds,
		"days_per_turn": game.days_per_turn,
		"turns": game.turns,
		"has_pgn": has_pgn,
		"updated_at": updated_at,
	}
	return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def _deserialize_completed_game(raw: bytes | dict[str, object]) -> CompletedGameSummary | None:
	try:
		data = json.loads(raw.decode("utf-8")) if isinstance(raw, (bytes, bytearray)) else raw
	except (UnicodeDecodeError, json.JSONDecodeError):
		return None
	if not isinstance(data, dict):
		return None
	try:
		return CompletedGameSummary(
			game_id=str(data["game_id"]),
			created_at_ms=int(data["created_at_ms"]),
			last_move_at_ms=int(data["last_move_at_ms"]),
			rated=bool(data["rated"]),
			variant=str(data["variant"]),
			speed=str(data["speed"]),
			perf=str(data["perf"]),
			status=str(data["status"]),
			winner=str(data["winner"]) if data.get("winner") is not None else None,
			user_color=str(data["user_color"]),
			user_result=str(data["user_result"]),
			white_name=str(data["white_name"]),
			black_name=str(data["black_name"]),
			white_rating=int(data["white_rating"]) if data.get("white_rating") is not None else None,
			black_rating=int(data["black_rating"]) if data.get("black_rating") is not None else None,
			opponent_name=str(data["opponent_name"]),
			opponent_rating=int(data["opponent_rating"]) if data.get("opponent_rating") is not None else None,
			opening_eco=str(data["opening_eco"]) if data.get("opening_eco") is not None else None,
			opening_name=str(data["opening_name"]) if data.get("opening_name") is not None else None,
			clock_initial_seconds=int(data["clock_initial_seconds"]) if data.get("clock_initial_seconds") is not None else None,
			clock_increment_seconds=int(data["clock_increment_seconds"]) if data.get("clock_increment_seconds") is not None else None,
			days_per_turn=int(data["days_per_turn"]) if data.get("days_per_turn") is not None else None,
			turns=int(data["turns"]) if data.get("turns") is not None else None,
			has_pgn=bool(data.get("has_pgn", False)),
		)
	except (KeyError, TypeError, ValueError):
		return None


def _matches_game_filter(game: CompletedGameSummary, criteria: CompletedGameFilter) -> bool:
	if criteria.opponent_query.strip() and criteria.opponent_query.strip().casefold() not in game.opponent_name.casefold():
		return False
	if criteria.color.casefold() not in {"", "all"} and game.user_color.casefold() != criteria.color.casefold():
		return False
	if criteria.result.casefold() not in {"", "all"} and game.user_result.casefold() != criteria.result.casefold():
		return False
	if criteria.rated.casefold() == "rated" and not game.rated:
		return False
	if criteria.rated.casefold() == "casual" and game.rated:
		return False
	if criteria.speed.casefold() not in {"", "all"} and game.speed.casefold() != criteria.speed.casefold():
		return False
	if criteria.variant.casefold() not in {"", "all"} and game.variant.casefold() != criteria.variant.casefold():
		return False
	if criteria.opening_query.strip():
		opening_hay = f"{game.opening_eco or ''} {game.opening_name or ''}".casefold()
		if criteria.opening_query.strip().casefold() not in opening_hay:
			return False
	if criteria.since_ms is not None and game.last_move_at_ms < criteria.since_ms:
		return False
	return not (criteria.until_ms is not None and game.last_move_at_ms > criteria.until_ms)


def _merge_event_preserving_complete(
	event: BroadcastTournament, existing_payload: dict[str, object] | None
) -> BroadcastTournament:
	if existing_payload is None:
		return event
	if (
		existing_payload.get("metadata_completeness") == MetadataCompleteness.COMPLETE.value
		and event.metadata_completeness is MetadataCompleteness.PREVIEW
	):
		try:
			prior = _deserialize_tournament(existing_payload)
			return BroadcastTournament(
				id=event.id,
				name=event.name or prior.name,
				slug=event.slug or prior.slug,
				url=event.url or prior.url,
				rounds=event.rounds or prior.rounds,
				dates=event.dates or prior.dates,
				description=event.description or prior.description,
				default_round_id=event.default_round_id or prior.default_round_id,
				metadata_completeness=(
					prior.metadata_completeness if not event.rounds else event.metadata_completeness
				),
			)
		except (KeyError, TypeError, ValueError):
			pass
	return event


def _encode_json(value: object) -> bytes:
	return json.dumps(value, separators=(",", ":")).encode("utf-8")


def _decode_json(raw: bytes | None) -> object | None:
	if raw is None:
		return None
	try:
		return json.loads(raw.decode("utf-8"))
	except (UnicodeDecodeError, json.JSONDecodeError):
		return None


def _encode_u64(value: int) -> bytes:
	return max(0, int(value)).to_bytes(8, "big", signed=False)


def _decode_u64(raw: bytes | None) -> int:
	if raw is None or len(raw) != 8:
		return 0
	return int.from_bytes(raw, "big", signed=False)


def _encode_export_value(pgn_text: str, fetched_at: float, last_accessed_at: float) -> tuple[bytes, int]:
	pgn_bytes = pgn_text.encode("utf-8")
	byte_size = len(pgn_bytes)
	return _EXPORT_HEADER.pack(fetched_at, last_accessed_at, byte_size) + pgn_bytes, byte_size


def _decode_export_value(raw: bytes | None) -> tuple[str, float, float, int] | None:
	if raw is None or len(raw) < _EXPORT_HEADER.size:
		return None
	fetched_at, last_accessed_at, byte_size = _EXPORT_HEADER.unpack_from(raw, 0)
	try:
		pgn_text = raw[_EXPORT_HEADER.size :].decode("utf-8")
	except UnicodeDecodeError:
		return None
	return pgn_text, float(fetched_at), float(last_accessed_at), int(byte_size)


def _default_redb_loader() -> Any:
	import redb  # Lazily imported so global plugin startup cannot fail if native module is unsupported.

	return redb


def _is_corrupt_redb_error(redb_mod: Any, exc: BaseException) -> bool:
	corrupted_cls = getattr(redb_mod, "Corrupted", None)
	if corrupted_cls is not None and isinstance(exc, corrupted_cls):
		return True
	io_cls = getattr(redb_mod, "Io", None)
	if io_cls is not None and isinstance(exc, io_cls):
		msg = str(exc).casefold()
		return any(
			token in msg
			for token in ("magic number mismatch", "corrupt", "not a redb database", "invalid header")
		)
	return False


def _sanitize_degraded_reason(redb_mod: Any | None, exc: BaseException) -> str:
	if isinstance(exc, (ImportError, ModuleNotFoundError)):
		return "Persistent database module is unavailable in this NVDA runtime; using memory cache."
	if isinstance(exc, _SchemaVersionMismatchError):
		return f"Existing local cache uses a newer format; preserved on disk. {exc}"
	if isinstance(exc, PermissionError):
		return "Persistent cache folder is not writable; using memory cache."
	if redb_mod is not None:
		already_open = getattr(redb_mod, "DatabaseAlreadyOpen", None)
		would_block = getattr(redb_mod, "WouldBlock", None)
		if (already_open and isinstance(exc, already_open)) or (would_block and isinstance(exc, would_block)):
			return "Local cache database is already open in another process; using memory cache."
		repair_aborted = getattr(redb_mod, "RepairAborted", None)
		if repair_aborted and isinstance(exc, repair_aborted):
			return "Local cache database could not complete repair; using memory cache."
	return f"Local cache could not initialize ({type(exc).__name__}); using memory cache."


def _quarantine_corrupt_file(path: Path) -> bool:
	if not path.exists():
		return True
	backup = path.with_name(f"{path.name}.corrupt")
	try:
		if backup.exists():
			backup.unlink()
		os.replace(path, backup)
		return True
	except OSError:
		return False


class _MemoryState:
	"""In-memory snapshot storage preserving exact transactional and index semantics."""

	def __init__(self) -> None:
		self.schema_version = SCHEMA_VERSION
		self.active_account_id: str | None = None
		self.accounts: dict[str, dict[str, object]] = {}
		self.datasets: dict[tuple[str, str], dict[str, object]] = {}
		self.broadcast_events: dict[str, dict[str, object]] = {}
		self.broadcast_rounds: dict[str, dict[str, object]] = {}
		self.completed_games: dict[str, dict[str, CompletedGameSummary]] = {}
		self.game_pgns: dict[tuple[str, str], tuple[str, float, float, int]] = {}
		self.game_sync_cursors: dict[str, CompletedGameSyncCursor] = {}


class _RedbTables:
	"""Typed redb TableDefinition registry."""

	def __init__(self, redb_mod: Any) -> None:
		td = redb_mod.TableDefinition
		r_str = redb_mod.str
		r_bytes = redb_mod.bytes
		self.schema_metadata = td("schema_metadata", r_str, r_bytes)
		self.accounts = td("accounts", r_str, r_bytes)
		self.api_cache = td("api_cache", r_str, r_bytes)
		self.cache_lru = td("cache_lru", r_str, r_bytes)
		self.broadcast_events = td("broadcast_events", r_str, r_bytes)
		self.broadcast_rounds = td("broadcast_rounds", r_str, r_bytes)
		self.completed_games = td("completed_games", r_str, r_bytes)
		self.games_by_date = td("games_by_date", r_str, r_str)
		self.games_by_opponent = td("games_by_opponent", r_str, r_str)
		self.game_exports = td("game_exports", r_str, r_bytes)
		self.sync_checkpoints = td("sync_checkpoints", r_str, r_bytes)
		self.all_definitions = (
			self.schema_metadata,
			self.accounts,
			self.api_cache,
			self.cache_lru,
			self.broadcast_events,
			self.broadcast_rounds,
			self.completed_games,
			self.games_by_date,
			self.games_by_opponent,
			self.game_exports,
			self.sync_checkpoints,
		)


class PersistentLichessStore:
	"""Transactional redb-backed Lichess cache & history store with safe in-memory fallback."""

	def __init__(
		self,
		db_path: Path | str | None = None,
		*,
		max_bytes: int = _DEFAULT_MAX_BYTES,
		wall_clock: Callable[[], float] = time.time,
		redb_loader: Callable[[], Any] | None = None,
		defer_open: bool = False,
	) -> None:
		if max_bytes < 1024:
			raise ValueError("max_bytes must be at least 1024 bytes")
		self._db_path = Path(db_path) if db_path not in (None, ":memory:") else None
		self._is_memory_requested = db_path == ":memory:" or db_path is None
		self._max_bytes = max_bytes
		self._wall_clock = wall_clock
		self._redb_loader = redb_loader or _default_redb_loader
		self._lifecycle_lock = threading.RLock()
		self._write_lock = threading.RLock()
		self._closed = False
		self._readiness = StorageReadiness.NOT_INITIALIZED
		self._db: Any = None
		self._redb: Any = None
		self._tables: _RedbTables | None = None
		self._mem: _MemoryState | None = None
		self._backend_kind = "memory"
		self._degraded_reason: str | None = None
		if not defer_open:
			self.initialize()

	@property
	def readiness(self) -> StorageReadiness:
		with self._lifecycle_lock:
			return self._readiness

	@property
	def is_ready(self) -> bool:
		with self._lifecycle_lock:
			return self._readiness in (StorageReadiness.READY, StorageReadiness.DEGRADED_TO_MEMORY)

	@property
	def is_closed(self) -> bool:
		with self._lifecycle_lock:
			return self._closed

	@property
	def backend_kind(self) -> str:
		return self._backend_kind

	@property
	def is_persistent(self) -> bool:
		return self._backend_kind == "redb"

	@property
	def degraded_reason(self) -> str | None:
		return self._degraded_reason

	@property
	def db_path(self) -> Path | None:
		return self._db_path

	def initialize(self) -> StorageReadiness:
		"""Open redb, inspect/migrate schema, or fall back to memory. Idempotent."""
		with self._lifecycle_lock:
			if self._closed:
				return self._readiness
			if self._readiness in (
				StorageReadiness.READY,
				StorageReadiness.DEGRADED_TO_MEMORY,
				StorageReadiness.FAILED,
			):
				return self._readiness
			self._readiness = StorageReadiness.INITIALIZING
			self._open_and_initialize()
			return self._readiness

	def _close_redb_handle(self, db: Any) -> None:
		redb_err = getattr(self._redb, "Error", RuntimeError) if self._redb is not None else RuntimeError
		try:
			db.close()
		except (OSError, RuntimeError, redb_err):
			return

	def _activate_memory_fallback(self, reason: str | None = None) -> None:
		if self._db is not None:
			self._close_redb_handle(self._db)
			self._db = None
		self._tables = None
		self._mem = _MemoryState()
		self._backend_kind = "memory"
		self._degraded_reason = reason
		self._readiness = (
			StorageReadiness.DEGRADED_TO_MEMORY if reason is not None else StorageReadiness.READY
		)

	def _open_and_initialize(self) -> None:
		with self._lifecycle_lock:
			if self._is_memory_requested or self._db_path is None:
				self._activate_memory_fallback(None)
				return
			redb_mod: Any = None
			try:
				redb_mod = self._redb_loader()
				self._redb = redb_mod
				self._tables = _RedbTables(redb_mod)
				self._db_path.parent.mkdir(parents=True, exist_ok=True)
				self._open_redb_and_migrate(redb_mod)
				self._backend_kind = "redb"
				self._degraded_reason = None
				self._readiness = StorageReadiness.READY
			except _SchemaVersionMismatchError as exc:
				self._activate_memory_fallback(_sanitize_degraded_reason(redb_mod, exc))
			except Exception as exc:  # noqa: BLE001 - intentional storage boundary fallback across native redb/OS errors
				if (
					redb_mod is not None
					and _is_corrupt_redb_error(redb_mod, exc)
					and _quarantine_corrupt_file(self._db_path)
				):
					try:
						self._open_redb_and_migrate(redb_mod)
						self._backend_kind = "redb"
						self._degraded_reason = None
						self._readiness = StorageReadiness.READY
						return
					except Exception as retry_exc:  # noqa: BLE001 - preserve files and degrade cleanly on retry failure
						self._activate_memory_fallback(_sanitize_degraded_reason(redb_mod, retry_exc))
						return
				self._activate_memory_fallback(_sanitize_degraded_reason(redb_mod, exc))

	def _open_redb_and_migrate(self, redb_mod: Any) -> None:
		assert self._db_path is not None
		assert self._tables is not None
		db = redb_mod.Database.create(str(self._db_path))
		self._db = db
		try:
			with db.begin_write() as txn:
				meta = txn.open_table(self._tables.schema_metadata)
				raw_ver = meta.get("version")
				ver_obj = _decode_json(raw_ver) if raw_ver is not None else None
				version = int(ver_obj) if isinstance(ver_obj, (int, float)) else 0
				if version > SCHEMA_VERSION:
					raise _SchemaVersionMismatchError(f"Unsupported future schema version {version}")
				for table_def in self._tables.all_definitions:
					txn.open_table(table_def)
				if version < SCHEMA_VERSION:
					meta["version"] = _encode_json(SCHEMA_VERSION)
					if meta.get("total_cache_bytes") is None:
						meta["total_cache_bytes"] = _encode_u64(0)
		except Exception:
			self._close_redb_handle(db)
			self._db = None
			raise

	def _require_open(self) -> None:
		if self._closed:
			raise RuntimeError("PersistentLichessStore is closed")
		if self._readiness in (StorageReadiness.NOT_INITIALIZED, StorageReadiness.INITIALIZING):
			raise StorageNotReadyError("PersistentLichessStore is not initialized")

	def _run_tx(self, fn: Callable[[Any], object]) -> object:
		"""Run an atomic write transaction (aborts & rolls back cleanly if fn raises)."""
		with self._write_lock:
			self._require_open()
			if self._backend_kind == "redb":
				assert self._db is not None
				with self._db.begin_write() as txn:
					return fn(txn)
			assert self._mem is not None
			working = copy.deepcopy(self._mem)
			result = fn(working)
			self._mem = working
			return result

	# --- Internal Accounting & Budget Helpers (called inside write lock/tx) ---

	@staticmethod
	def _redb_get_total_bytes(meta_tbl: Any) -> int:
		return _decode_u64(meta_tbl.get("total_cache_bytes"))

	@staticmethod
	def _redb_set_total_bytes(meta_tbl: Any, value: int) -> None:
		meta_tbl["total_cache_bytes"] = _encode_u64(max(0, value))

	def _redb_enforce_budget(self, txn: Any, now: float) -> None:
		assert self._tables is not None
		meta_tbl = txn.open_table(self._tables.schema_metadata)
		cache_tbl = txn.open_table(self._tables.api_cache)
		lru_tbl = txn.open_table(self._tables.cache_lru)
		export_tbl = txn.open_table(self._tables.game_exports)
		games_tbl = txn.open_table(self._tables.completed_games)

		total = self._redb_get_total_bytes(meta_tbl)

		# Purge expired max-retention dataset entries first.
		expired_entries: list[tuple[str, str | None, int]] = []
		for key, raw in cache_tbl.range():
			entry = _decode_json(raw)
			if isinstance(entry, dict):
				max_retain = entry.get("max_retain_until")
				if isinstance(max_retain, (int, float)) and float(max_retain) < now:
					lru_k = entry.get("lru_key")
					expired_entries.append(
						(
							key,
							str(lru_k) if isinstance(lru_k, str) else None,
							int(entry.get("byte_size") or 0),  # type: ignore[arg-type]
						)
					)
		for ds_key, lru_k, bsz in expired_entries:
			cache_tbl.remove(ds_key)
			if lru_k is not None:
				lru_tbl.remove(lru_k)
			total = max(0, total - bsz)

		while total > self._max_bytes:
			victim = lru_tbl.pop_first()
			if victim is None:
				break
			_lru_k, victim_raw = victim
			info = _decode_json(victim_raw)
			if not isinstance(info, dict):
				continue
			kind = str(info.get("kind") or "")
			item_key = str(info.get("item_key") or "")
			if kind == "ds":
				old_raw = cache_tbl.remove(item_key)
				old_entry = _decode_json(old_raw)
				if isinstance(old_entry, dict):
					total = max(0, total - int(old_entry.get("byte_size") or 0))  # type: ignore[arg-type]
			elif kind == "pgn":
				old_raw = export_tbl.remove(item_key)
				decoded = _decode_export_value(old_raw)
				if decoded is not None:
					total = max(0, total - decoded[3])
				ns = str(info.get("namespace") or "")
				gid = str(info.get("game_id") or "")
				if ns.startswith("account:") and gid:
					acct = ns.removeprefix("account:")
					gkey = _ns_key(acct, gid)
					g_raw = games_tbl.get(gkey)
					g_obj = _decode_json(g_raw)
					if isinstance(g_obj, dict) and g_obj.get("has_pgn"):
						g_obj["has_pgn"] = False
						games_tbl[gkey] = _encode_json(g_obj)

		self._redb_set_total_bytes(meta_tbl, total)

	def _mem_enforce_budget(self, state: _MemoryState, now: float) -> None:
		expired = [
			k
			for k, v in state.datasets.items()
			if v.get("max_retain_until") is not None and float(v["max_retain_until"]) < now  # type: ignore[arg-type]
		]
		for k in expired:
			del state.datasets[k]

		def total_bytes() -> int:
			ds_bytes = sum(int(v.get("byte_size") or 0) for v in state.datasets.values())  # type: ignore[arg-type]
			pgn_bytes = sum(v[3] for v in state.game_pgns.values())
			return ds_bytes + pgn_bytes

		while total_bytes() > self._max_bytes:
			oldest_ds = min(
				state.datasets.items(),
				key=lambda item: float(item[1].get("last_accessed_at") or 0.0),  # type: ignore[arg-type]
				default=None,
			)
			oldest_pgn = min(
				state.game_pgns.items(),
				key=lambda item: item[1][2],
				default=None,
			)
			if oldest_ds is None and oldest_pgn is None:
				break
			evict_ds = oldest_ds is not None and (
				oldest_pgn is None
				or float(oldest_ds[1].get("last_accessed_at") or 0.0) <= oldest_pgn[1][2]  # type: ignore[arg-type]
			)
			if evict_ds and oldest_ds is not None:
				del state.datasets[oldest_ds[0]]
			elif oldest_pgn is not None:
				ns, gid = oldest_pgn[0]
				del state.game_pgns[(ns, gid)]
				if ns.startswith("account:"):
					acct = ns.removeprefix("account:")
					acct_games = state.completed_games.get(acct)
					if acct_games and gid in acct_games:
						existing = acct_games[gid]
						acct_games[gid] = CompletedGameSummary(
							**{**existing.__dict__, "has_pgn": False}
						)

	# --- Non-secret Account Profile Metadata (NO tokens) ---

	def save_account_profile(
		self,
		*,
		account_id: str,
		username: str,
		granted_scopes: Iterable[str],
		last_verified_at: float | None = None,
	) -> None:
		now = self._wall_clock()
		scopes = sorted(set(granted_scopes))
		record = {
			"account_id": account_id,
			"username": username,
			"granted_scopes": scopes,
			"last_verified_at": last_verified_at,
			"updated_at": now,
		}

		def work(tx: Any) -> None:
			if self._backend_kind == "redb":
				assert self._tables is not None
				tx.open_table(self._tables.accounts)[account_id] = _encode_json(record)
				tx.open_table(self._tables.schema_metadata)["active_account_id"] = _encode_json(account_id)
			else:
				tx.accounts[account_id] = record
				tx.active_account_id = account_id

		self._run_tx(work)

	def load_active_account_profile(self) -> StoredAccountProfile | None:
		with self._lifecycle_lock:
			self._require_open()
			if self._backend_kind == "redb":
				assert self._db is not None and self._tables is not None
				with self._db.begin_read() as rtxn:
					meta = rtxn.open_table(self._tables.schema_metadata)
					active_raw = meta.get("active_account_id")
					account_id_obj = _decode_json(active_raw)
					if not isinstance(account_id_obj, str) or not account_id_obj:
						return None
					prof_raw = rtxn.open_table(self._tables.accounts).get(account_id_obj)
					prof = _decode_json(prof_raw)
					if not isinstance(prof, dict):
						return None
					return StoredAccountProfile(
						account_id=str(prof["account_id"]),
						username=str(prof["username"]),
						granted_scopes=frozenset(str(s) for s in (prof.get("granted_scopes") or ())),
						last_verified_at=(
							float(prof["last_verified_at"])
							if prof.get("last_verified_at") is not None
							else None
						),
					)
			with self._write_lock:
				self._require_open()
				assert self._mem is not None
				if not self._mem.active_account_id:
					return None
				prof = self._mem.accounts.get(self._mem.active_account_id)
				if not prof:
					return None
				return StoredAccountProfile(
					account_id=str(prof["account_id"]),
					username=str(prof["username"]),
					granted_scopes=frozenset(str(s) for s in (prof.get("granted_scopes") or ())),  # type: ignore[arg-type]
					last_verified_at=(
						float(prof["last_verified_at"])  # type: ignore[arg-type]
						if prof.get("last_verified_at") is not None
						else None
					),
				)

	def clear_active_account_hint(self) -> None:
		def work(tx: Any) -> None:
			if self._backend_kind == "redb":
				assert self._tables is not None
				tx.open_table(self._tables.schema_metadata).remove("active_account_id")
			else:
				tx.active_account_id = None

		self._run_tx(work)

	# --- Generic Dataset Entries ---

	def get_dataset(self, *, namespace: str, dataset_key: str) -> StoredDatasetRecord | None:
		now = self._wall_clock()
		key = _ns_key(namespace, dataset_key)
		with self._lifecycle_lock:
			self._require_open()
			if self._backend_kind != "redb":
				with self._write_lock:
					assert self._mem is not None
					entry = self._mem.datasets.get((namespace, dataset_key))
					if entry is None:
						return None
					max_retain = (
						float(entry["max_retain_until"])  # type: ignore[arg-type]
						if entry.get("max_retain_until") is not None
						else None
					)
					if max_retain is not None and now > max_retain:
						del self._mem.datasets[(namespace, dataset_key)]
						return None
					entry["last_accessed_at"] = now
					return StoredDatasetRecord(
						namespace=namespace,
						dataset_key=dataset_key,
						dataset_kind=str(entry["dataset_kind"]),
						payload=copy.deepcopy(entry["payload"]),
						revision=int(entry["revision"]),  # type: ignore[arg-type]
						fetched_at=float(entry["fetched_at"]),  # type: ignore[arg-type]
						expires_at=float(entry["expires_at"]),  # type: ignore[arg-type]
						max_retain_until=max_retain,
					)

			assert self._db is not None and self._tables is not None
			with self._db.begin_read() as rtxn:
				raw = rtxn.open_table(self._tables.api_cache).get(key)
				entry = _decode_json(raw)
			if not isinstance(entry, dict):
				return None
			max_retain_raw = entry.get("max_retain_until")
			max_retain = float(max_retain_raw) if isinstance(max_retain_raw, (int, float)) else None
			if max_retain is not None and now > max_retain:
				def purge(txn: Any) -> None:
					assert self._tables is not None
					old_raw = txn.open_table(self._tables.api_cache).remove(key)
					old_e = _decode_json(old_raw)
					if isinstance(old_e, dict):
						if isinstance(old_e.get("lru_key"), str):
							txn.open_table(self._tables.cache_lru).remove(old_e["lru_key"])
						meta = txn.open_table(self._tables.schema_metadata)
						total = self._redb_get_total_bytes(meta)
						self._redb_set_total_bytes(meta, total - int(old_e.get("byte_size") or 0))  # type: ignore[arg-type]

				self._run_tx(purge)
				return None

			old_ts_ms = int(float(entry.get("last_accessed_at") or 0.0) * 1000.0)  # type: ignore[arg-type]
			if int(now * 1000.0) != old_ts_ms:
				def touch(txn: Any) -> None:
					assert self._tables is not None
					cache_tbl = txn.open_table(self._tables.api_cache)
					cur_raw = cache_tbl.get(key)
					cur = _decode_json(cur_raw)
					if not isinstance(cur, dict):
						return
					lru_tbl = txn.open_table(self._tables.cache_lru)
					old_lru = cur.get("lru_key")
					if isinstance(old_lru, str):
						lru_tbl.remove(old_lru)
					new_lru = _lru_key(now, "ds", key)
					cur["last_accessed_at"] = now
					cur["lru_key"] = new_lru
					cache_tbl[key] = _encode_json(cur)
					lru_tbl[new_lru] = _encode_json({"kind": "ds", "item_key": key})

				self._run_tx(touch)

			return StoredDatasetRecord(
				namespace=namespace,
				dataset_key=dataset_key,
				dataset_kind=str(entry["dataset_kind"]),
				payload=entry["payload"],
				revision=int(entry["revision"]),  # type: ignore[arg-type]
				fetched_at=float(entry["fetched_at"]),  # type: ignore[arg-type]
				expires_at=float(entry["expires_at"]),  # type: ignore[arg-type]
				max_retain_until=max_retain,
			)

	def put_dataset(
		self,
		*,
		namespace: str,
		dataset_key: str,
		dataset_kind: str,
		payload: object,
		revision: int,
		ttl_seconds: float,
		max_retention_seconds: float | None = None,
	) -> StoredDatasetRecord:
		now = self._wall_clock()
		payload_json = json.dumps(payload, separators=(",", ":"))
		byte_size = len(payload_json.encode("utf-8"))
		expires_at = now + ttl_seconds
		max_retain_until = (now + max_retention_seconds) if max_retention_seconds is not None else None
		key = _ns_key(namespace, dataset_key)
		new_lru = _lru_key(now, "ds", key)
		entry = {
			"dataset_kind": dataset_kind,
			"payload": payload,
			"revision": revision,
			"fetched_at": now,
			"expires_at": expires_at,
			"max_retain_until": max_retain_until,
			"last_accessed_at": now,
			"byte_size": byte_size,
			"lru_key": new_lru,
		}

		def work(tx: Any) -> None:
			if self._backend_kind != "redb":
				tx.datasets[(namespace, dataset_key)] = copy.deepcopy(entry)
				self._mem_enforce_budget(tx, now)
				return
			assert self._tables is not None
			cache_tbl = tx.open_table(self._tables.api_cache)
			lru_tbl = tx.open_table(self._tables.cache_lru)
			meta_tbl = tx.open_table(self._tables.schema_metadata)
			total = self._redb_get_total_bytes(meta_tbl)
			old_raw = cache_tbl.get(key)
			old = _decode_json(old_raw)
			if isinstance(old, dict):
				if isinstance(old.get("lru_key"), str):
					lru_tbl.remove(old["lru_key"])
				total = max(0, total - int(old.get("byte_size") or 0))  # type: ignore[arg-type]
			cache_tbl[key] = _encode_json(entry)
			lru_tbl[new_lru] = _encode_json({"kind": "ds", "item_key": key})
			self._redb_set_total_bytes(meta_tbl, total + byte_size)
			self._redb_enforce_budget(tx, now)

		self._run_tx(work)
		return StoredDatasetRecord(
			namespace=namespace,
			dataset_key=dataset_key,
			dataset_kind=dataset_kind,
			payload=payload,
			revision=revision,
			fetched_at=now,
			expires_at=expires_at,
			max_retain_until=max_retain_until,
		)

	def delete_dataset_prefix(self, *, namespace: str, prefix: str) -> None:
		start_key = _ns_key(namespace, prefix)
		end_key = f"{start_key}\U0010ffff"

		def work(tx: Any) -> None:
			if self._backend_kind != "redb":
				keys = [k for k in tx.datasets if k[0] == namespace and k[1].startswith(prefix)]
				for k in keys:
					del tx.datasets[k]
				return
			assert self._tables is not None
			cache_tbl = tx.open_table(self._tables.api_cache)
			lru_tbl = tx.open_table(self._tables.cache_lru)
			meta_tbl = tx.open_table(self._tables.schema_metadata)
			total = self._redb_get_total_bytes(meta_tbl)
			victims = list(cache_tbl.range(start_key, end_key))
			for k, raw in victims:
				cache_tbl.remove(k)
				old = _decode_json(raw)
				if isinstance(old, dict):
					if isinstance(old.get("lru_key"), str):
						lru_tbl.remove(old["lru_key"])
					total = max(0, total - int(old.get("byte_size") or 0))  # type: ignore[arg-type]
			self._redb_set_total_bytes(meta_tbl, total)

		self._run_tx(work)

	# --- Normalized Broadcast Entities ---

	def upsert_broadcast_events(self, events: Iterable[BroadcastTournament]) -> None:
		now = self._wall_clock()
		items = tuple(events)
		if not items:
			return

		def work(tx: Any) -> None:
			if self._backend_kind != "redb":
				for event in items:
					existing = tx.broadcast_events.get(event.id)
					existing_payload = existing.get("payload") if isinstance(existing, dict) else None
					merged = _merge_event_preserving_complete(
						event, existing_payload if isinstance(existing_payload, dict) else None
					)
					tx.broadcast_events[merged.id] = {
						"payload": _serialize_tournament(merged),
						"completeness": merged.metadata_completeness.value,
						"updated_at": now,
					}
					for round_item in merged.rounds:
						rnd = tx.broadcast_rounds.setdefault(round_item.id, {})
						rnd["event_id"] = merged.id
						rnd["updated_at"] = now
				return

			assert self._tables is not None
			evt_tbl = tx.open_table(self._tables.broadcast_events)
			rnd_tbl = tx.open_table(self._tables.broadcast_rounds)
			for event in items:
				existing_raw = evt_tbl.get(event.id)
				existing_rec = _decode_json(existing_raw)
				existing_payload = existing_rec.get("payload") if isinstance(existing_rec, dict) else None
				merged = _merge_event_preserving_complete(
					event, existing_payload if isinstance(existing_payload, dict) else None
				)
				evt_tbl[merged.id] = _encode_json({
					"payload": _serialize_tournament(merged),
					"completeness": merged.metadata_completeness.value,
					"updated_at": now,
				})
				for round_item in merged.rounds:
					cur_rnd = _decode_json(rnd_tbl.get(round_item.id))
					rec = dict(cur_rnd) if isinstance(cur_rnd, dict) else {}
					rec["event_id"] = merged.id
					rec["updated_at"] = now
					rnd_tbl[round_item.id] = _encode_json(rec)

		self._run_tx(work)

	def get_broadcast_event(self, event_id: str) -> BroadcastTournament | None:
		with self._lifecycle_lock:
			self._require_open()
			if self._backend_kind != "redb":
				with self._write_lock:
					assert self._mem is not None
					rec = self._mem.broadcast_events.get(event_id)
					payload = rec.get("payload") if isinstance(rec, dict) else None
					if not isinstance(payload, dict):
						return None
					try:
						return _deserialize_tournament(payload)
					except (KeyError, TypeError, ValueError):
						return None
			assert self._db is not None and self._tables is not None
			with self._db.begin_read() as rtxn:
				raw = rtxn.open_table(self._tables.broadcast_events).get(event_id)
			rec = _decode_json(raw)
			payload = rec.get("payload") if isinstance(rec, dict) else None
			if not isinstance(payload, dict):
				return None
			try:
				return _deserialize_tournament(payload)
			except (KeyError, TypeError, ValueError):
				return None

	def upsert_broadcast_round_details(
		self, details: BroadcastRoundDetails, *, event_id: str = ""
	) -> None:
		now = self._wall_clock()
		serialized = _serialize_round_details(details)

		def work(tx: Any) -> None:
			if self._backend_kind != "redb":
				rec = tx.broadcast_rounds.setdefault(details.round.id, {})
				if event_id:
					rec["event_id"] = event_id
				rec["details"] = serialized
				rec["updated_at"] = now
				return
			assert self._tables is not None
			rnd_tbl = tx.open_table(self._tables.broadcast_rounds)
			cur = _decode_json(rnd_tbl.get(details.round.id))
			rec = dict(cur) if isinstance(cur, dict) else {}
			if event_id:
				rec["event_id"] = event_id
			elif "event_id" not in rec:
				rec["event_id"] = ""
			rec["details"] = serialized
			rec["updated_at"] = now
			rnd_tbl[details.round.id] = _encode_json(rec)

		self._run_tx(work)

	def get_broadcast_round_details(self, round_id: str) -> BroadcastRoundDetails | None:
		with self._lifecycle_lock:
			self._require_open()
			if self._backend_kind != "redb":
				with self._write_lock:
					assert self._mem is not None
					rec = self._mem.broadcast_rounds.get(round_id)
					det = rec.get("details") if isinstance(rec, dict) else None
					if not isinstance(det, dict):
						return None
					try:
						return _deserialize_round_details(det)
					except (KeyError, TypeError, ValueError):
						return None
			assert self._db is not None and self._tables is not None
			with self._db.begin_read() as rtxn:
				raw = rtxn.open_table(self._tables.broadcast_rounds).get(round_id)
			rec = _decode_json(raw)
			det = rec.get("details") if isinstance(rec, dict) else None
			if not isinstance(det, dict):
				return None
			try:
				return _deserialize_round_details(det)
			except (KeyError, TypeError, ValueError):
				return None

	def save_completed_broadcast_round_pgn(self, round_id: str, event_id: str, pgn_text: str) -> None:
		now = self._wall_clock()

		def work(tx: Any) -> None:
			if self._backend_kind != "redb":
				rec = tx.broadcast_rounds.setdefault(round_id, {})
				if event_id or "event_id" not in rec:
					rec["event_id"] = event_id
				rec["completed_pgn_text"] = pgn_text
				rec["pgn_fetched_at"] = now
				rec["updated_at"] = now
				return
			assert self._tables is not None
			rnd_tbl = tx.open_table(self._tables.broadcast_rounds)
			cur = _decode_json(rnd_tbl.get(round_id))
			rec = dict(cur) if isinstance(cur, dict) else {}
			if event_id or "event_id" not in rec:
				rec["event_id"] = event_id
			rec["completed_pgn_text"] = pgn_text
			rec["pgn_fetched_at"] = now
			rec["updated_at"] = now
			rnd_tbl[round_id] = _encode_json(rec)

		self._run_tx(work)

	def get_completed_broadcast_round_pgn(self, round_id: str) -> tuple[str, float] | None:
		with self._lifecycle_lock:
			self._require_open()
			if self._backend_kind != "redb":
				with self._write_lock:
					assert self._mem is not None
					rec = self._mem.broadcast_rounds.get(round_id)
					if not isinstance(rec, dict):
						return None
					text = rec.get("completed_pgn_text")
					ts = rec.get("pgn_fetched_at")
					if not isinstance(text, str) or not text or not isinstance(ts, (int, float)):
						return None
					return (text, float(ts))
			assert self._db is not None and self._tables is not None
			with self._db.begin_read() as rtxn:
				raw = rtxn.open_table(self._tables.broadcast_rounds).get(round_id)
			rec = _decode_json(raw)
			if not isinstance(rec, dict):
				return None
			text = rec.get("completed_pgn_text")
			ts = rec.get("pgn_fetched_at")
			if not isinstance(text, str) or not text or not isinstance(ts, (int, float)):
				return None
			return (text, float(ts))

	def save_broadcast_index(
		self,
		*,
		namespace: str,
		dataset_key: str,
		dataset_kind: str,
		events: Iterable[BroadcastTournament],
		revision: int,
		ttl_seconds: float,
		max_retention_seconds: float | None = None,
	) -> None:
		items = tuple(events)
		self.upsert_broadcast_events(items)
		self.put_dataset(
			namespace=namespace,
			dataset_key=dataset_key,
			dataset_kind=dataset_kind,
			payload=[item.id for item in items],
			revision=revision,
			ttl_seconds=ttl_seconds,
			max_retention_seconds=max_retention_seconds,
		)

	def load_broadcast_index(
		self, *, namespace: str, dataset_key: str
	) -> tuple[tuple[BroadcastTournament, ...], StoredDatasetRecord] | None:
		record = self.get_dataset(namespace=namespace, dataset_key=dataset_key)
		if record is None or not isinstance(record.payload, list):
			return None
		events: list[BroadcastTournament] = []
		for event_id in record.payload:
			event = self.get_broadcast_event(str(event_id))
			if event is None:
				return None
			events.append(event)
		return (tuple(events), record)

	def save_broadcast_search_page(
		self,
		*,
		namespace: str,
		dataset_key: str,
		page: BroadcastSearchPage,
		revision: int,
		ttl_seconds: float,
		max_retention_seconds: float | None = None,
	) -> None:
		self.upsert_broadcast_events(page.events)
		self.put_dataset(
			namespace=namespace,
			dataset_key=dataset_key,
			dataset_kind="broadcast_search",
			payload={
				"query": page.query,
				"current_page": page.current_page,
				"max_per_page": page.max_per_page,
				"next_page": page.next_page,
				"previous_page": page.previous_page,
				"event_ids": [item.id for item in page.events],
			},
			revision=revision,
			ttl_seconds=ttl_seconds,
			max_retention_seconds=max_retention_seconds,
		)

	def load_broadcast_search_page(
		self, *, namespace: str, dataset_key: str
	) -> tuple[BroadcastSearchPage, StoredDatasetRecord] | None:
		record = self.get_dataset(namespace=namespace, dataset_key=dataset_key)
		if record is None or not isinstance(record.payload, dict):
			return None
		payload = record.payload
		event_ids = payload.get("event_ids") or []
		events: list[BroadcastTournament] = []
		for event_id in event_ids:
			event = self.get_broadcast_event(str(event_id))
			if event is None:
				return None
			events.append(event)
		return (
			BroadcastSearchPage(
				query=str(payload["query"]),
				current_page=int(payload["current_page"]),
				max_per_page=int(payload.get("max_per_page") or 20),
				previous_page=int(payload["previous_page"]) if payload.get("previous_page") is not None else None,
				next_page=int(payload["next_page"]) if payload.get("next_page") is not None else None,
				events=tuple(events),
			),
			record,
		)

	# --- Account-Partitioned Completed Games, Secondary Indexes & PGNs ---

	def upsert_completed_games(self, account_id: str, games: Iterable[CompletedGameSummary]) -> int:
		items = tuple(games)
		if not items:
			return 0
		now = self._wall_clock()
		namespace = _account_namespace(account_id)
		count_key = f"completed_count:{account_id}"

		def work(tx: Any) -> int:
			if self._backend_kind != "redb":
				acct_map = tx.completed_games.setdefault(account_id, {})
				changed = 0
				for game in items:
					pgn_exists = (namespace, game.game_id) in tx.game_pgns
					prior = acct_map.get(game.game_id)
					has_pgn = bool(game.has_pgn or pgn_exists or (prior.has_pgn if prior is not None else False))
					acct_map[game.game_id] = CompletedGameSummary(
						**{**game.__dict__, "has_pgn": has_pgn}
					)
					changed += 1
				return changed

			assert self._tables is not None
			games_tbl = tx.open_table(self._tables.completed_games)
			date_tbl = tx.open_table(self._tables.games_by_date)
			opp_tbl = tx.open_table(self._tables.games_by_opponent)
			export_tbl = tx.open_table(self._tables.game_exports)
			meta_tbl = tx.open_table(self._tables.schema_metadata)
			count = _decode_u64(meta_tbl.get(count_key))
			changed = 0
			for game in items:
				gkey = _ns_key(account_id, game.game_id)
				old_raw = games_tbl.get(gkey)
				old_game = _deserialize_completed_game(old_raw) if old_raw is not None else None
				if old_game is not None:
					date_tbl.remove(_date_index_key(account_id, old_game))
					opp_tbl.remove(_opponent_index_key(account_id, old_game))
				else:
					count += 1
				pgn_exists = export_tbl.get(_ns_key(namespace, game.game_id)) is not None
				has_pgn = bool(game.has_pgn or pgn_exists or (old_game.has_pgn if old_game is not None else False))
				games_tbl[gkey] = _serialize_completed_game(game, has_pgn=has_pgn, updated_at=now)
				date_tbl[_date_index_key(account_id, game)] = game.game_id
				opp_tbl[_opponent_index_key(account_id, game)] = game.game_id
				changed += 1
			meta_tbl[count_key] = _encode_u64(count)
			return changed

		return int(self._run_tx(work))  # type: ignore[arg-type]

	def rebuild_completed_game_indexes(self, account_id: str) -> int:
		"""Rebuild chronological and opponent secondary indexes atomically from primary game records."""

		def work(tx: Any) -> int:
			if self._backend_kind != "redb":
				return len(tx.completed_games.get(account_id, {}))
			assert self._tables is not None
			games_tbl = tx.open_table(self._tables.completed_games)
			date_tbl = tx.open_table(self._tables.games_by_date)
			opp_tbl = tx.open_table(self._tables.games_by_opponent)
			meta_tbl = tx.open_table(self._tables.schema_metadata)
			p_start, p_end = _scope_prefix_bounds(account_id)
			for idx_k, _ in list(date_tbl.range(p_start, p_end)):
				date_tbl.remove(idx_k)
			for idx_k, _ in list(opp_tbl.range(p_start, p_end)):
				opp_tbl.remove(idx_k)
			rebuilt = 0
			for _k, raw in games_tbl.range(p_start, p_end):
				game = _deserialize_completed_game(raw)
				if game is None:
					continue
				date_tbl[_date_index_key(account_id, game)] = game.game_id
				opp_tbl[_opponent_index_key(account_id, game)] = game.game_id
				rebuilt += 1
			meta_tbl[f"completed_count:{account_id}"] = _encode_u64(rebuilt)
			return rebuilt

		return int(self._run_tx(work))  # type: ignore[arg-type]

	def query_completed_games(
		self,
		account_id: str,
		criteria: CompletedGameFilter | None = None,
		sort: CompletedGameSort = CompletedGameSort.RECENT,
		*,
		limit: int | None = None,
		offset: int = 0,
	) -> tuple[CompletedGameSummary, ...]:
		criteria = criteria or CompletedGameFilter()
		start_offset = max(0, offset)
		with self._lifecycle_lock:
			self._require_open()
			if self._backend_kind != "redb":
				with self._write_lock:
					assert self._mem is not None
					rows = filter_and_sort_completed_games(
						self._mem.completed_games.get(account_id, {}).values(),
						criteria,
						sort,
					)
					if limit is not None:
						return tuple(rows[start_offset : start_offset + max(0, limit)])
					return tuple(rows[start_offset:])

			assert self._db is not None and self._tables is not None
			p_start, p_end = _scope_prefix_bounds(account_id)
			matched: list[CompletedGameSummary] = []
			skipped = 0
			with self._db.begin_read() as rtxn:
				games_tbl = rtxn.open_table(self._tables.completed_games)
				if sort is CompletedGameSort.OPPONENT:
					idx_tbl = rtxn.open_table(self._tables.games_by_opponent)
					r_start, r_end, reverse = p_start, p_end, False
				elif sort is CompletedGameSort.OLDEST:
					idx_tbl = rtxn.open_table(self._tables.games_by_date)
					r_start = (
						f"{p_start}{_inv_ts_hex(criteria.until_ms)}\x00"
						if criteria.until_ms is not None
						else p_start
					)
					r_end = (
						f"{p_start}{_inv_ts_hex(criteria.since_ms)}\x01"
						if criteria.since_ms is not None
						else p_end
					)
					reverse = True
				else:
					idx_tbl = rtxn.open_table(self._tables.games_by_date)
					r_start = (
						f"{p_start}{_inv_ts_hex(criteria.until_ms)}\x00"
						if criteria.until_ms is not None
						else p_start
					)
					r_end = (
						f"{p_start}{_inv_ts_hex(criteria.since_ms)}\x01"
						if criteria.since_ms is not None
						else p_end
					)
					reverse = False

				if sort is CompletedGameSort.OLDEST:
					# Drain timestamp groups cleanly so identical timestamps still tie-break ascending by game_id.
					pending_group: list[CompletedGameSummary] = []
					pending_ts: tuple[int, int] | None = None

					def _flush_group() -> bool:
						nonlocal skipped
						pending_group.sort(key=lambda item: item.game_id)
						for g in pending_group:
							if skipped < start_offset:
								skipped += 1
								continue
							matched.append(g)
							if limit is not None and len(matched) >= limit:
								pending_group.clear()
								return True
						pending_group.clear()
						return False

					for _idx_k, game_id in idx_tbl.range(r_start, r_end, reverse=reverse):
						raw = games_tbl.get(_ns_key(account_id, game_id))
						if raw is None:
							continue
						game = _deserialize_completed_game(raw)
						if game is None or not _matches_game_filter(game, criteria):
							continue
						ts_pair = (game.last_move_at_ms, game.created_at_ms)
						if pending_ts is not None and ts_pair != pending_ts and _flush_group():
							break
						pending_ts = ts_pair
						pending_group.append(game)
					else:
						if pending_group:
							_flush_group()
				else:
					for _idx_k, game_id in idx_tbl.range(r_start, r_end, reverse=reverse):
						raw = games_tbl.get(_ns_key(account_id, game_id))
						if raw is None:
							continue
						game = _deserialize_completed_game(raw)
						if game is None or not _matches_game_filter(game, criteria):
							continue
						if skipped < start_offset:
							skipped += 1
							continue
						matched.append(game)
						if limit is not None and len(matched) >= limit:
							break
			return tuple(matched)

	def query_completed_games_page(
		self,
		account_id: str,
		criteria: CompletedGameFilter | None = None,
		sort: CompletedGameSort = CompletedGameSort.RECENT,
		*,
		limit: int = 50,
		offset: int = 0,
		cursor: GamePageCursor | None = None,
	) -> CompletedGamesPage:
		"""Return one bounded page of completed games using keyset cursor or offset."""
		criteria = criteria or CompletedGameFilter()
		page_limit = max(1, int(limit))
		start_offset = max(0, int(offset))
		active_cursor = cursor if (cursor is not None and cursor.sort is sort) else None

		with self._lifecycle_lock:
			self._require_open()
			if self._backend_kind != "redb":
				with self._write_lock:
					assert self._mem is not None
					all_account = self._mem.completed_games.get(account_id, {})
					total_downloaded = len(all_account)
					rows = filter_and_sort_completed_games(all_account.values(), criteria, sort)
					if active_cursor is not None:
						start_idx = 0
						for idx, g in enumerate(rows):
							if g.game_id == active_cursor.game_id:
								start_idx = idx + 1
								break
						else:
							start_idx = start_offset
					else:
						start_idx = start_offset
					window = rows[start_idx : start_idx + page_limit + 1]
					has_more = len(window) > page_limit
					page_items = tuple(window[:page_limit])
					next_cur = (
						GamePageCursor(
							sort=sort,
							last_move_at_ms=page_items[-1].last_move_at_ms,
							created_at_ms=page_items[-1].created_at_ms,
							opponent_name=page_items[-1].opponent_name,
							game_id=page_items[-1].game_id,
						)
						if has_more and page_items
						else None
					)
					return CompletedGamesPage(
						items=page_items,
						total_downloaded=total_downloaded,
						has_more_local=has_more,
						next_cursor=next_cur,
						offset=start_idx,
					)

			assert self._db is not None and self._tables is not None
			p_start, p_end = _scope_prefix_bounds(account_id)
			matched: list[CompletedGameSummary] = []
			fetch_target = page_limit + 1
			skipped = 0
			with self._db.begin_read() as rtxn:
				total_downloaded = _decode_u64(
					rtxn.open_table(self._tables.schema_metadata).get(f"completed_count:{account_id}")
				)
				games_tbl = rtxn.open_table(self._tables.completed_games)
				if sort is CompletedGameSort.OPPONENT:
					idx_tbl = rtxn.open_table(self._tables.games_by_opponent)
					reverse = False
					if active_cursor is not None:
						cursor_key = (
							f"{p_start}{active_cursor.opponent_name.casefold()}\x00"
							f"{_ts_hex(active_cursor.last_move_at_ms)}\x00{active_cursor.game_id}\x00"
						)
						r_start, r_end = cursor_key, p_end
					else:
						r_start, r_end = p_start, p_end
				elif sort is CompletedGameSort.OLDEST:
					idx_tbl = rtxn.open_table(self._tables.games_by_date)
					reverse = True
					r_start = (
						f"{p_start}{_inv_ts_hex(criteria.until_ms)}\x00"
						if criteria.until_ms is not None
						else p_start
					)
					r_end = (
						f"{p_start}{_inv_ts_hex(criteria.since_ms)}\x01"
						if criteria.since_ms is not None
						else p_end
					)
					if active_cursor is not None:
						ts_bound = (
							f"{p_start}{_inv_ts_hex(active_cursor.last_move_at_ms)}\x00"
							f"{_inv_ts_hex(active_cursor.created_at_ms)}\x01"
						)
						r_end = min(r_end, ts_bound)
				else:
					idx_tbl = rtxn.open_table(self._tables.games_by_date)
					reverse = False
					r_start = (
						f"{p_start}{_inv_ts_hex(criteria.until_ms)}\x00"
						if criteria.until_ms is not None
						else p_start
					)
					r_end = (
						f"{p_start}{_inv_ts_hex(criteria.since_ms)}\x01"
						if criteria.since_ms is not None
						else p_end
					)
					if active_cursor is not None:
						cursor_key = (
							f"{p_start}{_inv_ts_hex(active_cursor.last_move_at_ms)}\x00"
							f"{_inv_ts_hex(active_cursor.created_at_ms)}\x00"
							f"{active_cursor.game_id}\x00"
						)
						r_start = max(r_start, cursor_key)

				if sort is CompletedGameSort.OLDEST:
					pending_group: list[CompletedGameSummary] = []
					pending_ts: tuple[int, int] | None = None
					cursor_pair = (
						(active_cursor.last_move_at_ms, active_cursor.created_at_ms)
						if active_cursor is not None
						else None
					)

					def _flush_page_group() -> bool:
						nonlocal skipped
						pending_group.sort(key=lambda item: item.game_id)
						for g in pending_group:
							if active_cursor is not None and cursor_pair is not None:
								g_pair = (g.last_move_at_ms, g.created_at_ms)
								if g_pair < cursor_pair or (
									g_pair == cursor_pair and g.game_id <= active_cursor.game_id
								):
									continue
							elif skipped < start_offset:
								skipped += 1
								continue
							matched.append(g)
							if len(matched) >= fetch_target:
								pending_group.clear()
								return True
						pending_group.clear()
						return False

					for _idx_k, game_id in idx_tbl.range(r_start, r_end, reverse=reverse):
						raw = games_tbl.get(_ns_key(account_id, game_id))
						if raw is None:
							continue
						game = _deserialize_completed_game(raw)
						if game is None or not _matches_game_filter(game, criteria):
							continue
						ts_pair = (game.last_move_at_ms, game.created_at_ms)
						if pending_ts is not None and ts_pair != pending_ts and _flush_page_group():
							break
						pending_ts = ts_pair
						pending_group.append(game)
					else:
						if pending_group:
							_flush_page_group()
				else:
					effective_skip = 0 if active_cursor is not None else start_offset
					for _idx_k, game_id in idx_tbl.range(r_start, r_end, reverse=reverse):
						raw = games_tbl.get(_ns_key(account_id, game_id))
						if raw is None:
							continue
						game = _deserialize_completed_game(raw)
						if game is None or not _matches_game_filter(game, criteria):
							continue
						if skipped < effective_skip:
							skipped += 1
							continue
						matched.append(game)
						if len(matched) >= fetch_target:
							break

			has_more = len(matched) > page_limit
			page_items = tuple(matched[:page_limit])
			next_cur = (
				GamePageCursor(
					sort=sort,
					last_move_at_ms=page_items[-1].last_move_at_ms,
					created_at_ms=page_items[-1].created_at_ms,
					opponent_name=page_items[-1].opponent_name,
					game_id=page_items[-1].game_id,
				)
				if has_more and page_items
				else None
			)
			return CompletedGamesPage(
				items=page_items,
				total_downloaded=total_downloaded,
				has_more_local=has_more,
				next_cursor=next_cur,
				offset=start_offset,
			)

	def commit_completed_game_batch(
		self,
		account_id: str,
		batch: Iterable[CompletedGameSummary],
		*,
		older: bool,
		batch_size: int,
		now: float,
		previous_cursor: CompletedGameSyncCursor | None,
		page_limit: int = 50,
	) -> tuple[CompletedGameSyncCursor, CompletedGamesPage]:
		"""Atomically upsert a synchronized batch, advance the sync cursor, and return the first page."""
		items = tuple(batch)
		namespace = _account_namespace(account_id)
		count_key = f"completed_count:{account_id}"

		def work(tx: Any) -> CompletedGameSyncCursor:
			if self._backend_kind != "redb":
				acct_map = tx.completed_games.setdefault(account_id, {})
				existing_before = len(acct_map)
				for game in items:
					pgn_exists = (namespace, game.game_id) in tx.game_pgns
					prior = acct_map.get(game.game_id)
					has_pgn = bool(
						game.has_pgn or pgn_exists or (prior.has_pgn if prior is not None else False)
					)
					acct_map[game.game_id] = CompletedGameSummary(**{**game.__dict__, "has_pgn": has_pgn})
				total_after = len(acct_map)
			else:
				assert self._tables is not None
				games_tbl = tx.open_table(self._tables.completed_games)
				date_tbl = tx.open_table(self._tables.games_by_date)
				opp_tbl = tx.open_table(self._tables.games_by_opponent)
				export_tbl = tx.open_table(self._tables.game_exports)
				meta_tbl = tx.open_table(self._tables.schema_metadata)
				existing_before = _decode_u64(meta_tbl.get(count_key))
				count = existing_before
				for game in items:
					gkey = _ns_key(account_id, game.game_id)
					old_raw = games_tbl.get(gkey)
					old_game = _deserialize_completed_game(old_raw) if old_raw is not None else None
					if old_game is not None:
						date_tbl.remove(_date_index_key(account_id, old_game))
						opp_tbl.remove(_opponent_index_key(account_id, old_game))
					else:
						count += 1
					pgn_exists = export_tbl.get(_ns_key(namespace, game.game_id)) is not None
					has_pgn = bool(
						game.has_pgn or pgn_exists or (old_game.has_pgn if old_game is not None else False)
					)
					games_tbl[gkey] = _serialize_completed_game(game, has_pgn=has_pgn, updated_at=now)
					date_tbl[_date_index_key(account_id, game)] = game.game_id
					opp_tbl[_opponent_index_key(account_id, game)] = game.game_id
				meta_tbl[count_key] = _encode_u64(count)
				total_after = count

			newest_candidates = [g.last_move_at_ms for g in items if g.last_move_at_ms > 0]
			if previous_cursor is not None and previous_cursor.newest_ms is not None:
				newest_candidates.append(previous_cursor.newest_ms)
			oldest_candidates = [g.last_move_at_ms for g in items if g.last_move_at_ms > 0]
			if previous_cursor is not None and previous_cursor.oldest_ms is not None:
				oldest_candidates.append(previous_cursor.oldest_ms)
			exhausted = previous_cursor.exhausted_older if previous_cursor is not None else False
			if older:
				if len(items) < batch_size or total_after == existing_before:
					exhausted = True
			elif previous_cursor is None and len(items) < batch_size:
				exhausted = True
			new_cursor = CompletedGameSyncCursor(
				account_id=account_id,
				newest_ms=max(newest_candidates) if newest_candidates else None,
				oldest_ms=min(oldest_candidates) if oldest_candidates else None,
				exhausted_older=exhausted,
				total_synced=total_after,
				last_sync_at=now,
			)
			if self._backend_kind != "redb":
				tx.game_sync_cursors[account_id] = new_cursor
			else:
				assert self._tables is not None
				payload = {
					"newest_ms": new_cursor.newest_ms,
					"oldest_ms": new_cursor.oldest_ms,
					"exhausted_older": new_cursor.exhausted_older,
					"total_synced": new_cursor.total_synced,
					"last_sync_at": new_cursor.last_sync_at,
				}
				tx.open_table(self._tables.sync_checkpoints)[account_id] = _encode_json(payload)
			return new_cursor

		new_cursor = self._run_tx(work)
		page = self.query_completed_games_page(account_id, limit=page_limit)
		return new_cursor, page  # type: ignore[return-value]

	def commit_finished_game(
		self,
		account_id: str,
		summary: CompletedGameSummary,
		*,
		now: float,
		page_limit: int = 50,
	) -> tuple[CompletedGameSyncCursor, CompletedGamesPage]:
		"""Atomically insert one finished game, update the sync cursor, and return the first page."""
		namespace = _account_namespace(account_id)
		count_key = f"completed_count:{account_id}"

		def work(tx: Any) -> CompletedGameSyncCursor:
			if self._backend_kind != "redb":
				acct_map = tx.completed_games.setdefault(account_id, {})
				pgn_exists = (namespace, summary.game_id) in tx.game_pgns
				prior = acct_map.get(summary.game_id)
				has_pgn = bool(
					summary.has_pgn or pgn_exists or (prior.has_pgn if prior is not None else False)
				)
				acct_map[summary.game_id] = CompletedGameSummary(**{**summary.__dict__, "has_pgn": has_pgn})
				total = len(acct_map)
				cursor = tx.game_sync_cursors.get(account_id)
			else:
				assert self._tables is not None
				games_tbl = tx.open_table(self._tables.completed_games)
				date_tbl = tx.open_table(self._tables.games_by_date)
				opp_tbl = tx.open_table(self._tables.games_by_opponent)
				export_tbl = tx.open_table(self._tables.game_exports)
				meta_tbl = tx.open_table(self._tables.schema_metadata)
				ckpt_tbl = tx.open_table(self._tables.sync_checkpoints)
				count = _decode_u64(meta_tbl.get(count_key))
				gkey = _ns_key(account_id, summary.game_id)
				old_raw = games_tbl.get(gkey)
				old_game = _deserialize_completed_game(old_raw) if old_raw is not None else None
				if old_game is not None:
					date_tbl.remove(_date_index_key(account_id, old_game))
					opp_tbl.remove(_opponent_index_key(account_id, old_game))
				else:
					count += 1
				pgn_exists = export_tbl.get(_ns_key(namespace, summary.game_id)) is not None
				has_pgn = bool(
					summary.has_pgn or pgn_exists or (old_game.has_pgn if old_game is not None else False)
				)
				games_tbl[gkey] = _serialize_completed_game(summary, has_pgn=has_pgn, updated_at=now)
				date_tbl[_date_index_key(account_id, summary)] = summary.game_id
				opp_tbl[_opponent_index_key(account_id, summary)] = summary.game_id
				meta_tbl[count_key] = _encode_u64(count)
				total = count
				raw_cursor = _decode_json(ckpt_tbl.get(account_id))
				cursor = (
					CompletedGameSyncCursor(
						account_id=account_id,
						newest_ms=(
							int(raw_cursor["newest_ms"])
							if isinstance(raw_cursor, dict) and raw_cursor.get("newest_ms") is not None
							else None
						),
						oldest_ms=(
							int(raw_cursor["oldest_ms"])
							if isinstance(raw_cursor, dict) and raw_cursor.get("oldest_ms") is not None
							else None
						),
						exhausted_older=bool(raw_cursor.get("exhausted_older", False))
						if isinstance(raw_cursor, dict)
						else False,
						total_synced=int(raw_cursor.get("total_synced") or 0)
						if isinstance(raw_cursor, dict)
						else 0,
						last_sync_at=(
							float(raw_cursor["last_sync_at"])
							if isinstance(raw_cursor, dict) and raw_cursor.get("last_sync_at") is not None
							else None
						),
					)
					if isinstance(raw_cursor, dict)
					else None
				)

			newest = max(
				filter(None, [summary.last_move_at_ms, cursor.newest_ms if cursor else None]),
				default=None,
			)
			oldest = min(
				filter(None, [summary.last_move_at_ms, cursor.oldest_ms if cursor else None]),
				default=None,
			)
			new_cursor = CompletedGameSyncCursor(
				account_id=account_id,
				newest_ms=newest,
				oldest_ms=oldest,
				exhausted_older=cursor.exhausted_older if cursor else False,
				total_synced=total,
				last_sync_at=now,
			)
			if self._backend_kind != "redb":
				tx.game_sync_cursors[account_id] = new_cursor
			else:
				assert self._tables is not None
				payload = {
					"newest_ms": new_cursor.newest_ms,
					"oldest_ms": new_cursor.oldest_ms,
					"exhausted_older": new_cursor.exhausted_older,
					"total_synced": new_cursor.total_synced,
					"last_sync_at": new_cursor.last_sync_at,
				}
				tx.open_table(self._tables.sync_checkpoints)[account_id] = _encode_json(payload)
			return new_cursor

		new_cursor = self._run_tx(work)
		page = self.query_completed_games_page(account_id, limit=page_limit)
		return new_cursor, page  # type: ignore[return-value]

	def get_game_sync_cursor(self, account_id: str) -> CompletedGameSyncCursor | None:
		with self._lifecycle_lock:
			self._require_open()
			if self._backend_kind != "redb":
				with self._write_lock:
					assert self._mem is not None
					return self._mem.game_sync_cursors.get(account_id)
			assert self._db is not None and self._tables is not None
			with self._db.begin_read() as rtxn:
				raw = rtxn.open_table(self._tables.sync_checkpoints).get(account_id)
			data = _decode_json(raw)
			if not isinstance(data, dict):
				return None
			return CompletedGameSyncCursor(
				account_id=account_id,
				newest_ms=int(data["newest_ms"]) if data.get("newest_ms") is not None else None,  # type: ignore[arg-type]
				oldest_ms=int(data["oldest_ms"]) if data.get("oldest_ms") is not None else None,  # type: ignore[arg-type]
				exhausted_older=bool(data.get("exhausted_older", False)),
				total_synced=int(data.get("total_synced") or 0),  # type: ignore[arg-type]
				last_sync_at=float(data["last_sync_at"]) if data.get("last_sync_at") is not None else None,  # type: ignore[arg-type]
			)

	def save_game_sync_cursor(self, cursor: CompletedGameSyncCursor) -> None:
		payload = {
			"newest_ms": cursor.newest_ms,
			"oldest_ms": cursor.oldest_ms,
			"exhausted_older": cursor.exhausted_older,
			"total_synced": cursor.total_synced,
			"last_sync_at": cursor.last_sync_at,
		}

		def work(tx: Any) -> None:
			if self._backend_kind != "redb":
				tx.game_sync_cursors[cursor.account_id] = cursor
				return
			assert self._tables is not None
			tx.open_table(self._tables.sync_checkpoints)[cursor.account_id] = _encode_json(payload)

		self._run_tx(work)

	def count_completed_games(self, account_id: str) -> int:
		with self._lifecycle_lock:
			self._require_open()
			if self._backend_kind != "redb":
				with self._write_lock:
					assert self._mem is not None
					return len(self._mem.completed_games.get(account_id, {}))
			assert self._db is not None and self._tables is not None
			with self._db.begin_read() as rtxn:
				raw = rtxn.open_table(self._tables.schema_metadata).get(f"completed_count:{account_id}")
				return _decode_u64(raw)

	def get_game_pgn(self, game_id: str, *, account_id: str | None = None) -> tuple[str, float] | None:
		namespace = _account_namespace(account_id)
		now = self._wall_clock()
		key = _ns_key(namespace, game_id)
		with self._lifecycle_lock:
			self._require_open()
			if self._backend_kind != "redb":
				with self._write_lock:
					assert self._mem is not None
					entry = self._mem.game_pgns.get((namespace, game_id))
					if entry is None:
						return None
					pgn_text, fetched_at, _last_acc, bsz = entry
					self._mem.game_pgns[(namespace, game_id)] = (pgn_text, fetched_at, now, bsz)
					return (pgn_text, fetched_at)

			assert self._db is not None and self._tables is not None
			with self._db.begin_read() as rtxn:
				raw = rtxn.open_table(self._tables.game_exports).get(key)
			decoded = _decode_export_value(raw)
			if decoded is None:
				return None
			pgn_text, fetched_at, prev_accessed, _byte_size = decoded
			if int(now * 1000.0) != int(prev_accessed * 1000.0):
				def touch(txn: Any) -> None:
					assert self._tables is not None
					export_tbl = txn.open_table(self._tables.game_exports)
					lru_tbl = txn.open_table(self._tables.cache_lru)
					cur_decoded = _decode_export_value(export_tbl.get(key))
					if cur_decoded is None:
						return
					cur_text, cur_fetched, cur_acc, _bsz = cur_decoded
					lru_tbl.remove(_lru_key(cur_acc, "pgn", key))
					new_raw, _ = _encode_export_value(cur_text, cur_fetched, now)
					export_tbl[key] = new_raw
					lru_tbl[_lru_key(now, "pgn", key)] = _encode_json({
						"kind": "pgn",
						"item_key": key,
						"namespace": namespace,
						"game_id": game_id,
					})

				self._run_tx(touch)
			return (pgn_text, fetched_at)

	def save_game_pgn(self, game_id: str, pgn_text: str, *, account_id: str | None = None) -> None:
		namespace = _account_namespace(account_id)
		now = self._wall_clock()
		key = _ns_key(namespace, game_id)
		encoded, byte_size = _encode_export_value(pgn_text, now, now)

		def work(tx: Any) -> None:
			if self._backend_kind != "redb":
				tx.game_pgns[(namespace, game_id)] = (pgn_text, now, now, byte_size)
				if account_id and account_id in tx.completed_games and game_id in tx.completed_games[account_id]:
					old_g = tx.completed_games[account_id][game_id]
					tx.completed_games[account_id][game_id] = CompletedGameSummary(
						**{**old_g.__dict__, "has_pgn": True}
					)
				self._mem_enforce_budget(tx, now)
				return

			assert self._tables is not None
			export_tbl = tx.open_table(self._tables.game_exports)
			lru_tbl = tx.open_table(self._tables.cache_lru)
			meta_tbl = tx.open_table(self._tables.schema_metadata)
			games_tbl = tx.open_table(self._tables.completed_games)
			total = self._redb_get_total_bytes(meta_tbl)
			prev_decoded = _decode_export_value(export_tbl.get(key))
			if prev_decoded is not None:
				lru_tbl.remove(_lru_key(prev_decoded[2], "pgn", key))
				total = max(0, total - prev_decoded[3])
			export_tbl[key] = encoded
			lru_tbl[_lru_key(now, "pgn", key)] = _encode_json({
				"kind": "pgn",
				"item_key": key,
				"namespace": namespace,
				"game_id": game_id,
			})
			if account_id:
				gkey = _ns_key(account_id, game_id)
				g_obj = _decode_json(games_tbl.get(gkey))
				if isinstance(g_obj, dict) and not g_obj.get("has_pgn"):
					g_obj["has_pgn"] = True
					games_tbl[gkey] = _encode_json(g_obj)
			self._redb_set_total_bytes(meta_tbl, total + byte_size)
			self._redb_enforce_budget(tx, now)

		self._run_tx(work)

	# --- Maintenance, Cleanup & Eviction ---

	def clear_account_data(self, account_id: str) -> int:
		namespace = _account_namespace(account_id)

		def work(tx: Any) -> int:
			if self._backend_kind != "redb":
				removed = 0
				for k in [k for k in tx.datasets if k[0] == namespace]:
					del tx.datasets[k]
					removed += 1
				for k in [k for k in tx.game_pgns if k[0] == namespace]:
					del tx.game_pgns[k]
					removed += 1
				if account_id in tx.completed_games:
					removed += len(tx.completed_games.pop(account_id))
				if tx.game_sync_cursors.pop(account_id, None) is not None:
					removed += 1
				if tx.accounts.pop(account_id, None) is not None:
					removed += 1
				if tx.active_account_id == account_id:
					tx.active_account_id = None
				return removed

			assert self._tables is not None
			deleted = 0
			cache_tbl = tx.open_table(self._tables.api_cache)
			export_tbl = tx.open_table(self._tables.game_exports)
			lru_tbl = tx.open_table(self._tables.cache_lru)
			meta_tbl = tx.open_table(self._tables.schema_metadata)
			games_tbl = tx.open_table(self._tables.completed_games)
			date_tbl = tx.open_table(self._tables.games_by_date)
			opp_tbl = tx.open_table(self._tables.games_by_opponent)
			total = self._redb_get_total_bytes(meta_tbl)

			ns_start, ns_end = _scope_prefix_bounds(namespace)
			for k, raw in list(cache_tbl.range(ns_start, ns_end)):
				cache_tbl.remove(k)
				old = _decode_json(raw)
				if isinstance(old, dict):
					if isinstance(old.get("lru_key"), str):
						lru_tbl.remove(old["lru_key"])
					total = max(0, total - int(old.get("byte_size") or 0))  # type: ignore[arg-type]
				deleted += 1

			for k, raw in list(export_tbl.range(ns_start, ns_end)):
				export_tbl.remove(k)
				decoded = _decode_export_value(raw)
				if decoded is not None:
					lru_tbl.remove(_lru_key(decoded[2], "pgn", k))
					total = max(0, total - decoded[3])
				deleted += 1

			acct_start, acct_end = _scope_prefix_bounds(account_id)
			for k, _ in list(games_tbl.range(acct_start, acct_end)):
				games_tbl.remove(k)
				deleted += 1
			for k, _ in list(date_tbl.range(acct_start, acct_end)):
				date_tbl.remove(k)
			for k, _ in list(opp_tbl.range(acct_start, acct_end)):
				opp_tbl.remove(k)

			meta_tbl.remove(f"completed_count:{account_id}")
			if tx.open_table(self._tables.sync_checkpoints).remove(account_id) is not None:
				deleted += 1
			if tx.open_table(self._tables.accounts).remove(account_id) is not None:
				deleted += 1
			active_raw = meta_tbl.get("active_account_id")
			if _decode_json(active_raw) == account_id:
				meta_tbl.remove("active_account_id")
			self._redb_set_total_bytes(meta_tbl, total)
			return deleted

		return int(self._run_tx(work))  # type: ignore[arg-type]

	def clear_downloaded_data(self, *, include_game_library: bool = False) -> int:
		"""Clear disposable API cache and optionally downloaded completed-game library."""

		def work(tx: Any) -> int:
			if self._backend_kind != "redb":
				removed = len(tx.datasets) + len(tx.broadcast_events) + len(tx.broadcast_rounds)
				tx.datasets.clear()
				tx.broadcast_events.clear()
				tx.broadcast_rounds.clear()
				if include_game_library:
					removed += len(tx.game_pgns) + sum(len(m) for m in tx.completed_games.values()) + len(
						tx.game_sync_cursors
					)
					tx.game_pgns.clear()
					tx.completed_games.clear()
					tx.game_sync_cursors.clear()
				return removed

			assert self._tables is not None
			removed = 0
			cache_tbl = tx.open_table(self._tables.api_cache)
			evt_tbl = tx.open_table(self._tables.broadcast_events)
			rnd_tbl = tx.open_table(self._tables.broadcast_rounds)
			lru_tbl = tx.open_table(self._tables.cache_lru)
			meta_tbl = tx.open_table(self._tables.schema_metadata)
			export_tbl = tx.open_table(self._tables.game_exports)

			for k, _ in list(cache_tbl.range()):
				cache_tbl.remove(k)
				removed += 1
			for k, _ in list(evt_tbl.range()):
				evt_tbl.remove(k)
				removed += 1
			for k, _ in list(rnd_tbl.range()):
				rnd_tbl.remove(k)
				removed += 1

			if include_game_library:
				for k, _ in list(export_tbl.range()):
					export_tbl.remove(k)
					removed += 1
				for k, _ in list(lru_tbl.range()):
					lru_tbl.remove(k)
				games_tbl = tx.open_table(self._tables.completed_games)
				date_tbl = tx.open_table(self._tables.games_by_date)
				opp_tbl = tx.open_table(self._tables.games_by_opponent)
				ckpt_tbl = tx.open_table(self._tables.sync_checkpoints)
				for k, _ in list(games_tbl.range()):
					games_tbl.remove(k)
					removed += 1
				for k, _ in list(date_tbl.range()):
					date_tbl.remove(k)
				for k, _ in list(opp_tbl.range()):
					opp_tbl.remove(k)
				for k, _ in list(ckpt_tbl.range()):
					ckpt_tbl.remove(k)
					removed += 1
				for mk, _ in list(meta_tbl.range("completed_count:", "completed_count;")):
					meta_tbl.remove(mk)
				self._redb_set_total_bytes(meta_tbl, 0)
			else:
				# Rebuild LRU table and total byte counter strictly from remaining game_exports.
				for lk, _ in list(lru_tbl.range()):
					lru_tbl.remove(lk)
				new_total = 0
				for k, raw in export_tbl.range():
					decoded = _decode_export_value(raw)
					if decoded is None:
						continue
					new_total += decoded[3]
					lru_tbl[_lru_key(decoded[2], "pgn", k)] = _encode_json({"kind": "pgn", "item_key": k})
				self._redb_set_total_bytes(meta_tbl, new_total)
			return removed

		return int(self._run_tx(work))  # type: ignore[arg-type]

	def storage_size_bytes(self) -> int:
		with self._lifecycle_lock:
			if self._closed or self._readiness in (
				StorageReadiness.NOT_INITIALIZED,
				StorageReadiness.INITIALIZING,
				StorageReadiness.FAILED,
			):
				return 0
			self._require_open()
			if self._backend_kind != "redb":
				with self._write_lock:
					assert self._mem is not None
					total = sum(int(v.get("byte_size") or 0) for v in self._mem.datasets.values())  # type: ignore[arg-type]
					total += sum(v[3] for v in self._mem.game_pgns.values())
					return total
			if self._db_path is not None and self._db_path.is_file():
				return self._db_path.stat().st_size
			assert self._db is not None and self._tables is not None
			with self._db.begin_read() as rtxn:
				return self._redb_get_total_bytes(rtxn.open_table(self._tables.schema_metadata))

	def close(self) -> None:
		with self._lifecycle_lock, self._write_lock:
			if self._closed:
				return
			self._readiness = StorageReadiness.CLOSING
			self._closed = True
			if self._db is not None:
				self._close_redb_handle(self._db)
				self._db = None
			self._tables = None
			self._mem = None
			self._readiness = StorageReadiness.CLOSED
