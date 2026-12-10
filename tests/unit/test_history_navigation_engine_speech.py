"""Regression tests ensuring Shift+A/D history navigation does not announce engine-analysed moves."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import chess
from globalPlugins.accessibleLichess.accessible_lichess.application.commands import BoardCommand
from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
	AnalysisResult,
	AnalysisStatus,
	Variation,
)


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
		dlg._suppress_auto_engine_speech = True
		dlg._pending_engine_action = None
		dlg._engine_announcements = EngineAnnouncementPlanner()
		dlg.engine_settings = SimpleNamespace(
			current=lambda: SimpleNamespace(announcements=EngineAnnouncementPolicy())
		)
		dlg.engine_controller = SimpleNamespace(is_result_current=lambda _r: True)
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
		dlg._suppress_auto_engine_speech = False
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
		from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

		dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
		dlg._closing = False
		dlg._suppress_auto_engine_speech = False
		dlg._pending_engine_action = None
		dlg._engine_announcements = EngineAnnouncementPlanner()
		dlg._engine_settings = SimpleNamespace(
			current=lambda: SimpleNamespace(announcements=EngineAnnouncementPolicy())
		)
		dlg.engine_controller = SimpleNamespace(is_result_current=lambda _r: True)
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
		assert dlg._suppress_auto_engine_speech is True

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
	dlg._suppress_auto_engine_speech = False
	dlg._pending_engine_action = None
	dlg._engine_announcements = EngineAnnouncementPlanner()
	dlg.engine_controller = SimpleNamespace(is_result_current=lambda _r: True)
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
	assert short.spoken == ["Analysis complete. Best move: White pawn to e4."]


def test_the_workspace_announcement_controls_map_to_the_saved_policy(monkeypatch):
	from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
		EngineAnnouncementMode,
		EngineAnnouncementPolicy,
		EngineAnnouncementTrigger,
	)

	dlg = _workspace_dialog_for_policy(monkeypatch, EngineAnnouncementPolicy())
	dlg.engine_announcement_mode = SimpleNamespace(GetSelection=lambda: 1)
	dlg.engine_announcement_trigger = SimpleNamespace(GetSelection=lambda: 1)

	assert dlg._current_engine_announcement_policy() == EngineAnnouncementPolicy(
		EngineAnnouncementMode.BEST_MOVE, EngineAnnouncementTrigger.POSITION_CHANGE
	)
	# Missing controls fall back to the saved defaults instead of raising.
	dlg.engine_announcement_mode = None
	dlg.engine_announcement_trigger = None
	assert dlg._current_engine_announcement_policy() == EngineAnnouncementPolicy()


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
	dlg._suppress_auto_engine_speech = False
	dlg._pending_engine_action = None
	dlg._engine_announcements = EngineAnnouncementPlanner()
	dlg.engine_controller = SimpleNamespace(is_result_current=lambda _r: True)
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
	assert dlg.spoken == ["Analysis complete. Best move: White pawn to e4."]


def test_the_watch_dialog_saves_the_announcement_policy_for_every_workspace(monkeypatch):
	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	_ensure_fake_wx_and_nvda()
	if "config" not in sys.modules:
		monkeypatch.setitem(sys.modules, "config", SimpleNamespace(conf={}))
	from globalPlugins.accessibleLichess.accessible_lichess.engine.models import (
		EngineAnnouncementMode,
		EngineAnnouncementPolicy,
		EngineAnnouncementTrigger,
		EngineOptions,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.engine.settings import EngineSettingsSnapshot
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.engine_announcements import (
		EngineAnnouncementPlanner,
	)
	from globalPlugins.accessibleLichess.accessible_lichess.ui import spectator_dialogs

	dlg = spectator_dialogs.WatchGameDialog.__new__(spectator_dialogs.WatchGameDialog)
	dlg._engine_announcements = EngineAnnouncementPlanner()
	# Index 1 is "Best move only"; index 1 of the triggers is "Only when the position changes".
	dlg.announcement_mode = SimpleNamespace(GetSelection=lambda: 1)
	dlg.announcement_trigger = SimpleNamespace(GetSelection=lambda: 1)
	dlg.spoken = []
	dlg._announce = lambda msg, **_kw: dlg.spoken.append(msg)
	saved: dict[str, object] = {}
	dlg._engine_settings = SimpleNamespace(
		current=lambda: EngineSettingsSnapshot(EngineOptions()),
		save=lambda snapshot: saved.__setitem__("snapshot", snapshot),
	)

	dlg._save_announcement_policy()

	policy = saved["snapshot"].announcements
	assert policy == EngineAnnouncementPolicy(
		EngineAnnouncementMode.BEST_MOVE, EngineAnnouncementTrigger.POSITION_CHANGE
	)
	assert dlg._engine_announcements.policy == policy
	assert dlg.spoken == ["Engine announcements: best move only, once per position."]


