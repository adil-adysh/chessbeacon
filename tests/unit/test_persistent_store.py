from __future__ import annotations

import threading
from pathlib import Path

from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_models import (
	BroadcastGameStatus,
	BroadcastGameSummary,
	BroadcastPlayer,
	BroadcastRound,
	BroadcastRoundDetails,
	BroadcastSearchPage,
	BroadcastTournament,
	MetadataCompleteness,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	CompletedGameFilter,
	CompletedGameSort,
	CompletedGameSummary,
	CompletedGameSyncCursor,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.persistent_store import PersistentLichessStore


def _sample_game(
	game_id: str,
	*,
	ts: int = 1_700_000_000_000,
	opponent: str = "Dala1300",
	color: str = "black",
	result: str = "win",
	rated: bool = True,
	speed: str = "classical",
) -> CompletedGameSummary:
	white = "MeUser" if color == "white" else opponent
	black = opponent if color == "white" else "MeUser"
	winner = color if result == "win" else ("black" if color == "white" else "white") if result == "loss" else None
	return CompletedGameSummary(
		game_id=game_id,
		created_at_ms=ts - 60_000,
		last_move_at_ms=ts,
		rated=rated,
		variant="standard",
		speed=speed,
		perf=speed,
		status="mate" if winner else "draw",
		winner=winner,
		user_color=color,
		user_result=result,
		white_name=white,
		black_name=black,
		white_rating=1500,
		black_rating=1510,
		opponent_name=opponent,
		opponent_rating=1510,
		opening_eco="C50",
		opening_name="Italian Game",
		clock_initial_seconds=1800,
		clock_increment_seconds=0,
	)


def test_persistent_store_survives_restart_and_distinguishes_empty_from_missing(tmp_path: Path) -> None:
	db = tmp_path / "cache.redb"
	now = [1_000.0]
	store = PersistentLichessStore(db, wall_clock=lambda: now[0])
	assert store.backend_kind == "redb"
	assert store.is_persistent is True
	assert store.degraded_reason is None
	assert store.get_dataset(namespace="public", dataset_key="missing") is None
	store.put_dataset(
		namespace="public",
		dataset_key="empty_list",
		dataset_kind="official_broadcast_index",
		payload=[],
		revision=1,
		ttl_seconds=300.0,
	)
	store.save_account_profile(
		account_id="user1",
		username="UserOne",
		granted_scopes=("board:play", "study:read"),
		last_verified_at=999.0,
	)
	store.upsert_completed_games("user1", (_sample_game("abcd1234"),))
	store.save_game_pgn("abcd1234", '[Event "Test"]\n\n1. e4 e5 *\n', account_id="user1")
	store.close()

	reopened = PersistentLichessStore(db, wall_clock=lambda: now[0])
	try:
		empty = reopened.get_dataset(namespace="public", dataset_key="empty_list")
		assert empty is not None
		assert empty.payload == []
		profile = reopened.load_active_account_profile()
		assert profile is not None
		assert (profile.account_id, profile.username) == ("user1", "UserOne")
		games = reopened.query_completed_games("user1")
		assert len(games) == 1
		assert games[0].has_pgn is True
		assert reopened.get_game_pgn("abcd1234", account_id="user1") is not None
	finally:
		reopened.close()


def test_persistent_store_isolates_accounts_and_clears_without_cross_exposure(tmp_path: Path) -> None:
	db = tmp_path / "cache.redb"
	store = PersistentLichessStore(db)
	try:
		store.upsert_completed_games("accA", (_sample_game("aaaa1111", opponent="Alice"),))
		store.upsert_completed_games("accB", (_sample_game("bbbb2222", opponent="Bob"),))
		store.save_game_pgn("aaaa1111", '[Event "A"]\n\n1. e4 *\n', account_id="accA")

		assert [g.game_id for g in store.query_completed_games("accA")] == ["aaaa1111"]
		assert [g.game_id for g in store.query_completed_games("accB")] == ["bbbb2222"]
		assert store.get_game_pgn("aaaa1111", account_id="accB") is None
		assert store.get_game_pgn("aaaa1111", account_id="accA") is not None
	finally:
		store.close()


def test_persistent_store_recovers_from_corrupt_database_file(tmp_path: Path) -> None:
	db = tmp_path / "corrupt.redb"
	db.write_bytes(b"not a valid redb database header at all!!!")
	store = PersistentLichessStore(db)
	assert store.is_persistent is True
	assert db.with_name("corrupt.redb.corrupt").exists()
	try:
		store.put_dataset(
			namespace="public",
			dataset_key="ok",
			dataset_kind="test",
			payload={"ok": True},
			revision=1,
			ttl_seconds=60.0,
		)
		loaded = store.get_dataset(namespace="public", dataset_key="ok")
		assert loaded is not None
		assert loaded.payload == {"ok": True}
	finally:
		store.close()


def test_persistent_store_rolls_back_interrupted_transaction(tmp_path: Path) -> None:
	db = tmp_path / "tx.redb"
	store = PersistentLichessStore(db)
	try:
		store.upsert_completed_games("u1", (_sample_game("11112222"),))

		def failing_tx(txn) -> None:
			assert store._tables is not None
			tbl = txn.open_table(store._tables.completed_games)
			for k, _ in list(tbl.range()):
				tbl.remove(k)
			raise RuntimeError("interrupted mid-transaction")

		try:
			store._run_tx(failing_tx)
		except RuntimeError:
			pass
		assert len(store.query_completed_games("u1")) == 1
	finally:
		store.close()


def test_persistent_store_evicts_lru_entries_when_budget_exceeded(tmp_path: Path) -> None:
	db = tmp_path / "budget.redb"
	now = [100.0]
	store = PersistentLichessStore(db, max_bytes=2048, wall_clock=lambda: now[0])
	try:
		store.upsert_completed_games("u1", (_sample_game("game0001"), _sample_game("game0002")))
		store.save_game_pgn("game0001", "A" * 1200, account_id="u1")
		now[0] += 10.0
		store.save_game_pgn("game0002", "B" * 1200, account_id="u1")

		# Total exceeds 2048 bytes, so oldest accessed game0001 PGN must be evicted while metadata stays.
		assert store.get_game_pgn("game0001", account_id="u1") is None
		assert store.get_game_pgn("game0002", account_id="u1") is not None
		games = {g.game_id: g for g in store.query_completed_games("u1")}
		assert games["game0001"].has_pgn is False
		assert games["game0002"].has_pgn is True
	finally:
		store.close()


def test_persistent_store_normalizes_broadcast_entities_and_search(tmp_path: Path) -> None:
	db = tmp_path / "broadcast.redb"
	store = PersistentLichessStore(db)
	try:
		r1 = BroadcastRound("rnd00001", "Round 1", "round-1", "https://lichess.org/r1", False, finished_at=1_700_000_000)
		complete_event = BroadcastTournament(
			"evt00001",
			"World Championship",
			"world-championship",
			"https://lichess.org/evt",
			(r1,),
			metadata_completeness=MetadataCompleteness.COMPLETE,
		)
		store.upsert_broadcast_events((complete_event,))
		# Later preview from search must not erase complete round details.
		preview_event = BroadcastTournament(
			"evt00001",
			"World Championship",
			"world-championship",
			"https://lichess.org/evt",
			(),
			metadata_completeness=MetadataCompleteness.PREVIEW,
		)
		page = BroadcastSearchPage("world", 1, 20, None, None, (preview_event,))
		store.save_broadcast_search_page(
			namespace="account:u1",
			dataset_key="broadcast_search:world:1",
			page=page,
			revision=1,
			ttl_seconds=180.0,
		)
		loaded_event = store.get_broadcast_event("evt00001")
		assert loaded_event is not None
		assert loaded_event.rounds == (r1,)
		assert loaded_event.metadata_completeness is MetadataCompleteness.COMPLETE

		details = BroadcastRoundDetails(
			r1,
			(BroadcastGameSummary(
				"gm000001", BroadcastPlayer("A"), BroadcastPlayer("B"), BroadcastGameStatus.UNFINISHED,
				fen="rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
			),),
		)
		store.upsert_broadcast_round_details(details, event_id="evt00001")
		assert store.get_broadcast_round_details("rnd00001") == details
	finally:
		store.close()


def test_persistent_store_handles_concurrent_readers_writers_and_2000_games(tmp_path: Path) -> None:
	db = tmp_path / "scale.redb"
	store = PersistentLichessStore(db)
	try:
		games = [
			_sample_game(
				f"g{index:07d}",
				ts=1_700_000_000_000 + index * 1000,
				opponent=f"Player{index % 25}",
				color="white" if index % 2 == 0 else "black",
				result=("win", "loss", "draw")[index % 3],
				speed=("classical", "rapid", "blitz")[(index // 3) % 3],
			)
			for index in range(2000)
		]
		store.upsert_completed_games("scaleUser", games)
		store.save_game_sync_cursor(
			CompletedGameSyncCursor("scaleUser", newest_ms=games[-1].last_move_at_ms, oldest_ms=games[0].last_move_at_ms, total_synced=2000)
		)

		filtered = store.query_completed_games(
			"scaleUser",
			CompletedGameFilter(opponent_query="player7", result="win", speed="rapid"),
			CompletedGameSort.RECENT,
		)
		assert filtered
		assert all("player7" in g.opponent_name.casefold() and g.user_result == "win" for g in filtered)

		errors: list[Exception] = []

		def reader() -> None:
			try:
				for _ in range(20):
					assert store.count_completed_games("scaleUser") >= 2000
					store.query_completed_games("scaleUser", CompletedGameFilter(opponent_query="Player1"))
			except Exception as exc:  # noqa: BLE001 - capture any worker thread exception for assertion
				errors.append(exc)

		def writer() -> None:
			try:
				for i in range(10):
					store.put_dataset(
						namespace="public",
						dataset_key=f"k{i}",
						dataset_kind="test",
						payload=[i],
						revision=i,
						ttl_seconds=60.0,
					)
			except Exception as exc:  # noqa: BLE001 - capture any worker thread exception for assertion
				errors.append(exc)

		threads = [threading.Thread(target=reader) for _ in range(3)] + [threading.Thread(target=writer) for _ in range(2)]
		for t in threads:
			t.start()
		for t in threads:
			t.join(timeout=5.0)
		assert errors == []
	finally:
		store.close()


def test_persistent_store_secondary_indexes_pagination_updates_and_rebuild(tmp_path: Path) -> None:
	db = tmp_path / "indexes.redb"
	store = PersistentLichessStore(db)
	try:
		same_ts = 1_700_000_500_000
		g_a = _sample_game("gameaaaa", ts=same_ts, opponent="Alpha")
		g_b = _sample_game("gamebbbb", ts=same_ts, opponent="Zulu")
		g_c = _sample_game("gamecccc", ts=same_ts + 1000, opponent="Beta")
		store.upsert_completed_games("u1", (g_a, g_b, g_c))

		page1 = store.query_completed_games("u1", sort=CompletedGameSort.RECENT, limit=2, offset=0)
		page2 = store.query_completed_games("u1", sort=CompletedGameSort.RECENT, limit=2, offset=2)
		assert [g.game_id for g in page1] == ["gamecccc", "gameaaaa"]
		assert [g.game_id for g in page2] == ["gamebbbb"]
		by_opp = store.query_completed_games("u1", sort=CompletedGameSort.OPPONENT)
		assert [g.opponent_name for g in by_opp] == ["Alpha", "Beta", "Zulu"]

		# Update timestamp & opponent -> stale index entries must be removed, count stays 3.
		updated_a = CompletedGameSummary(**{**g_a.__dict__, "last_move_at_ms": same_ts + 5000, "opponent_name": "Omega"})
		store.upsert_completed_games("u1", (updated_a,))
		assert store.count_completed_games("u1") == 3
		newest = store.query_completed_games("u1", sort=CompletedGameSort.RECENT)
		assert [g.game_id for g in newest] == ["gameaaaa", "gamecccc", "gamebbbb"]
		oldest = store.query_completed_games("u1", sort=CompletedGameSort.OLDEST)
		assert [g.game_id for g in oldest] == ["gamebbbb", "gamecccc", "gameaaaa"]
		assert [g.opponent_name for g in store.query_completed_games("u1", sort=CompletedGameSort.OPPONENT)] == [
			"Beta",
			"Omega",
			"Zulu",
		]
		assert store.rebuild_completed_game_indexes("u1") == 3
		assert [g.game_id for g in store.query_completed_games("u1", sort=CompletedGameSort.RECENT)] == [
			"gameaaaa",
			"gamecccc",
			"gamebbbb",
		]
	finally:
		store.close()


def test_persistent_store_degrades_gracefully_on_missing_locked_permission_or_schema_mismatch(tmp_path: Path) -> None:
	# 1. Missing redb module degrades to memory without touching existing files
	missing_path = tmp_path / "keep_me.redb"
	missing_path.write_bytes(b"sentinel")
	mem_store = PersistentLichessStore(
		missing_path,
		redb_loader=lambda: (_ for _ in ()).throw(ImportError("No module named 'redb'")),
	)
	assert mem_store.backend_kind == "memory"
	assert mem_store.degraded_reason is not None
	assert missing_path.read_bytes() == b"sentinel"
	mem_store.put_dataset(
		namespace="public", dataset_key="k", dataset_kind="test", payload=[1], revision=1, ttl_seconds=60.0
	)
	assert mem_store.get_dataset(namespace="public", dataset_key="k") is not None
	mem_store.close()

	# 2. Already-open database lock degrades without deleting DB
	lock_path = tmp_path / "locked.redb"
	primary = PersistentLichessStore(lock_path)
	try:
		primary.upsert_completed_games("u1", (_sample_game("lock0001"),))
		secondary = PersistentLichessStore(lock_path)
		assert secondary.backend_kind == "memory"
		assert secondary.degraded_reason is not None
		secondary.close()
	finally:
		primary.close()

	# 3. Future schema version preserves DB file cleanly
	future_path = tmp_path / "future.redb"
	creator = PersistentLichessStore(future_path)
	assert creator._tables is not None
	with creator._db.begin_write() as txn:
		txn.open_table(creator._tables.schema_metadata)["version"] = b"999"
	creator.close()
	reopened = PersistentLichessStore(future_path)
	assert reopened.backend_kind == "memory"
	assert reopened.degraded_reason is not None and "newer format" in reopened.degraded_reason
	assert future_path.exists()
	reopened.close()

	# 4. PermissionError on open preserves fallback cleanly
	perm_store = PersistentLichessStore(
		tmp_path / "perm.redb",
		redb_loader=lambda: (_ for _ in ()).throw(PermissionError("Access denied")),
	)
	assert perm_store.backend_kind == "memory"
	assert perm_store.degraded_reason is not None
	perm_store.close()
