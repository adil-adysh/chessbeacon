from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Protocol

from .models import PlayerKind, SessionAction, SessionEvent, SessionSnapshot


SessionListener = Callable[[SessionEvent], None]
log = logging.getLogger(__name__)


class GameSession(Protocol):
	@property
	def snapshot(self) -> SessionSnapshot: ...

	def subscribe(self, listener: SessionListener) -> Callable[[], None]: ...

	def request_move(
		self,
		uci: str,
		expected_revision: int,
		actor: PlayerKind = PlayerKind.HUMAN,
	) -> str: ...

	def perform_action(self, action: SessionAction) -> None: ...

	def close(self) -> None: ...


class SessionEventBus:
	"""Delivers immutable session events on the thread that publishes them."""

	def __init__(self) -> None:
		self._listeners: list[SessionListener] = []
		self._lock = threading.RLock()

	def subscribe(self, listener: SessionListener) -> Callable[[], None]:
		with self._lock:
			if listener not in self._listeners:
				self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def publish(self, event: SessionEvent) -> None:
		with self._lock:
			listeners = tuple(self._listeners)
		for listener in listeners:
			try:
				listener(event)
			except Exception:
				log.exception("Session event listener failed")
