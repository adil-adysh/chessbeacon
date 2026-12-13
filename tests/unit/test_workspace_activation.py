"""Show/hide/reopen must reconcile the workspace, not just call wx.Show()."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

_ensure_fake_wx_and_nvda()
if "config" not in sys.modules:
	sys.modules["config"] = SimpleNamespace(conf={})

from accessible_lichess.application.interaction_mode import InteractionMode
from accessible_lichess.application.workspace_lifecycle import (
	WorkspaceLifecycle,
	WorkspacePhase,
)
from accessible_lichess.ui import workspace_dialog


class _Speech:
	def __init__(self) -> None:
		self.foreground_session = None

	def set_foreground_session(self, session_id) -> None:
		self.foreground_session = session_id


def _dialog(*, reconcile=None) -> workspace_dialog.ChessDialog:
	dialog = workspace_dialog.ChessDialog.__new__(workspace_dialog.ChessDialog)
	dialog._speech_session_id = "workspace-session"
	dialog._speech = _Speech()
	dialog._engine_shutdown = False
	dialog._workspace_lifecycle = WorkspaceLifecycle("workspace-session")
	dialog.shown = []
	dialog.hidden = []
	dialog.reconciled = []
	dialog.Show = lambda: dialog.shown.append(True)
	dialog.Raise = lambda: None
	dialog.Hide = lambda: dialog.hidden.append(True)
	dialog.focus = lambda: None
	if reconcile is not None:
		dialog._reconcile_activation = reconcile
	return dialog


def _recording_dialog() -> workspace_dialog.ChessDialog:
	dialog = _dialog()
	dialog._reconcile_activation = lambda: dialog.reconciled.append(True)
	return dialog


def test_reopening_a_workspace_resumes_it_and_reconciles_every_activation() -> None:
	dialog = _recording_dialog()

	dialog.show()
	assert dialog.workspace_phase is WorkspacePhase.ACTIVE
	assert dialog._workspace_lifecycle.activations == 1
	assert dialog.reconciled == [True]

	dialog.show()
	assert dialog.workspace_phase is WorkspacePhase.ACTIVE
	assert dialog._workspace_lifecycle.activations == 1
	assert dialog.reconciled == [True, True]

	dialog.hide()
	assert dialog.workspace_phase is WorkspacePhase.SUSPENDED
	assert dialog.hidden == [True]

	dialog.show()
	assert dialog.workspace_phase is WorkspacePhase.ACTIVE
	assert dialog._workspace_lifecycle.activations == 2
	assert dialog.reconciled == [True, True, True]


def test_a_closed_workspace_cannot_be_shown_again() -> None:
	dialog = _recording_dialog()
	dialog.show()
	dialog._workspace_lifecycle.begin_close()
	dialog._workspace_lifecycle.close()

	dialog.show()

	assert dialog.workspace_phase is WorkspacePhase.CLOSED
	assert dialog.shown == [True]
	assert dialog.reconciled == [True]


def test_failed_activation_is_recorded_and_the_next_show_recovers() -> None:
	calls = []

	def fail_once() -> None:
		calls.append("reconcile")
		if len(calls) == 1:
			raise RuntimeError("render failed")

	dialog = _dialog(reconcile=fail_once)

	with pytest.raises(RuntimeError, match="render failed"):
		dialog.show()
	assert dialog.workspace_phase is WorkspacePhase.FAILED
	assert dialog._workspace_lifecycle.failure_reason == "activationFailed"

	dialog.show()
	assert dialog.workspace_phase is WorkspacePhase.ACTIVE
	assert dialog._workspace_lifecycle.failure_reason is None
	assert dialog._workspace_lifecycle.activations == 2


def test_reconcile_activation_attempts_every_step_even_when_one_fails(monkeypatch) -> None:
	import logging

	monkeypatch.setattr(workspace_dialog, "log", logging.getLogger("test.workspace"))
	dialog = _dialog()
	calls = []

	def fail() -> None:
		raise RuntimeError("stale control")

	dialog._refresh_engine_controls_from_store = fail
	dialog._apply_engine_configuration_change = lambda: calls.append("configuration")
	dialog._cancel_policy_bound_searches = lambda: calls.append("permissions")
	dialog._resume_activation_analysis = lambda: calls.append("analysis")
	dialog._render_all = lambda: calls.append("render")

	dialog._reconcile_activation()

	assert calls == ["configuration", "permissions", "analysis", "render"]


def _analysis_dialog(mode: InteractionMode) -> workspace_dialog.ChessDialog:
	dialog = _dialog()
	dialog._engine_shutdown = False
	dialog._auto_analysis_requested = True
	dialog.controller = SimpleNamespace(interaction_mode=mode)
	dialog.engine_controller = SimpleNamespace(auto_analysis_enabled=False)
	dialog.analysis_orchestrator = SimpleNamespace(
		branch_analysis_auto_enabled=False,
		active_ticket=None,
		set_branch_analysis_auto_enabled=lambda _enabled: None,
	)
	dialog.started = []
	dialog._start_engine_analysis = lambda _event=None: dialog.started.append(True)
	dialog._can_analyze_mode = lambda: True
	dialog._update_engine_analysis_controls = lambda: None
	return dialog


def test_activation_restarts_requested_automatic_analysis() -> None:
	dialog = _analysis_dialog(InteractionMode.VIEW)

	dialog._resume_activation_analysis()

	assert dialog.started == [True]


def test_activation_does_not_restart_analysis_in_play_mode() -> None:
	dialog = _analysis_dialog(InteractionMode.PLAY)

	dialog._resume_activation_analysis()

	assert dialog.started == []


def test_activation_does_not_restart_analysis_the_user_stopped() -> None:
	dialog = _analysis_dialog(InteractionMode.VIEW)
	dialog._auto_analysis_requested = False

	dialog._resume_activation_analysis()

	assert dialog.started == []


def test_activation_reconciles_a_superseded_branch_analysis_request() -> None:
	dialog = _analysis_dialog(InteractionMode.ANALYZE)
	dialog._auto_analysis_requested = False
	dialog.analysis_orchestrator.branch_analysis_auto_enabled = True
	dialog.analysis_orchestrator.active_ticket = None
	requests = []
	dialog._analyze_branch_position = lambda action, request_origin: requests.append(
		(action, request_origin)
	) or True

	dialog._resume_activation_analysis()

	assert [(action, str(origin)) for action, origin in requests] == [
		("evaluation", "AnalysisRequestOrigin.AUTOMATIC")
	]


def test_activation_clears_branch_auto_state_when_the_restart_is_denied() -> None:
	dialog = _analysis_dialog(InteractionMode.ANALYZE)
	dialog._auto_analysis_requested = False
	dialog.analysis_orchestrator.branch_analysis_auto_enabled = True
	dialog.analysis_orchestrator.active_ticket = None
	cleared = []
	dialog.analysis_orchestrator.set_branch_analysis_auto_enabled = cleared.append
	dialog._analyze_branch_position = lambda _action, request_origin: False

	dialog._resume_activation_analysis()

	assert cleared == [False]
