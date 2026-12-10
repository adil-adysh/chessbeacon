"""``best N`` searches for enough candidates instead of refusing beyond MultiPV."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import chess
import pytest
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisResult,
	AnalysisStatus,
	EngineAnnouncementPolicy,
	EngineOptions,
	Variation,
)
from globalPlugins.accessibleLichess.accessible_lichess.engine.settings import (
	MAX_CANDIDATE_RANK,
	resolve_candidate_search,
)


def _result(variations: int, *, position_id: str = "p1") -> AnalysisResult:
	lines = tuple(
		Variation(
			rank=rank,
			score_cp=20 * rank,
			mate=None,
			uci_moves=(("g1f3", "d7d5") if rank % 2 else ("e2e4", "e7e5")),
			san_moves=(("Nf3", "d5") if rank % 2 else ("e4", "e5")),
			depth=12,
		)
		for rank in range(1, variations + 1)
	)
	return AnalysisResult(
		fen=chess.STARTING_FEN,
		search_id="s1",
		position_id=position_id,
		depth=12,
		elapsed_ms=40,
		nodes=900,
		variations=lines,
		status=AnalysisStatus.COMPLETE,
	)


def test_the_one_off_search_widens_multipv_without_changing_the_saved_value() -> None:
	saved = EngineOptions(multipv=3, time_limit=2.0, pv_length=8)

	widened = resolve_candidate_search(saved, 4)
	assert widened.multipv == 4
	assert (widened.time_limit, widened.pv_length) == (2.0, 8)
	assert saved.multipv == 3, "the saved preference is untouched"

	assert resolve_candidate_search(saved, 2).multipv == 3, "never narrows the search"


@pytest.mark.parametrize("rank", [0, -1, MAX_CANDIDATE_RANK + 1, True, 2.5])
def test_an_impossible_rank_is_rejected(rank) -> None:
	with pytest.raises(ValueError):
		resolve_candidate_search(EngineOptions(), rank)


def _workspace_dialog():
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
		EngineFeedbackPresenter,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import workspace_dialog

	dialog = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dialog._analysis_result = None
	dialog._pending_engine_action = None
	dialog._widened_candidate_rank = None
	dialog._analysis_branch = None
	dialog._variation_navigator = None
	dialog.controller = SimpleNamespace(
		interaction_mode=InteractionMode.VIEW,
		require_capability=lambda _capability: None,
	)
	dialog._engine_presenter = EngineFeedbackPresenter()
	dialog._engine_options_from_controls = lambda: EngineOptions(multipv=3)
	calls: list[dict] = []
	dialog.engine_controller = SimpleNamespace(
		is_result_current=lambda _result: True,
		auto_analysis_enabled=False,
		start_analysis=lambda options, callback=None: calls.append(
			{"options": options, "callback": callback}
		)
		or "search-1",
	)
	dialog.calls = calls
	dialog.spoken = []
	dialog._announce = lambda message, **_kwargs: dialog.spoken.append(message)
	return dialog


def test_workspace_best_4_searches_when_the_current_result_stops_at_three(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _workspace_dialog()
	dialog._analysis_result = _result(3)

	assert dialog._announce_best_move(4) is True

	assert dialog.calls, "a widened search must be started"
	assert dialog.calls[0]["options"].multipv == 4
	assert dialog._pending_engine_action == "best_move:4"
	assert "Searching this position for choice 4." in dialog.spoken


def test_workspace_best_4_announces_the_fourth_choice_when_it_arrives(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _workspace_dialog()
	dialog._analysis_result = _result(4)

	assert dialog._announce_best_move(4) is True
	assert dialog.calls == [], "no extra search when the line is already there"
	assert dialog.spoken[0].startswith("Choice number 4:")


def test_workspace_stops_after_one_widened_search(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _workspace_dialog()
	dialog._analysis_result = _result(3)

	dialog._announce_best_move(4)
	spoken_before = len(dialog.spoken)
	# The engine answered with three lines anyway (the position has that few moves).
	assert dialog._announce_best_move(4) is False
	assert len(dialog.calls) == 1, "one retry only, never a search loop"
	assert "Only 3 candidate moves are available" in dialog.spoken[spoken_before]


def test_workspace_best_4_searches_when_nothing_has_been_analysed(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	dialog = _workspace_dialog()
	dialog._analysis_result = None

	assert dialog._announce_best_move(4) is True

	assert dialog.calls[0]["options"].multipv == 4
	assert dialog._pending_engine_action == "best_move:4"
	assert "Searching this position for choice 4." in dialog.spoken


def test_the_watch_window_also_widens_the_search(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
		InteractionModeState,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
		EngineFeedbackPresenter,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	dialog = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dialog._analysis_result = _result(3)
	dialog._pending_engine_action = None
	dialog._widened_candidate_rank = None
	dialog._analysis_branch = None
	dialog._analysis_mode_state = InteractionModeState(InteractionMode.VIEW)
	dialog._engine_presenter = EngineFeedbackPresenter()
	dialog._engine_settings = SimpleNamespace(
		current=lambda: SimpleNamespace(announcements=EngineAnnouncementPolicy())
	)
	dialog._current_engine_options = lambda: EngineOptions(multipv=3)
	calls: list[dict] = []
	dialog.engine_controller = SimpleNamespace(
		is_result_current=lambda _result: True,
		auto_analysis_enabled=False,
		start_analysis=lambda options, callback=None: calls.append({"options": options}) or "search-1",
	)
	dialog.spoken = []
	dialog._announce = lambda message, **_kwargs: dialog.spoken.append(message)

	assert dialog._announce_best_move(4) is True
	assert calls[0]["options"].multipv == 4
	assert dialog._pending_engine_action == "best_move:4"
	assert "Searching this position for choice 4." in dialog.spoken


def test_the_watch_window_stops_after_one_widened_search(monkeypatch) -> None:
	monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	from globalPlugins.accessibleLichess.accessible_lichess.application.interaction_mode import (
		InteractionMode,
		InteractionModeState,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
		EngineFeedbackPresenter,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	dialog = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dialog._analysis_result = _result(3)
	dialog._pending_engine_action = None
	dialog._widened_candidate_rank = None
	dialog._analysis_branch = None
	dialog._analysis_mode_state = InteractionModeState(InteractionMode.VIEW)
	dialog._engine_presenter = EngineFeedbackPresenter()
	dialog._current_engine_options = lambda: EngineOptions(multipv=3)
	calls: list[dict] = []
	dialog.engine_controller = SimpleNamespace(
		is_result_current=lambda _result: True,
		auto_analysis_enabled=False,
		start_analysis=lambda options, callback=None: calls.append({"options": options}) or "search-1",
	)
	dialog.spoken = []
	dialog._announce = lambda message, **_kwargs: dialog.spoken.append(message)

	dialog._announce_best_move(4)
	spoken_before = len(dialog.spoken)
	assert dialog._announce_best_move(4) is False
	assert len(calls) == 1, "one retry only, never a search loop"
	assert "Only 3 candidate moves are available" in dialog.spoken[spoken_before]

