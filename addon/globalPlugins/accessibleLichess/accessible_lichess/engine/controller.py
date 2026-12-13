import threading
import uuid
from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

import chess

from ..application.analysis_jobs import (
	AnalysisCancellationReason,
	AnalysisCompletionState,
	AnalysisJobManager,
	AnalysisJobTicket,
	analysis_result_matches_ticket,
)
from ..policies.capabilities import Capability, GameContext, PolicyAction, PolicyError
from ..policies.service import PolicyRequest
from .models import (
	AnalysisCompleteness,
	AnalysisRequest,
	AnalysisRequestOrigin,
	AnalysisRequestType,
	AnalysisResult,
	AnalysisStatus,
	AnalysisTarget,
	EngineOptions,
)
from .service import EngineService


class PositionSource(Protocol):
	@property
	def fen(self) -> str: ...

	@property
	def position_id(self) -> str: ...

	@property
	def context(self) -> GameContext: ...

	@property
	def workspace_revision(self) -> int | None: ...

	def subscribe_position_changes(self, listener: Callable[[], None]) -> Callable[[], None]: ...

	def require_capability(self, capability: Capability) -> None: ...

	def engine_position_snapshot(self) -> tuple[str, str]: ...

	def engine_position_is_current(self, position_id: str) -> bool: ...


