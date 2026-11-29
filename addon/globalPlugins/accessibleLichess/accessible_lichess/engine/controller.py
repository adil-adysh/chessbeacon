import threading
from collections.abc import Callable
from typing import Protocol

from ..policies.capabilities import Capability, GameContext, PolicyError
from .models import AnalysisResult, EngineOptions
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

	def __init__(self, position_source: PositionSource, service: EngineService):
		self._position_source = position_source
		self._service = service
		self._lock = threading.RLock()
		self._generation = 0
		self._active_search_id: str | None = None
		self._unsubscribe = position_source.subscribe_position_changes(self._on_position_change)

	def start_analysis(
		self,
		options: EngineOptions,
		*,
		callback: Callable[[AnalysisResult], None] | None = None,
	) -> str:
		self._position_source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		fen, position_id = self._position_source.engine_position_snapshot()
		with self._lock:
			self._generation += 1
			generation = self._generation
			self._active_search_id = None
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
			if not self.is_result_current(result):
				return
			if callback is not None:
				callback(result)

		search_id = self._service.start_analysis(fen, options, position_id=position_id, callback=deliver)
		position_is_current = self._position_source.engine_position_is_current(position_id)
		analysis_allowed = self._capability_allowed()
		with self._lock:
			search_is_current = generation == self._generation and position_is_current and analysis_allowed
			if search_is_current:
				self._active_search_id = search_id
				ready_results = tuple(pending_results)
			else:
				ready_results = ()
		if not search_is_current:
			self._service.stop_analysis(search_id)
			return search_id
		for result in ready_results:
			deliver(result)
		return search_id

	def stop_analysis(self) -> bool:
		with self._lock:
			search_id = self._active_search_id
			self._active_search_id = None
			self._generation += 1
		return self._service.stop_analysis(search_id) if search_id is not None else False

	def is_result_current(self, result: AnalysisResult) -> bool:
		with self._lock:
			search_is_current = result.search_id == self._active_search_id
		return (
			search_is_current
			and self._position_source.engine_position_is_current(result.position_id)
			and self._capability_allowed()
		)

	def shutdown(self) -> None:
		self._unsubscribe()
		with self._lock:
			self._generation += 1
			self._active_search_id = None
		self._service.shutdown()

	def release(self) -> None:
		"""Detach this controller without shutting down a shared engine service."""
		self.stop_analysis()
		self._unsubscribe()

	def _on_position_change(self) -> None:
		with self._lock:
			self._generation += 1
			search_id = self._active_search_id
			self._active_search_id = None
		if search_id is not None:
			self._service.stop_analysis(search_id)

	def _capability_allowed(self) -> bool:
		try:
			self._position_source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		except PolicyError:
			return False
		return True
