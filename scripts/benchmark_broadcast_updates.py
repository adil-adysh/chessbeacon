"""Measure bounded broadcast queue processing without requiring NVDA or a network."""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon" / "globalPlugins"))

from accessibleLichess.accessible_lichess.application.broadcast_models import BroadcastGame
from accessibleLichess.accessible_lichess.lichess.broadcast_stream import BroadcastRoundStreamService

DISPATCH_LIMIT = 256


def _game(game_number: int, revision: int) -> BroadcastGame:
	game_id = f"game{game_number:04d}"
	return BroadcastGame(
		game_id=game_id,
		white=f"White {game_number}",
		black=f"Black {game_number}",
		fen="startpos",
		fens=("startpos",),
		uci_moves=(),
		last_move_san=None,
		result="*",
		pgn=f'[Event "Synthetic {game_number}"]\n[Revision "{revision}"]\n\n*',
	)


def _run_scenario(name: str, event_plan: list[tuple[int, int]], queue_capacity: int) -> dict[str, object]:
	service = BroadcastRoundStreamService(None, "bench001", queue_capacity=queue_capacity)  # type: ignore[arg-type]
	tracemalloc.start()
	start_memory, _ = tracemalloc.get_traced_memory()
	started = time.perf_counter()
	accepted = 0
	peak_queue_size = 0
	overflowed = False
	for game_number, revision in event_plan:
		if not service._publish_game(_game(game_number, revision)):
			overflowed = True
			break
		accepted += 1
		peak_queue_size = max(peak_queue_size, service._queue.qsize())
	queued_at = time.perf_counter()
	batch_drain_ms: list[float] = []
	processed = 0
	processed_game_updates = 0
	batches = 0
	while True:
		batch_started = time.perf_counter()
		events = service.drain_events(DISPATCH_LIMIT)
		if not events:
			break
		batch_drain_ms.append((time.perf_counter() - batch_started) * 1000)
		processed += len(events)
		processed_game_updates += sum(event.kind == "game" for event in events)
		batches += 1
	finished = time.perf_counter()
	current_memory, peak_memory = tracemalloc.get_traced_memory()
	tracemalloc.stop()
	return {
		"scenario": name,
		"synthetic_games": len({game_number for game_number, _ in event_plan}),
		"requested_events": len(event_plan),
		"accepted_events": accepted,
		"publish_calls_accepted": accepted,
		"game_updates_processed": processed_game_updates,
		"game_updates_lost_or_unattempted": len(event_plan) - processed_game_updates,
		"queue_overflowed": overflowed,
		"queue_capacity": queue_capacity,
		"peak_queue_size": peak_queue_size,
		"processed_events": processed,
		"dispatch_limit": DISPATCH_LIMIT,
		"dispatch_batches": batches,
		"batch_render_count_estimate": batches,
		"individual_render_count_comparison": processed,
		"enqueue_ms": round((queued_at - started) * 1000, 3),
		"total_processing_ms": round((finished - started) * 1000, 3),
		"drain_latency_ms_median": round(statistics.median(batch_drain_ms), 4) if batch_drain_ms else 0,
		"drain_latency_ms_max": round(max(batch_drain_ms), 4) if batch_drain_ms else 0,
		"traced_memory_delta_bytes": max(0, current_memory - start_memory),
		"traced_peak_bytes": peak_memory,
	}


def main() -> None:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--queue-capacity", type=int, default=2048)
	queue_capacity = parser.parse_args().queue_capacity
	if queue_capacity < 1:
		parser.error("--queue-capacity must be positive")
	scenarios = [
		("championship", [(1, 1)]),
		("small_tournament", [(index, 1) for index in range(20)]),
		("large_tournament", [(index, 1) for index in range(100)]),
		("large_open_tournament", [(index, 1) for index in range(500)]),
		("burst_stress", [(index % 100, index // 100 + 1) for index in range(1000)]),
	]
	print(json.dumps([_run_scenario(name, plan, queue_capacity) for name, plan in scenarios], indent=2))


if __name__ == "__main__":
	main()
