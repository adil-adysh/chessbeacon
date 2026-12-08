"""Authoritative, UI-independent state for one official broadcast round."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from enum import Enum
from types import MappingProxyType
from typing import Protocol


class RoundStreamService(Protocol):
	def start(self) -> None: ...

	def close(self, join_timeout: float = 1.0) -> None: ...

	def drain_events(self, limit: int = 256) -> tuple[object, ...]: ...


class BroadcastRoundConnectionState(str, Enum):
	INACTIVE = "inactive"
	CONNECTING = "connecting"
	CONNECTED = "connected"
	RECONNECTING = "reconnecting"
	DISCONNECTED = "disconnected"
	COMPLETED = "completed"
	FAILED = "failed"
	CLOSED = "closed"


@dataclass(frozen=True)
class BroadcastRoundSnapshot:
	round_id: str | None
	generation: int
	games: Mapping[str, object]
	revision: int
	state: BroadcastRoundConnectionState
	retry_available: bool


class BroadcastRoundSession:
	"""Own one round stream and its last confirmed game collection."""

	def __init__(self, service_factory: Callable[[object, str], RoundStreamService]):
		self._service_factory = service_factory
		self._lock = threading.RLock()
		self._client: object | None = None
		self._service: RoundStreamService | None = None
		self._round_id: str | None = None
		self._generation = 0
		self._revision = 0
		self._games: dict[str, object] = {}
		self._state = BroadcastRoundConnectionState.INACTIVE
		self._retry_available = False
		self._listeners: list[Callable[[BroadcastRoundSnapshot], None]] = []

	def snapshot(self) -> BroadcastRoundSnapshot:
		with self._lock:
			return BroadcastRoundSnapshot(
				self._round_id,
				self._generation,
				MappingProxyType(dict(self._games)),
				self._revision,
				self._state,
				self._retry_available,
			)

	@property
	def active_service(self) -> RoundStreamService | None:
		with self._lock:
			return self._service

	def subscribe(self, listener: Callable[[BroadcastRoundSnapshot], None]) -> Callable[[], None]:
		with self._lock:
			if listener not in self._listeners:
				self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def open_round(self, client: object, round_id: str) -> int:
		if not isinstance(round_id, str) or not round_id:
			raise ValueError("round_id must not be empty")
		with self._lock:
			if self._state is BroadcastRoundConnectionState.CLOSED:
				raise RuntimeError("Broadcast round session is closed")
			previous = self._service
			self._service = None
			self._client = client
			self._round_id = round_id
			self._generation += 1
			self._revision = 0
			self._games.clear()
			self._state = BroadcastRoundConnectionState.CONNECTING
			self._retry_available = False
			generation = self._generation
			snapshot = self._publish_locked()
		self._notify(snapshot)
		if previous is not None:
			previous.close(join_timeout=0)
		self._start_service(client, round_id, generation)
		return generation

	def retry(self, client: object | None = None) -> bool:
		with self._lock:
			if (
				self._state is BroadcastRoundConnectionState.CLOSED
				or not self._retry_available
				or self._client is None
				or self._round_id is None
			):
				return False
			previous = self._service
			self._service = None
			client = client if client is not None else self._client
			self._client = client
			round_id = self._round_id
			self._generation += 1
			generation = self._generation
			self._state = BroadcastRoundConnectionState.RECONNECTING
			self._retry_available = False
			snapshot = self._publish_locked()
		self._notify(snapshot)
		if previous is not None:
			previous.close(join_timeout=0)
		self._start_service(client, round_id, generation)
		return True

	def install_completed_games(self, round_id: str, games: tuple[object, ...]) -> int:
		"""Replace the active round with a completed PGN snapshot and no stream worker."""
		if not isinstance(round_id, str) or not round_id:
			raise ValueError("round_id must not be empty")
		with self._lock:
			if self._state is BroadcastRoundConnectionState.CLOSED:
				raise RuntimeError("Broadcast round session is closed")
			previous = self._service
			self._service = None
			self._client = None
			self._round_id = round_id
			self._generation += 1
			self._revision = 0
			self._games.clear()
			for game in games:
				game_id = getattr(game, "game_id", None)
				if not isinstance(game_id, str) or not game_id:
					continue
				self._revision += 1
				self._games[game_id] = replace(game, revision=self._revision)
			self._state = BroadcastRoundConnectionState.COMPLETED
			self._retry_available = False
			generation = self._generation
			snapshot = self._publish_locked()
		if previous is not None:
			previous.close(join_timeout=0)
		self._notify(snapshot)
		return generation

	def deactivate(self) -> None:
		with self._lock:
			if self._state is BroadcastRoundConnectionState.CLOSED:
				return
			service = self._service
			self._service = None
			self._client = None
			self._round_id = None
			self._generation += 1
			self._revision = 0
			self._games.clear()
			self._state = BroadcastRoundConnectionState.INACTIVE
			self._retry_available = False
			snapshot = self._publish_locked()
		if service is not None:
			service.close(join_timeout=0)
		self._notify(snapshot)

	def apply_confirmed_game(self, game: object, *, allow_correction: bool = False) -> object | None:
		game_id = getattr(game, "game_id", None)
		if not isinstance(game_id, str) or not game_id:
			return None
		with self._lock:
			if self._state in {BroadcastRoundConnectionState.INACTIVE, BroadcastRoundConnectionState.CLOSED}:
				return None
			previous = self._games.get(game_id)
			if previous is not None and not allow_correction and not _is_monotonic_update(previous, game):
				return None
			self._revision += 1
			accepted = replace(game, revision=self._revision)
			self._games[game_id] = accepted
			self._state = BroadcastRoundConnectionState.CONNECTED
			self._retry_available = False
			snapshot = self._publish_locked()
		self._notify(snapshot)
		return accepted

	def apply_stream_events(self, events: tuple[object, ...], *, generation: int) -> BroadcastRoundSnapshot:
		with self._lock:
			if generation != self._generation or self._state is BroadcastRoundConnectionState.CLOSED:
				return self.snapshot()
			for event in events:
				kind = getattr(event, "kind", None)
				if kind == "game":
					game = getattr(event, "game", None)
					game_id = getattr(game, "game_id", None)
					if not isinstance(game_id, str) or not game_id:
						continue
					previous = self._games.get(game_id)
					if previous is not None and not _is_monotonic_update(previous, game):
						continue
					self._revision += 1
					self._games[game_id] = replace(game, revision=self._revision)
					self._state = BroadcastRoundConnectionState.CONNECTED
					self._retry_available = False
				elif kind == "reconnected":
					self._state = BroadcastRoundConnectionState.CONNECTED
					self._retry_available = False
				elif kind == "reconnecting":
					self._state = BroadcastRoundConnectionState.RECONNECTING
				elif kind == "complete":
					self._state = BroadcastRoundConnectionState.COMPLETED
					self._retry_available = True
				elif kind == "error":
					self._state = BroadcastRoundConnectionState.DISCONNECTED
					self._retry_available = True
			snapshot = self._publish_locked()
		self._notify(snapshot)
		return snapshot

	def mark_disconnected(self) -> None:
		with self._lock:
			if self._state is BroadcastRoundConnectionState.CLOSED:
				return
			self._state = BroadcastRoundConnectionState.DISCONNECTED
			self._retry_available = True
			snapshot = self._publish_locked()
		self._notify(snapshot)

	def close(self) -> None:
		with self._lock:
			if self._state is BroadcastRoundConnectionState.CLOSED:
				return
			service = self._service
			self._service = None
			self._client = None
			self._generation += 1
			self._state = BroadcastRoundConnectionState.CLOSED
			self._retry_available = False
			snapshot = self._publish_locked()
		if service is not None:
			service.close(join_timeout=0)
		self._notify(snapshot)

	def _start_service(self, client: object, round_id: str, generation: int) -> None:
		service = self._service_factory(client, round_id)
		with self._lock:
			if generation != self._generation or self._state is BroadcastRoundConnectionState.CLOSED:
				service.close(join_timeout=0)
				return
			self._service = service
		try:
			service.start()
		except RuntimeError:
			with self._lock:
				if generation == self._generation:
					self._service = None
					self._state = BroadcastRoundConnectionState.FAILED
					self._retry_available = True
					snapshot = self._publish_locked()
				else:
					snapshot = None
			if snapshot is not None:
				self._notify(snapshot)
		else:
			with self._lock:
				if generation == self._generation:
					snapshot = self._publish_locked()
				else:
					snapshot = None
			if snapshot is not None:
				self._notify(snapshot)

	def _publish_locked(self) -> BroadcastRoundSnapshot:
		return BroadcastRoundSnapshot(
			self._round_id,
			self._generation,
			MappingProxyType(dict(self._games)),
			self._revision,
			self._state,
			self._retry_available,
		)

	def _notify(self, snapshot: BroadcastRoundSnapshot) -> None:
		with self._lock:
			listeners = tuple(self._listeners)
		self._notify_listeners(listeners, snapshot)

	@staticmethod
	def _notify_listeners(
		listeners: tuple[Callable[[BroadcastRoundSnapshot], None], ...],
		snapshot: BroadcastRoundSnapshot,
	) -> None:
		for listener in listeners:
			listener(snapshot)


def _is_monotonic_update(previous: object, incoming: object) -> bool:
	old_moves = tuple(getattr(previous, "uci_moves", ()))
	new_moves = tuple(getattr(incoming, "uci_moves", ()))
	return len(new_moves) >= len(old_moves) and new_moves[: len(old_moves)] == old_moves
