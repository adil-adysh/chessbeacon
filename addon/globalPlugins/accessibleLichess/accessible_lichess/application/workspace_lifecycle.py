"""Explicit lifecycle phases for one workspace instance.

The existing :mod:`application.lifecycle` module owns background worker lifetimes
and shutdown admission. This module is deliberately smaller: it answers only
"where is this workspace in its open/suspend/close story?" so UI adapters do not
have to infer that from cached dialog references, timers and constructor flags.

Construction, starting, activation, suspension and closure are separate phases.
A workspace that is active but waiting for a position is ``ACTIVE`` with a
position readiness of ``WAITING``; the two facts are independent.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from logging import getLogger

log = getLogger(__name__)


class WorkspacePhase(StrEnum):
	CREATED = "created"
	STARTING = "starting"
	ACTIVE = "active"
	SUSPENDED = "suspended"
	FAILED = "failed"
	CLOSING = "closing"
	CLOSED = "closed"


class WorkspaceTransitionError(RuntimeError):
	"""Raised for a lifecycle transition the workspace contract does not allow."""


@dataclass(frozen=True)
class WorkspaceLifecycleSnapshot:
	workspace_id: str
	phase: WorkspacePhase
	generation: int
	activations: int
	failure_reason: str | None = None

	@property
	def reusable(self) -> bool:
		return self.phase not in {WorkspacePhase.CLOSING, WorkspacePhase.CLOSED}

	@property
	def accepts_operations(self) -> bool:
		return self.phase is WorkspacePhase.ACTIVE


PhaseListener = Callable[[WorkspaceLifecycleSnapshot], None]


class WorkspaceLifecycle:
	"""One authoritative phase machine for a workspace instance.

	Every successful transition advances the generation and notifies the optional
	listener after internal state is committed. A failing listener cannot change
	the transition or break the workspace.
	"""

	def __init__(
		self,
		workspace_id: str,
		*,
		on_phase_changed: PhaseListener | None = None,
	) -> None:
		if not isinstance(workspace_id, str) or not workspace_id.strip():
			raise ValueError("Workspace identity must not be empty")
		self._workspace_id = workspace_id
		self._on_phase_changed = on_phase_changed
		self._phase = WorkspacePhase.CREATED
		self._generation = 0
		self._activations = 0
		self._failure_reason: str | None = None

	@property
	def workspace_id(self) -> str:
		return self._workspace_id

	@property
	def phase(self) -> WorkspacePhase:
		return self._phase

	@property
	def generation(self) -> int:
		return self._generation

	@property
	def activations(self) -> int:
		return self._activations

	@property
	def failure_reason(self) -> str | None:
		return self._failure_reason

	@property
	def reusable(self) -> bool:
		return self._phase not in {WorkspacePhase.CLOSING, WorkspacePhase.CLOSED}

	@property
	def accepts_operations(self) -> bool:
		return self._phase is WorkspacePhase.ACTIVE

	def snapshot(self) -> WorkspaceLifecycleSnapshot:
		return WorkspaceLifecycleSnapshot(
			self._workspace_id,
			self._phase,
			self._generation,
			self._activations,
			self._failure_reason,
		)

	def start(self) -> bool:
		"""Allocate subscriptions and services for the first activation or a retry."""
		if self._phase is WorkspacePhase.STARTING:
			return False
		if self._phase not in {WorkspacePhase.CREATED, WorkspacePhase.FAILED}:
			raise WorkspaceTransitionError(
				f"Cannot start workspace {self._workspace_id!r} from {self._phase.value}"
			)
		self._failure_reason = None
		self._transition(WorkspacePhase.STARTING)
		return True

	def activate(self) -> bool:
		"""Present the workspace, or resume it from suspension."""
		if self._phase is WorkspacePhase.ACTIVE:
			return False
		if self._phase not in {WorkspacePhase.STARTING, WorkspacePhase.SUSPENDED}:
			raise WorkspaceTransitionError(
				f"Cannot activate workspace {self._workspace_id!r} from {self._phase.value}"
			)
		self._activations += 1
		self._transition(WorkspacePhase.ACTIVE)
		return True

	def resume(self) -> bool:
		"""Return a suspended workspace to interaction."""
		if self._phase is WorkspacePhase.ACTIVE:
			return False
		if self._phase is not WorkspacePhase.SUSPENDED:
			raise WorkspaceTransitionError(
				f"Cannot resume workspace {self._workspace_id!r} from {self._phase.value}"
			)
		return self.activate()

	def suspend(self) -> bool:
		"""Preserve state while the activity is no longer foreground."""
		if self._phase is WorkspacePhase.SUSPENDED:
			return False
		if self._phase in {
			WorkspacePhase.CREATED,
			WorkspacePhase.STARTING,
			WorkspacePhase.FAILED,
			WorkspacePhase.CLOSING,
			WorkspacePhase.CLOSED,
		}:
			# Never-shown, already-failed or already-retiring workspaces have no
			# foreground effects left to suppress.
			return False
		if self._phase is not WorkspacePhase.ACTIVE:
			raise WorkspaceTransitionError(
				f"Cannot suspend workspace {self._workspace_id!r} from {self._phase.value}"
			)
		self._transition(WorkspacePhase.SUSPENDED)
		return True

	def fail(self, reason: str) -> bool:
		"""Record an activation failure so the next attempt starts cleanly."""
		if not isinstance(reason, str) or not reason.strip():
			raise ValueError("A workspace failure reason must not be empty")
		if self._phase is WorkspacePhase.CLOSED:
			raise WorkspaceTransitionError(
				f"Cannot fail closed workspace {self._workspace_id!r}"
			)
		if self._phase is WorkspacePhase.CLOSING:
			return False
		if self._phase is WorkspacePhase.FAILED and self._failure_reason == reason:
			return False
		self._failure_reason = reason
		self._transition(WorkspacePhase.FAILED)
		return True

	def begin_close(self) -> bool:
		"""Retire the workspace; safe from every non-closed phase and idempotent."""
		if self._phase in {WorkspacePhase.CLOSING, WorkspacePhase.CLOSED}:
			return False
		self._transition(WorkspacePhase.CLOSING)
		return True

	def close(self) -> bool:
		"""Finish retirement after owned resources have been released."""
		if self._phase is WorkspacePhase.CLOSED:
			return False
		if self._phase is not WorkspacePhase.CLOSING:
			raise WorkspaceTransitionError(
				f"Cannot finish closing workspace {self._workspace_id!r} from {self._phase.value}"
			)
		self._transition(WorkspacePhase.CLOSED)
		return True

	def _transition(self, phase: WorkspacePhase) -> None:
		self._phase = WorkspacePhase(phase)
		self._generation += 1
		listener = self._on_phase_changed
		if listener is None:
			return
		try:
			listener(self.snapshot())
		except Exception:
			log.exception(
				"Workspace lifecycle listener failed for %s at %s",
				self._workspace_id,
				self._phase.value,
			)
