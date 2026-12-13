from __future__ import annotations

import threading
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
from logging import getLogger

from .diagnostics import DiagnosticEvent, DiagnosticKind, DiagnosticSink, record_diagnostic

log = getLogger(__name__)


class AnalysisCompletionState(str, Enum):
	PENDING = "pending"
	SUCCEEDED = "succeeded"
	FAILED = "failed"
	CANCELLED = "cancelled"


class AnalysisCancellationReason(str, Enum):
	POSITION_CHANGED = "position_changed"
	SOURCE_REPLACED = "source_replaced"
	ENGINE_CONFIGURATION_CHANGED = "engine_configuration_changed"
	AUTHORIZATION_REVOKED = "authorization_revoked"
	USER_STOPPED = "user_stopped"
	WORKSPACE_CLOSED = "workspace_closed"
	SUPERSEDED_INCOMPATIBLE_REQUEST = "superseded_incompatible_request"
	PREVIEW_CHANGED = "preview_changed"
	ENGINE_FAILED = "engine_failed"


@dataclass(frozen=True)
class AnalysisJobTicket:
	job_id: str
	request_generation: int
	workspace_id: str
	source_identity: str
	source_position_id: str
	authorization_context: str
	policy_revision: int | None = None


@dataclass(frozen=True)
class AnalysisJobSnapshot:
	"""Expose coordinator invalidation separately from the worker's terminal outcome."""

	ticket: AnalysisJobTicket
	cancelled: bool
	completion: AnalysisCompletionState


