import logging
from dataclasses import FrozenInstanceError, fields

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.analysis_jobs import AnalysisJobManager
from globalPlugins.accessibleLichess.accessible_lichess.application.diagnostics import (
	DiagnosticEvent,
	DiagnosticKind,
	record_diagnostic,
)


class RecordingSink:
	def __init__(self):
		self.events = []

	def record(self, event):
		self.events.append(event)


def test_diagnostic_events_are_immutable_identified_and_content_minimized() -> None:
	event = DiagnosticEvent(
		DiagnosticKind.COMMAND_COMPLETED,
		correlation_id="command-1",
		operation="analysis_line",
		outcome="accepted",
	)
	field_names = {field.name for field in fields(event)}

	assert event.event_id
	assert event.correlation_id == "command-1"
	assert "fen" not in field_names
	assert "moves" not in field_names
	assert "token" not in field_names
	assert "exception_message" not in field_names
	with pytest.raises(FrozenInstanceError):
		event.outcome = "rejected"


def test_diagnostic_sink_failure_does_not_escape_application_boundary() -> None:
	class FailingSink:
		def record(self, _event):
			raise RuntimeError("private details must not be logged")

	assert record_diagnostic(FailingSink(), DiagnosticEvent(DiagnosticKind.WORKSPACE_CLOSED)) is False


def test_logging_adapter_writes_only_approved_structured_fields(caplog) -> None:
	from globalPlugins.accessibleLichess.infrastructure.logging_diagnostics import LoggingDiagnosticSink

	logger_name = "chessbeacon.test.diagnostics"
	sink = LoggingDiagnosticSink(logging.getLogger(logger_name))
	event = DiagnosticEvent(
		DiagnosticKind.POLICY_DENIED,
		correlation_id="request-1",
		operation="engine_analysis",
		outcome="denied",
		reason_code="account_activity_unknown",
	)

	with caplog.at_level(logging.INFO, logger=logger_name):
		sink.record(event)

	assert len(caplog.records) == 1
	assert "kind=policy_denied" in caplog.records[0].message
	assert "reason_code=account_activity_unknown" in caplog.records[0].message
	assert "fen=" not in caplog.records[0].message
	assert "token=" not in caplog.records[0].message


def test_engine_jobs_emit_correlated_lifecycle_and_stale_result_events() -> None:
	sink = RecordingSink()
	manager = AnalysisJobManager(diagnostic_sink=sink)
	first = manager.begin("workspace-1", "pgn:private-id", "position:private-id", "offlineAnalysis")
	manager.cancel(first)
	second = manager.begin("workspace-2", "spectator:private-id", "position:private-id", "liveSpectator")
	assert not manager.accept_result(first, authorized=True, source_current=True)
	assert manager.accept_result(second, authorized=True, source_current=True)

	assert [event.kind for event in sink.events] == [
		DiagnosticKind.ANALYSIS_JOB_STARTED,
		DiagnosticKind.ANALYSIS_JOB_CANCELLED,
		DiagnosticKind.ANALYSIS_JOB_STARTED,
		DiagnosticKind.STALE_RESULT_REJECTED,
		DiagnosticKind.ANALYSIS_JOB_COMPLETED,
	]
	assert {event.correlation_id for event in sink.events} == {first.job_id, second.job_id}
	assert all("private-id" not in repr(event) for event in sink.events)
	assert all(event.operation != "pgn:private-id" for event in sink.events)


def test_engine_failure_is_recorded_without_raw_engine_error_text() -> None:
	sink = RecordingSink()
	manager = AnalysisJobManager(diagnostic_sink=sink)
	ticket = manager.begin("workspace-1", "offline:source", "cursor:1", "offlineAnalysis")

	assert manager.accept_result(ticket, authorized=True, source_current=True, successful=False)

	event = sink.events[-1]
	assert event.kind is DiagnosticKind.ANALYSIS_JOB_FAILED
	assert event.correlation_id == ticket.job_id
	assert "private engine error" not in repr(event)


def test_failing_sink_does_not_change_engine_job_acceptance() -> None:
	class FailingSink:
		def record(self, _event):
			raise RuntimeError("private details must not escape")

	manager = AnalysisJobManager(diagnostic_sink=FailingSink())
	ticket = manager.begin("workspace-1", "offline:source", "cursor:1", "offlineAnalysis")

	assert manager.accept_result(ticket, authorized=True, source_current=True)
