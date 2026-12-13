from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_jobs import (
	AnalysisCancellationReason,
	AnalysisCompletionState,
	AnalysisJobManager,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import GameContext


def begin(manager: AnalysisJobManager, *, workspace_id: str = "workspace-1", job_id: str | None = None):
	return manager.begin(
		workspace_id,
		"source:session-1",
		"position:12",
		GameContext.OFFLINE_ANALYSIS,
		policy_revision=7,
		job_id=job_id,
	)


def test_job_ticket_captures_identity_generation_and_authorization_context() -> None:
	manager = AnalysisJobManager()

	ticket = begin(manager, job_id="job-1")
	state = manager.status(ticket.job_id)

	assert ticket.job_id == "job-1"
	assert ticket.request_generation == 1
	assert ticket.workspace_id == "workspace-1"
	assert ticket.source_identity == "source:session-1"
	assert ticket.source_position_id == "position:12"
	assert ticket.authorization_context == GameContext.OFFLINE_ANALYSIS.value
	assert ticket.policy_revision == 7
	assert state is not None
	assert state.cancelled is False
	assert state.completion is AnalysisCompletionState.PENDING


def test_competing_workspace_supersedes_pending_job_even_at_the_same_position() -> None:
	manager = AnalysisJobManager()
	first = begin(manager, workspace_id="workspace-1", job_id="first")
	second = begin(manager, workspace_id="workspace-2", job_id="second")

	assert second.request_generation > first.request_generation
	assert not manager.is_current(first)
	assert manager.status(first.job_id).cancelled is True
	assert manager.is_current(second)


def test_invalidation_notifies_job_owner_after_result_identity_is_revoked() -> None:
	manager = AnalysisJobManager()
	first = begin(manager, job_id="first")
	seen = []
	unsubscribe = manager.subscribe_invalidations(
		lambda ticket: seen.append((ticket, manager.is_current(ticket)))
	)

	begin(manager, workspace_id="workspace-2", job_id="second")

	assert seen == [(first, False)]
	unsubscribe()


def test_result_acceptance_is_current_once_and_records_completion() -> None:
	manager = AnalysisJobManager()
	ticket = begin(manager, job_id="complete")

	assert manager.accept_result(ticket, authorized=True, source_current=True)
	assert manager.status(ticket.job_id).completion is AnalysisCompletionState.SUCCEEDED
	assert manager.is_current(ticket)
	assert not manager.accept_result(ticket, authorized=True, source_current=True)


@pytest.mark.parametrize(
	("authorized", "source_current"),
	[(False, True), (True, False)],
)
def test_unauthorized_or_stale_result_cancels_ticket(authorized: bool, source_current: bool) -> None:
	manager = AnalysisJobManager()
	ticket = begin(manager)

	assert not manager.accept_result(ticket, authorized=authorized, source_current=source_current)
	assert manager.status(ticket.job_id).cancelled is True
	assert not manager.is_current(ticket)


def test_cancel_invalidates_result_without_claiming_engine_cleanup() -> None:
	manager = AnalysisJobManager()
	ticket = begin(manager)

	assert manager.cancel(ticket)
	assert manager.status(ticket.job_id).cancelled is True
	assert not manager.is_current(ticket)
	assert not manager.accept_result(ticket, authorized=True, source_current=True)


def test_cancellation_records_the_explicit_reason() -> None:
	events = []

	class Sink:
		def record(self, event):
			events.append(event)

	manager = AnalysisJobManager(diagnostic_sink=Sink())
	ticket = begin(manager)

	assert manager.cancel(ticket, reason=AnalysisCancellationReason.POSITION_CHANGED)

	cancel_event = next(event for event in events if event.reason_code == "position_changed")
	assert cancel_event.kind.value == "analysis_job_cancelled"


def test_completed_job_is_not_reclassified_as_cancelled() -> None:
	manager = AnalysisJobManager()
	ticket = begin(manager)

	assert manager.accept_result(ticket, authorized=True, source_current=True)
	assert not manager.cancel(ticket)
	assert not manager.cancel_workspace(ticket.workspace_id)
	assert manager.status(ticket.job_id).cancelled is False


def test_workspace_close_cancels_only_its_current_job() -> None:
	manager = AnalysisJobManager()
	first = begin(manager, workspace_id="workspace-1", job_id="first")
	second = begin(manager, workspace_id="workspace-2", job_id="second")

	assert manager.cancel_workspace("workspace-1") is None
	assert manager.cancel_workspace("workspace-2") == second
	assert manager.status(second.job_id).cancelled is True
	assert manager.status(first.job_id).cancelled is True


def test_manager_close_notifies_owner_after_invalidating_pending_ticket() -> None:
	manager = AnalysisJobManager()
	ticket = begin(manager)
	seen = []
	manager.subscribe_invalidations(lambda invalidated: seen.append((invalidated, manager.is_current(invalidated))))

	manager.close()

	assert seen == [(ticket, False)]
	assert manager.status(ticket.job_id).cancelled is True


def test_failed_completion_is_retained_and_closed_manager_rejects_new_jobs() -> None:
	manager = AnalysisJobManager()
	ticket = begin(manager, job_id="failed")

	assert manager.accept_result(ticket, authorized=True, source_current=True, successful=False)
	assert manager.status(ticket.job_id).completion is AnalysisCompletionState.FAILED

	manager.close()
	assert not manager.is_current(ticket)
	with pytest.raises(RuntimeError, match="closed"):
		begin(manager, job_id="after-close")


def test_terminal_history_is_bounded() -> None:
	manager = AnalysisJobManager(history_limit=2)
	tickets = [begin(manager, job_id=f"job-{index}") for index in range(3)]
	manager.cancel(tickets[-1])

	assert manager.status(tickets[0].job_id) is None
	assert manager.status(tickets[1].job_id) is not None
	assert manager.status(tickets[2].job_id) is not None


def test_result_identity_requires_matching_ticket_source_position_context_revision_and_fen() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_jobs import (
		analysis_result_matches_ticket,
	)

	manager = AnalysisJobManager()
	ticket = manager.begin(
		"workspace-1", "pgn:session-1", "position:12", GameContext.OFFLINE_ANALYSIS, policy_revision=7
	)
	identity = {
		"result_position_id": "position:12",
		"result_fen": "fen:captured",
		"expected_fen": "fen:captured",
		"expected_position_id": "position:12",
		"current_source_identity": "pgn:session-1",
		"authorization_context": GameContext.OFFLINE_ANALYSIS,
		"policy_revision": 7,
	}

	assert analysis_result_matches_ticket(manager, ticket, **identity)
	for change in (
		{"result_position_id": "position:other"},
		{"expected_position_id": "position:other"},
		{"result_fen": "fen:other"},
		{"expected_fen": "fen:other"},
		{"current_source_identity": "pgn:session-2"},
		{"authorization_context": GameContext.LIVE_SPECTATOR},
		{"policy_revision": 8},
	):
		assert not analysis_result_matches_ticket(manager, ticket, **(identity | change))

	manager.cancel(ticket)
	assert not analysis_result_matches_ticket(manager, ticket, **identity)
