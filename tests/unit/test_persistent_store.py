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
	db = tmp_path / "cache.sqlite3"
	now = [1_000.0]
	store = PersistentLichessStore(db, wall_clock=lambda: now[0])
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
	db = tmp_path / "cache.sqlite3"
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
	db = tmp_path / "corrupt.sqlite3"
	db.write_bytes(b"not a valid sqlite database header at all!!!")
	store = PersistentLichessStore(db)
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
	db = tmp_path / "tx.sqlite3"
	store = PersistentLichessStore(db)
	try:
		store.upsert_completed_games("u1", (_sample_game("11112222"),))

		def failing_tx(conn) -> None:
			conn.execute("DELETE FROM completed_games WHERE account_id = 'u1'")
			raise RuntimeError("interrupted mid-transaction")

		try:
			store._run_tx(failing_tx)
		except RuntimeError:
			pass
		assert len(store.query_completed_games("u1")) == 1
	finally:
		store.close()


def test_persistent_store_evicts_lru_entries_when_budget_exceeded(tmp_path: Path) -> None:
	db = tmp_path / "budget.sqlite3"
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
	db = tmp_path / "broadcast.sqlite3"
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
			(BroadcastGameSummary("gm000001", BroadcastPlayer("A"), BroadcastPlayer("B"), BroadcastGameStatus.UNFINISHED),),
		)
		store.upsert_broadcast_round_details(details, event_id="evt00001")
		assert store.get_broadcast_round_details("rnd00001") == details
	finally:
		store.close()


def test_persistent_store_handles_concurrent_readers_writers_and_2000_games(tmp_path: Path) -> None:
	db = tmp_path / "scale.sqlite3"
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
