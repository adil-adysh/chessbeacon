"""Authoritative, UI-independent state for one official broadcast round."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from time import monotonic
from types import MappingProxyType
from typing import Protocol

import chess

from ..application.broadcast_models import (
	BroadcastGame,
	BroadcastGameSummary,
	BroadcastRoundDetails,
	classify_broadcast_update,
)
from ..application.clock_models import ClockReading
from .broadcast_clocks import BroadcastRoundClocks


class RoundStreamService(Protocol):
	def start(self) -> None: ...

	def close(self, join_timeout: float = 1.0) -> None: ...

	def drain_events(self, limit: int = 256) -> tuple[object, ...]: ...


class BroadcastExecutor(Protocol):
	def submit(self, task: Callable[[], object], complete: Callable[[object | None, Exception | None], None]) -> None: ...


class ScheduledCall(Protocol):
	def cancel(self) -> None: ...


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
	authoritative_corrections: frozenset[str] = frozenset()
	correction_revisions: Mapping[str, int] = field(default_factory=dict)
	correction_games: Mapping[str, BroadcastGame] = field(default_factory=dict)


@dataclass(frozen=True)
class _RoundDetailUpdate:
	details: BroadcastRoundDetails
	received_at: float
	catch_up_games: tuple[BroadcastGame, ...]


class BroadcastRoundSession:
	"""Own one round stream and its last confirmed game collection."""

	def __init__(
		self,
		service_factory: Callable[[object, str], RoundStreamService],
		*,
		pgn_loader: Callable[[object, str | None, str], tuple[BroadcastGame, ...]] | None = None,
		details_loader: Callable[[object, str | None, str], BroadcastRoundDetails] | None = None,
		details_interval: float = 15.0,
		executor: BroadcastExecutor | None = None,
		scheduler: Callable[[float, Callable[[], None]], ScheduledCall] | None = None,
		clock: Callable[[], float] = monotonic,
		resync_cooldown: float = 2.0,
	):
		self._service_factory = service_factory
		self._pgn_loader = pgn_loader
		self._details_loader = details_loader
		self._details_interval = max(1.0, details_interval)
		self._detail_timer: ScheduledCall | None = None
		self._detail_in_flight = False
		self._executor = executor
		self._scheduler = scheduler or _schedule_timer
		self._clock = clock
		self._resync_cooldown = max(0.0, resync_cooldown)
		self._lock = threading.RLock()
		self._client: object | None = None
		self._account_id: str | None = None
		self._service: RoundStreamService | None = None
		self._round_id: str | None = None
		self._generation = 0
		self._revision = 0
		self._games: dict[str, object] = {}
		self._clocks = BroadcastRoundClocks(clock)
		self._state = BroadcastRoundConnectionState.INACTIVE
		self._retry_available = False
		self._listeners: list[Callable[[BroadcastRoundSnapshot], None]] = []
		self._pending_corrections: dict[str, tuple[int, BroadcastGame]] = {}
		self._inflight_corrections: dict[str, tuple[int, BroadcastGame]] = {}
		self._correction_serial = 0
		self._resync_in_flight = False
		self._resync_timer: ScheduledCall | None = None
		self._last_resync_at: float | None = None
		self._correction_revisions: dict[str, int] = {}
		self._correction_games: dict[str, BroadcastGame] = {}

	def snapshot(self) -> BroadcastRoundSnapshot:
		with self._lock:
			return BroadcastRoundSnapshot(
				self._round_id,
				self._generation,
				MappingProxyType(dict(self._games)),
				self._revision,
				self._state,
				self._retry_available,
				frozenset(
					game_id for game_id in self._correction_revisions if game_id in self._games
				),
				MappingProxyType(dict(self._correction_revisions)),
				MappingProxyType(dict(self._correction_games)),
			)

	def clock_reading(self, game_id: str) -> ClockReading | None:
		"""Read one game's current clock estimate without owning per-game timers."""
		with self._lock:
			return self._clocks.reading(game_id)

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

	def open_round(self, client: object, round_id: str, *, account_id: str | None = None) -> int:
		if not isinstance(round_id, str) or not round_id:
			raise ValueError("round_id must not be empty")
		with self._lock:
			if self._state is BroadcastRoundConnectionState.CLOSED:
				raise RuntimeError("Broadcast round session is closed")
			previous = self._service
			self._service = None
			self._client = client
			self._account_id = account_id
			self._round_id = round_id
			self._generation += 1
			self._revision = 0
			self._games.clear()
			self._clocks.clear()
			self._cancel_detail_refresh_locked()
			self._reset_corrections_locked()
			self._clear_correction_lineage_locked()
			self._state = BroadcastRoundConnectionState.CONNECTING
			self._retry_available = False
			generation = self._generation
			snapshot = self._publish_locked()
		self._notify(snapshot)
		if previous is not None:
			previous.close(join_timeout=0)
		self._start_service(client, round_id, generation)
		with self._lock:
			self._arm_detail_refresh_locked(0.0)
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
			pending_by_id = dict(self._inflight_corrections)
			pending_by_id.update(self._pending_corrections)
			pending = tuple(pending_by_id.values())
			last_resync_at = self._last_resync_at
			self._cancel_detail_refresh_locked()
			self._reset_corrections_locked()
			self._pending_corrections = {game.game_id: (serial, game) for serial, game in pending}
			self._last_resync_at = last_resync_at
			self._state = BroadcastRoundConnectionState.RECONNECTING
			self._retry_available = False
			snapshot = self._publish_locked()
		self._notify(snapshot)
		with self._lock:
			self._arm_resync_locked()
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
			self._account_id = None
			self._round_id = round_id
			self._generation += 1
			self._revision = 0
			self._games.clear()
			self._clocks.clear()
			self._cancel_detail_refresh_locked()
			self._reset_corrections_locked()
			self._clear_correction_lineage_locked()
			for game in games:
				game_id = getattr(game, "game_id", None)
				if not isinstance(game_id, str) or not game_id:
					continue
				self._revision += 1
				installed = replace(game, revision=self._revision)
				self._games[game_id] = installed
				self._clocks.install_completed(installed)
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
			self._account_id = None
			self._round_id = None
			self._generation += 1
			self._revision = 0
			self._games.clear()
			self._clocks.clear()
			self._cancel_detail_refresh_locked()
			self._reset_corrections_locked()
			self._clear_correction_lineage_locked()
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
			if previous is not None and not allow_correction:
				classification = classify_broadcast_update(previous, game)
				if classification == "ambiguous":
					self._record_correction_locked(game)
					self._arm_resync_locked()
					return None
			self._revision += 1
			accepted = replace(game, revision=self._revision)
			self._games[game_id] = accepted
			if allow_correction and previous is not None:
				self._correction_revisions[game_id] = accepted.revision
				self._correction_games[game_id] = accepted
			self._clocks.apply_pgn(accepted, previous)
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
					if previous is not None and classify_broadcast_update(previous, game) == "ambiguous":
						self._record_correction_locked(game)
						continue
					self._revision += 1
					accepted = replace(game, revision=self._revision)
					self._games[game_id] = accepted
					self._clocks.apply_pgn(accepted, previous, received_at=getattr(event, "received_at", None))
					self._state = BroadcastRoundConnectionState.CONNECTED
					self._retry_available = False
				elif kind in {"connected", "reconnected"}:
					self._state = BroadcastRoundConnectionState.CONNECTED
					self._retry_available = False
				elif kind == "reconnecting":
					self._state = BroadcastRoundConnectionState.RECONNECTING
					self._clocks.mark_connection_lost(reconnecting=True)
				elif kind == "complete":
					self._state = BroadcastRoundConnectionState.COMPLETED
					self._retry_available = True
				elif kind == "error":
					self._state = BroadcastRoundConnectionState.DISCONNECTED
					self._retry_available = True
					self._clocks.mark_connection_lost()
			snapshot = self._publish_locked()
			if self._pending_corrections:
				self._arm_resync_locked()
		self._notify(snapshot)
		return snapshot

	def mark_disconnected(self) -> None:
		with self._lock:
			if self._state is BroadcastRoundConnectionState.CLOSED:
				return
			self._state = BroadcastRoundConnectionState.DISCONNECTED
			self._retry_available = True
			self._clocks.mark_connection_lost()
			snapshot = self._publish_locked()
		self._notify(snapshot)

	def drain_events(self, limit: int = 256) -> tuple[object, ...]:
		"""Drain the active worker and apply its events under the session generation fence."""
		with self._lock:
			service = self._service
			generation = self._generation
		if service is None:
			return ()
		events = service.drain_events(limit)
		if events:
			self.apply_stream_events(events, generation=generation)
		return events

	def close(self) -> None:
		with self._lock:
			if self._state is BroadcastRoundConnectionState.CLOSED:
				return
			service = self._service
			self._service = None
			self._client = None
			self._account_id = None
			self._generation += 1
			self._cancel_detail_refresh_locked()
			self._reset_corrections_locked()
			self._clear_correction_lineage_locked()
			self._state = BroadcastRoundConnectionState.CLOSED
			self._clocks.close()
			self._retry_available = False
			snapshot = self._publish_locked()
		if service is not None:
			service.close(join_timeout=0)
		self._notify(snapshot)

	def _cancel_detail_refresh_locked(self) -> None:
		timer = self._detail_timer
		self._detail_timer = None
		self._detail_in_flight = False
		if timer is None:
			return
		cancel = getattr(timer, "cancel", None)
		if cancel is not None:
			cancel()
			return
		cancel_scheduled = getattr(self._scheduler, "cancel", None)
		if cancel_scheduled is not None:
			cancel_scheduled(timer)

	def _has_unfinished_games_locked(self) -> bool:
		return any(isinstance(game, BroadcastGame) and game.result == "*" for game in self._games.values())

	def _needs_round_details_locked(self) -> bool:
		return self._has_unfinished_games_locked() or (not self._games and self._pgn_loader is not None)

	def _arm_detail_refresh_locked(self, delay: float) -> None:
		"""Schedule a round-detail read for pending games or server clock updates."""
		if (
			self._details_loader is None
			or self._executor is None
			or self._detail_in_flight
			or self._detail_timer is not None
			or self._client is None
			or self._state in {BroadcastRoundConnectionState.CLOSED, BroadcastRoundConnectionState.INACTIVE}
			or not self._needs_round_details_locked()
		):
			return
		generation = self._generation
		schedule = getattr(self._scheduler, "schedule", self._scheduler)
		self._detail_timer = schedule(max(0.0, delay), lambda: self._begin_detail_refresh(generation))

	def _begin_detail_refresh(self, generation: int) -> None:
		with self._lock:
			if generation != self._generation:
				return
			self._detail_timer = None
			if (
				self._detail_in_flight
				or self._state in {BroadcastRoundConnectionState.CLOSED, BroadcastRoundConnectionState.INACTIVE}
				or not self._needs_round_details_locked()
				or self._client is None
				or self._round_id is None
				or self._executor is None
				or self._details_loader is None
			):
				return
			client, account_id, round_id = self._client, self._account_id, self._round_id
			loader, executor = self._details_loader, self._executor
			pgn_loader = self._pgn_loader
			self._detail_in_flight = True

		def load_details() -> _RoundDetailUpdate:
			details = loader(client, account_id, round_id)
			received_at = self._clock()
			catch_up_games = ()
			if pgn_loader is not None and details.round.id == round_id:
				with self._lock:
					ahead = self._games_ahead_of_stream_locked(details) if generation == self._generation else set()
				if ahead:
					catch_up_games = tuple(game for game in pgn_loader(client, account_id, round_id) if game.game_id in ahead)
			return _RoundDetailUpdate(details, received_at, catch_up_games)

		executor.submit(
			load_details,
			lambda details, error: self._finish_detail_refresh(generation, details, error),
		)

	def _finish_detail_refresh(self, generation: int, details: object, error: Exception | None) -> None:
		with self._lock:
			if generation != self._generation or self._state in {
				BroadcastRoundConnectionState.CLOSED,
				BroadcastRoundConnectionState.INACTIVE,
			}:
				return
			self._detail_in_flight = False
			changed = False
			if error is None and isinstance(details, _RoundDetailUpdate) and details.details.round.id == self._round_id:
				changed = self._apply_catch_up_games_locked(details.catch_up_games)
				changed = self._apply_round_details_locked(details.details, details.received_at) or changed
			self._arm_detail_refresh_locked(self._details_interval)
			snapshot = self._publish_locked() if changed else None
		if snapshot is not None:
			self._notify(snapshot)

	def _games_ahead_of_stream_locked(self, details: BroadcastRoundDetails) -> set[str]:
		ahead = set()
		for summary in details.games:
			game = self._games.get(summary.game_id)
			if game is None:
				ahead.add(summary.game_id)
				continue
			if not isinstance(game, BroadcastGame) or game.result != "*":
				continue
			if summary.fen is None:
				if not game.uci_moves and (
					summary.last_move is not None or details.round.ongoing or details.round.finished_at is not None
				):
					ahead.add(summary.game_id)
				continue
			try:
				if chess.Board(summary.fen).ply() > chess.Board(game.fen).ply():
					ahead.add(summary.game_id)
			except ValueError:
				continue
		return ahead

	def _apply_catch_up_games_locked(self, games: tuple[BroadcastGame, ...]) -> bool:
		changed = False
		for game in games:
			previous = self._games.get(game.game_id)
			if previous is not None and (
				not isinstance(previous, BroadcastGame)
				or previous.result != "*"
				or previous.fens[:1] != game.fens[:1]
				or classify_broadcast_update(previous, game) != "continuation"
			):
				continue
			self._revision += 1
			accepted = replace(game, revision=self._revision)
			self._games[game.game_id] = accepted
			self._clocks.apply_pgn(accepted, previous)
			changed = True
		return changed

	def _apply_round_details_locked(self, details: BroadcastRoundDetails, received_at: float) -> bool:
		changed = False
		for summary in details.games:
			if not isinstance(summary, BroadcastGameSummary):
				continue
			game = self._games.get(summary.game_id)
			if isinstance(game, BroadcastGame) and self._clocks.apply_details(
				game, summary, revision=self._revision, received_at=received_at
			):
				changed = True
		return changed

	def _record_correction_locked(self, game: BroadcastGame) -> None:
		self._correction_serial += 1
		self._pending_corrections[game.game_id] = (self._correction_serial, game)

	def _arm_resync_locked(self) -> None:
		if (
			self._pgn_loader is None
			or self._executor is None
			or self._state in {BroadcastRoundConnectionState.CLOSED, BroadcastRoundConnectionState.INACTIVE}
			or self._resync_in_flight
			or self._resync_timer is not None
			or not self._pending_corrections
		):
			return
		delay = 0.0
		if self._last_resync_at is not None:
			delay = max(0.0, self._resync_cooldown - (self._clock() - self._last_resync_at))
		generation = self._generation
		schedule = getattr(self._scheduler, "schedule", self._scheduler)
		self._resync_timer = schedule(delay, lambda: self._begin_resync(generation))

	def _begin_resync(self, generation: int) -> None:
		with self._lock:
			self._resync_timer = None
			if (
				generation != self._generation
				or self._state in {BroadcastRoundConnectionState.CLOSED, BroadcastRoundConnectionState.INACTIVE}
				or self._resync_in_flight
				or not self._pending_corrections
				or self._client is None
				or self._round_id is None
				or self._executor is None
				or self._pgn_loader is None
			):
				return
			client, account_id, round_id = self._client, self._account_id, self._round_id
			requested = dict(self._pending_corrections)
			self._pending_corrections.clear()
			self._inflight_corrections = dict(requested)
			base_revisions = {game_id: getattr(self._games.get(game_id), "revision", 0) for game_id in requested}
			self._resync_in_flight = True
			self._last_resync_at = self._clock()
			loader, executor = self._pgn_loader, self._executor

		def load_round() -> tuple[BroadcastGame, ...]:
			return loader(client, account_id, round_id)

		executor.submit(
			load_round,
			lambda games, error: self._finish_resync(
				generation, requested, base_revisions, games, error
			),
		)

	def _finish_resync(self, generation, requested, base_revisions, games, error) -> None:
		with self._lock:
			if generation != self._generation or self._state in {
				BroadcastRoundConnectionState.CLOSED,
				BroadcastRoundConnectionState.INACTIVE,
			}:
				return
			self._resync_in_flight = False
			self._inflight_corrections.clear()
			if error is None and isinstance(games, tuple):
				confirmed_games = {game.game_id: game for game in games if isinstance(game, BroadcastGame)}
				for game_id in requested:
					if game_id in self._pending_corrections:
						continue
					if getattr(self._games.get(game_id), "revision", 0) != base_revisions[game_id]:
						continue
					confirmed = confirmed_games.get(game_id)
					if confirmed is None:
						continue
					current = self._games.get(game_id)
					if current is not None and classify_broadcast_update(current, confirmed) != "ambiguous":
						continue
					self._revision += 1
					accepted = replace(confirmed, revision=self._revision)
					self._games[game_id] = accepted
					self._correction_revisions[game_id] = self._revision
					self._correction_games[game_id] = accepted
					self._clocks.reconcile_correction(accepted)
			self._arm_resync_locked()
			snapshot = self._publish_locked()
		self._notify(snapshot)

	def _reset_corrections_locked(self) -> None:
		if self._resync_timer is not None:
			cancel = getattr(self._resync_timer, "cancel", None)
			if cancel is not None:
				cancel()
			else:
				cancel_scheduled = getattr(self._scheduler, "cancel", None)
				if cancel_scheduled is not None:
					cancel_scheduled(self._resync_timer)
		self._resync_timer = None
		self._pending_corrections.clear()
		self._inflight_corrections.clear()
		self._resync_in_flight = False
		self._last_resync_at = None

	def _clear_correction_lineage_locked(self) -> None:
		self._correction_revisions.clear()
		self._correction_games.clear()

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
		self._arm_detail_refresh_locked(self._details_interval)
		return BroadcastRoundSnapshot(
			self._round_id,
			self._generation,
			MappingProxyType(dict(self._games)),
			self._revision,
			self._state,
			self._retry_available,
			frozenset(
				game_id
				for game_id in self._correction_revisions
				if game_id in self._games
			),
			MappingProxyType(dict(self._correction_revisions)),
			MappingProxyType(dict(self._correction_games)),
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


def _schedule_timer(delay: float, callback: Callable[[], None]) -> ScheduledCall:
	timer = threading.Timer(delay, callback)
	timer.daemon = True
	timer.start()
	return timer
