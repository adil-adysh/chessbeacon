"""Benchmark ChessBeacon ranked commands against an installed UCI engine.

Run from the repository root with python scripts/benchmark_exploration.py ENGINE.
"""
import argparse
import hashlib
import json
import math
import platform
import queue
import sys
import time
from pathlib import Path

addon_dir = Path(__file__).resolve().parents[1] / "addon"
sys.path[:0] = [str(addon_dir / "globalPlugins" / "accessibleLichess" / "vendor"), str(addon_dir)]

import chess
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.engine.exploration import (
	EngineExplorationService,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineOptions
from globalPlugins.accessibleLichess.accessible_lichess.engine.service import EngineService
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import Capability


def measure(engine_path: Path, selectors: tuple[int, ...] | int) -> list[dict[str, int | float]]:
	controller = ChessController()

	def authorize() -> bool:
		controller.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		return True

	options = EngineOptions(
		# Match the public minimum accepted by EngineConfiguration.
		path=str(engine_path), threads=1, hash_mb=32, time_limit=1.0, multipv=4,
	)
	engine = EngineService(authorize=authorize)
	exploration = EngineExplorationService(engine)
	root = chess.Board()
	samples = []
	try:
		engine.configure_engine(options).result(timeout=15)
		for _ in range(2):
			results = queue.Queue()
			before = engine.cache_counts()
			started = time.perf_counter()
			kwargs = {
				"authorize": authorize, "is_current": lambda identity: identity == "root",
				"callback": results.put,
			}
			if isinstance(selectors, int):
				exploration.explore_lines(root, "root", selectors, 6, options, **kwargs)
			else:
				exploration.explore_line(root, "root", selectors, 6, options, **kwargs)
			result = results.get(timeout=20)
			elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
			if result.error or not result.complete:
				raise RuntimeError(f"Benchmark command returned incomplete data: {result}")
			for line in result.lines:
				board = root.copy()
				for move in line.uci_moves:
					board.push_uci(move)
				if line.final_fen != board.fen():
					raise RuntimeError("Reported final FEN differs from the explored moves")
			after = engine.cache_counts()
			samples.append({"ms": elapsed_ms, "hits": after[0] - before[0], "misses": after[1] - before[1]})
		return samples
	finally:
		exploration.close()
		engine.shutdown()


def summarize(samples: list[dict[str, int | float]]) -> dict:
	values = sorted(sample["ms"] for sample in samples)
	return {
		"p50_ms": values[math.ceil(len(values) * 0.50) - 1],
		"p95_ms": values[math.ceil(len(values) * 0.95) - 1],
		"samples": samples,
	}


def main() -> None:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("engine", type=Path)
	parser.add_argument("--trials", type=int, default=10)
	args = parser.parse_args()
	if args.trials < 1:
		parser.error("trials must be positive")
	engine_path = args.engine.resolve()
	with engine_path.open("rb") as executable:
		digest = hashlib.file_digest(executable, "sha256").hexdigest()
	results = {}
	for command, selectors in (("line 1(6)", (1,)), ("line 2>1>2(6)", (2, 1, 2)), ("lines 4(6)", 4)):
		pairs = [measure(engine_path, selectors) for _ in range(args.trials)]
		results[command] = {
			"cold_cache": summarize([pair[0] for pair in pairs]),
			"warm_cache": summarize([pair[1] for pair in pairs]),
		}
	print(json.dumps({
		"engine": engine_path.name, "sha256": digest, "python": platform.python_version(),
		"platform": platform.platform(), "trials": args.trials, "results": results,
	}, indent=2))


if __name__ == "__main__":
	main()
