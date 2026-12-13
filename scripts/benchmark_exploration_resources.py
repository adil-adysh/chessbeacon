"""Stress the ChessBeacon exploration cache with one persistent UCI engine.

Run with python scripts/benchmark_exploration_resources.py ENGINE.
The benchmark uses psutil for process sampling.
"""
import argparse
import hashlib
import json
import os
import queue
import random
import time
from pathlib import Path

import psutil
from benchmark_exploration import (
	Capability,
	ChessController,
	EngineExplorationService,
	EngineOptions,
	EngineService,
	chess,
	summarize,
)


def opening_positions(count: int):
	randomizer = random.Random(401)
	seen = set()
	while len(seen) < count:
		board = chess.Board()
		for _ in range(8):
			moves = sorted(board.legal_moves, key=lambda move: move.uci())
			if not moves:
				break
			board.push(randomizer.choice(moves))
		fen = board.fen()
		if fen not in seen and not board.is_game_over():
			seen.add(fen)
			yield board


def run(engine_path: Path, positions: int) -> dict:
	controller = ChessController()

	def authorize() -> bool:
		controller.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		return True

	engine = EngineService(authorize=authorize)
	exploration = EngineExplorationService(engine)
	# EngineConfiguration requires at least one second per UCI search.
	options = EngineOptions(path=str(engine_path), threads=1, hash_mb=32, time_limit=1.0, multipv=2)
	host = psutil.Process(os.getpid())
	board_set = list(opening_positions(positions))
	samples = {"new": [], "recent": [], "oldest": []}
	resource_samples = []

	def visit(board, label: str) -> None:
		result_queue = queue.Queue()
		before = engine.cache_counts()
		started = time.perf_counter()
		exploration.explore_line(
			board, "benchmark", (1,), 2, options, authorize=authorize,
			is_current=lambda identity: identity == "benchmark", callback=result_queue.put,
		)
		result = result_queue.get(timeout=15)
		elapsed = (time.perf_counter() - started) * 1000
		if not result.complete or result.error:
			raise RuntimeError(f"Incomplete benchmark exploration: {result}")
		replayed = board.copy()
		for uci in result.lines[0].uci_moves:
			replayed.push_uci(uci)
		if replayed.fen() != result.lines[0].final_fen or result.source_position_id != "benchmark":
			raise RuntimeError("Exploration result does not match its source")
		hits, misses, entries = engine.cache_counts()
		samples[label].append({
			"ms": round(elapsed, 3), "hits": hits - before[0],
			"misses": misses - before[1], "entries": entries,
		})

	def resources(child: psutil.Process, visits: int) -> None:
		cpu = child.cpu_times()
		resource_samples.append({
			"visits": visits, "engine_rss_bytes": child.memory_info().rss,
			"host_rss_bytes": host.memory_info().rss, "engine_threads": child.num_threads(),
			"engine_cpu_seconds": cpu.user + cpu.system,
		})

	started = time.perf_counter()
	try:
		engine.configure_engine(options).result(timeout=15)
		children = host.children()
		if len(children) != 1:
			raise RuntimeError(f"Expected one engine process, found {len(children)}")
		child = children[0]
		resources(child, 0)
		original_positions = [(board.fen(), tuple(board.move_stack)) for board in board_set]
		for index, board in enumerate(board_set, 1):
			visit(board, "new")
			if index % 8 == 0:
				visit(board, "recent")
				if [process.pid for process in host.children()] != [child.pid]:
					raise RuntimeError("Engine process ownership changed during the benchmark")
				resources(child, index)
		visit(board_set[0], "oldest")
		if any((board.fen(), tuple(board.move_stack)) != original for board, original in zip(
			board_set, original_positions, strict=True,
		)):
			raise RuntimeError("Source position changed during exploration")
		cache_peak = max(row["entries"] for group in samples.values() for row in group)
		if cache_peak > 128:
			raise RuntimeError("Analysis cache exceeded its capacity")
		if any(row["misses"] for row in samples["recent"]):
			raise RuntimeError("A recently explored position missed the cache")
		if positions > 128 and (cache_peak != 128 or not samples["oldest"][0]["misses"]):
			raise RuntimeError("The workload did not fill the cache and evict the oldest exploration")
		resources(child, positions)
	finally:
		exploration.close()
		engine.shutdown()
	remaining = host.children()
	if remaining:
		raise RuntimeError(f"Engine process still present after shutdown: {[process.pid for process in remaining]}")
	with engine_path.open("rb") as executable:
		digest = hashlib.file_digest(executable, "sha256").hexdigest()
	return {
		"engine": engine_path.name, "engine_sha256": digest, "unique_roots": positions,
		"search_threads": options.threads, "hash_mb": options.hash_mb, "stage_time_limit_seconds": options.time_limit,
		"elapsed_seconds": round(time.perf_counter() - started, 3),
		"command_latency": {label: summarize(group) for label, group in samples.items()},
		"process_samples": resource_samples, "running_engine_count": 1, "engine_count_after_shutdown": 0,
	}


def main() -> None:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("engine", type=Path)
	parser.add_argument("--positions", type=int, default=192)
	args = parser.parse_args()
	if args.positions < 8:
		parser.error("choose at least eight positions")
	print(json.dumps(run(args.engine.resolve(), args.positions), indent=2))


if __name__ == "__main__":
	main()
