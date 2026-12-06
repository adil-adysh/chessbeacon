from __future__ import annotations

from ..offline.game_settings import OpponentKind
from ..sessions.models import (
	MoveRejected,
	PlayerKind,
	PositionChanged,
	SessionAction,
	SessionClosed,
	SessionEvent,
	SessionStatus,
)
from ..sessions.offline import OfflineGameSession
from .models import EngineOptions, OpponentMoveResult
from .service import EngineService


class EngineOpponentController:
	"""Requests and validates engine turns independently from analysis."""

	def __init__(self, session: OfflineGameSession, service: EngineService):
		self._session = session
		self._service = service
		self._request_id: str | None = None
		self._request_revision: int | None = None
		self._closed = False
		self._unsubscribe = session.subscribe(self._on_session_event)

	def start_if_engine_turn(self) -> str | None:
		snapshot = self._session.snapshot
		if self._request_id is not None and self._service.active_search_id != self._request_id:
			# The engine request was superseded elsewhere; never wait on a dead request.
			self._request_id = None
			self._request_revision = None
		if (
			self._closed
			or self._request_id is not None
			or snapshot.status is not SessionStatus.ACTIVE
			or self._session.settings.opponent is not OpponentKind.ENGINE
			or (snapshot.white if snapshot.turn == "white" else snapshot.black).kind is not PlayerKind.ENGINE
		):
			return None
		options: EngineOptions | None = self._session.settings.engine_options
		if options is None:
			return None
		pending: list[OpponentMoveResult] = []

		def deliver(result: OpponentMoveResult) -> None:
			if self._request_id is None:
				pending.append(result)
				return
			self._on_engine_result(result)

		self._request_revision = snapshot.position_revision
		request_id = self._service.start_opponent_move(
			snapshot.fen,
			options,
			self._session.settings.engine_difficulty,
			session_id=snapshot.session_id,
			position_revision=snapshot.position_revision,
			callback=deliver,
		)
		self._request_id = request_id
		for result in pending:
			self._on_engine_result(result)
		return request_id

	def cancel(self) -> bool:
		request_id = self._request_id
		if request_id is None:
			return False
		self._request_id = None
		self._request_revision = None
		return self._service.stop_analysis(request_id)

	def retry(self) -> None:
		if self._session.snapshot.status is SessionStatus.ENGINE_ERROR:
			self._session.perform_action(SessionAction.RETRY_ENGINE)
		else:
			self.start_if_engine_turn()

	def close(self) -> None:
		if self._closed:
			return
		self._closed = True
		self.cancel()
		self._unsubscribe()

	def _on_session_event(self, event: SessionEvent) -> None:
		if event.session_id != self._session.snapshot.session_id:
			return
		snapshot = self._session.snapshot
		engine_turn = (
			(snapshot.white if snapshot.turn == "white" else snapshot.black).kind is PlayerKind.ENGINE
		)
		if self._request_id is not None and (
			snapshot.status is not SessionStatus.ACTIVE
			or snapshot.position_revision != self._request_revision
			or not engine_turn
		):
			self.cancel()
		if isinstance(event, SessionClosed):
			self.close()
		elif isinstance(event, (PositionChanged, MoveRejected)) and snapshot.status is SessionStatus.ACTIVE:
			self.start_if_engine_turn()

	def _on_engine_result(self, result: OpponentMoveResult) -> None:
		if result.request_id != self._request_id:
			return
		snapshot = self._session.snapshot
		if (
			result.session_id != snapshot.session_id
			or result.position_revision != snapshot.position_revision
			or result.position_revision != self._request_revision
			or snapshot.status is not SessionStatus.ACTIVE
		):
			self._request_id = None
			self._request_revision = None
			return
		if result.cancelled:
			self._request_id = None
			self._request_revision = None
			self._restart_if_still_engine_turn()
			return
		if result.error is not None or result.uci is None:
			self._request_id = None
			self._request_revision = None
			self._session.engine_failed(result.request_id, result.error or "Engine returned no move")
			return
		board = snapshot.to_board_state()
		try:
			board.push_uci(result.uci)
		except ValueError as error:
			self._request_id = None
			self._request_revision = None
			self._session.engine_failed(result.request_id, f"Engine returned an illegal move: {error}")
			return
		self._request_id = None
		self._request_revision = None
		self._session.request_move(result.uci, snapshot.position_revision, actor=PlayerKind.ENGINE)

	def _restart_if_still_engine_turn(self) -> None:
		"""Re-request the engine move a cancelled request left the game waiting for."""
		if self._closed:
			return
		snapshot = self._session.snapshot
		engine_turn = (
			(snapshot.white if snapshot.turn == "white" else snapshot.black).kind is PlayerKind.ENGINE
		)
		if snapshot.status is SessionStatus.ACTIVE and engine_turn:
			self.start_if_engine_turn()
