from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from logging import getLogger
from typing import Protocol
from uuid import uuid4

log = getLogger(__name__)


class DiagnosticKind(str, Enum):
	COMMAND_COMPLETED = "command_completed"
	SOURCE_CHANGED = "source_changed"
	WORKSPACE_CLOSED = "workspace_closed"
	WORKSPACE_LIFECYCLE = "workspace_lifecycle"
	POLICY_DENIED = "policy_denied"
	ANALYSIS_JOB_STARTED = "analysis_job_started"
	ANALYSIS_JOB_COMPLETED = "analysis_job_completed"
	ANALYSIS_JOB_FAILED = "analysis_job_failed"
	ANALYSIS_JOB_CANCELLED = "analysis_job_cancelled"
	STALE_RESULT_REJECTED = "stale_result_rejected"
	ANALYSIS_MANAGER_CLOSED = "analysis_manager_closed"
	ADDON_SHUTDOWN = "addon_shutdown"
	RUNTIME_STARTED = "runtime_started"
	RUNTIME_SHUTDOWN_STARTED = "runtime_shutdown_started"
	RUNTIME_SHUTDOWN = "runtime_shutdown"
	TASK_CANCEL_REQUESTED = "task_cancel_requested"
	TASK_CANCELLED = "task_cancelled"
	TASK_FAILED = "task_failed"
	BLOCKING_WORKER_STARTED = "blocking_worker_started"
	BLOCKING_WORKER_TERMINATED = "blocking_worker_terminated"
	BLOCKING_WORKER_SHUTDOWN_INCOMPLETE = "blocking_worker_shutdown_incomplete"


@dataclass(frozen=True)
class DiagnosticEvent:
	kind: DiagnosticKind
	event_id: str = field(default_factory=lambda: uuid4().hex)
	correlation_id: str | None = None
	operation: str | None = None
	outcome: str | None = None
	reason_code: str | None = None

	def __post_init__(self) -> None:
		object.__setattr__(self, "kind", DiagnosticKind(self.kind))
		if not self.event_id:
			raise ValueError("Diagnostic event ID must not be empty")


class DiagnosticSink(Protocol):
	"""Accept privacy-minimized application observations without changing outcomes."""

	def record(self, event: DiagnosticEvent) -> None: ...


def record_diagnostic(sink: DiagnosticSink | None, event: DiagnosticEvent) -> bool:
	"""Send an observation while keeping sink failures outside application behavior."""
	if sink is None:
		return False
	try:
		sink.record(event)
	except Exception as error:  # noqa: BLE001 - diagnostic failures must not affect application outcomes.
		log.warning(
			"Application diagnostic sink failed (event=%s, error_type=%s)",
			event.kind.value,
			type(error).__name__,
		)
		return False
	return True
