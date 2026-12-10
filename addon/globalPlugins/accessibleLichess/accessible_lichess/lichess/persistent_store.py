"""SQLite-backed persistent local storage for ChessBeacon Lichess datasets."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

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
)

SCHEMA_VERSION = 1
_DEFAULT_MAX_BYTES = 32 * 1024 * 1024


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


def _account_namespace(account_id: str | None) -> str:
	if account_id is None or not account_id.strip():
		return "public"
	return f"account:{account_id.strip()}"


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
				metadata_completeness=MetadataCompleteness(str(item.get("metadata_completeness") or MetadataCompleteness.PREVIEW.value)),
			)
		)
	completeness = MetadataCompleteness(str(data.get("metadata_completeness") or MetadataCompleteness.COMPLETE.value))
	return BroadcastRoundDetails(round=round_info, games=tuple(games), metadata_completeness=completeness)


class PersistentLichessStore:
	"""Atomic, corruption-recoverable SQLite store for Lichess cache & game history."""

	def __init__(
		self,
		db_path: Path | str | None = None,
		*,
		max_bytes: int = _DEFAULT_MAX_BYTES,
		wall_clock: Callable[[], float] = time.time,
	) -> None:
		if max_bytes < 1024:
			raise ValueError("max_bytes must be at least 1024 bytes")
		self._db_path = Path(db_path) if db_path not in (None, ":memory:") else None
		self._is_memory = db_path == ":memory:" or db_path is None
		self._max_bytes = max_bytes
		self._wall_clock = wall_clock
		self._lock = threading.RLock()
		self._closed = False
		self._conn: sqlite3.Connection | None = None
		self._open_and_initialize()

	def _open_and_initialize(self) -> None:
		with self._lock:
			if self._db_path is not None:
				self._db_path.parent.mkdir(parents=True, exist_ok=True)
			try:
				self._connect_and_migrate()
			except sqlite3.DatabaseError:
				self._recover_corrupt_database()

	def _connect_and_migrate(self) -> None:
		target = ":memory:" if self._is_memory or self._db_path is None else str(self._db_path)
		conn = sqlite3.connect(target, check_same_thread=False, isolation_level=None)
		self._conn = conn
		if not self._is_memory:
			conn.execute("PRAGMA journal_mode=WAL;")
			conn.execute("PRAGMA synchronous=NORMAL;")
		conn.execute("PRAGMA busy_timeout=5000;")
		conn.execute("BEGIN IMMEDIATE;")
		try:
			conn.execute(
				"CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
			)
			row = conn.execute("SELECT value FROM schema_meta WHERE key = 'version'").fetchone()
			version = int(row[0]) if row is not None else 0
			if version > SCHEMA_VERSION:
				raise sqlite3.DatabaseError(f"Unsupported future schema version {version}")
			if version < 1:
				self._create_v1_schema(conn)
				conn.execute(
					"INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('version', ?)",
					(str(SCHEMA_VERSION),),
				)
			if conn.in_transaction:
				conn.execute("COMMIT;")
		except Exception:
			try:
				conn.execute("ROLLBACK;")
			except sqlite3.Error:
				pass
			conn.close()
			self._conn = None
			raise

	def _recover_corrupt_database(self) -> None:
		if self._conn is not None:
			try:
				self._conn.close()
			except sqlite3.Error:
				pass
			self._conn = None
		if self._db_path is not None:
			for candidate in (
				self._db_path,
				Path(f"{self._db_path}-wal"),
				Path(f"{self._db_path}-shm"),
			):
				try:
					if candidate.exists():
						candidate.unlink()
				except OSError:
					pass
		self._connect_and_migrate()

	@staticmethod
	def _create_v1_schema(conn: sqlite3.Connection) -> None:
		statements = (
			"""
			CREATE TABLE IF NOT EXISTS app_meta (
				key TEXT PRIMARY KEY,
				value TEXT NOT NULL
			)
			""",
			"""
			CREATE TABLE IF NOT EXISTS account_profiles (
				account_id TEXT PRIMARY KEY,
				username TEXT NOT NULL,
				granted_scopes_json TEXT NOT NULL,
				last_verified_at REAL,
				updated_at REAL NOT NULL
			)
			""",
			"""
			CREATE TABLE IF NOT EXISTS dataset_entries (
				namespace TEXT NOT NULL,
				dataset_key TEXT NOT NULL,
				dataset_kind TEXT NOT NULL,
				payload_json TEXT NOT NULL,
				revision INTEGER NOT NULL,
				fetched_at REAL NOT NULL,
				expires_at REAL NOT NULL,
				max_retain_until REAL,
				last_accessed_at REAL NOT NULL,
				byte_size INTEGER NOT NULL,
				PRIMARY KEY (namespace, dataset_key)
			)
			""",
			"""
			CREATE TABLE IF NOT EXISTS broadcast_events (
				event_id TEXT PRIMARY KEY,
				payload_json TEXT NOT NULL,
				completeness TEXT NOT NULL,
				updated_at REAL NOT NULL
			)
			""",
			"""
			CREATE TABLE IF NOT EXISTS broadcast_rounds (
				round_id TEXT PRIMARY KEY,
				event_id TEXT NOT NULL,
				payload_json TEXT,
				completed_pgn_text TEXT,
				pgn_fetched_at REAL,
				updated_at REAL NOT NULL
			)
			""",
			"""
			CREATE TABLE IF NOT EXISTS completed_games (
				account_id TEXT NOT NULL,
				game_id TEXT NOT NULL,
				created_at_ms INTEGER NOT NULL,
				last_move_at_ms INTEGER NOT NULL,
				rated INTEGER NOT NULL,
				variant TEXT NOT NULL,
				speed TEXT NOT NULL,
				perf TEXT NOT NULL,
				status TEXT NOT NULL,
				winner TEXT,
				user_color TEXT NOT NULL,
				user_result TEXT NOT NULL,
				white_name TEXT NOT NULL,
				black_name TEXT NOT NULL,
				white_rating INTEGER,
				black_rating INTEGER,
				opponent_name TEXT NOT NULL,
				opponent_rating INTEGER,
				opening_eco TEXT,
				opening_name TEXT,
				clock_initial_seconds INTEGER,
				clock_increment_seconds INTEGER,
				days_per_turn INTEGER,
				turns INTEGER,
				has_pgn INTEGER NOT NULL DEFAULT 0,
				updated_at REAL NOT NULL,
				PRIMARY KEY (account_id, game_id)
			)
			""",
			"""
			CREATE INDEX IF NOT EXISTS idx_completed_games_recent
				ON completed_games(account_id, last_move_at_ms DESC, created_at_ms DESC, game_id)
			""",
			"""
			CREATE INDEX IF NOT EXISTS idx_completed_games_opponent
				ON completed_games(account_id, opponent_name COLLATE NOCASE)
			""",
			"""
			CREATE INDEX IF NOT EXISTS idx_completed_games_result
				ON completed_games(account_id, user_result)
			""",
			"""
			CREATE INDEX IF NOT EXISTS idx_completed_games_speed
				ON completed_games(account_id, speed)
			""",
			"""
			CREATE TABLE IF NOT EXISTS game_pgns (
				namespace TEXT NOT NULL,
				game_id TEXT NOT NULL,
				pgn_text TEXT NOT NULL,
				fetched_at REAL NOT NULL,
				last_accessed_at REAL NOT NULL,
				byte_size INTEGER NOT NULL,
				PRIMARY KEY (namespace, game_id)
			)
			""",
			"""
			CREATE TABLE IF NOT EXISTS game_sync_cursors (
				account_id TEXT PRIMARY KEY,
				newest_ms INTEGER,
				oldest_ms INTEGER,
				exhausted_older INTEGER NOT NULL DEFAULT 0,
				total_synced INTEGER NOT NULL DEFAULT 0,
				last_sync_at REAL
			)
			""",
		)
		for sql in statements:
			conn.execute(sql)

	def _require_conn(self) -> sqlite3.Connection:
		if self._closed or self._conn is None:
			raise RuntimeError("PersistentLichessStore is closed")
		return self._conn

	def _run_tx(self, fn: Callable[[sqlite3.Connection], object]) -> object:
		with self._lock:
			conn = self._require_conn()
			conn.execute("BEGIN IMMEDIATE;")
			try:
				result = fn(conn)
				conn.execute("COMMIT;")
				return result
			except Exception:
				try:
					conn.execute("ROLLBACK;")
				except sqlite3.Error:
					pass
				raise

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
		scopes_json = json.dumps(sorted(set(granted_scopes)))

		def work(conn: sqlite3.Connection) -> None:
			conn.execute(
				"""
				INSERT OR REPLACE INTO account_profiles
					(account_id, username, granted_scopes_json, last_verified_at, updated_at)
				VALUES (?, ?, ?, ?, ?)
				""",
				(account_id, username, scopes_json, last_verified_at, now),
			)
			conn.execute(
				"INSERT OR REPLACE INTO app_meta (key, value) VALUES ('active_account_id', ?)",
				(account_id,),
			)

		self._run_tx(work)

	def load_active_account_profile(self) -> StoredAccountProfile | None:
		with self._lock:
			conn = self._require_conn()
			row = conn.execute(
				"SELECT value FROM app_meta WHERE key = 'active_account_id'"
			).fetchone()
			if row is None or not row[0]:
				return None
			account_id = str(row[0])
			profile = conn.execute(
				"""
				SELECT account_id, username, granted_scopes_json, last_verified_at
				FROM account_profiles WHERE account_id = ?
				""",
				(account_id,),
			).fetchone()
			if profile is None:
				return None
			scopes = frozenset(json.loads(str(profile[2])))
			return StoredAccountProfile(
				account_id=str(profile[0]),
				username=str(profile[1]),
				granted_scopes=scopes,
				last_verified_at=float(profile[3]) if profile[3] is not None else None,
			)

	def clear_active_account_hint(self) -> None:
		self._run_tx(lambda conn: conn.execute("DELETE FROM app_meta WHERE key = 'active_account_id'"))

	# --- Generic Dataset Entries ---

	def get_dataset(self, *, namespace: str, dataset_key: str) -> StoredDatasetRecord | None:
		now = self._wall_clock()
		with self._lock:
			conn = self._require_conn()
			row = conn.execute(
				"""
				SELECT dataset_kind, payload_json, revision, fetched_at, expires_at, max_retain_until
				FROM dataset_entries
				WHERE namespace = ? AND dataset_key = ?
				""",
				(namespace, dataset_key),
			).fetchone()
			if row is None:
				return None
			max_retain = float(row[5]) if row[5] is not None else None
			if max_retain is not None and now > max_retain:
				self._run_tx(
					lambda tx: tx.execute(
						"DELETE FROM dataset_entries WHERE namespace = ? AND dataset_key = ?",
						(namespace, dataset_key),
					)
				)
				return None
			try:
				payload = json.loads(str(row[1]))
			except json.JSONDecodeError:
				return None
			self._run_tx(
				lambda tx: tx.execute(
					"UPDATE dataset_entries SET last_accessed_at = ? WHERE namespace = ? AND dataset_key = ?",
					(now, namespace, dataset_key),
				)
			)
			return StoredDatasetRecord(
				namespace=namespace,
				dataset_key=dataset_key,
				dataset_kind=str(row[0]),
				payload=payload,
				revision=int(row[2]),
				fetched_at=float(row[3]),
				expires_at=float(row[4]),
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

		def work(conn: sqlite3.Connection) -> None:
			conn.execute(
				"""
				INSERT OR REPLACE INTO dataset_entries (
					namespace, dataset_key, dataset_kind, payload_json, revision,
					fetched_at, expires_at, max_retain_until, last_accessed_at, byte_size
				) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
				""",
				(
					namespace,
					dataset_key,
					dataset_kind,
					payload_json,
					revision,
					now,
					expires_at,
					max_retain_until,
					now,
					byte_size,
				),
			)
			self._enforce_budget_locked(conn)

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
		self._run_tx(
			lambda conn: conn.execute(
				"DELETE FROM dataset_entries WHERE namespace = ? AND dataset_key LIKE ?",
				(namespace, f"{prefix}%"),
			)
		)

	# --- Normalized Broadcast Entities ---

	def upsert_broadcast_events(self, events: Iterable[BroadcastTournament]) -> None:
		now = self._wall_clock()
		items = tuple(events)
		if not items:
			return

		def work(conn: sqlite3.Connection) -> None:
			for event in items:
				existing = conn.execute(
					"SELECT payload_json, completeness FROM broadcast_events WHERE event_id = ?",
					(event.id,),
				).fetchone()
				to_store = event
				if (
					existing is not None
					and existing[1] == MetadataCompleteness.COMPLETE.value
					and event.metadata_completeness is MetadataCompleteness.PREVIEW
				):
					# Preserve richer details/rounds when a preview record arrives later.
					try:
						prior = _deserialize_tournament(json.loads(str(existing[0])))
						to_store = BroadcastTournament(
							id=event.id,
							name=event.name or prior.name,
							slug=event.slug or prior.slug,
							url=event.url or prior.url,
							rounds=event.rounds or prior.rounds,
							dates=event.dates or prior.dates,
							description=event.description or prior.description,
							default_round_id=event.default_round_id or prior.default_round_id,
							metadata_completeness=(
								prior.metadata_completeness
								if not event.rounds
								else event.metadata_completeness
							),
						)
					except (json.JSONDecodeError, KeyError, ValueError):
						pass
				payload_json = json.dumps(_serialize_tournament(to_store), separators=(",", ":"))
				conn.execute(
					"""
					INSERT OR REPLACE INTO broadcast_events (event_id, payload_json, completeness, updated_at)
					VALUES (?, ?, ?, ?)
					""",
					(to_store.id, payload_json, to_store.metadata_completeness.value, now),
				)
				for round_item in to_store.rounds:
					conn.execute(
						"""
						INSERT INTO broadcast_rounds (round_id, event_id, payload_json, completed_pgn_text, pgn_fetched_at, updated_at)
						VALUES (?, ?, NULL, NULL, NULL, ?)
						ON CONFLICT(round_id) DO UPDATE SET
							event_id = excluded.event_id,
							updated_at = excluded.updated_at
						""",
						(round_item.id, to_store.id, now),
					)

		self._run_tx(work)

	def get_broadcast_event(self, event_id: str) -> BroadcastTournament | None:
		with self._lock:
			conn = self._require_conn()
			row = conn.execute(
				"SELECT payload_json FROM broadcast_events WHERE event_id = ?",
				(event_id,),
			).fetchone()
			if row is None:
				return None
			try:
				return _deserialize_tournament(json.loads(str(row[0])))
			except (json.JSONDecodeError, KeyError, ValueError):
				return None

	def upsert_broadcast_round_details(
		self, details: BroadcastRoundDetails, *, event_id: str = ""
	) -> None:
		now = self._wall_clock()
		payload_json = json.dumps(_serialize_round_details(details), separators=(",", ":"))

		def work(conn: sqlite3.Connection) -> None:
			conn.execute(
				"""
				INSERT INTO broadcast_rounds (round_id, event_id, payload_json, completed_pgn_text, pgn_fetched_at, updated_at)
				VALUES (?, ?, ?, NULL, NULL, ?)
				ON CONFLICT(round_id) DO UPDATE SET
					event_id = CASE WHEN excluded.event_id != '' THEN excluded.event_id ELSE broadcast_rounds.event_id END,
					payload_json = excluded.payload_json,
					updated_at = excluded.updated_at
				""",
				(details.round.id, event_id, payload_json, now),
			)

		self._run_tx(work)

	def get_broadcast_round_details(self, round_id: str) -> BroadcastRoundDetails | None:
		with self._lock:
			conn = self._require_conn()
			row = conn.execute(
				"SELECT payload_json FROM broadcast_rounds WHERE round_id = ?",
				(round_id,),
			).fetchone()
			if row is None or not row[0]:
				return None
			try:
				return _deserialize_round_details(json.loads(str(row[0])))
			except (json.JSONDecodeError, KeyError, ValueError):
				return None

	def save_completed_broadcast_round_pgn(self, round_id: str, event_id: str, pgn_text: str) -> None:
		now = self._wall_clock()

		def work(conn: sqlite3.Connection) -> None:
			conn.execute(
				"""
				INSERT INTO broadcast_rounds (round_id, event_id, payload_json, completed_pgn_text, pgn_fetched_at, updated_at)
				VALUES (?, ?, NULL, ?, ?, ?)
				ON CONFLICT(round_id) DO UPDATE SET
					completed_pgn_text = excluded.completed_pgn_text,
					pgn_fetched_at = excluded.pgn_fetched_at,
					updated_at = excluded.updated_at
				""",
				(round_id, event_id, pgn_text, now, now),
			)

		self._run_tx(work)

	def get_completed_broadcast_round_pgn(self, round_id: str) -> tuple[str, float] | None:
		with self._lock:
			conn = self._require_conn()
			row = conn.execute(
				"SELECT completed_pgn_text, pgn_fetched_at FROM broadcast_rounds WHERE round_id = ?",
				(round_id,),
			).fetchone()
			if row is None or not row[0] or row[1] is None:
				return None
			return (str(row[0]), float(row[1]))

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
			if event is not None:
				events.append(event)
		if len(events) != len(record.payload):
			return None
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

	# --- Account-Partitioned Completed Games & PGNs ---

	def upsert_completed_games(self, account_id: str, games: Iterable[CompletedGameSummary]) -> int:
		items = tuple(games)
		if not items:
			return 0
		now = self._wall_clock()
		namespace = _account_namespace(account_id)

		def work(conn: sqlite3.Connection) -> int:
			changed = 0
			for game in items:
				pgn_exists = conn.execute(
					"SELECT 1 FROM game_pgns WHERE namespace = ? AND game_id = ?",
					(namespace, game.game_id),
				).fetchone() is not None
				conn.execute(
					"""
					INSERT OR REPLACE INTO completed_games (
						account_id, game_id, created_at_ms, last_move_at_ms, rated, variant,
						speed, perf, status, winner, user_color, user_result,
						white_name, black_name, white_rating, black_rating,
						opponent_name, opponent_rating, opening_eco, opening_name,
						clock_initial_seconds, clock_increment_seconds, days_per_turn,
						turns, has_pgn, updated_at
					) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
					""",
					(
						account_id,
						game.game_id,
						game.created_at_ms,
						game.last_move_at_ms,
						1 if game.rated else 0,
						game.variant,
						game.speed,
						game.perf,
						game.status,
						game.winner,
						game.user_color,
						game.user_result,
						game.white_name,
						game.black_name,
						game.white_rating,
						game.black_rating,
						game.opponent_name,
						game.opponent_rating,
						game.opening_eco,
						game.opening_name,
						game.clock_initial_seconds,
						game.clock_increment_seconds,
						game.days_per_turn,
						game.turns,
						1 if (game.has_pgn or pgn_exists) else 0,
						now,
					),
				)
				changed += 1
			return changed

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
		clauses = ["account_id = ?"]
		params: list[object] = [account_id]
		if criteria.opponent_query.strip():
			clauses.append("LOWER(opponent_name) LIKE ?")
			params.append(f"%{criteria.opponent_query.strip().casefold()}%")
		if criteria.color.casefold() not in {"", "all"}:
			clauses.append("LOWER(user_color) = ?")
			params.append(criteria.color.casefold())
		if criteria.result.casefold() not in {"", "all"}:
			clauses.append("LOWER(user_result) = ?")
			params.append(criteria.result.casefold())
		if criteria.rated.casefold() == "rated":
			clauses.append("rated = 1")
		elif criteria.rated.casefold() == "casual":
			clauses.append("rated = 0")
		if criteria.speed.casefold() not in {"", "all"}:
			clauses.append("LOWER(speed) = ?")
			params.append(criteria.speed.casefold())
		if criteria.variant.casefold() not in {"", "all"}:
			clauses.append("LOWER(variant) = ?")
			params.append(criteria.variant.casefold())
		if criteria.opening_query.strip():
			clauses.append("LOWER(COALESCE(opening_eco, '') || ' ' || COALESCE(opening_name, '')) LIKE ?")
			params.append(f"%{criteria.opening_query.strip().casefold()}%")
		if criteria.since_ms is not None:
			clauses.append("last_move_at_ms >= ?")
			params.append(criteria.since_ms)
		if criteria.until_ms is not None:
			clauses.append("last_move_at_ms <= ?")
			params.append(criteria.until_ms)

		if sort is CompletedGameSort.OLDEST:
			order_by = "last_move_at_ms ASC, created_at_ms ASC, game_id ASC"
		elif sort is CompletedGameSort.OPPONENT:
			order_by = "opponent_name COLLATE NOCASE ASC, last_move_at_ms DESC, game_id ASC"
		else:
			order_by = "last_move_at_ms DESC, created_at_ms DESC, game_id ASC"

		sql = (
			"SELECT game_id, created_at_ms, last_move_at_ms, rated, variant, speed, perf, "
			"status, winner, user_color, user_result, white_name, black_name, "
			"white_rating, black_rating, opponent_name, opponent_rating, "
			"opening_eco, opening_name, clock_initial_seconds, clock_increment_seconds, "
			"days_per_turn, turns, has_pgn "
			f"FROM completed_games WHERE {' AND '.join(clauses)} ORDER BY {order_by}"
		)
		if limit is not None:
			sql += " LIMIT ? OFFSET ?"
			params.extend([limit, max(0, offset)])

		with self._lock:
			conn = self._require_conn()
			rows = conn.execute(sql, params).fetchall()
			return tuple(
				CompletedGameSummary(
					game_id=str(row[0]),
					created_at_ms=int(row[1]),
					last_move_at_ms=int(row[2]),
					rated=bool(row[3]),
					variant=str(row[4]),
					speed=str(row[5]),
					perf=str(row[6]),
					status=str(row[7]),
					winner=str(row[8]) if row[8] is not None else None,
					user_color=str(row[9]),
					user_result=str(row[10]),
					white_name=str(row[11]),
					black_name=str(row[12]),
					white_rating=int(row[13]) if row[13] is not None else None,
					black_rating=int(row[14]) if row[14] is not None else None,
					opponent_name=str(row[15]),
					opponent_rating=int(row[16]) if row[16] is not None else None,
					opening_eco=str(row[17]) if row[17] is not None else None,
					opening_name=str(row[18]) if row[18] is not None else None,
					clock_initial_seconds=int(row[19]) if row[19] is not None else None,
					clock_increment_seconds=int(row[20]) if row[20] is not None else None,
					days_per_turn=int(row[21]) if row[21] is not None else None,
					turns=int(row[22]) if row[22] is not None else None,
					has_pgn=bool(row[23]),
				)
				for row in rows
			)

	def get_game_sync_cursor(self, account_id: str) -> CompletedGameSyncCursor | None:
		with self._lock:
			conn = self._require_conn()
			row = conn.execute(
				"""
				SELECT newest_ms, oldest_ms, exhausted_older, total_synced, last_sync_at
				FROM game_sync_cursors WHERE account_id = ?
				""",
				(account_id,),
			).fetchone()
			if row is None:
				return None
			return CompletedGameSyncCursor(
				account_id=account_id,
				newest_ms=int(row[0]) if row[0] is not None else None,
				oldest_ms=int(row[1]) if row[1] is not None else None,
				exhausted_older=bool(row[2]),
				total_synced=int(row[3]),
				last_sync_at=float(row[4]) if row[4] is not None else None,
			)

	def save_game_sync_cursor(self, cursor: CompletedGameSyncCursor) -> None:
		def work(conn: sqlite3.Connection) -> None:
			conn.execute(
				"""
				INSERT OR REPLACE INTO game_sync_cursors (
					account_id, newest_ms, oldest_ms, exhausted_older, total_synced, last_sync_at
				) VALUES (?, ?, ?, ?, ?, ?)
				""",
				(
					cursor.account_id,
					cursor.newest_ms,
					cursor.oldest_ms,
					1 if cursor.exhausted_older else 0,
					cursor.total_synced,
					cursor.last_sync_at,
				),
			)

		self._run_tx(work)

	def count_completed_games(self, account_id: str) -> int:
		with self._lock:
			conn = self._require_conn()
			row = conn.execute(
				"SELECT COUNT(*) FROM completed_games WHERE account_id = ?",
				(account_id,),
			).fetchone()
			return int(row[0]) if row is not None else 0

	def get_game_pgn(self, game_id: str, *, account_id: str | None = None) -> tuple[str, float] | None:
		namespace = _account_namespace(account_id)
		now = self._wall_clock()
		with self._lock:
			conn = self._require_conn()
			row = conn.execute(
				"SELECT pgn_text, fetched_at FROM game_pgns WHERE namespace = ? AND game_id = ?",
				(namespace, game_id),
			).fetchone()
			if row is None:
				return None
			self._run_tx(
				lambda tx: tx.execute(
					"UPDATE game_pgns SET last_accessed_at = ? WHERE namespace = ? AND game_id = ?",
					(now, namespace, game_id),
				)
			)
			return (str(row[0]), float(row[1]))

	def save_game_pgn(self, game_id: str, pgn_text: str, *, account_id: str | None = None) -> None:
		namespace = _account_namespace(account_id)
		now = self._wall_clock()
		byte_size = len(pgn_text.encode("utf-8"))

		def work(conn: sqlite3.Connection) -> None:
			conn.execute(
				"""
				INSERT OR REPLACE INTO game_pgns (
					namespace, game_id, pgn_text, fetched_at, last_accessed_at, byte_size
				) VALUES (?, ?, ?, ?, ?, ?)
				""",
				(namespace, game_id, pgn_text, now, now, byte_size),
			)
			if account_id:
				conn.execute(
					"UPDATE completed_games SET has_pgn = 1 WHERE account_id = ? AND game_id = ?",
					(account_id, game_id),
				)
			self._enforce_budget_locked(conn)

		self._run_tx(work)

	# --- Maintenance, Cleanup & Eviction ---

	def clear_account_data(self, account_id: str) -> int:
		namespace = _account_namespace(account_id)

		def work(conn: sqlite3.Connection) -> int:
			deleted = 0
			deleted += conn.execute("DELETE FROM dataset_entries WHERE namespace = ?", (namespace,)).rowcount
			deleted += conn.execute("DELETE FROM game_pgns WHERE namespace = ?", (namespace,)).rowcount
			deleted += conn.execute("DELETE FROM completed_games WHERE account_id = ?", (account_id,)).rowcount
			deleted += conn.execute("DELETE FROM game_sync_cursors WHERE account_id = ?", (account_id,)).rowcount
			deleted += conn.execute("DELETE FROM account_profiles WHERE account_id = ?", (account_id,)).rowcount
			return deleted

		return int(self._run_tx(work))  # type: ignore[arg-type]

	def clear_downloaded_data(self, *, include_game_library: bool = False) -> int:
		"""Clear disposable API cache and optionally downloaded completed-game library."""

		def work(conn: sqlite3.Connection) -> int:
			removed = 0
			removed += conn.execute("DELETE FROM dataset_entries").rowcount
			removed += conn.execute("DELETE FROM broadcast_events").rowcount
			removed += conn.execute("DELETE FROM broadcast_rounds").rowcount
			if include_game_library:
				removed += conn.execute("DELETE FROM game_pgns").rowcount
				removed += conn.execute("DELETE FROM completed_games").rowcount
				removed += conn.execute("DELETE FROM game_sync_cursors").rowcount
			return removed

		return int(self._run_tx(work))  # type: ignore[arg-type]

	def storage_size_bytes(self) -> int:
		with self._lock:
			conn = self._require_conn()
			total = conn.execute(
				"""
				SELECT
					COALESCE((SELECT SUM(byte_size) FROM dataset_entries), 0)
					+ COALESCE((SELECT SUM(byte_size) FROM game_pgns), 0)
					+ COALESCE((SELECT SUM(LENGTH(CAST(payload_json AS BLOB))) FROM broadcast_events), 0)
					+ COALESCE((SELECT SUM(LENGTH(CAST(COALESCE(completed_pgn_text, '') AS BLOB))) FROM broadcast_rounds), 0)
				"""
			).fetchone()
			return int(total[0]) if total is not None else 0

	def _enforce_budget_locked(self, conn: sqlite3.Connection) -> None:
		now = self._wall_clock()
		conn.execute(
			"DELETE FROM dataset_entries WHERE max_retain_until IS NOT NULL AND max_retain_until < ?",
			(now,),
		)
		while True:
			row = conn.execute(
				"""
				SELECT
					COALESCE((SELECT SUM(byte_size) FROM dataset_entries), 0)
					+ COALESCE((SELECT SUM(byte_size) FROM game_pgns), 0)
				"""
			).fetchone()
			used = int(row[0]) if row is not None else 0
			if used <= self._max_bytes:
				break
			victim_dataset = conn.execute(
				"SELECT namespace, dataset_key, last_accessed_at FROM dataset_entries ORDER BY last_accessed_at ASC LIMIT 1"
			).fetchone()
			victim_pgn = conn.execute(
				"SELECT namespace, game_id, last_accessed_at FROM game_pgns ORDER BY last_accessed_at ASC LIMIT 1"
			).fetchone()
			if victim_dataset is None and victim_pgn is None:
				break
			evict_dataset = (
				victim_dataset is not None
				and (victim_pgn is None or float(victim_dataset[2]) <= float(victim_pgn[2]))
			)
			if evict_dataset and victim_dataset is not None:
				conn.execute(
					"DELETE FROM dataset_entries WHERE namespace = ? AND dataset_key = ?",
					(victim_dataset[0], victim_dataset[1]),
				)
			elif victim_pgn is not None:
				ns = str(victim_pgn[0])
				gid = str(victim_pgn[1])
				conn.execute("DELETE FROM game_pgns WHERE namespace = ? AND game_id = ?", (ns, gid))
				if ns.startswith("account:"):
					account_id = ns.removeprefix("account:")
					conn.execute(
						"UPDATE completed_games SET has_pgn = 0 WHERE account_id = ? AND game_id = ?",
						(account_id, gid),
					)

	def close(self) -> None:
		with self._lock:
			if self._closed:
				return
			self._closed = True
			if self._conn is not None:
				try:
					self._conn.close()
				except sqlite3.Error:
					pass
				self._conn = None
