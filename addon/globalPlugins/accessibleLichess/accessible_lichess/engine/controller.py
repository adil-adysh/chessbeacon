import threading
import uuid
from collections.abc import Callable
from typing import Protocol

from ..application.analysis_jobs import (
	AnalysisCompletionState,
	AnalysisJobManager,
	AnalysisJobTicket,
	analysis_result_matches_ticket,
)
from ..policies.capabilities import Capability, GameContext, PolicyAction, PolicyError
from ..policies.service import PolicyRequest
from .models import AnalysisResult, AnalysisStatus, EngineOptions
from .service import EngineService


class PositionSource(Protocol):
	@property
	def fen(self) -> str: ...

	@property
	def position_id(self) -> str: ...

	@property
	def context(self) -> GameContext: ...

	def subscribe_position_changes(self, listener: Callable[[], None]) -> Callable[[], None]: ...

	def require_capability(self, capability: Capability) -> None: ...

	def engine_position_snapshot(self) -> tuple[str, str]: ...

	def engine_position_is_current(self, position_id: str) -> bool: ...


class EngineAnalysisController:
	"""Applies ChessBeacon fair-play policy before any local engine search."""

	def __init__(
		self,
		position_source: PositionSource,
		service: EngineService,
		*,
		job_manager: AnalysisJobManager | None = None,
		workspace_id: str | None = None,
		source_identity: str | Callable[[], str] | None = None,
	):
		self._position_source = position_source
		self._service = service
		self._workspace_id = workspace_id or f"workspace:{uuid.uuid4().hex}"
		self._source_identity_provider = (
		source_identity
		if callable(source_identity)
		else lambda: source_identity or self._derive_source_identity(position_source)
		)
		self._job_manager = job_manager or AnalysisJobManager()
		self._lock = threading.RLock()
		self._generation = 0
		self._active_search_id: str | None = None
		self._active_job_ticket: AnalysisJobTicket | None = None
		self._active_policy_revision: int | None = None
		self._active_analysis_target: tuple[str, str, str] | None = None
		self._policy_service = getattr(position_source, "policy_service", None)
		self._auto_options: EngineOptions | None = None
		self._auto_options_provider: Callable[[], EngineOptions] | None = None
		self._auto_callback: Callable[[AnalysisResult], None] | None = None
		self._auto_generation = 0
		self._unsubscribe_job = self._job_manager.subscribe_invalidations(self._on_job_invalidated)
		self._unsubscribe = position_source.subscribe_position_changes(self._on_position_change)
		policy_subscribe = getattr(self._policy_service, "subscribe_revision_changes", None)
		self._unsubscribe_policy = policy_subscribe(self._on_policy_change) if callable(policy_subscribe) else None

	@property
	def auto_analysis_enabled(self) -> bool:
		with self._lock:
			return self._auto_options is not None

	@property
	def active_job_ticket(self) -> AnalysisJobTicket | None:
		with self._lock:
			return self._active_job_ticket

	def enable_auto_analysis(
		self,
		options: EngineOptions | Callable[[], EngineOptions],
		*,
		callback: Callable[[AnalysisResult], None] | None = None,
		progressive: bool = False,
	) -> str:
		provider = options if callable(options) else None
		resolved_options = provider() if provider is not None else options
		if not isinstance(resolved_options, EngineOptions):
			raise TypeError("Automatic analysis settings must be an EngineOptions snapshot")
		with self._lock:
			self._auto_generation += 1
			self._auto_options = resolved_options
			self._auto_options_provider = provider
			self._auto_callback = callback
			auto_generation = self._auto_generation
		try:
			search_id = self.start_analysis(resolved_options, callback=callback, progressive=progressive)
		except Exception:
			with self._lock:
				if self._auto_generation == auto_generation:
					self._auto_options = None
					self._auto_options_provider = None
					self._auto_callback = None
					self._auto_generation += 1
			raise
		with self._lock:
			auto_is_current = self._auto_generation == auto_generation and self._auto_options is not None
		if not auto_is_current:
			self._service.stop_analysis(search_id)
		return search_id

	def start_analysis(
		self,
		options: EngineOptions,
		*,
		callback: Callable[[AnalysisResult], None] | None = None,
		progressive: bool = False,
	) -> str:
		self._position_source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		context = self._position_source.context
		if not self._policy_action_allowed(PolicyAction.ENGINE_ANALYSIS, context=context):
			self._position_source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		fen, position_id = self._position_source.engine_position_snapshot()
		policy_revision = self._engine_authorization_revision(context)
		ticket = self._job_manager.begin(
			self._workspace_id,
			self._source_identity_provider(),
			position_id,
			context,
			policy_revision=policy_revision,
		)
		with self._lock:
			self._generation += 1
			generation = self._generation
			if not self._job_manager.is_current(ticket):
				self._job_manager.cancel(ticket)
				return ticket.job_id
			self._active_search_id = None
			self._active_job_ticket = ticket
			self._active_analysis_target = (self._source_identity_provider(), position_id, fen)
		pending_results: list[AnalysisResult] = []

		def deliver(result: AnalysisResult) -> None:
			with self._lock:
				if generation != self._generation:
					return
				if self._active_search_id is None:
					pending_results.append(result)
					return
				if result.search_id != self._active_search_id:
					return
			if not analysis_result_matches_ticket(
				self._job_manager,
				ticket,
				result_position_id=result.position_id,
				result_fen=result.fen,
				expected_fen=fen,
				expected_position_id=position_id,
				current_source_identity=self._current_source_identity(),
				authorization_context=self._position_source.context,
				policy_revision=policy_revision,
			) or not self.is_result_current(result):
				self._job_manager.reject_stale_result(
					ticket,
					reason_code="result_identity_or_authorization_changed",
				)
				return
			if result.status is AnalysisStatus.PROVISIONAL:
				if callback is not None:
					callback(result)
				return
			if not self._job_manager.accept_result(
				ticket,
				authorized=self._policy_action_allowed(PolicyAction.ENGINE_RESULT_PRESENTATION),
				source_current=self._position_source.engine_position_is_current(position_id),
				successful=result.status is AnalysisStatus.COMPLETE,
				engine_cancelled=result.status is AnalysisStatus.CANCELLED,
			):
				return
			if callback is not None:
				callback(result)

		try:
			if progressive:
				search_id = self._service.start_analysis(
					fen, options, position_id=position_id, callback=deliver, progressive=True,
				)
			else:
				search_id = self._service.start_analysis(fen, options, position_id=position_id, callback=deliver)
		except (OSError, RuntimeError, ValueError, PolicyError):
			self._job_manager.cancel(ticket)
			with self._lock:
				if self._active_job_ticket == ticket:
					self._active_job_ticket = None
			raise
		position_is_current = self._position_source.engine_position_is_current(position_id)
		source_identity_is_current = self._source_identity_is_current(ticket)
		analysis_allowed = self._policy_action_allowed(PolicyAction.ENGINE_ANALYSIS, context=context)
		authorization_context_is_current = ticket.authorization_context == self._position_source.context.value
		policy_is_current = (
			self._policy_service is None
			or self._engine_authorization_revision(context) == policy_revision
		)
		with self._lock:
			search_is_current = (
				generation == self._generation
				and position_is_current
				and source_identity_is_current
				and analysis_allowed
				and authorization_context_is_current
				and policy_is_current
				and self._job_manager.is_current(ticket)
				and self._active_job_ticket == ticket
			)
			if search_is_current:
				self._active_search_id = search_id
				self._active_policy_revision = policy_revision
				ready_results = tuple(pending_results)
			else:
				ready_results = ()
		if not search_is_current:
			self._job_manager.cancel(ticket, reason_code="source_or_authorization_changed")
			self._service.stop_analysis(search_id)
			return search_id
		for result in ready_results:
			deliver(result)
		return search_id

	def stop_analysis(self) -> bool:
		with self._lock:
			search_id = self._active_search_id
			ticket = self._active_job_ticket
			self._active_search_id = None
			self._active_job_ticket = None
			self._active_policy_revision = None
			self._active_analysis_target = None
			self._generation += 1
			self._auto_options = None
			self._auto_options_provider = None
			self._auto_callback = None
			self._auto_generation += 1
		if ticket is not None:
			self._job_manager.cancel(ticket)
		return self._service.stop_analysis(search_id) if search_id is not None else False

	def is_result_current(self, result: AnalysisResult) -> bool:
		with self._lock:
			search_is_current = result.search_id == self._active_search_id
			ticket = self._active_job_ticket
			policy_revision = self._active_policy_revision
		if not search_is_current or ticket is None:
			return False
		if result.status is AnalysisStatus.PROVISIONAL:
			snapshot = self._job_manager.status(ticket.job_id)
			if snapshot is None or snapshot.completion is not AnalysisCompletionState.PENDING:
				return False
		policy_is_current = (
			self._policy_service is None
			or policy_revision is not None
			and self._engine_authorization_revision(self._position_source.context) == policy_revision
		)
		return (
			self._job_manager.is_current(ticket)
			and ticket.source_position_id == result.position_id
			and self._source_identity_is_current(ticket)
			and ticket.authorization_context == self._position_source.context.value
			and policy_is_current
			and self._policy_action_allowed(PolicyAction.ENGINE_RESULT_PRESENTATION)
			and self._position_source.engine_position_is_current(result.position_id)
			and self._capability_allowed()
		)

	def shutdown(self) -> None:
		self._unsubscribe()
		self._unsubscribe_job()
		if self._unsubscribe_policy is not None:
			self._unsubscribe_policy()
		with self._lock:
			self._generation += 1
			self._active_search_id = None
			ticket = self._active_job_ticket
			self._active_job_ticket = None
			self._active_policy_revision = None
			self._active_analysis_target = None
			self._auto_options = None
			self._auto_options_provider = None
			self._auto_callback = None
			self._auto_generation += 1
		if ticket is not None:
			self._job_manager.cancel(ticket)
		self._service.shutdown()

	def release(self) -> None:
		"""Detach this controller without shutting down a shared engine service."""
		self.stop_analysis()
		self._unsubscribe()
		self._unsubscribe_job()
		if self._unsubscribe_policy is not None:
			self._unsubscribe_policy()

	def close_workspace(self) -> None:
		"""Invalidate this workspace's result ticket and release its search resource."""
		self._job_manager.cancel_workspace(self._workspace_id)

	def _on_job_invalidated(self, ticket: AnalysisJobTicket) -> None:
		"""Invalidate local callbacks, then stop this job's engine resource."""
		with self._lock:
			if self._active_job_ticket != ticket:
				return
			search_id = self._active_search_id
			self._active_job_ticket = None
			self._active_policy_revision = None
			self._generation += 1
			self._auto_options = None
			self._auto_options_provider = None
			self._auto_callback = None
			self._auto_generation += 1
			self._active_search_id = None
		if search_id is not None:
			self._service.stop_analysis(search_id)

	def _on_position_change(self) -> None:
		try:
			fen, position_id = self._position_source.engine_position_snapshot()
			current_target = (self._source_identity_provider(), position_id, fen)
		except (OSError, RuntimeError, ValueError):
			current_target = None
		with self._lock:
			if current_target is not None and current_target == self._active_analysis_target:
				return
			self._generation += 1
			search_id = self._active_search_id
			ticket = self._active_job_ticket
			self._active_search_id = None
			self._active_job_ticket = None
			self._active_policy_revision = None
			self._active_analysis_target = None
			auto_options = self._auto_options
			auto_provider = self._auto_options_provider
			auto_callback = self._auto_callback
			auto_generation = self._auto_generation
		if ticket is not None:
			self._job_manager.cancel(ticket)
		if search_id is not None:
			self._service.stop_analysis(search_id)
		if auto_options is None:
			return
		if not self._capability_allowed():
			self._disable_auto_analysis(auto_generation)
			return
		if auto_provider is not None:
			try:
				refreshed = auto_provider()
			except (OSError, RuntimeError, ValueError):
				self._disable_auto_analysis(auto_generation)
				return
			if not isinstance(refreshed, EngineOptions):
				self._disable_auto_analysis(auto_generation)
				return
			auto_options = refreshed
			with self._lock:
				if self._auto_generation != auto_generation or self._auto_options is None:
					return
				self._auto_options = auto_options
		with self._lock:
			if self._auto_generation != auto_generation or self._auto_options is None:
				return
		try:
			new_search_id = self.start_analysis(auto_options, callback=auto_callback)
		except (OSError, RuntimeError, ValueError, PolicyError):
			self._disable_auto_analysis(auto_generation)
			return
		with self._lock:
			auto_is_current = self._auto_generation == auto_generation and self._auto_options is not None
		if not auto_is_current:
			self._service.stop_analysis(new_search_id)

	def _disable_auto_analysis(self, generation: int) -> None:
		with self._lock:
			if self._auto_generation != generation:
				return
			self._auto_options = None
			self._auto_options_provider = None
			self._auto_callback = None
			self._auto_generation += 1

	def _on_policy_change(self, _revision: int) -> None:
		"""Cancel work only when its engine authorization scope changed."""
		context = self._position_source.context
		with self._lock:
			ticket = self._active_job_ticket
			if ticket is not None and ticket.authorization_context == context.value:
				current_revision = self._engine_authorization_revision(context)
				if ticket.policy_revision == current_revision:
					return
			elif ticket is None and not self._engine_authorization_uses_account_activity(context):
				return
			self._generation += 1
			search_id = self._active_search_id
			self._active_search_id = None
			self._active_job_ticket = None
			self._active_policy_revision = None
			self._auto_options = None
			self._auto_options_provider = None
			self._auto_callback = None
			self._auto_generation += 1
		if ticket is not None:
			self._job_manager.cancel(ticket)
		if search_id is not None:
			self._service.stop_analysis(search_id)

	def _capability_allowed(self) -> bool:
		try:
			self._position_source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		except PolicyError:
			return False
		return True

	def _policy_action_allowed(
		self,
		action: PolicyAction,
		*,
		context: GameContext | None = None,
	) -> bool:
		if self._policy_service is None:
			return self._capability_allowed()
		context = self._position_source.context if context is None else context
		decision = self._policy_service.evaluate(
			PolicyRequest(
				action=action,
				context=context,
				source_capabilities=frozenset({Capability.ENGINE_RECOMMENDATIONS}),
			)
		)
		is_current = getattr(self._policy_service, "is_engine_decision_current", None)
		if callable(is_current):
			current = is_current(decision, context)
		else:
			current = self._policy_service.is_current(decision)
		return decision.allowed and current

	def _engine_authorization_revision(self, context: GameContext | None = None) -> int | None:
		if self._policy_service is None:
			return None
		context = self._position_source.context if context is None else context
		revision_for_context = getattr(self._policy_service, "engine_authorization_revision", None)
		if callable(revision_for_context):
			return revision_for_context(context)
		return getattr(self._policy_service, "revision", None)

	def _engine_authorization_uses_account_activity(self, context: GameContext) -> bool:
		if self._policy_service is None:
			return False
		depends_on_account = getattr(
			self._policy_service,
			"engine_authorization_uses_account_activity",
			None,
		)
		if callable(depends_on_account):
			return depends_on_account(context)
		return True

	def _source_identity_is_current(self, ticket: AnalysisJobTicket) -> bool:
		return self._current_source_identity() == ticket.source_identity

	def _current_source_identity(self) -> str | None:
		try:
			return self._source_identity_provider()
		except (AttributeError, RuntimeError, ValueError):
			return None

	@staticmethod
	def _derive_source_identity(position_source: PositionSource) -> str:
		identity = getattr(position_source, "source_identity", None)
		source_id = getattr(identity, "source_id", identity)
		if isinstance(source_id, str) and source_id.strip():
			return source_id
		return f"{type(position_source).__module__}.{type(position_source).__qualname__}:{id(position_source)}"
