"""The workspace phase machine makes open/suspend/resume/close deterministic."""

from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.workspace_lifecycle import (
	WorkspaceLifecycle,
	WorkspacePhase,
	WorkspaceTransitionError,
)


def _started() -> WorkspaceLifecycle:
	lifecycle = WorkspaceLifecycle("workspace-1")
	lifecycle.start()
	return lifecycle


def test_a_new_workspace_is_created_and_not_operational() -> None:
	lifecycle = WorkspaceLifecycle("workspace-1")

	assert lifecycle.phase is WorkspacePhase.CREATED
	assert lifecycle.activations == 0
	assert lifecycle.reusable is True
	assert lifecycle.accepts_operations is False
	with pytest.raises(WorkspaceTransitionError, match="Cannot activate"):
		lifecycle.activate()


def test_start_activate_suspend_resume_and_close_follow_the_contract() -> None:
	lifecycle = _started()
	assert lifecycle.phase is WorkspacePhase.STARTING

	assert lifecycle.activate() is True
	assert lifecycle.phase is WorkspacePhase.ACTIVE
	assert lifecycle.activations == 1
	assert lifecycle.accepts_operations is True

	assert lifecycle.suspend() is True
	assert lifecycle.phase is WorkspacePhase.SUSPENDED
	assert lifecycle.accepts_operations is False
	assert lifecycle.reusable is True

	assert lifecycle.activate() is True
	assert lifecycle.phase is WorkspacePhase.ACTIVE
	assert lifecycle.activations == 2

	assert lifecycle.begin_close() is True
	assert lifecycle.phase is WorkspacePhase.CLOSING
	assert lifecycle.reusable is False
	assert lifecycle.accepts_operations is False

	assert lifecycle.close() is True
	assert lifecycle.phase is WorkspacePhase.CLOSED
	assert lifecycle.reusable is False


def test_repeated_lifecycle_calls_are_idempotent_where_the_ui_needs_it() -> None:
	lifecycle = _started()
	lifecycle.activate()

	assert lifecycle.activate() is False
	assert lifecycle.activations == 1
	assert lifecycle.resume() is False
	assert lifecycle.suspend() is True
	assert lifecycle.suspend() is False
	assert lifecycle.begin_close() is True
	assert lifecycle.begin_close() is False
	assert lifecycle.close() is True
	assert lifecycle.close() is False


def test_closing_a_workspace_that_never_started_is_safe() -> None:
	lifecycle = WorkspaceLifecycle("workspace-1")

	assert lifecycle.begin_close() is True
	assert lifecycle.close() is True
	assert lifecycle.phase is WorkspacePhase.CLOSED


def test_a_failed_activation_can_be_retried_from_a_clean_start() -> None:
	lifecycle = _started()

	assert lifecycle.fail("activationFailed") is True
	assert lifecycle.phase is WorkspacePhase.FAILED
	assert lifecycle.failure_reason == "activationFailed"
	assert lifecycle.accepts_operations is False
	with pytest.raises(WorkspaceTransitionError, match="Cannot activate"):
		lifecycle.activate()

	assert lifecycle.start() is True
	assert lifecycle.phase is WorkspacePhase.STARTING
	assert lifecycle.failure_reason is None
	assert lifecycle.activate() is True
	assert lifecycle.phase is WorkspacePhase.ACTIVE


def test_transitions_after_closure_are_rejected() -> None:
	lifecycle = _started()
	lifecycle.activate()
	lifecycle.begin_close()
	lifecycle.close()

	for operation in (lifecycle.start, lifecycle.activate):
		with pytest.raises(WorkspaceTransitionError, match="closed"):
			operation()
	assert lifecycle.close() is False


def test_every_successful_transition_advances_generation_and_notifies_once() -> None:
	seen = []
	lifecycle = WorkspaceLifecycle("workspace-1", on_phase_changed=seen.append)

	lifecycle.start()
	lifecycle.activate()
	lifecycle.suspend()

	assert [snapshot.phase for snapshot in seen] == [
		WorkspacePhase.STARTING,
		WorkspacePhase.ACTIVE,
		WorkspacePhase.SUSPENDED,
	]
	assert [snapshot.generation for snapshot in seen] == [1, 2, 3]
	assert lifecycle.generation == 3
	assert seen[-1].activations == 1


def test_a_failing_listener_cannot_break_the_transition() -> None:
	def explode(_snapshot) -> None:
		raise RuntimeError("diagnostics failed")

	lifecycle = WorkspaceLifecycle("workspace-1", on_phase_changed=explode)

	lifecycle.start()
	lifecycle.activate()

	assert lifecycle.phase is WorkspacePhase.ACTIVE


def test_invalid_identity_and_failure_reason_are_rejected() -> None:
	with pytest.raises(ValueError, match="identity"):
		WorkspaceLifecycle(" ")

	lifecycle = _started()
	with pytest.raises(ValueError, match="reason"):
		lifecycle.fail("")
