"""Regression tests ensuring Shift+A/D history navigation does not announce engine-analysed moves."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import chess
from globalPlugins.accessibleLichess.accessible_lichess.application.commands import BoardCommand
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisRequestOrigin,
	AnalysisResult,
	AnalysisStatus,
	Variation,
)

from tests.support.analysis_intent import AnalysisIntentStub


def _sample_result() -> AnalysisResult:
	return AnalysisResult(
		fen=chess.STARTING_FEN,
		search_id="s1",
		position_id="p1",
		depth=12,
		elapsed_ms=50,
		nodes=1000,
		variations=(
			Variation(
				rank=1,
				score_cp=30,
				mate=None,
				uci_moves=("e2e4", "e7e5"),
				san_moves=("e4", "e5"),
				depth=12,
			),
		),
		status=AnalysisStatus.COMPLETE,
	)


def test_workspace_shift_a_d_suppresses_auto_engine_move_announcement(monkeypatch):
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	before_ui = {k for k in sys.modules if ".ui." in k}
	_ensure_fake_wx_and_nvda()
	if "config" not in sys.modules:
		monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))

	try:
		from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineAnnouncementPolicy
		from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_announcements import (
			EngineAnnouncementPlanner,
		)
		from globalPlugins.accessibleLichess.accessible_lichess.ui import workspace_dialog

		dlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
		dlg._engine_shutdown = False
		dlg._pending_engine_action = None
		dlg._engine_announcements = EngineAnnouncementPlanner()
		dlg._engine_announcements.suppress_automatic_speech(True)
		dlg.engine_settings = SimpleNamespace(
			current=lambda: SimpleNamespace(announcements=EngineAnnouncementPolicy())
		)
		dlg.engine_controller = SimpleNamespace(is_result_current=lambda _r: True)
		dlg.analysis_orchestrator = AnalysisIntentStub(accepts_position_result=lambda _r: True)
		dlg._update_engine_analysis_controls = lambda: None
		dlg.engine_status = SimpleNamespace(SetLabel=lambda _s: None)
		set_items: list[list[str]] = []
		dlg.engine_results = SimpleNamespace(Set=lambda items: set_items.append(list(items)))
		dlg._engine_presenter = SimpleNamespace(variation=lambda v, _f: f"1. {v.principal_variation}")
		spoken: list[str] = []
		dlg._announce = lambda msg, **_kw: spoken.append(msg)

		result = _sample_result()
		dlg._on_engine_result(result)
		# Candidate list is populated, but no engine-analysed move is spoken.
		assert len(set_items) == 1
		assert dlg._analysis_result is result
		assert spoken == []

		# Explicit analysis start re-enables announcement.
		dlg._engine_announcements.suppress_automatic_speech(False)
		dlg._on_engine_result(result)
		assert len(spoken) == 1
		assert "Analysis complete." in spoken[0]
	finally:
		for k in list(sys.modules):
			if ".ui." in k and k not in before_ui:
				sys.modules.pop(k, None)


def test_spectator_shift_a_d_suppresses_auto_engine_move_announcement(monkeypatch):
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	before_ui = {k for k in sys.modules if ".ui." in k}
	_ensure_fake_wx_and_nvda()
	if "config" not in sys.modules:
		monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))

	try:
		from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineAnnouncementPolicy
		from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_announcements import (
			EngineAnnouncementPlanner,
		)
		from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
			EngineFeedbackPresenter,
		)
		from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

		dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
		dlg._closing = False
		dlg._pending_engine_action = None
		dlg._engine_announcements = EngineAnnouncementPlanner()
		dlg._engine_settings = SimpleNamespace(
			current=lambda: SimpleNamespace(announcements=EngineAnnouncementPolicy())
		)
		dlg.engine_controller = SimpleNamespace(is_result_current=lambda _r: True)
		dlg.analysis_orchestrator = AnalysisIntentStub(accepts_position_result=lambda _r: True)
		dlg._update_engine_analysis_controls = lambda: None
		dlg.analysis_status = SimpleNamespace(SetLabel=lambda _s: None)
		set_items: list[list[str]] = []
		dlg.engine_results = SimpleNamespace(Set=lambda items: set_items.append(list(items)))
		dlg._engine_presenter = SimpleNamespace(variation=lambda v, _f: f"1. {v.principal_variation}")
		spoken: list[str] = []
		dlg._announce = lambda msg, **_kw: spoken.append(msg)

		# Simulate Shift+D / next_move workspace callback
		dlg._view_snapshot_override = None
		dlg._leave_variation = lambda: None
		dlg._focused_button_coordinate = lambda: None
		dlg._render_position = lambda **_kw: None
		dlg._sound_feedback = None
		dlg._announce_view = lambda **_kw: None
		dlg._on_workspace_source_position_changed(BoardCommand("next_move"), SimpleNamespace(), True)
		assert dlg._engine_announcements.announcement_for_origin(
			AnalysisRequestOrigin.AUTOMATIC, _sample_result(), EngineFeedbackPresenter()
		) is None

		result = _sample_result()
		dlg._on_engine_result(result)
		assert len(set_items) == 1
		assert dlg._analysis_result is result
		assert spoken == []
	finally:
		for k in list(sys.modules):
			if ".ui." in k and k not in before_ui:
				sys.modules.pop(k, None)


def _workspace_dialog_for_policy(monkeypatch, policy):
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	if "config" not in sys.modules:
		monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineOptions
	from globalPlugins.accessibleLichess.accessible_lichess.engine.settings import EngineSettingsSnapshot
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_announcements import (
		EngineAnnouncementPlanner,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
		EngineFeedbackPresenter,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import workspace_dialog

	dlg = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dlg._engine_shutdown = False
	dlg._pending_engine_action = None
	dlg._engine_announcements = EngineAnnouncementPlanner()
	dlg.engine_controller = SimpleNamespace(is_result_current=lambda _r: True)
	dlg.analysis_orchestrator = AnalysisIntentStub(accepts_position_result=lambda _r: True)
	dlg._update_engine_analysis_controls = lambda: None
	dlg.engine_status = SimpleNamespace(SetLabel=lambda _s: None)
	dlg.engine_results = SimpleNamespace(Set=lambda _items: None)
	dlg._engine_presenter = EngineFeedbackPresenter()
	dlg.engine_settings = SimpleNamespace(
		current=lambda: EngineSettingsSnapshot(EngineOptions(), announcements=policy)
	)
	dlg.spoken = []
	dlg._announce = lambda msg, **_kw: dlg.spoken.append(msg)
	return dlg


def test_the_workspace_announcement_selector_decides_whether_and_how_it_speaks(monkeypatch):
	from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
		EngineAnnouncementMode,
		EngineAnnouncementPolicy,
	)

	silent = _workspace_dialog_for_policy(
		monkeypatch, EngineAnnouncementPolicy(EngineAnnouncementMode.OFF)
	)
	silent._on_engine_result(_sample_result())
	assert silent.spoken == [], "turning automatic announcements off must stay silent"

	short = _workspace_dialog_for_policy(
		monkeypatch, EngineAnnouncementPolicy(EngineAnnouncementMode.BEST_MOVE)
	)
	short._on_engine_result(_sample_result())
	assert short.spoken == ["Analysis complete. Best move: White pawn e4."]


def test_workspace_refreshes_announcement_policy_from_shared_settings(monkeypatch):
	from globalPlugins.accessibleLichess.accessible_lichess.engine.models import EngineAnnouncementPolicy

	dlg = _workspace_dialog_for_policy(monkeypatch, EngineAnnouncementPolicy())
	dlg.engine_results = object()
	updated = []
	dlg._engine_announcements = SimpleNamespace(update_policy=updated.append)
	workspace_dialog = __import__(
		"globalPlugins.accessibleLichess.accessible_lichess.ui.workspace_dialog",
		fromlist=["ChessDialog"],
	)
	workspace_dialog.ChessDialog._refresh_engine_controls_from_store(dlg)
	assert updated == [EngineAnnouncementPolicy()]


def test_the_spectator_uses_the_saved_announcement_policy(monkeypatch):
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	if "config" not in sys.modules:
		monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
		EngineAnnouncementMode,
		EngineAnnouncementPolicy,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_announcements import (
		EngineAnnouncementPlanner,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_feedback import (
		EngineFeedbackPresenter,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._closing = False
	dlg._pending_engine_action = None
	dlg._engine_announcements = EngineAnnouncementPlanner()
	dlg.engine_controller = SimpleNamespace(is_result_current=lambda _r: True)
	dlg.analysis_orchestrator = AnalysisIntentStub(accepts_position_result=lambda _r: True)
	dlg._update_engine_analysis_controls = lambda: None
	dlg.analysis_status = SimpleNamespace(SetLabel=lambda _s: None)
	dlg.engine_results = SimpleNamespace(Set=lambda _items: None)
	dlg._engine_presenter = EngineFeedbackPresenter()
	dlg.spoken = []
	dlg._announce = lambda msg, **_kw: dlg.spoken.append(msg)

	dlg._engine_settings = SimpleNamespace(
		current=lambda: SimpleNamespace(
			announcements=EngineAnnouncementPolicy(EngineAnnouncementMode.OFF)
		)
	)
	dlg._on_engine_result(_sample_result())
	assert dlg.spoken == [], "a watched game honours the saved off policy"

	dlg._engine_settings = SimpleNamespace(
		current=lambda: SimpleNamespace(
			announcements=EngineAnnouncementPolicy(EngineAnnouncementMode.BEST_MOVE)
		)
	)
	dlg._on_engine_result(_sample_result())
	assert dlg.spoken == ["Analysis complete. Best move: White pawn e4."]


def test_the_watch_dialog_opens_shared_engine_manager_and_refreshes_policy(monkeypatch):
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	if "config" not in sys.modules:
		monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
		EngineAnnouncementMode,
		EngineAnnouncementPolicy,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_announcements import (
		EngineAnnouncementPlanner,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	policy = EngineAnnouncementPolicy(EngineAnnouncementMode.BEST_MOVE)
	dlg._engine_announcements = EngineAnnouncementPlanner()
	dlg._engine_settings = SimpleNamespace(current=lambda: SimpleNamespace(announcements=policy))
	managed = []
	dlg._on_manage_engines = lambda parent: managed.append(parent)
	dlg._open_engine_manager(None)
	assert managed == [dlg]
	assert dlg._engine_announcements.policy == policy


