from collections.abc import Callable

from ..controller.controller import ChessController
from ..policies.capabilities import Capability
from .models import AnalysisResult, EngineOptions
from .service import EngineService


class EngineAnalysisController:
	"""Applies ChessBeacon fair-play policy before any local engine search."""

	def __init__(self, chess_controller: ChessController, service: EngineService):
		self._chess_controller = chess_controller
		self._service = service
		self._active_search_id: str | None = None
		self._unsubscribe = chess_controller.subscribe_position_changes(self._on_position_change)

	def start_analysis(
		self,
		options: EngineOptions,
		*,
		callback: Callable[[AnalysisResult], None] | None = None,
	) -> str:
		self._chess_controller.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		fen = self._chess_controller.fen
		position_id = self._chess_controller.position_id
		pending_results: list[AnalysisResult] = []

		def deliver(result: AnalysisResult) -> None:
			if self._active_search_id is None:
				pending_results.append(result)
				return
			if not self.is_result_current(result):
				return
			if callback is not None:
				callback(result)

		self._active_search_id = None
		search_id = self._service.start_analysis(fen, options, position_id=position_id, callback=deliver)
		self._active_search_id = search_id
		for result in pending_results:
			deliver(result)
		return search_id

	def stop_analysis(self) -> bool:
		return self._service.stop_analysis()

	def is_result_current(self, result: AnalysisResult) -> bool:
		return (
			result.search_id == self._active_search_id
			and result.position_id == self._chess_controller.position_id
			and self._chess_controller.capability_allowed(Capability.ENGINE_RECOMMENDATIONS)
		)

	def shutdown(self) -> None:
		self._unsubscribe()
		self._active_search_id = None
		self._service.shutdown()

	def _on_position_change(self) -> None:
		if self._active_search_id is not None:
			self._service.stop_analysis()
			self._active_search_id = None
