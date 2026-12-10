from __future__ import annotations

from collections.abc import Callable

from ..application.interaction_mode import InteractionMode
from ..policies.capabilities import (
	Capability,
	GameContext,
	PolicyAction,
	PolicyError,
	PolicyReasonCode,
)
from ..policies.service import PolicyRequest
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

	def __init__(
		self,
		session: GameSession,
		board_controller: ChessController,
		engine_controller=None,
		*,
		dispatch: Callable[[Callable[[], None]], None] | None = None,
	):
		self._board_controller = board_controller
		self._bind_policy_authority(session)
		self._session = session
		self._engine_controller = engine_controller
		self._listeners: list[Callable[[], None]] = []
		self._rejection_listeners: list[Callable[[MoveRejected], None]] = []
		self._dispatch = dispatch or (lambda callback: callback())
		self._closed = False
		self._rendering_session = False
		self._unsubscribe = session.subscribe(self._on_session_event)
		self._board_unsubscribe = board_controller.subscribe_position_changes(self._on_board_position_change)
		self._render(session.snapshot)

	@property
	def session(self) -> GameSession:
		return self._session

	@property
	def fen(self) -> str:
		if self._review_board_is_active():
			return self._board_controller.fen
		return self._session.snapshot.fen

	@property
	def position_id(self) -> str:
		snapshot = self._session.snapshot
		if self._review_board_is_active():
			return f"{snapshot.session_id}:review:{self._board_controller.position_id}"
		return f"{snapshot.session_id}:{snapshot.position_revision}:{snapshot.fen}"

	@property
	def context(self) -> GameContext:
		snapshot = self._session.snapshot
		status = snapshot.status
		if status is SessionStatus.COMPLETED:
			return GameContext.COMPLETED_GAME_REVIEW
		if getattr(getattr(self._session, "settings", None), "analysis_only", False):
			return GameContext.OFFLINE_ANALYSIS
		if status in (SessionStatus.ACTIVE, SessionStatus.PAUSED) and (
			snapshot.white.kind is PlayerKind.HUMAN and snapshot.black.kind is PlayerKind.HUMAN
		):
			return GameContext.ACTIVE_COMPETITIVE_GAME
		if status is SessionStatus.ACTIVE:
			return GameContext.ACTIVE_COMPETITIVE_GAME
		if status is SessionStatus.PAUSED or status is SessionStatus.ENGINE_ERROR:
			return (
				GameContext.OFFLINE_ANALYSIS
				if PlayerKind.ENGINE in (snapshot.white.kind, snapshot.black.kind)
				else GameContext.ACTIVE_COMPETITIVE_GAME
			)
		return GameContext.ACTIVE_COMPETITIVE_GAME

	@property
	def board_controller(self) -> ChessController:
		return self._board_controller

	@property
	def policy_service(self):
		return self._board_controller.policy_service

	def subscribe_position_changes(self, listener: Callable[[], None]) -> Callable[[], None]:
		if listener not in self._listeners:
			self._listeners.append(listener)

		def unsubscribe() -> None:
			if listener in self._listeners:
				self._listeners.remove(listener)

		return unsubscribe

	def subscribe_move_rejections(self, listener: Callable[[MoveRejected], None]) -> Callable[[], None]:
		if listener not in self._rejection_listeners:
			self._rejection_listeners.append(listener)

		def unsubscribe() -> None:
			if listener in self._rejection_listeners:
				self._rejection_listeners.remove(listener)

		return unsubscribe

	def capability_allowed(self, capability: Capability) -> bool:
		return self.policy_service.evaluate(
			PolicyRequest(
				action=PolicyAction.CAPABILITY_ACCESS,
				context=self.context,
				source_capabilities=frozenset({Capability.ENGINE_RECOMMENDATIONS, Capability.MOVE_SUBMISSION}),
				capability=capability,
			),
			# A query, not an attempt: the UI asks this on every render.
			record_denial=False,
		).allowed

	def require_capability(self, capability: Capability) -> None:
		self.policy_service.require(
			PolicyRequest(
				action=PolicyAction.CAPABILITY_ACCESS,
				context=self.context,
				source_capabilities=frozenset({Capability.ENGINE_RECOMMENDATIONS, Capability.MOVE_SUBMISSION}),
				capability=capability,
			)
		)

	def engine_position_snapshot(self) -> tuple[str, str]:
		self.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		snapshot = self._session.snapshot
		if self._review_board_is_active():
			fen, board_position_id = self._board_controller.engine_position_snapshot()
			return fen, f"{snapshot.session_id}:review:{board_position_id}"
		return snapshot.fen, f"{snapshot.session_id}:{snapshot.position_revision}:{snapshot.fen}"

	def engine_position_is_current(self, position_id: str) -> bool:
		try:
			return self.engine_position_snapshot()[1] == position_id
		except PolicyError:
			return False

	def request_move(self, uci: str, actor: PlayerKind = PlayerKind.HUMAN) -> str:
		if self._closed:
			raise ValueError("Game controller is closed")
		if PlayerKind(actor) is PlayerKind.HUMAN and self._board_controller.interaction_mode is not InteractionMode.PLAY:
			raise PolicyError(
				"Real moves can be submitted only in Play mode.",
				PolicyReasonCode.INTERACTION_MODE_RESTRICTED,
			)
		snapshot = self._session.snapshot
		self.policy_service.require(
			PolicyRequest(
				action=PolicyAction.REAL_MOVE_SUBMISSION,
				context=self.context,
				source_capabilities=frozenset({Capability.MOVE_SUBMISSION}),
				position_writable=snapshot.status is SessionStatus.ACTIVE,
				authorization_fresh=True,
			)
		)
		return self._session.request_move(uci, snapshot.position_revision, actor=actor)

	def perform_action(self, action: SessionAction | str) -> None:
		if self._closed:
			raise ValueError("Game controller is closed")
		self._session.perform_action(action)

	def replace_session(self, session: GameSession, engine_controller=None) -> None:
		if self._closed:
			raise ValueError("Game controller is closed")
		self._bind_policy_authority(session)
		old_session = self._session
		self._unsubscribe()
		self._board_unsubscribe()
		if self._engine_controller is not None:
			self._engine_controller.close()
		self._session = session
		self._engine_controller = engine_controller
		self._unsubscribe = session.subscribe(self._on_session_event)
		self._board_unsubscribe = self._board_controller.subscribe_position_changes(self._on_board_position_change)
		self._render(session.snapshot)
		old_session.close()

	def _bind_policy_authority(self, session: GameSession) -> None:
		bind_policy_service = getattr(session, "bind_policy_service", None)
		if callable(bind_policy_service):
			bind_policy_service(self._board_controller.policy_service)

	def close(self) -> None:
		if self._closed:
			return
		self._closed = True
		self._unsubscribe()
		self._board_unsubscribe()
		if self._engine_controller is not None:
			self._engine_controller.close()
		self._session.close()
		self._listeners.clear()
		self._rejection_listeners.clear()

	def _on_session_event(self, event: SessionEvent) -> None:
		if self._closed or event.session_id != self._session.snapshot.session_id:
			return
		if isinstance(event, PositionChanged):
			snapshot = event.snapshot or self._session.snapshot
			self._dispatch(lambda: self._render(snapshot))
		elif isinstance(event, MoveRejected):
			self._dispatch(lambda: self._notify_move_rejected(event))
		elif isinstance(event, SessionClosed):
			snapshot = self._session.snapshot
			self._dispatch(lambda: self._render(snapshot))

	def _render(self, snapshot: SessionSnapshot) -> None:
		if self._closed or snapshot.session_id != self._session.snapshot.session_id:
			return
		latest = self._session.snapshot
		if snapshot.position_revision < latest.position_revision:
			snapshot = latest
		last_move = snapshot.move_history[-1] if snapshot.move_history else None
		mover_role = (
			snapshot.white if last_move.color == "white" else snapshot.black
		) if last_move is not None else None
		self._rendering_session = True
		try:
			if self._board_controller.mode.value != "pgnReview":
				try:
					self._board_controller.set_position_snapshot(
						snapshot,
						context=self._context_for(snapshot),
						preserve_focus=mover_role is not None and mover_role.kind is PlayerKind.ENGINE,
					)
				except PolicyError:
					pass
		finally:
			self._rendering_session = False
		for listener in tuple(self._listeners):
			listener()

	def _on_board_position_change(self) -> None:
		if self._closed or self._rendering_session:
			return
		for listener in tuple(self._listeners):
			listener()

	def _notify_move_rejected(self, event: MoveRejected) -> None:
		if self._closed or event.session_id != self._session.snapshot.session_id:
			return
		for listener in tuple(self._rejection_listeners):
			listener(event)

	def _review_board_is_active(self) -> bool:
		return (
			self._board_controller.mode.value == "pgnReview"
			and self.context is not GameContext.ACTIVE_COMPETITIVE_GAME
		)

	def _context_for(self, snapshot: SessionSnapshot) -> GameContext:
		if snapshot.status is SessionStatus.COMPLETED:
			return GameContext.COMPLETED_GAME_REVIEW
		if getattr(getattr(self._session, "settings", None), "analysis_only", False):
			return GameContext.OFFLINE_ANALYSIS
		if snapshot.status is SessionStatus.ACTIVE:
			return GameContext.ACTIVE_COMPETITIVE_GAME
		if snapshot.status in (SessionStatus.PAUSED, SessionStatus.ENGINE_ERROR):
			if PlayerKind.ENGINE in (snapshot.white.kind, snapshot.black.kind):
				return GameContext.OFFLINE_ANALYSIS
			return GameContext.ACTIVE_COMPETITIVE_GAME
		return GameContext.ACTIVE_COMPETITIVE_GAME
