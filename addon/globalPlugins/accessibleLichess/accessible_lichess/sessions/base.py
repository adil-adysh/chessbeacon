from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from .models import SessionAction, SessionEvent, SessionSnapshot


SessionListener = Callable[[SessionEvent], None]


class GameSession(Protocol):
	@property
	def snapshot(self) -> SessionSnapshot: ...

	def subscribe(self, listener: SessionListener) -> Callable[[], None]: ...

	def request_move(self, uci: str, expected_revision: int) -> str: ...

	def perform_action(self, action: SessionAction) -> None: ...

	def close(self) -> None: ...


class SessionEventBus:
	"""Delivers immutable session events on the thread that publishes them."""

	def __init__(self) -> None:
		self._listeners: list[SessionListener] = []

	def subscribe(self, listener: SessionListener) -> Callable[[], None]:
		if listener not in self._listeners:
			self._listeners.append(listener)

		def unsubscribe() -> None:
			if listener in self._listeners:
				self._listeners.remove(listener)

		return unsubscribe

	def publish(self, event: SessionEvent) -> None:
		for listener in tuple(self._listeners):
			listener(event)
