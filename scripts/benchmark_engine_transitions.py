"""Exercise real-UCI request overlap, stop, and workspace transitions."""
import argparse
import json
import queue
import threading
import time
from pathlib import Path

from benchmark_exploration import (
	Capability,
	ChessController,
	EngineExplorationService,
	EngineOptions,
	EngineService,
	chess,
	summarize,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.controller import EngineAnalysisController
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import AnalysisStatus
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import GameContext, PolicyError


def wait_for_status(engine: EngineService, status: AnalysisStatus) -> None:
	deadline = time.perf_counter() + 5
	while engine.get_analysis_status() is not status:
		if time.perf_counter() > deadline:
			raise RuntimeError(f"Expected {status.value}, observed {engine.get_analysis_status().value}")
		time.sleep(0.001)


def measure(engine_path: Path, trials: int) -> dict:
	position = ChessController()
	engine = EngineService(authorize=lambda: position.require_capability(Capability.ENGINE_RECOMMENDATIONS))
	workspace = EngineAnalysisController(position, engine)
	exploration = EngineExplorationService(engine)
	long = EngineOptions(path=str(engine_path), time_limit=1.0, threads=1, hash_mb=32, multipv=2)
	quick = EngineOptions(path=str(engine_path), time_limit=0.15, threads=1, hash_mb=32, multipv=2)
	samples = {name: [] for name in ("coalesced_cancel", "stop", "position_change", "authorization_change", "preview_change")}

	def elapsed(started: float) -> float:
		return round(1000 * (time.perf_counter() - started), 3)

	try:
		started = time.perf_counter()
		engine.configure_engine(long).result(timeout=15)
		initialize_ms = elapsed(started)
		for _ in range(trials):
			# Alternate source boards while retaining one process and the same policy service.
			first_result, second_result = queue.Queue(), queue.Queue()
			root = position.fen
			before = engine.cache_counts()
			first = engine.start_analysis(root, quick, position_id="first", callback=first_result.put, use_cache=True)
			wait_for_status(engine, AnalysisStatus.ANALYZING)
			second = engine.start_analysis(root, quick, position_id="second", callback=second_result.put, use_cache=True)
			started = time.perf_counter()
			if first == second or not engine.stop_analysis(first):
				raise RuntimeError("Shared search did not give the callers independent identities")
			cancelled = first_result.get(timeout=3)
			ack_ms = elapsed(started)
			result = second_result.get(timeout=5)
			if cancelled.status is not AnalysisStatus.CANCELLED or cancelled.variations:
				raise RuntimeError("Cancelled subscriber received engine output")
			if result.status is not AnalysisStatus.COMPLETE or result.search_id != second or not result.variations:
				raise RuntimeError("Surviving subscriber did not receive its own completed result")
			if engine.cache_counts()[1] - before[1] != 1:
				raise RuntimeError("Compatible requests did not share one uncached search")
			samples["coalesced_cancel"].append({"ms": ack_ms})

			results = queue.Queue()
			ticket = engine.start_analysis(root, long, position_id="stop", callback=results.put)
			wait_for_status(engine, AnalysisStatus.ANALYZING)
			started = time.perf_counter()
			if not engine.stop_analysis(ticket):
				raise RuntimeError("Active UCI search could not be stopped")
			result = results.get(timeout=5)
			if result.status is not AnalysisStatus.CANCELLED or result.variations:
				raise RuntimeError("Stopped search returned a usable result")
			samples["stop"].append({"ms": elapsed(started)})

			stale_results = queue.Queue()
			workspace.start_analysis(long, callback=stale_results.put)
			wait_for_status(engine, AnalysisStatus.ANALYZING)
			board = chess.Board(root)
			move = min(board.legal_moves, key=lambda candidate: candidate.uci())
			started = time.perf_counter()
			board.push(move)
			position.load_pgn(f'[SetUp "1"]\n[FEN "{board.fen()}"]\n\n*')
			wait_for_status(engine, AnalysisStatus.CANCELLED)
			if not stale_results.empty():
				raise RuntimeError("Workspace received a result after source movement")
			samples["position_change"].append({"ms": elapsed(started)})

			workspace.start_analysis(long, callback=stale_results.put)
			wait_for_status(engine, AnalysisStatus.ANALYZING)
			started = time.perf_counter()
			position.register_active_competitive_game("benchmark-game")
			wait_for_status(engine, AnalysisStatus.CANCELLED)
			if not stale_results.empty():
				raise RuntimeError("Workspace received a result after competitive play began")
			samples["authorization_change"].append({"ms": elapsed(started)})
			try:
				engine.start_analysis(root, quick, position_id="blocked", use_cache=True)
			except PolicyError:
				pass
			else:
				raise RuntimeError("An engine request was accepted under competitive policy")
			position.policy_service.reconcile_active_competitive_games([])
			position.set_context(GameContext.OFFLINE_ANALYSIS)
			current = threading.Event()
			current.set()
			exploration.explore_line(
				position.fen, "preview", (1,), 4, long, authorize=lambda: True,
				is_current=lambda _, event=current: event.is_set(), callback=stale_results.put,
			)
			wait_for_status(engine, AnalysisStatus.ANALYZING)
			started = time.perf_counter()
			current.clear()
			wait_for_status(engine, AnalysisStatus.CANCELLED)
			if not stale_results.empty():
				raise RuntimeError("An abandoned preview delivered a continuation")
			samples["preview_change"].append({"ms": elapsed(started)})
	finally:
		exploration.close()
		workspace.release()
		engine.shutdown()

	return {
		"engine": engine_path.name,
		"initialization_ms": initialize_ms,
		"trials": trials,
		"measurements": {name: summarize(group) for name, group in samples.items()},
	}


def main() -> None:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("engine", type=Path)
	parser.add_argument("--trials", type=int, default=10)
	args = parser.parse_args()
	if args.trials < 1:
		parser.error("trials must be positive")
	print(json.dumps(measure(args.engine.resolve(), args.trials), indent=2))


if __name__ == "__main__":
	main()
