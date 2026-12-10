"""Local responsiveness and redb scalability benchmarks for the ChessBeacon Lichess platform."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "addon"))

from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	CompletedGameFilter,
	CompletedGameSort,
	CompletedGameSummary,
	CompletedGameSyncCursor,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.pgn import PGNReview
from globalPlugins.accessibleLichess.accessible_lichess.lichess.auth import LichessOAuth
from globalPlugins.accessibleLichess.accessible_lichess.lichess.gateway import LichessApiGateway
from globalPlugins.accessibleLichess.accessible_lichess.lichess.sync_service import LichessPlatform


class _EmptyCreds:
	def load(self) -> str | None:
		return None

	def save(self, token: str) -> None:
		pass

	def clear(self) -> None:
		pass


def _measure_ms(fn) -> tuple[float, object]:
	start = time.perf_counter()
	result = fn()
	return ((time.perf_counter() - start) * 1000.0, result)


def _make_games(count: int, *, offset: int = 0) -> list[CompletedGameSummary]:
	return [
		CompletedGameSummary(
			game_id=f"b{index:07d}",
			created_at_ms=1_700_000_000_000 + index * 1000,
			last_move_at_ms=1_700_000_001_000 + index * 1000,
			rated=(index % 2 == 0),
			variant="standard",
			speed=("classical", "rapid", "blitz")[(index // 3) % 3],
			perf="rapid",
			status="mate",
			winner="white" if index % 2 == 0 else "black",
			user_color="white",
			user_result="win" if index % 2 == 0 else "loss",
			white_name="BenchUser",
			black_name=f"Opponent_{index % 50}",
			opponent_name=f"Opponent_{index % 50}",
			opening_eco="C50",
			opening_name="Italian Game",
		)
		for index in range(offset, offset + count)
	]


def benchmark_scale(count: int) -> dict[str, object]:
	with tempfile.TemporaryDirectory() as tmp:
		db_path = Path(tmp) / f"bench_{count}.redb"
		games = _make_games(count)
		seed = LichessPlatform(
			db_path=db_path,
			oauth=LichessOAuth("chessbeacon-nvda", _EmptyCreds()),
			active_game_guard=_EmptyCreds(),
			gateway=LichessApiGateway(),
		)
		seed_insert_ms, _ = _measure_ms(lambda: seed.store.upsert_completed_games("benchuser", games))
		seed.store.save_game_sync_cursor(
			CompletedGameSyncCursor(
				"benchuser",
				newest_ms=games[-1].last_move_at_ms,
				oldest_ms=games[0].last_move_at_ms,
				total_synced=count,
			)
		)
		sample_pgn = (
			'[Event "Bench Game"]\n[Site "https://lichess.org/b0000001"]\n\n'
			"1. e4 e5 2. Nf3 Nc6 3. Bc4 Bc5 4. c3 Nf6 5. d4 exd4 6. cxd4 Bb4+ *\n"
		)
		seed.store.save_game_pgn("b0000001", sample_pgn, account_id="benchuser")
		seed.store.save_account_profile(
			account_id="benchuser",
			username="BenchUser",
			granted_scopes=("board:play", "study:read"),
			last_verified_at=time.time(),
		)
		seed.close()

		tracemalloc.start()
		mem_before, _ = tracemalloc.get_traced_memory()
		startup_ms, platform = _measure_ms(
			lambda: LichessPlatform(
				db_path=db_path,
				oauth=LichessOAuth("chessbeacon-nvda", _EmptyCreds()),
				active_game_guard=_EmptyCreds(),
				gateway=LichessApiGateway(),
			)
		)
		assert isinstance(platform, LichessPlatform)
		try:
			page1_ms, page1 = _measure_ms(
				lambda: platform.store.query_completed_games(
					"benchuser", CompletedGameFilter(), CompletedGameSort.RECENT, limit=50, offset=0
				)
			)
			page2_ms, _page2 = _measure_ms(
				lambda: platform.store.query_completed_games(
					"benchuser", CompletedGameFilter(), CompletedGameSort.RECENT, limit=50, offset=50
				)
			)
			opp_filter_ms, opp_rows = _measure_ms(
				lambda: platform.store.query_completed_games(
					"benchuser",
					CompletedGameFilter(opponent_query="opponent_14"),
					CompletedGameSort.RECENT,
					limit=50,
				)
			)
			result_filter_ms, res_rows = _measure_ms(
				lambda: platform.store.query_completed_games(
					"benchuser",
					CompletedGameFilter(result="win", speed="rapid"),
					CompletedGameSort.RECENT,
					limit=50,
				)
			)
			inc_games = _make_games(10, offset=count)
			incremental_insert_ms, _ = _measure_ms(
				lambda: platform.store.upsert_completed_games("benchuser", inc_games)
			)
			updated_one = CompletedGameSummary(
				**{**inc_games[0].__dict__, "opponent_name": "UpdatedOpponent"}
			)
			update_existing_ms, _ = _measure_ms(
				lambda: platform.store.upsert_completed_games("benchuser", (updated_one,))
			)
			cached_pgn_ms, review = _measure_ms(
				lambda: PGNReview.from_text(
					platform.game_exports.get_cached_pgn("b0000001", account_id="benchuser") or ""
				)
			)
			mem_current, mem_peak = tracemalloc.get_traced_memory()
			tracemalloc.stop()
			shutdown_ms, _ = _measure_ms(platform.close)
			return {
				"games_count": count,
				"backend": "redb",
				"platform_startup_ms": round(startup_ms, 2),
				"seed_insert_ms": round(seed_insert_ms, 2),
				"page1_50_ms": round(page1_ms, 2),
				"page2_50_ms": round(page2_ms, 2),
				"opponent_filter_50_ms": round(opp_filter_ms, 2),
				"result_filter_50_ms": round(result_filter_ms, 2),
				"incremental_insert_10_ms": round(incremental_insert_ms, 2),
				"update_existing_1_ms": round(update_existing_ms, 2),
				"open_cached_pgn_ms": round(cached_pgn_ms, 2),
				"shutdown_ms": round(shutdown_ms, 2),
				"page1_rows": len(page1),  # type: ignore[arg-type]
				"opponent_matches": len(opp_rows),  # type: ignore[arg-type]
				"result_matches": len(res_rows),  # type: ignore[arg-type]
				"review_moves": review.move_count,  # type: ignore[attr-defined]
				"db_size_bytes": db_path.stat().st_size,
				"python_heap_peak_delta_kb": round((mem_peak - mem_before) / 1024.0, 1),
				"python_heap_current_delta_kb": round((mem_current - mem_before) / 1024.0, 1),
			}
		finally:
			platform.close()


def main() -> int:
	results = [benchmark_scale(count) for count in (100, 1000, 10000, 50000)]
	print(json.dumps({"benchmarks": results}, indent=2))
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
