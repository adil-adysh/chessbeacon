from __future__ import annotations

from collections.abc import Callable

from ..policies.capabilities import Capability, GameContext, PolicyError, capability_allowed
from ..sessions.base import GameSession
from ..sessions.models import (
	MoveRejected,
	PlayerKind,
	PositionChanged,
	SessionAction,
	SessionClosed,
	SessionEvent,
	SessionSnapshot,
	SessionStatus,
)
from .controller import ChessController


class OfflineGameController:
	"""Connects an authoritative offline session to board navigation and engine policy."""

	def __init__(self, session: GameSession, board_controller: ChessController, engine_controller=None):
		self._session = session
		self._board_controller = board_controller
		self._engine_controller = engine_controller
		self._listeners: list[Callable[[], None]] = []
		self._closed = False
		self._unsubscribe = session.subscribe(self._on_session_event)
		self._render(session.snapshot)

	@property
	def session(self) -> GameSession:
		return self._session

	@property
	def fen(self) -> str:
		return self._session.snapshot.fen

	@property
	def position_id(self) -> str:
		snapshot = self._session.snapshot
		return f"{snapshot.session_id}:{snapshot.position_revision}:{snapshot.fen}"

	@property
	def context(self) -> GameContext:
		status = self._session.snapshot.status
		if status is SessionStatus.COMPLETED:
			return GameContext.COMPLETED_GAME_REVIEW
		if status is SessionStatus.ACTIVE:
			return GameContext.ACTIVE_COMPETITIVE_GAME
		return GameContext.OFFLINE_ANALYSIS

	@property
	def board_controller(self) -> ChessController:
		return self._board_controller

	def subscribe_position_changes(self, listener: Callable[[], None]) -> Callable[[], None]:
		if listener not in self._listeners:
			self._listeners.append(listener)

		def unsubscribe() -> None:
			if listener in self._listeners:
				self._listeners.remove(listener)

		return unsubscribe

	def capability_allowed(self, capability: Capability) -> bool:
		return capability_allowed(self.context, capability)

	def require_capability(self, capability: Capability) -> None:
		if not self.capability_allowed(capability):
			raise PolicyError(f"{capability.value} is disabled during an active competitive game")

	def request_move(self, uci: str, actor: PlayerKind = PlayerKind.HUMAN) -> str:
		if self._closed:
			raise ValueError("Game controller is closed")
		snapshot = self._session.snapshot
		return self._session.request_move(uci, snapshot.position_revision, actor=actor)

	def perform_action(self, action: SessionAction | str) -> None:
		if self._closed:
			raise ValueError("Game controller is closed")
		self._session.perform_action(action)

	def replace_session(self, session: GameSession, engine_controller=None) -> None:
		if self._closed:
			raise ValueError("Game controller is closed")
		old_session = self._session
		self._unsubscribe()
		if self._engine_controller is not None:
			self._engine_controller.close()
		self._session = session
		self._engine_controller = engine_controller
		self._unsubscribe = session.subscribe(self._on_session_event)
		self._render(session.snapshot)
		old_session.close()

	def close(self) -> None:
		if self._closed:
			return
		self._closed = True
		self._unsubscribe()
		if self._engine_controller is not None:
			self._engine_controller.close()
		self._session.close()
		self._listeners.clear()

	def _on_session_event(self, event: SessionEvent) -> None:
		if self._closed or event.session_id != self._session.snapshot.session_id:
			return
		if isinstance(event, PositionChanged):
			self._render(event.snapshot or self._session.snapshot)
		elif isinstance(event, MoveRejected):
			return
		elif isinstance(event, SessionClosed):
			self._render(self._session.snapshot)

	def _render(self, snapshot: SessionSnapshot) -> None:
		if snapshot.session_id != self._session.snapshot.session_id:
			return
		self._board_controller.set_position_snapshot(snapshot, context=self._context_for(snapshot))
		for listener in tuple(self._listeners):
			listener()

	@staticmethod
	def _context_for(snapshot: SessionSnapshot) -> GameContext:
		if snapshot.status is SessionStatus.COMPLETED:
			return GameContext.COMPLETED_GAME_REVIEW
		if snapshot.status is SessionStatus.ACTIVE:
			return GameContext.ACTIVE_COMPETITIVE_GAME
		return GameContext.OFFLINE_ANALYSIS
