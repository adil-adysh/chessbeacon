"""Measure local Shift+O analysis work without NVDA speech or engine searches."""

from __future__ import annotations

import statistics
import sys
import threading
import time
from concurrent.futures import Future
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "addon" / "globalPlugins" / "accessibleLichess"
sys.path.insert(0, str(PACKAGE_ROOT))
sys.path.insert(0, str(PACKAGE_ROOT / "vendor"))

import chess
from accessible_lichess.application.engine_line_viewer import EngineLineViewer
from accessible_lichess.application.square_inspection import square_inspection_command
from accessible_lichess.controller.controller import ChessController
from accessible_lichess.controller.keyboard import KeyGesture, map_board_gesture
from accessible_lichess.engine.models import AnalysisStatus, EngineOptions, Variation
from accessible_lichess.engine.service import EngineService
from accessible_lichess.presentation.engine_feedback import describe_best_move, format_evaluation
from accessible_lichess.presentation.inspection import inspect_position


def inspect(fen: str, square: str, *, selected_origin: str | None = None, detailed: bool = False) -> None:
	command = square_inspection_command(
		fen,
		square,
		selected_origin=selected_origin,
		detailed=detailed,
	)
	query = command.spatial_query or command.inspection
	if query is None:
		raise RuntimeError("Inspection command did not contain a structured query")
	inspect_position(fen, query)


def measure(operation, samples: int) -> tuple[float, float, float]:
	durations = []
	for _ in range(samples):
		started = time.perf_counter_ns()
		operation()
		durations.append((time.perf_counter_ns() - started) / 1_000_000)
	durations.sort()
	return (
		statistics.median(durations),
		durations[min(len(durations) - 1, int(len(durations) * 0.95))],
		durations[-1],
	)


class _FakeAnalysis:
	def __init__(self, infos):
		self.multipv = infos

	def wait(self) -> None:
		return None

	def stop(self) -> None:
		return None


class _FakeEngine:
	"""Deterministic engine transport for measuring the real service cache path."""

	def __init__(self):
		self.options = {"Threads": type("Option", (), {"max": 8})(), "Hash": type("Option", (), {"max": 2048})(), "MultiPV": type("Option", (), {"max": 3})()}
		self.returncode = Future()
		self.returncode.set_result(0)

	def ping(self) -> None:
		return None
	def configure(self, _options) -> None:
		return None
	def analysis(self, board, _limit, *, multipv=None):
		infos = []
		for index, uci in enumerate(("e2e4", "d2d4", "g1f3"), 1):
			if multipv is None and index > 1:
				break
			infos.append({
				"score": chess.engine.PovScore(chess.engine.Cp(40 - (index - 1) * 20), chess.WHITE),
				"pv": [chess.Move.from_uci(uci)], "depth": 18, "time": 0.001, "nodes": 500,
			})
		return _FakeAnalysis(infos)
	def quit(self) -> None:
		return None
	def close(self) -> None:
		return None


def main() -> None:
	samples = 1000
	fen = chess.STARTING_FEN
	operations = {
		"occupied square, concise": lambda: inspect(fen, "e2"),
		"occupied square, detailed": lambda: inspect(fen, "e2", detailed=True),
		"empty square, concise": lambda: inspect(fen, "e4"),
		"selected legal destination": lambda: inspect(fen, "f3", selected_origin="g1"),
	}
	controller = ChessController()
	controller.select_square("e4")
	operations["basic board navigation (Right arrow) value path"] = lambda: (
		map_board_gesture(KeyGesture("RIGHT"), board_focused=True, command_focused=False),
		controller.move_selection(1, 0),
	)
	print(f"Local square inspection benchmark: {samples} samples per case; FEN is the initial position")
	print("Includes command creation, chess-fact calculation, formatting, or core navigation; excludes wx, UI and speech latency.")
	for label, operation in operations.items():
		median_ms, p95_ms, max_ms = measure(operation, samples)
		print(f"{label}: median {median_ms:.4f} ms, p95 {p95_ms:.4f} ms, max {max_ms:.4f} ms")

	lines = (
		Variation(1, 30, None, ("e2e4", "e7e5", "g1f3"), ("e4", "e5", "Nf3"), 24),
		Variation(2, 22, None, ("d2d4", "d7d5", "c2c4"), ("d4", "d5", "c4"), 24),
	)

	def fresh_viewer() -> EngineLineViewer:
		return EngineLineViewer(fen, lines, "benchmark-position")

	def activation_setup() -> EngineLineViewer:
		return fresh_viewer()

	def activation(viewer: EngineLineViewer) -> None:
		viewer.select_line(2)
		viewer.move_forward()

	def navigation_setup() -> EngineLineViewer:
		viewer = fresh_viewer()
		viewer.select_line(2)
		viewer.move_forward()
		return viewer

	def next_move(viewer: EngineLineViewer) -> None:
		viewer.move_forward()

	def preview_setup() -> EngineLineViewer:
		viewer = fresh_viewer()
		viewer.select_line(2)
		viewer.move_forward()
		return viewer

	def restore(viewer: EngineLineViewer) -> None:
		viewer.return_to_root()

	print("Engine line viewer benchmark: core cursor operations only; excludes UI rendering and speech.")
	for label, setup, operation in (
		("existing candidate activation (select + first move)", activation_setup, activation),
		("existing variation navigation (next move)", navigation_setup, next_move),
		("preview cursor restoration (return to root)", preview_setup, restore),
	):
		durations = []
		for _ in range(samples):
			viewer = setup()
			started = time.perf_counter_ns()
			operation(viewer)
			durations.append((time.perf_counter_ns() - started) / 1_000_000)
		durations.sort()
		median_ms = statistics.median(durations)
		p95_ms = durations[min(len(durations) - 1, int(len(durations) * 0.95))]
		print(f"{label}: median {median_ms:.4f} ms, p95 {p95_ms:.4f} ms, max {durations[-1]:.4f} ms")

	service = EngineService(engine_factory=lambda *_args, **_kwargs: _FakeEngine(), authorize=lambda: None)
	options = EngineOptions(path=sys.executable, multipv=3)
	try:
		service.configure_engine(options).result(timeout=5)
		ready = threading.Event()
		initial = []
		service.start_analysis(fen, options, position_id="benchmark", callback=lambda result: (initial.append(result), ready.set()), use_cache=True)
		if not ready.wait(5) or initial[0].status is not AnalysisStatus.COMPLETE:
			raise RuntimeError("Could not prime the production engine cache")

		def cached_query(kind: str) -> None:
			ready = threading.Event()
			result = []
			service.start_analysis(fen, options, position_id="benchmark", callback=lambda item: (result.append(item), ready.set()), use_cache=True)
			if not ready.wait(5) or not result[0].cache_hit:
				raise RuntimeError("Expected a compatible production cache hit")
			if kind == "evaluation":
				format_evaluation(result[0].variations[0], explicit=True)
			else:
				describe_best_move(result[0].variations[0], result[0].fen)

		print("Engine cache benchmark: production EngineService cache hit + production formatting; deterministic injected engine; excludes wx/speech.")
		for label, kind in (("compatible cached evaluation", "evaluation"), ("compatible cached best move", "best")):
			median_ms, p95_ms, max_ms = measure(lambda kind=kind: cached_query(kind), samples)
			print(f"{label}: median {median_ms:.4f} ms, p95 {p95_ms:.4f} ms, max {max_ms:.4f} ms")
	finally:
		service.shutdown()


if __name__ == "__main__":
	main()