class DisplayedPositionAnalysisSource:
	"""Expose a temporary displayed preview as an engine target without mutating its source."""

	def __init__(self, source: PositionSource):
		self._source = source
		self._lock = threading.RLock()
		self._override: tuple[str, str] | None = None
		self._listeners: list[Callable[[], None]] = []
		self._unsubscribe_source = source.subscribe_position_changes(self._on_source_changed)

	@property
	def context(self) -> GameContext:
		return self._source.context

	@property
	def policy_service(self):
		return getattr(self._source, "policy_service", None)

	@property
	def fen(self) -> str:
		return self.engine_position_snapshot()[0]

	@property
	def position_id(self) -> str:
		return self.engine_position_snapshot()[1]

	@property
	def workspace_revision(self) -> int | None:
		with self._lock:
			if self._override is not None:
				return None
		return getattr(self._source, "workspace_revision", None)

	def require_capability(self, capability: Capability) -> None:
		self._source.require_capability(capability)

	def subscribe_position_changes(self, listener: Callable[[], None]) -> Callable[[], None]:
		with self._lock:
			if listener not in self._listeners:
				self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def engine_position_snapshot(self) -> tuple[str, str]:
		self._source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		with self._lock:
			override = self._override
		return override if override is not None else self._source.engine_position_snapshot()

	def analysis_prefetch_positions(self) -> tuple[tuple[chess.Board, str], ...]:
		with self._lock:
			if self._override is not None:
				return ()
		provider = getattr(self._source, "analysis_prefetch_positions", None)
		return tuple(provider()) if callable(provider) else ()

	def engine_position_is_current(self, position_id: str) -> bool:
		try:
			self._source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		except PolicyError:
			return False
		with self._lock:
			override = self._override
		if override is not None:
			return position_id == override[1]
		return self._source.engine_position_is_current(position_id)

	def show_displayed_position(self, fen: str, position_id: str) -> bool:
		if not fen.strip() or not position_id.strip():
			raise ValueError("Displayed engine position requires a FEN and position identity")
		with self._lock:
			if self._override == (fen, position_id):
				return False
			self._override = (fen, position_id)
		listeners = tuple(self._listeners)
		for listener in listeners:
			listener()
		return True

	def restore_source_position(self) -> bool:
		with self._lock:
			if self._override is None:
				return False
			self._override = None
		listeners = tuple(self._listeners)
		for listener in listeners:
			listener()
		return True

	def close(self) -> None:
		self._unsubscribe_source()
		with self._lock:
			self._listeners.clear()
			self._override = None

	def _on_source_changed(self) -> None:
		with self._lock:
			if self._override is not None:
				return
			listeners = tuple(self._listeners)
		for listener in listeners:
			listener()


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
		self._active_analysis_options: EngineOptions | None = None
		self._active_analysis_request: AnalysisRequest | None = None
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

	@property
	def active_analysis_request(self) -> AnalysisRequest | None:
		with self._lock:
			return self._active_analysis_request

	def request_analysis(
		self,
		options: EngineOptions,
		*,
		callback: Callable[[AnalysisResult], None] | None = None,
		progressive: bool = False,
		request_type: AnalysisRequestType = AnalysisRequestType.EVALUATION,
		request_origin: AnalysisRequestOrigin = AnalysisRequestOrigin.USER_QUERY,
		requested_rank: int | None = None,
	) -> tuple[str, bool]:
		"""Reuse compatible active work, otherwise start one authorized calculation.

		The returned boolean reports whether a new search was started. A reused
		search retains its existing result callback, so callers should route all
		requests through the same workspace result handler.
		"""
		self._position_source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		fen, position_id = self._position_source.engine_position_snapshot()
		context = self._position_source.context
		request = AnalysisRequest(
			target=AnalysisTarget(
				workspace_id=self._workspace_id,
				source_identity=self._source_identity_provider(),
				position_id=position_id,
				fen=fen,
				authorization_context=context.value,
				policy_revision=self._engine_authorization_revision(context),
				workspace_revision=self._workspace_revision(),
			),
			request_type=request_type,
			origin=request_origin,
			options=options,
			requested_rank=requested_rank,
		)
		with self._lock:
			ticket = self._active_job_ticket
			search_id = self._active_search_id
			active_target = self._active_analysis_target
			active_options = self._active_analysis_options
			active_request = self._active_analysis_request
		state = self._job_manager.status(ticket.job_id) if ticket is not None else None
		if (
			search_id is not None
			and ticket is not None
			and state is not None
			and state.completion is AnalysisCompletionState.PENDING
			and not state.cancelled
			and active_target == (self._source_identity_provider(), position_id, fen)
			and active_request is not None
			and active_request.target == request.target
			and active_options is not None
			and self._options_satisfy(active_options, options)
			and self._job_manager.is_current(ticket)
			and self._policy_action_allowed(PolicyAction.ENGINE_ANALYSIS)
			and self._position_source.engine_position_is_current(position_id)
		):
			with self._lock:
				if self._active_search_id == search_id and self._active_job_ticket == ticket:
					self._active_analysis_request = request
			return search_id, False
		return self.start_analysis(
			options, callback=callback, progressive=progressive, request=request,
		), True

	@staticmethod
	def _options_satisfy(active: EngineOptions, requested: EngineOptions) -> bool:
		"""Check search compatibility; a wider MultiPV can satisfy a narrower request."""
		return active.multipv >= requested.multipv and replace(
			active,
			multipv=requested.multipv,
			verbosity=requested.verbosity,
			prefetch=requested.prefetch,
		) == requested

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
			search_id = self.start_analysis(
				resolved_options,
				callback=callback,
				progressive=progressive,
				request_type=AnalysisRequestType.AUTOMATIC_ANALYSIS,
				request_origin=AnalysisRequestOrigin.AUTOMATIC,
			)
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
		request: AnalysisRequest | None = None,
		request_type: AnalysisRequestType = AnalysisRequestType.EVALUATION,
		request_origin: AnalysisRequestOrigin = AnalysisRequestOrigin.USER_QUERY,
	) -> str:
		self._position_source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		context = self._position_source.context
		if not self._policy_action_allowed(PolicyAction.ENGINE_ANALYSIS, context=context):
			self._position_source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		fen, position_id = self._position_source.engine_position_snapshot()
		policy_revision = self._engine_authorization_revision(context)
		target = AnalysisTarget(
			workspace_id=self._workspace_id,
			source_identity=self._source_identity_provider(),
			position_id=position_id,
			fen=fen,
			authorization_context=context.value,
			policy_revision=policy_revision,
			workspace_revision=self._workspace_revision(),
		)
		if request is None or request.target != target:
			request = AnalysisRequest(
				target=target,
				request_type=request.request_type if request is not None else request_type,
				origin=request.origin if request is not None else request_origin,
				options=options,
				requested_rank=request.requested_rank if request is not None else None,
				completeness=request.completeness if request is not None else AnalysisCompleteness.COMPLETE,
			)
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
			self._active_analysis_options = options
			self._active_analysis_request = request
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
			if result.status is AnalysisStatus.COMPLETE:
				self._prefetch_completed_result(
					result,
					options,
					ticket=ticket,
					generation=generation,
					position_id=position_id,
					policy_revision=policy_revision,
				)

		try:
			if progressive:
				search_id = self._service.start_analysis(
					fen, options, position_id=position_id, callback=deliver,
					use_cache=True, progressive=True,
				)
			else:
				search_id = self._service.start_analysis(
					fen, options, position_id=position_id, callback=deliver, use_cache=True,
				)
		except (OSError, RuntimeError, ValueError, PolicyError):
			self._job_manager.cancel(ticket, reason=AnalysisCancellationReason.ENGINE_FAILED)
			with self._lock:
				if self._active_job_ticket == ticket:
					self._active_job_ticket = None
					self._active_search_id = None
					self._active_policy_revision = None
					self._active_analysis_target = None
					self._active_analysis_options = None
					self._active_analysis_request = None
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
			reason = (
				AnalysisCancellationReason.AUTHORIZATION_REVOKED
				if not analysis_allowed or not authorization_context_is_current or not policy_is_current
				else AnalysisCancellationReason.SOURCE_REPLACED
				if not source_identity_is_current
				else AnalysisCancellationReason.POSITION_CHANGED
			)
			self._job_manager.cancel(ticket, reason=reason)
			self._service.stop_analysis(search_id)
			return search_id
		for result in ready_results:
			deliver(result)
		return search_id

	def _prefetch_completed_result(
		self,
		result: AnalysisResult,
		options: EngineOptions,
		*,
		ticket: AnalysisJobTicket,
		generation: int,
		position_id: str,
		policy_revision: int,
	) -> None:
		if not options.prefetch:
			return
		provider = getattr(self._position_source, "analysis_prefetch_positions", None)
		try:
			history_positions = tuple(provider()) if callable(provider) else ()
		except (OSError, RuntimeError, ValueError, PolicyError):
			history_positions = ()

		def request_current() -> bool:
			with self._lock:
				generation_is_current = (
					generation == self._generation and self._active_job_ticket == ticket
				)
			if not generation_is_current:
				return False
			try:
				self._position_source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
				context = self._position_source.context
				return (
					self._position_source.engine_position_is_current(position_id)
					and self._source_identity_is_current(ticket)
					and ticket.authorization_context == context.value
					and self._engine_authorization_revision(context) == policy_revision
					and self._policy_action_allowed(PolicyAction.ENGINE_ANALYSIS, context=context)
				)
			except (OSError, RuntimeError, ValueError, PolicyError):
				return False

		try:
			self._service.prefetch_completed_analysis(
				result,
				options,
				request_current=request_current,
				history_positions=history_positions,
			)
		except (OSError, RuntimeError, ValueError, PolicyError):
			# Prefetch is optional background work and cannot fail the completed answer.
			return

	def stop_analysis(
		self,
		reason: AnalysisCancellationReason = AnalysisCancellationReason.USER_STOPPED,
	) -> bool:
		with self._lock:
			search_id = self._active_search_id
			ticket = self._active_job_ticket
			self._active_search_id = None
			self._active_job_ticket = None
			self._active_policy_revision = None
			self._active_analysis_target = None
			self._active_analysis_options = None
			self._active_analysis_request = None
			self._generation += 1
			self._auto_options = None
			self._auto_options_provider = None
			self._auto_callback = None
			self._auto_generation += 1
		if ticket is not None:
			self._job_manager.cancel(ticket, reason=reason)
		return self._service.stop_analysis(search_id) if search_id is not None else False

	def configuration_changed(self, options: EngineOptions) -> bool:
		"""Invalidate incompatible results and restart automatic work with fresh options."""
		if not isinstance(options, EngineOptions):
			raise TypeError("Engine configuration must be an EngineOptions snapshot")
		with self._lock:
			active_options = self._active_analysis_options
			if active_options is None or self._options_satisfy(active_options, options):
				return False
			ticket = self._active_job_ticket
			search_id = self._active_search_id
			auto_enabled = self._auto_options is not None
			auto_provider = self._auto_options_provider
			auto_callback = self._auto_callback
			auto_generation = self._auto_generation
			self._generation += 1
			self._active_job_ticket = None
			self._active_search_id = None
			self._active_policy_revision = None
			self._active_analysis_target = None
			self._active_analysis_options = None
			self._active_analysis_request = None
		if ticket is not None:
			self._job_manager.cancel(
				ticket, reason=AnalysisCancellationReason.ENGINE_CONFIGURATION_CHANGED,
			)
		if search_id is not None:
			self._service.stop_analysis(search_id)
		if not auto_enabled:
			return True
		if auto_provider is not None:
			try:
				options = auto_provider()
			except (OSError, RuntimeError, ValueError):
				self._disable_auto_analysis(auto_generation)
				return True
			if not isinstance(options, EngineOptions):
				self._disable_auto_analysis(auto_generation)
				return True
		with self._lock:
			if self._auto_generation != auto_generation or self._auto_options is None:
				return True
			self._auto_options = options
		try:
			self.start_analysis(
				options,
				callback=auto_callback,
				request_type=AnalysisRequestType.AUTOMATIC_ANALYSIS,
				request_origin=AnalysisRequestOrigin.AUTOMATIC,
			)
		except (OSError, RuntimeError, ValueError, PolicyError):
			self._disable_auto_analysis(auto_generation)
		return True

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
			self._active_analysis_options = None
			self._active_analysis_request = None
			self._auto_options = None
			self._auto_options_provider = None
			self._auto_callback = None
			self._auto_generation += 1
		if ticket is not None:
			self._job_manager.cancel(ticket, reason=AnalysisCancellationReason.WORKSPACE_CLOSED)
		self._service.shutdown()

	def release(self) -> None:
		"""Detach this controller without shutting down a shared engine service."""
		self.stop_analysis(AnalysisCancellationReason.WORKSPACE_CLOSED)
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
			self._active_analysis_target = None
			self._active_analysis_options = None
			self._active_analysis_request = None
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
			previous_target = self._active_analysis_target
			self._generation += 1
			search_id = self._active_search_id
			ticket = self._active_job_ticket
			self._active_search_id = None
			self._active_job_ticket = None
			self._active_policy_revision = None
			self._active_analysis_target = None
			self._active_analysis_options = None
			self._active_analysis_request = None
			auto_options = self._auto_options
			auto_provider = self._auto_options_provider
			auto_callback = self._auto_callback
			auto_generation = self._auto_generation
		if ticket is not None:
			self._job_manager.cancel(
				ticket,
				reason=(
					AnalysisCancellationReason.AUTHORIZATION_REVOKED
					if not self._capability_allowed()
					else AnalysisCancellationReason.SOURCE_REPLACED
					if current_target is None
					or previous_target is not None and current_target[0] != previous_target[0]
					else AnalysisCancellationReason.POSITION_CHANGED
				),
			)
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
			new_search_id = self.start_analysis(
				auto_options,
				callback=auto_callback,
				request_type=AnalysisRequestType.AUTOMATIC_ANALYSIS,
				request_origin=AnalysisRequestOrigin.AUTOMATIC,
			)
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
			self._active_analysis_target = None
			self._active_analysis_options = None
			self._active_analysis_request = None
			self._auto_options = None
			self._auto_options_provider = None
			self._auto_callback = None
			self._auto_generation += 1
		if ticket is not None:
			self._job_manager.cancel(ticket, reason=AnalysisCancellationReason.AUTHORIZATION_REVOKED)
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

	def _workspace_revision(self) -> int | None:
		"""Return a position source's monotonic displayed revision when it exposes one."""
		if hasattr(type(self._position_source), "workspace_revision"):
			revision = self._position_source.workspace_revision
		else:
			position = getattr(self._position_source, "current_position", None)
			revision = getattr(position, "revision", None)
		return revision if isinstance(revision, int) and not isinstance(revision, bool) else None

	@staticmethod
	def _derive_source_identity(position_source: PositionSource) -> str:
		identity = getattr(position_source, "source_identity", None)
		source_id = getattr(identity, "source_id", identity)
		if isinstance(source_id, str) and source_id.strip():
			return source_id
		return f"{type(position_source).__module__}.{type(position_source).__qualname__}:{id(position_source)}"
