from __future__ import annotations

import threading
from collections.abc import Callable
from enum import Enum

import chess

from ..engine.exploration import EngineExplorationService
from ..engine.models import AnalysisResult, EngineOptions, ExplorationBudgets, ExplorationResult
from ..engine.service import EngineService
from ..policies.capabilities import GameContext, PolicyError
from .analysis_jobs import AnalysisJobManager, AnalysisJobTicket, analysis_result_matches_ticket


class AnalysisResultDisposition(str, Enum):
	ACCEPTED = "accepted"
	REJECTED = "rejected"
	CANCELLED = "cancelled"


class AnalysisOrchestrator:
	"""Coordinate one workspace's analysis requests around shared services.

	EngineService remains the scheduler and process owner; AnalysisJobManager remains the
	shared cross-workspace authority for result identity and cancellation.
	"""

	def __init__(
		self,
		job_manager: AnalysisJobManager,
		workspace_id: str,
		engine: EngineService,
		exploration: EngineExplorationService,
	):
		if not workspace_id:
			raise ValueError("Workspace identity must not be empty")
		self._job_manager = job_manager
		self._workspace_id = workspace_id
		self._engine = engine
		self._exploration = exploration
		self._lock = threading.RLock()
		self._ticket: AnalysisJobTicket | None = None
		self._search_id: str | None = None
		self._unsubscribe = job_manager.subscribe_invalidations(self._on_invalidated)

	@property
	def active_search_id(self) -> str | None:
		with self._lock:
			return self._search_id

	@property
	def active_ticket(self) -> AnalysisJobTicket | None:
		with self._lock:
			return self._ticket

	def start_branch_analysis(
		self,
		fen: str,
		position_id: str,
		options: EngineOptions | None,
		*,
		source_identity: str,
		authorization_context: GameContext,
		policy_revision: int,
		deliver: Callable[[AnalysisJobTicket, AnalysisResult], None],
	) -> AnalysisJobTicket:
		ticket = self._job_manager.begin(
			self._workspace_id,
			source_identity,
			position_id,
			authorization_context,
			policy_revision=policy_revision,
		)
		with self._lock:
			self._ticket = ticket
		pending_results: list[AnalysisResult] = []
		registered_search_id: list[str | None] = [None]

		def receive(result: AnalysisResult) -> None:
			with self._lock:
				if self._ticket != ticket:
					return
				if registered_search_id[0] is None:
					pending_results.append(result)
					return
				if result.search_id != registered_search_id[0]:
					return
			deliver(ticket, result)

		try:
			search_id = self._engine.start_analysis(fen, options, position_id=position_id, callback=receive)
		except (PolicyError, ValueError, RuntimeError):
			self._job_manager.cancel(ticket)
			raise
		with self._lock:
			current = self._ticket == ticket
			if current:
				self._search_id = search_id
				registered_search_id[0] = search_id
				ready_results = tuple(pending_results)
			else:
				ready_results = ()
		if not current:
			self._engine.stop_analysis(search_id)
		else:
			for result in ready_results:
				receive(result)
		return ticket

	def cancel(self) -> bool:
		with self._lock:
			ticket, search_id = self._ticket, self._search_id
			self._ticket = None
			self._search_id = None
		cancelled = self._job_manager.cancel(ticket) if ticket is not None else False
		if search_id is not None:
			self._engine.stop_analysis(search_id)
		return cancelled or search_id is not None

	def start_exploration(
		self,
		fen: str | chess.Board,
		position_id: str,
		options: EngineOptions,
		*,
		source_identity: str,
		authorization_context: GameContext,
		policy_revision: int,
		requested_plies: int,
		authorize: Callable[[], bool],
		is_current: Callable[[str], bool],
		callback: Callable[[ExplorationResult], None],
		rank_path: tuple[int, ...] | None = None,
		line_count: int | None = None,
		budgets: ExplorationBudgets | None = None,
	) -> str:
		if rank_path is not None and line_count is None:
			return self._exploration.explore_line(
				fen,
				position_id,
				rank_path,
				requested_plies,
				options,
				budgets=budgets,
				authorize=authorize,
				is_current=is_current,
				callback=callback,
				source_identity=source_identity,
				authorization_context=authorization_context,
				policy_revision=policy_revision,
			)
		if line_count is not None and rank_path is None:
			return self._exploration.explore_lines(
				fen,
				position_id,
				line_count,
				requested_plies,
				options,
				budgets=budgets,
				authorize=authorize,
				is_current=is_current,
				callback=callback,
				source_identity=source_identity,
				authorization_context=authorization_context,
				policy_revision=policy_revision,
			)
		raise ValueError("Choose one exploration request type")

	def exploration_job_is_current(
		self,
		job_id: str,
		*,
		source_identity: str,
		position_id: str,
		authorization_context: GameContext,
		policy_revision: int,
		current: bool,
	) -> bool:
		state = self._job_manager.status(job_id)
		if state is None:
			return False
		ticket = state.ticket
		return (
			current
			and not state.cancelled
			and self._job_manager.is_current(ticket)
			and state.completion.value != "pending"
			and ticket.workspace_id == self._workspace_id
			and ticket.source_identity == source_identity
			and ticket.source_position_id == position_id
			and ticket.authorization_context == authorization_context.value
			and ticket.policy_revision == policy_revision
		)

	def accepts_result(
		self,
		ticket: AnalysisJobTicket,
		result: AnalysisResult,
		*,
		expected_fen: str,
		expected_position_id: str,
		current_source_identity: str | None,
		authorization_context: GameContext,
		policy_revision: int | None,
		authorized: bool,
		source_current: bool,
	) -> AnalysisResultDisposition:
		with self._lock:
			if self._ticket != ticket or self._search_id != result.search_id:
				return AnalysisResultDisposition.REJECTED
		is_current = analysis_result_matches_ticket(
			self._job_manager,
			ticket,
			result_position_id=result.position_id,
			result_fen=result.fen,
			expected_fen=expected_fen,
			expected_position_id=expected_position_id,
			current_source_identity=current_source_identity,
			authorization_context=authorization_context,
			policy_revision=policy_revision,
		) and source_current
		accepted = self._job_manager.accept_result(
			ticket,
			authorized=authorized,
			source_current=is_current,
			successful=result.status.value == "complete",
			engine_cancelled=result.status.value == "cancelled",
		)
		if accepted:
			with self._lock:
				if self._ticket == ticket:
					self._ticket = None
					self._search_id = None
			return (
				AnalysisResultDisposition.CANCELLED
				if result.status.value == "cancelled"
				else AnalysisResultDisposition.ACCEPTED
			)
		return AnalysisResultDisposition.REJECTED

	def close(self) -> None:
		self.cancel()
		self._unsubscribe()

	def _on_invalidated(self, ticket: AnalysisJobTicket) -> None:
		with self._lock:
			if self._ticket != ticket:
				return
			search_id = self._search_id
			self._ticket = None
			self._search_id = None
		if search_id is not None:
			self._engine.stop_analysis(search_id)