class AnalysisJobManager:
	"""Track result identity and lifecycle for one shared engine-analysis resource."""

	def __init__(
		self,
		*,
		history_limit: int = 256,
		diagnostic_sink: DiagnosticSink | None = None,
	) -> None:
		if history_limit < 1:
			raise ValueError("history_limit must be positive")
		self._lock = threading.RLock()
		self._history_limit = history_limit
		self._diagnostic_sink = diagnostic_sink
		self._generation = 0
		self._active_job_id: str | None = None
		self._jobs: dict[str, AnalysisJobSnapshot] = {}
		self._job_order: deque[str] = deque()
		self._invalidation_listeners: dict[int, Callable[[AnalysisJobTicket], None]] = {}
		self._next_listener_id = 0
		self._closed = False

	@property
	def diagnostic_sink(self) -> DiagnosticSink | None:
		return self._diagnostic_sink

	def begin(
		self,
		workspace_id: str,
		source_identity: str,
		source_position_id: str,
		authorization_context,
		*,
		policy_revision: int | None = None,
		job_id: str | None = None,
		supersede_reason: AnalysisCancellationReason = AnalysisCancellationReason.SUPERSEDED_INCOMPATIBLE_REQUEST,
	) -> AnalysisJobTicket:
		workspace_id = self._required_identity(workspace_id, "workspace_id")
		source_identity = self._required_identity(source_identity, "source_identity")
		source_position_id = self._required_identity(source_position_id, "source_position_id")
		context_value = getattr(authorization_context, "value", authorization_context)
		context = self._required_identity(context_value, "authorization_context")
		if policy_revision is not None and policy_revision < 0:
			raise ValueError("policy_revision must be nonnegative")
		supersede_reason = AnalysisCancellationReason(supersede_reason)
		selected_job_id = uuid.uuid4().hex if job_id is None else self._required_identity(job_id, "job_id")
		with self._lock:
			if self._closed:
				raise RuntimeError("Analysis job manager is closed")
			if selected_job_id in self._jobs:
				raise ValueError("job_id has already been used")
			invalidated = self._cancel_active_locked()
			self._generation += 1
			ticket = AnalysisJobTicket(
				selected_job_id,
				self._generation,
				workspace_id,
				source_identity,
				source_position_id,
				context,
				policy_revision,
			)
			self._jobs[ticket.job_id] = AnalysisJobSnapshot(
				ticket,
				False,
				AnalysisCompletionState.PENDING,
			)
			self._job_order.append(ticket.job_id)
			self._active_job_id = ticket.job_id
			self._trim_history_locked()
			listeners = tuple(self._invalidation_listeners.values())
		self._notify_invalidated(invalidated, listeners)
		if invalidated is not None:
			self._report(
				DiagnosticKind.ANALYSIS_JOB_CANCELLED,
				invalidated,
				operation="superseded",
				outcome="cancelled",
				reason_code=supersede_reason.value,
			)
		self._report(
			DiagnosticKind.ANALYSIS_JOB_STARTED,
			ticket,
			operation="engine_analysis",
			outcome="started",
		)
		return ticket

	def subscribe_invalidations(self, listener: Callable[[AnalysisJobTicket], None]) -> Callable[[], None]:
		"""Notify job owners after a pending ticket stops accepting results."""
		if not callable(listener):
			raise TypeError("listener must be callable")
		with self._lock:
			if self._closed:
				return lambda: None
			self._next_listener_id += 1
			listener_id = self._next_listener_id
			self._invalidation_listeners[listener_id] = listener

		def unsubscribe() -> None:
			with self._lock:
				self._invalidation_listeners.pop(listener_id, None)

		return unsubscribe

	def is_current(self, ticket: AnalysisJobTicket) -> bool:
		if not isinstance(ticket, AnalysisJobTicket):
			return False
		with self._lock:
			state = self._jobs.get(ticket.job_id)
			return (
				self._active_job_id == ticket.job_id
				and state is not None
				and state.ticket == ticket
				and not state.cancelled
			)

	def accept_result(
		self,
		ticket: AnalysisJobTicket,
		*,
		authorized: bool,
		source_current: bool,
		successful: bool = True,
		engine_cancelled: bool = False,
		provisional: bool = False,
	) -> bool:
		"""Record worker completion, separately from coordinator-triggered invalidation."""
		if not self.is_current(ticket):
			self._report(
				DiagnosticKind.STALE_RESULT_REJECTED,
				ticket,
				operation="accept_result",
				outcome="rejected",
				reason_code="job_not_current",
			)
			return False
		if not authorized or not source_current:
			self._report(
				DiagnosticKind.STALE_RESULT_REJECTED,
				ticket,
				operation="accept_result",
				outcome="rejected",
				reason_code="authorization_denied" if not authorized else "source_changed",
			)
			self.cancel(
				ticket,
				reason=(
					AnalysisCancellationReason.AUTHORIZATION_REVOKED
					if not authorized
					else AnalysisCancellationReason.POSITION_CHANGED
				),
			)
			return False
		if provisional:
			# Interim engine information is valid for presentation but does not finish
			# the job; a later complete callback must still be accepted.
			return self.is_current(ticket)
		if engine_cancelled:
			completion = AnalysisCompletionState.CANCELLED
			kind = DiagnosticKind.ANALYSIS_JOB_CANCELLED
			outcome = "cancelled"
			reason_code = "engine_cancelled"
		elif successful:
			completion = AnalysisCompletionState.SUCCEEDED
			kind = DiagnosticKind.ANALYSIS_JOB_COMPLETED
			outcome = "succeeded"
			reason_code = None
		else:
			completion = AnalysisCompletionState.FAILED
			kind = DiagnosticKind.ANALYSIS_JOB_FAILED
			outcome = "failed"
			reason_code = None
		with self._lock:
			state = self._jobs.get(ticket.job_id)
			still_pending = not (
				self._active_job_id != ticket.job_id
				or state is None
				or state.ticket != ticket
				or state.cancelled
				or state.completion is not AnalysisCompletionState.PENDING
			)
			if still_pending and state is not None:
				self._jobs[ticket.job_id] = replace(state, completion=completion)
		if not still_pending:
			self._report(
				DiagnosticKind.STALE_RESULT_REJECTED,
				ticket,
				operation="accept_result",
				outcome="rejected",
				reason_code="job_changed_during_acceptance",
			)
			return False
		self._report(
			kind,
			ticket,
			operation="engine_analysis",
			outcome=outcome,
			reason_code=reason_code,
		)
		return True

	def cancel(
		self,
		ticket: AnalysisJobTicket,
		*,
		reason: AnalysisCancellationReason = AnalysisCancellationReason.USER_STOPPED,
		reason_code: str | None = None,
	) -> bool:
		if not isinstance(ticket, AnalysisJobTicket):
			return False
		reason_value = reason_code or AnalysisCancellationReason(reason).value
		with self._lock:
			state = self._jobs.get(ticket.job_id)
			if (
				self._active_job_id != ticket.job_id
				or state is None
				or state.ticket != ticket
				or state.cancelled
				or state.completion is not AnalysisCompletionState.PENDING
			):
				return False
			self._jobs[ticket.job_id] = replace(state, cancelled=True)
			self._active_job_id = None
			listeners = tuple(self._invalidation_listeners.values())
		self._notify_invalidated(ticket, listeners)
		self._report(
			DiagnosticKind.ANALYSIS_JOB_CANCELLED,
			ticket,
			operation="engine_analysis",
			outcome="cancelled",
			reason_code=reason_value,
		)
		return True

	def reject_stale_result(self, ticket: AnalysisJobTicket, *, reason_code: str) -> bool:
		"""Record rejected callback identity, then revoke and clean up its pending job."""
		self._report(
			DiagnosticKind.STALE_RESULT_REJECTED,
			ticket,
			operation="accept_result",
			outcome="rejected",
			reason_code=reason_code,
		)
		return self.cancel(ticket, reason_code=reason_code)

	def cancel_workspace(self, workspace_id: str) -> AnalysisJobTicket | None:
		with self._lock:
			if self._active_job_id is None:
				return None
			state = self._jobs[self._active_job_id]
			if (
				state.ticket.workspace_id != workspace_id
				or state.completion is not AnalysisCompletionState.PENDING
			):
				return None
			ticket = state.ticket
			self._jobs[ticket.job_id] = replace(state, cancelled=True)
			self._active_job_id = None
			listeners = tuple(self._invalidation_listeners.values())
		self._notify_invalidated(ticket, listeners)
		self._report(
			DiagnosticKind.ANALYSIS_JOB_CANCELLED,
			ticket,
			operation="engine_analysis",
			outcome="cancelled",
			reason_code=AnalysisCancellationReason.WORKSPACE_CLOSED.value,
		)
		return ticket

	def status(self, job_id: str) -> AnalysisJobSnapshot | None:
		with self._lock:
			return self._jobs.get(job_id)

	def close(self) -> None:
		with self._lock:
			if self._closed:
				return
			invalidated = self._cancel_active_locked()
			self._closed = True
			listeners = tuple(self._invalidation_listeners.values())
			self._invalidation_listeners.clear()
		self._notify_invalidated(invalidated, listeners)
		if invalidated is not None:
			self._report(
				DiagnosticKind.ANALYSIS_JOB_CANCELLED,
				invalidated,
				operation="engine_analysis",
				outcome="cancelled",
				reason_code=AnalysisCancellationReason.WORKSPACE_CLOSED.value,
			)
		record_diagnostic(
			self._diagnostic_sink,
			DiagnosticEvent(DiagnosticKind.ANALYSIS_MANAGER_CLOSED, operation="close", outcome="closed"),
		)

	def _cancel_active_locked(self) -> AnalysisJobTicket | None:
		if self._active_job_id is None:
			return None
		state = self._jobs.get(self._active_job_id)
		invalidated = None
		if state is not None and not state.cancelled and state.completion is AnalysisCompletionState.PENDING:
			self._jobs[self._active_job_id] = replace(state, cancelled=True)
			invalidated = state.ticket
		self._active_job_id = None
		return invalidated

	@staticmethod
	def _notify_invalidated(ticket: AnalysisJobTicket | None, listeners) -> None:
		if ticket is None:
			return
		for listener in listeners:
			try:
				listener(ticket)
			except Exception:
				log.exception("Analysis job invalidation listener failed")

	def _trim_history_locked(self) -> None:
		while len(self._job_order) > self._history_limit:
			job_id = self._job_order[0]
			if job_id == self._active_job_id:
				break
			self._job_order.popleft()
			self._jobs.pop(job_id, None)

	def _report(
		self,
		kind: DiagnosticKind,
		ticket: AnalysisJobTicket,
		*,
		operation: str,
		outcome: str,
		reason_code: str | None = None,
	) -> None:
		record_diagnostic(
			self._diagnostic_sink,
			DiagnosticEvent(
				kind,
				correlation_id=ticket.job_id,
				operation=operation,
				outcome=outcome,
				reason_code=reason_code,
			),
		)

	@staticmethod
	def _required_identity(value, name: str) -> str:
		if not isinstance(value, str) or not value.strip():
			raise ValueError(f"{name} must not be empty")
		return value


def analysis_result_matches_ticket(
	manager: AnalysisJobManager,
	ticket: AnalysisJobTicket,
	*,
	result_position_id: str,
	result_fen: str,
	expected_fen: str,
	expected_position_id: str,
	current_source_identity: str | None,
	authorization_context: object,
	policy_revision: int | None,
) -> bool:
	"""Check a callback's captured result identity before a caller accepts it."""
	context_value = getattr(authorization_context, "value", authorization_context)
	return (
		manager.is_current(ticket)
		and ticket.source_position_id == expected_position_id == result_position_id
		and result_fen == expected_fen
		and ticket.source_identity == current_source_identity
		and ticket.authorization_context == context_value
		and ticket.policy_revision == policy_revision
	)
