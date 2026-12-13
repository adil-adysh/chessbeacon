from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from enum import Enum
from typing import TYPE_CHECKING

import chess

from ..engine.exploration import EngineExplorationService
from ..engine.models import (
	AnalysisRequest,
	AnalysisRequestOrigin,
	AnalysisRequestType,
	AnalysisResult,
	AnalysisTarget,
	EngineOptions,
	ExplorationBudgets,
	ExplorationResult,
)
from ..engine.service import EngineService
from ..policies.capabilities import GameContext, PolicyError
from .analysis_jobs import (
	AnalysisCancellationReason,
	AnalysisCompletionState,
	AnalysisJobManager,
	AnalysisJobTicket,
	analysis_result_matches_ticket,
)

if TYPE_CHECKING:
	from ..engine.controller import EngineAnalysisController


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
		position_controller: EngineAnalysisController | None = None,
	):
		if not workspace_id:
			raise ValueError("Workspace identity must not be empty")
		self._job_manager = job_manager
		self._workspace_id = workspace_id
		self._engine = engine
		self._exploration = exploration
		self._position_controller = position_controller
		self._lock = threading.RLock()
		self._ticket: AnalysisJobTicket | None = None
		self._search_id: str | None = None
		self._options: EngineOptions | None = None
		self._deliver: Callable[[AnalysisJobTicket, AnalysisResult], None] | None = None
		self._request: AnalysisRequest | None = None
		self._position_request: AnalysisRequest | None = None
		self._position_ticket: AnalysisJobTicket | None = None
		self._completed_branch_results: dict[AnalysisTarget, tuple[AnalysisResult, EngineOptions]] = {}
		self._pending_engine_action: str | None = None
		self._widened_candidate_rank: int | None = None
		self._branch_analysis_auto_enabled = False
		self._unsubscribe = job_manager.subscribe_invalidations(self._on_invalidated)

	@property
	def active_search_id(self) -> str | None:
		with self._lock:
			return self._search_id

	@property
	def active_ticket(self) -> AnalysisJobTicket | None:
		with self._lock:
			return self._ticket

	@property
	def active_request(self) -> AnalysisRequest | None:
		with self._lock:
			return self._request

	@property
	def active_position_request(self) -> AnalysisRequest | None:
		with self._lock:
			return self._position_request

	@property
	def pending_engine_action(self) -> str | None:
		"""The explicit engine query awaiting the next source-position result."""
		with self._lock:
			return self._pending_engine_action

	def set_pending_engine_action(self, action: str | None) -> None:
		if action is not None and (not isinstance(action, str) or not action):
			raise ValueError("Pending engine actions must be nonempty text or None")
		with self._lock:
			self._pending_engine_action = action

	@property
	def widened_candidate_rank(self) -> int | None:
		"""The one-off candidate rank being searched for the current position."""
		with self._lock:
			return self._widened_candidate_rank

	def set_widened_candidate_rank(self, rank: int | None) -> None:
		if rank is not None and (isinstance(rank, bool) or not isinstance(rank, int) or rank < 1):
			raise ValueError("Widened candidate rank must be a positive integer or None")
		with self._lock:
			self._widened_candidate_rank = rank

	@property
	def branch_analysis_auto_enabled(self) -> bool:
		with self._lock:
			return self._branch_analysis_auto_enabled

	def set_branch_analysis_auto_enabled(self, enabled: bool) -> None:
		if not isinstance(enabled, bool):
			raise TypeError("Branch automatic analysis state must be boolean")
		with self._lock:
			self._branch_analysis_auto_enabled = enabled

	def request_position_analysis(
		self,
		options: EngineOptions,
		*,
		callback: Callable[[AnalysisResult], None] | None = None,
		progressive: bool = False,
		request_type: AnalysisRequestType = AnalysisRequestType.EVALUATION,
		request_origin: AnalysisRequestOrigin = AnalysisRequestOrigin.USER_QUERY,
		requested_rank: int | None = None,
	) -> tuple[str, bool]:
		"""Resolve an ordinary query through the workspace's authoritative position controller."""
		if self._position_controller is None:
			raise RuntimeError("No displayed-position controller is configured")
		search_id, started = self._position_controller.request_analysis(
			options,
			callback=callback,
			progressive=progressive,
			request_type=request_type,
			request_origin=request_origin,
			requested_rank=requested_rank,
		)
		with self._lock:
			self._position_request = self._position_controller.active_analysis_request
			self._position_ticket = self._position_controller.active_job_ticket
		return search_id, started

	def accepts_position_result(self, result: AnalysisResult) -> bool:
		"""Validate a source-position result before either workspace dialog presents it."""
		controller = self._position_controller
		if controller is None:
			return False
		request = controller.active_analysis_request
		if request is None or request.target.workspace_id != self._workspace_id:
			return False
		if (
			request.target.position_id != result.position_id
			or request.target.fen != result.fen
		):
			return False
		return controller.is_result_current(result)

	def prefetch_completed_result(
		self,
		result: AnalysisResult,
		options: EngineOptions,
		*,
		request_current: Callable[[], bool],
		history_positions: tuple[tuple[chess.Board, str], ...] = (),
	) -> str | None:
		"""Delegate silent cache warming after the owner validates a completed result."""
		return self._engine.prefetch_completed_analysis(
			result,
			options,
			request_current=request_current,
			history_positions=history_positions,
		)

	def is_branch_result_current(
		self,
		result: AnalysisResult,
		*,
		source_identity: str,
		position_id: str,
		fen: str,
		authorization_context: GameContext,
		policy_revision: int,
		options: EngineOptions,
	) -> bool:
		"""Check a completed branch result against its accepted target and current search options."""
		target = AnalysisTarget(
			workspace_id=self._workspace_id,
			source_identity=source_identity,
			position_id=position_id,
			fen=fen,
			authorization_context=authorization_context.value,
			policy_revision=policy_revision,
			# Branch node identity is stable across cursor revisions; navigation away
			# and back must retain that node's compatible completed evaluation.
			workspace_revision=None,
		)
		with self._lock:
			accepted = self._completed_branch_results.get(target)
		return (
			accepted is not None
			and accepted[0] == result
			and result.status.value == "complete"
			and self._options_satisfy(accepted[1], options)
		)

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
		request_type: AnalysisRequestType = AnalysisRequestType.EVALUATION,
		request_origin: AnalysisRequestOrigin = AnalysisRequestOrigin.USER_QUERY,
		requested_rank: int | None = None,
		workspace_revision: int | None = None,
	) -> AnalysisJobTicket:
		request = AnalysisRequest(
			target=AnalysisTarget(
				workspace_id=self._workspace_id,
				source_identity=source_identity,
				position_id=position_id,
				fen=fen,
				authorization_context=authorization_context.value,
				policy_revision=policy_revision,
				workspace_revision=workspace_revision,
			),
			request_type=request_type,
			origin=request_origin,
			options=options or EngineOptions(),
			requested_rank=requested_rank,
		)
		with self._lock:
			self._position_ticket = None
			self._position_request = None
			active_ticket = self._ticket
			active_search_id = self._search_id
			active_options = self._options
		state = self._job_manager.status(active_ticket.job_id) if active_ticket is not None else None
		if (
			active_ticket is not None
			and active_search_id is not None
			and state is not None
			and state.completion is AnalysisCompletionState.PENDING
			and not state.cancelled
			and active_ticket.workspace_id == self._workspace_id
			and active_ticket.source_identity == source_identity
			and active_ticket.source_position_id == position_id
			and active_ticket.authorization_context == authorization_context.value
			and active_ticket.policy_revision == policy_revision
			and self._request is not None
			and self._request.target == request.target
			and self._options_satisfy(active_options, options)
			and self._job_manager.is_current(active_ticket)
		):
			with self._lock:
				if self._ticket == active_ticket and self._search_id == active_search_id:
					# A later query replaces the pending presentation, not compatible UCI work.
					self._deliver = deliver
					self._request = request
					return active_ticket
		ticket = self._job_manager.begin(
			self._workspace_id,
			source_identity,
			position_id,
			authorization_context,
			policy_revision=policy_revision,
		)
		with self._lock:
			self._ticket = ticket
			self._options = options
			self._deliver = deliver
			self._request = request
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
				current_deliver = self._deliver
			if current_deliver is not None:
				current_deliver(ticket, result)

		try:
			search_id = self._engine.start_analysis(
				fen, options, position_id=position_id, callback=receive, use_cache=True,
				progressive=True,
			)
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

	def cancel(
		self,
		reason: AnalysisCancellationReason = AnalysisCancellationReason.USER_STOPPED,
	) -> bool:
		with self._lock:
			ticket, search_id = self._ticket, self._search_id
			self._ticket = None
			self._search_id = None
			self._options = None
			self._deliver = None
			self._request = None
		cancelled = self._job_manager.cancel(ticket, reason=reason) if ticket is not None else False
		if search_id is not None:
			self._engine.stop_analysis(search_id)
		return cancelled or search_id is not None

	def configuration_changed(self, options: EngineOptions) -> bool:
		with self._lock:
			request = self._request
			if request is None or self._options_satisfy(request.options, options):
				return False
		return self.cancel(AnalysisCancellationReason.ENGINE_CONFIGURATION_CHANGED)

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
			provisional=result.status.value == "provisional",
		)
		if accepted:
			if result.status.value == "provisional":
				return AnalysisResultDisposition.ACCEPTED
			with self._lock:
				if self._ticket == ticket:
					if result.status.value == "complete" and self._request is not None:
						cache_target = replace(self._request.target, workspace_revision=None)
						self._completed_branch_results[cache_target] = (result, self._request.options)
						if len(self._completed_branch_results) > 128:
							self._completed_branch_results.pop(next(iter(self._completed_branch_results)))
					self._ticket = None
					self._search_id = None
					self._options = None
					self._deliver = None
					self._request = None
			return (
				AnalysisResultDisposition.CANCELLED
				if result.status.value == "cancelled"
				else AnalysisResultDisposition.ACCEPTED
			)
		return AnalysisResultDisposition.REJECTED

	def close(self) -> None:
		self.cancel(AnalysisCancellationReason.WORKSPACE_CLOSED)
		self.set_pending_engine_action(None)
		self.set_widened_candidate_rank(None)
		self.set_branch_analysis_auto_enabled(False)
		self._unsubscribe()

	def _on_invalidated(self, ticket: AnalysisJobTicket) -> None:
		with self._lock:
			if self._position_ticket == ticket:
				self._position_ticket = None
				self._position_request = None
			if self._ticket != ticket:
				return
			search_id = self._search_id
			self._ticket = None
			self._search_id = None
			self._options = None
			self._deliver = None
			self._request = None
		if search_id is not None:
			self._engine.stop_analysis(search_id)

	@staticmethod
	def _options_satisfy(active: EngineOptions | None, requested: EngineOptions | None) -> bool:
		if active is None or requested is None:
			return active is requested
		return active.multipv >= requested.multipv and replace(
			active,
			multipv=requested.multipv,
			verbosity=requested.verbosity,
			prefetch=requested.prefetch,
		) == requested
