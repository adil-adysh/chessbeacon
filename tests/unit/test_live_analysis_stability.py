from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.engine.controller import EngineAnalysisController
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisResult,
	AnalysisStatus,
	EngineOptions,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator import SpectatorPlayer
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import SpectatorSnapshot
from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
	SpectatorAnalysisPositionSource,
	SpectatorCursor,
)

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
AFTER_E5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
PGN = '[Event "Test"]\n\n1. e4 *\n'


class FakeService:
	def __init__(self):
		self.starts = []
		self.stop_calls = 0

	def start_analysis(self, fen, options, *, position_id, callback, use_cache=False, progressive=False):
		self.starts.append((fen, options, position_id, callback))
		return f"search-{len(self.starts)}"

	def stop_analysis(self, search_id=None):
		self.stop_calls += 1
		return True

	def shutdown(self):
		return None


def _snapshot(fen: str, turns: int, revision: int = 1) -> SpectatorSnapshot:
	return SpectatorSnapshot(
		"abcd1234", fen, START, turns, "started", None, SpectatorPlayer(), SpectatorPlayer(), "standard", None,
		False, None, None, None, revision,
	)


def _analysis(source: SpectatorAnalysisPositionSource, service: FakeService):
	results = []
	controller = EngineAnalysisController(source, service)
	search_id = controller.start_analysis(EngineOptions(path="unused"), callback=results.append)
	fence = service.starts[-1]
	return controller, search_id, fence, results


def test_clock_metadata_and_reconnect_updates_preserve_completed_engine_result() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn('[Event "Live"]\n\n*', expected_fen=START)
	cursor.update_live(_snapshot(START, 0, revision=1))
	source = SpectatorAnalysisPositionSource(cursor, ChessController())
	service = FakeService()
	controller, search_id, fence, results = _analysis(source, service)

	assert cursor.update_live(_snapshot(START, 0, revision=2)) is True  # clock/revision only
	fen, _options, position_id, deliver = fence
	result = AnalysisResult(fen, search_id, position_id, 12, 25, None, (), AnalysisStatus.COMPLETE)
	deliver(result)

	assert controller.active_job_ticket is not None
	assert service.stop_calls == 0
	assert results == [result]
	assert controller.is_result_current(result)

	controller.close_workspace()
	source.close()


def test_live_move_during_pinned_engine_preview_preserves_result_and_cursor() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn(PGN, expected_fen=AFTER_E4)
	cursor.update_live(_snapshot(AFTER_E4, 1, revision=1))
	source = SpectatorAnalysisPositionSource(cursor, ChessController())
	variation_id = "line:root:ply:1"
	source.set_analysis_position(AFTER_E4, variation_id)
	service = FakeService()
	controller, search_id, fence, results = _analysis(source, service)

	assert cursor.update_live(_snapshot(AFTER_E5, 2, revision=2)) is True
	fen, _options, position_id, deliver = fence
	result = AnalysisResult(fen, search_id, position_id, 16, 31, None, (), AnalysisStatus.COMPLETE)
	deliver(result)

	assert cursor.view.fen == AFTER_E5
	assert source.engine_position_snapshot() == (AFTER_E4, variation_id)
	assert service.stop_calls == 0
	assert results == [result]
	assert controller.is_result_current(result)

	controller.close_workspace()
	source.close()


def test_duplicate_clock_metadata_fixture_never_replays_duplicate_moves() -> None:
	import json
	from pathlib import Path

	from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import SpectatorSession

	fixture = (
		Path(__file__).resolve().parents[1]
		/ "fixtures"
		/ "lichess"
		/ "synthetic"
		/ "game_stream_revision_only_and_duplicate.ndjson"
	)
	session = SpectatorSession("synthe01")
	accepted_moves = []
	for line in fixture.read_text(encoding="utf-8").splitlines():
		event = json.loads(line)
		previous_turns = session.snapshot.turns if session.snapshot is not None else -1
		if session.apply_event(event) and event.get("lm") and session.snapshot.turns > previous_turns:
			accepted_moves.append(event["lm"])

	assert accepted_moves == ["e2e4", "e7e5"]
	assert session.snapshot is not None
	assert session.snapshot.history_moves == ("e2e4", "e7e5")
