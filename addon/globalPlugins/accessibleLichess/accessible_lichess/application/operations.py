from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from enum import Enum


class OperationKind(str, Enum):
	GAME_IMPORT = "game_import"
	GAME_OPEN = "game_open"
	PUBLIC_MATCHMAKING = "public_matchmaking"
	CHALLENGE_MUTATION = "challenge_mutation"
	MOVE_SUBMISSION = "move_submission"
	ONLINE_GAME_ACTION = "online_game_action"
	FINAL_GAME_SYNC = "final_game_sync"
	COMPLETED_GAME_EXPORT = "completed_game_export"
	PGN_LOAD = "pgn_load"
	PGN_SAVE = "pgn_save"
	BROADCAST_DISCOVERY = "broadcast_discovery"
	BROADCAST_EVENT_DETAILS = "broadcast_event_details"
	BROADCAST_ROUND_DETAILS = "broadcast_round_details"
	BROADCAST_ROUND_PGN = "broadcast_round_pgn"
	BROADCAST_RESYNC = "broadcast_resync"


class OperationState(str, Enum):
	PENDING = "pending"
	RUNNING = "running"
	COMPLETED = "completed"
	FAILED = "failed"
	CANCELLED = "cancelled"
	SUPERSEDED = "superseded"


TERMINAL_OPERATION_STATES = frozenset({
	OperationState.COMPLETED,
	OperationState.FAILED,
	OperationState.CANCELLED,
	OperationState.SUPERSEDED,
})


@dataclass(frozen=True)
class OperationTicket:
	operation: OperationKind
	request_id: int
	workspace_id: str
	source_generation: int
	identity: str


@dataclass(frozen=True)
class OperationSnapshot:
	ticket: OperationTicket
	state: OperationState


@dataclass(frozen=True)
class _OperationRecord:
	ticket: OperationTicket
	state: OperationState


class OperationCoordinator:
	"""Validate asynchronous results against workspace, source generation and request identity."""

	def __init__(self, workspace_id: str, *, history_limit: int = 256):
		if not isinstance(workspace_id, str) or not workspace_id.strip():
			raise ValueError("workspace_id must not be empty")
		if history_limit < 1:
			raise ValueError("history_limit must be positive")
		self.workspace_id = workspace_id
		self._lock = threading.RLock()
		self._generation = 0
		self._request_ids: dict[OperationKind, int] = {}
		self._active: dict[OperationKind, OperationTicket] = {}
		self._records: dict[tuple[OperationKind, int], _OperationRecord] = {}
		self._order: deque[tuple[OperationKind, int]] = deque()
		self._history_limit = history_limit
		self._closed = False

	@property
	def source_generation(self) -> int:
		with self._lock:
			return self._generation

	def advance_generation(self) -> int:
		"""Invalidate every in-flight operation bound to the previous source generation."""
		with self._lock:
			self._generation += 1
			for ticket in tuple(self._active.values()):
				self._supersede_locked(ticket)
			self._active.clear()
			return self._generation

	def begin(self, operation: OperationKind, *, identity: str) -> OperationTicket:
		operation = OperationKind(operation)
		if not isinstance(identity, str) or not identity.strip():
			raise ValueError("identity must not be empty")
		with self._lock:
			if self._closed:
				raise RuntimeError("Operation coordinator is closed")
			previous = self._active.get(operation)
			if previous is not None:
				self._set_state_locked(previous, OperationState.SUPERSEDED)
			request_id = self._request_ids.get(operation, 0) + 1
			self._request_ids[operation] = request_id
			ticket = OperationTicket(operation, request_id, self.workspace_id, self._generation, identity)
			self._active[operation] = ticket
			self._remember_locked(ticket, OperationState.PENDING)
			return ticket

	def start(self, ticket: OperationTicket) -> bool:
		with self._lock:
			if not self._is_current_locked(ticket):
				self._supersede_locked(ticket)
				return False
			self._set_state_locked(ticket, OperationState.RUNNING)
			return True

	def is_valid(self, ticket: OperationTicket) -> bool:
		"""True only while this exact request may still publish its result."""
		if not isinstance(ticket, OperationTicket):
			return False
		with self._lock:
			if self._is_current_locked(ticket):
				return True
			self._supersede_locked(ticket)
			return False

	def complete(self, ticket: OperationTicket) -> bool:
		if not isinstance(ticket, OperationTicket):
			return False
		with self._lock:
			if not self._is_current_locked(ticket):
				self._supersede_locked(ticket)
				return False
			self._set_state_locked(ticket, OperationState.COMPLETED)
			self._active.pop(ticket.operation, None)
			return True

	def fail(self, ticket: OperationTicket) -> None:
		if not isinstance(ticket, OperationTicket):
			return
		with self._lock:
			if self._is_current_locked(ticket):
				self._set_state_locked(ticket, OperationState.FAILED)
				self._active.pop(ticket.operation, None)

	def cancel(self, operation: OperationKind) -> None:
		with self._lock:
			ticket = self._active.get(OperationKind(operation))
			if ticket is None:
				return
			self._set_state_locked(ticket, OperationState.CANCELLED)
			self._active.pop(ticket.operation, None)

	def is_active(self, operation: OperationKind) -> bool:
		"""Whether an operation of this kind is currently pending or running."""
		with self._lock:
			return OperationKind(operation) in self._active

	def cancel_all(self) -> None:
		with self._lock:
			for ticket in tuple(self._active.values()):
				self._set_state_locked(ticket, OperationState.CANCELLED)
			self._active.clear()

	def close(self) -> None:
		with self._lock:
			if self._closed:
				return
			for ticket in tuple(self._active.values()):
				self._set_state_locked(ticket, OperationState.CANCELLED)
			self._active.clear()
			self._closed = True

	def status(self, ticket: OperationTicket) -> OperationSnapshot | None:
		if not isinstance(ticket, OperationTicket):
			return None
		with self._lock:
			record = self._records.get(self._key(ticket))
			if record is None or record.ticket != ticket:
				return None
			return OperationSnapshot(record.ticket, record.state)

	@staticmethod
	def _key(ticket: OperationTicket) -> tuple[OperationKind, int]:
		return (ticket.operation, ticket.request_id)

	def _is_current_locked(self, ticket: OperationTicket) -> bool:
		if not isinstance(ticket, OperationTicket):
			return False
		active = self._active.get(ticket.operation)
		return (
			active == ticket
			and ticket.workspace_id == self.workspace_id
			and ticket.source_generation == self._generation
			and not self._closed
		)

	def _supersede_locked(self, ticket: OperationTicket) -> None:
		record = self._records.get(self._key(ticket))
		if record is None or record.ticket != ticket:
			return
		if record.state in TERMINAL_OPERATION_STATES:
			return
		self._set_state_locked(ticket, OperationState.SUPERSEDED)
		if self._active.get(ticket.operation) == ticket:
			self._active.pop(ticket.operation, None)

	def _set_state_locked(self, ticket: OperationTicket, state: OperationState) -> None:
		key = self._key(ticket)
		record = self._records.get(key)
		if record is None or record.ticket != ticket:
			return
		self._records[key] = _OperationRecord(ticket, state)

	def _remember_locked(self, ticket: OperationTicket, state: OperationState) -> None:
		key = self._key(ticket)
		self._records[key] = _OperationRecord(ticket, state)
		self._order.append(key)
		while len(self._order) > self._history_limit:
			oldest = self._order.popleft()
			record = self._records.get(oldest)
			if record is not None and record.state in TERMINAL_OPERATION_STATES:
				self._records.pop(oldest, None)
			else:
				self._order.append(oldest)
				break
