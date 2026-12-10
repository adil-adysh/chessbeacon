"""Authoritative, UI-independent state for one official broadcast round."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from time import monotonic
from types import MappingProxyType
from typing import Protocol

from ..application.broadcast_models import (
	BroadcastGame,
	BroadcastGameSummary,
	BroadcastRoundDetails,
	classify_broadcast_update,
)
from ..application.clock_models import ClockFreshness, ClockMeasurement, ClockSource
from ..application.synchronized_clock import SynchronizedClock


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
		self._clocks: dict[str, SynchronizedClock] = {}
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

	def clock_reading(self, game_id: str):
		"""Read one game's current clock estimate without owning per-game timers."""
		with self._lock:
			clock = self._clocks.get(game_id)
		return clock.reading() if clock is not None else None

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
			self._reset_corrections_locked()
			self._clear_correction_lineage_locked()
			for game in games:
				game_id = getattr(game, "game_id", None)
				if not isinstance(game_id, str) or not game_id:
					continue
				self._revision += 1
				installed = replace(game, revision=self._revision)
				self._games[game_id] = installed
				self._initialize_completed_clock_locked(installed)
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
			self._update_clock_locked(accepted, previous, None)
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
					self._update_clock_locked(accepted, previous, event)
					self._state = BroadcastRoundConnectionState.CONNECTED
					self._retry_available = False
				elif kind in {"connected", "reconnected"}:
					self._state = BroadcastRoundConnectionState.CONNECTED
					self._retry_available = False
				elif kind == "reconnecting":
					self._state = BroadcastRoundConnectionState.RECONNECTING
					self._mark_clocks_stale_locked(reconnecting=True)
				elif kind == "complete":
					self._state = BroadcastRoundConnectionState.COMPLETED
					self._retry_available = True
				elif kind == "error":
					self._state = BroadcastRoundConnectionState.DISCONNECTED
					self._retry_available = True
					self._mark_clocks_stale_locked()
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
			self._mark_clocks_stale_locked()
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
			self._mark_clocks_closed_locked()
			self._retry_available = False
			snapshot = self._publish_locked()
		if service is not None:
			service.close(join_timeout=0)
		self._notify(snapshot)

	def _reconcile_clock_locked(self, game: BroadcastGame) -> None:
		"""Re-anchor the broadcast estimate to a corrected authoritative history."""
		game_id = game.game_id
		clock = self._clocks.get(game_id)
		white_cs, black_cs = game.white_clock_centiseconds, game.black_clock_centiseconds
		if game.result not in (None, "*"):
			if clock is None:
				self._initialize_completed_clock_locked(game)
			else:
				clock.finish()
			return
		if white_cs is None or black_cs is None:
			if clock is not None:
				clock.mark_stale()
			return
		if clock is None:
			clock = self._clocks[game_id] = SynchronizedClock(monotonic=self._clock)
		turn = game.fen.split()[1:2]
		active_color = "white" if turn == ["w"] else "black" if turn == ["b"] else None
		if active_color is None:
			clock.mark_stale()
			return
		clock.synchronize(
			ClockMeasurement(
				game_id=game_id,
				white_ms=white_cs * 10,
				black_ms=black_cs * 10,
				active_color=active_color,
				revision=self._revision,
				measurement_id=f"{game_id}:correction:{self._revision}:{len(game.uci_moves)}",
				received_at=self._clock(),
				running=True,
				source=ClockSource.OFFICIAL_BROADCAST,
				freshness=ClockFreshness.ESTIMATED,
				history_ply=len(game.uci_moves),
				precision_ms=10,
			)
		)

	def _initialize_completed_clock_locked(self, game: object) -> None:
		game_id = getattr(game, "game_id", None)
		if not isinstance(game_id, str) or not game_id:
			return
		white_cs = getattr(game, "white_clock_centiseconds", None)
		black_cs = getattr(game, "black_clock_centiseconds", None)
		white_ms = white_cs * 10 if isinstance(white_cs, int) and white_cs >= 0 else None
		black_ms = black_cs * 10 if isinstance(black_cs, int) and black_cs >= 0 else None
		history = tuple(getattr(game, "clock_history", ()))
		if white_ms is None and black_ms is None and history:
			last = history[-1]
			white_ms = getattr(last, "white_ms", None)
			black_ms = getattr(last, "black_ms", None)
		if white_ms is None and black_ms is None:
			return
		moves = tuple(getattr(game, "uci_moves", ()))
		clock = self._clocks[game_id] = SynchronizedClock(monotonic=self._clock)
		clock.synchronize(
			ClockMeasurement(
				game_id=game_id,
				white_ms=white_ms,
				black_ms=black_ms,
				active_color=None,
				revision=getattr(game, "revision", self._revision),
				measurement_id=f"{game_id}:completed:{len(moves)}:{white_ms}:{black_ms}",
				received_at=self._clock(),
				running=False,
				source=ClockSource.OFFICIAL_BROADCAST,
				freshness=ClockFreshness.RETAINED,
				history_ply=len(moves),
				precision_ms=10,
			)
		)
		clock.finish()

	def _update_clock_locked(self, game: object, previous: object | None, event: object | None) -> None:
		game_id = getattr(game, "game_id", None)
		if not isinstance(game_id, str):
			return
		clock = self._clocks.get(game_id)
		completed = getattr(game, "result", None) not in (None, "*")
		white_centiseconds = getattr(game, "white_clock_centiseconds", None)
		black_centiseconds = getattr(game, "black_clock_centiseconds", None)
		moves = tuple(getattr(game, "uci_moves", ()))
		previous_moves = tuple(getattr(previous, "uci_moves", ())) if previous is not None else ()
		new_move = (
			previous is not None
			and len(moves) > len(previous_moves)
			and moves[: len(previous_moves)] == previous_moves
		)
		if white_centiseconds is None and black_centiseconds is None:
			if completed and clock is not None:
				clock.finish()
			elif clock is not None and new_move:
				clock.mark_stale()
			return
		if clock is None:
			clock = self._clocks[game_id] = SynchronizedClock(monotonic=self._clock)
		prior = clock.measurement
		white_ms = white_centiseconds * 10 if white_centiseconds is not None else (
			prior.white_ms if prior is not None else None
		)
		black_ms = black_centiseconds * 10 if black_centiseconds is not None else (
			prior.black_ms if prior is not None else None
		)
		fen_parts = getattr(game, "fen", "").split()
		turn = fen_parts[1] if len(fen_parts) > 1 else None
		# A live broadcast game is on the clock for the side to move, whether or not
		# this update also moved. The PGN annotations are the remaining times at the
		# last move, so the countdown runs from when the running side's measurement
		# was first seen; a new measurement of that same value (or a move) rebases
		# it. Repeated identical updates keep their measurement identity and do not
		# restart it, and an update that only changes the paused side's clock keeps
		# the running side's anchor, so the countdown never jumps back up.
		active_color = None
		if not completed and turn in {"w", "b"}:
			active_color = "white" if turn == "w" else "black"
		running = False if completed else (True if active_color is not None else None)
		received_at = getattr(event, "received_at", None) if event is not None else None
		if not isinstance(received_at, (int, float)) or isinstance(received_at, bool):
			received_at = self._clock()
		if prior is not None and active_color is not None and prior.active_color == active_color:
			prior_active_ms = prior.white_ms if active_color == "white" else prior.black_ms
			new_active_ms = white_ms if active_color == "white" else black_ms
			if prior_active_ms == new_active_ms and prior.received_at is not None:
				received_at = prior.received_at
		measurement_id = f"{game_id}:{len(moves)}:{white_ms}:{black_ms}"
		clock.synchronize(
			ClockMeasurement(
				game_id=game_id,
				white_ms=white_ms,
				black_ms=black_ms,
				active_color=active_color,
				revision=getattr(game, "revision", self._revision),
				measurement_id=measurement_id,
				received_at=float(received_at),
				running=running,
				source=ClockSource.OFFICIAL_BROADCAST,
				freshness=(
					ClockFreshness.RETAINED if active_color is None else ClockFreshness.ESTIMATED
				),
				history_ply=len(moves),
				precision_ms=10,
			)
		)
		if completed:
			clock.finish()

	def _mark_clocks_stale_locked(self, *, reconnecting: bool = False) -> None:
		for clock in self._clocks.values():
			if reconnecting:
				clock.mark_reconnecting()
			else:
				clock.mark_disconnected()

	def _mark_clocks_closed_locked(self) -> None:
		for clock in self._clocks.values():
			clock.close()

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

	def _has_live_clock_games_locked(self) -> bool:
		for game in self._games.values():
			if getattr(game, "result", None) not in (None, "*"):
				continue
			if getattr(game, "white_clock_centiseconds", None) is None and getattr(
				game, "black_clock_centiseconds", None
			) is None:
				continue
			return True
		return False

	def _arm_detail_refresh_locked(self, delay: float) -> None:
		"""Schedule the next round-detail clock read, which supplies server think time."""
		if (
			self._details_loader is None
			or self._executor is None
			or self._detail_in_flight
			or self._detail_timer is not None
			or self._state in {BroadcastRoundConnectionState.CLOSED, BroadcastRoundConnectionState.INACTIVE}
			or not self._has_live_clock_games_locked()
		):
			return
		generation = self._generation
		schedule = getattr(self._scheduler, "schedule", self._scheduler)
		self._detail_timer = schedule(max(0.0, delay), lambda: self._begin_detail_refresh(generation))

	def _begin_detail_refresh(self, generation: int) -> None:
		with self._lock:
			self._detail_timer = None
			if (
				generation != self._generation
				or self._detail_in_flight
				or self._state in {BroadcastRoundConnectionState.CLOSED, BroadcastRoundConnectionState.INACTIVE}
				or not self._has_live_clock_games_locked()
				or self._client is None
				or self._round_id is None
				or self._executor is None
				or self._details_loader is None
			):
				return
			client, account_id, round_id = self._client, self._account_id, self._round_id
			loader, executor = self._details_loader, self._executor
			self._detail_in_flight = True

		def load_details() -> object:
			return loader(client, account_id, round_id)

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
			if error is None and isinstance(details, BroadcastRoundDetails):
				changed = self._apply_round_details_locked(details)
			self._arm_detail_refresh_locked(self._details_interval)
			snapshot = self._publish_locked() if changed else None
		if snapshot is not None:
			self._notify(snapshot)

	def _apply_round_details_locked(self, details: BroadcastRoundDetails) -> bool:
		"""Re-anchor live broadcast clocks from the server's own elapsed think time."""
		changed = False
		for summary in details.games:
			if not isinstance(summary, BroadcastGameSummary):
				continue
			game = self._games.get(summary.game_id)
			if not isinstance(game, BroadcastGame) or game.result not in (None, "*"):
				continue
			think = summary.think_time_seconds
			if think is None:
				continue
			# A stale detail response must never roll the clock back to an earlier move.
			if game.uci_moves and summary.last_move != game.uci_moves[-1]:
				continue
			white_ms = (
				summary.white_clock_centiseconds * 10
				if summary.white_clock_centiseconds is not None
				else None
			)
			black_ms = (
				summary.black_clock_centiseconds * 10
				if summary.black_clock_centiseconds is not None
				else None
			)
			turn = getattr(game, "fen", "").split()[1:2]
			active_color = "white" if turn == ["w"] else "black" if turn == ["b"] else None
			if active_color is None:
				continue
			active_ms = white_ms if active_color == "white" else black_ms
			if active_ms is None:
				continue
			elapsed_ms = think * 1000
			if active_color == "white":
				white_ms = max(0, active_ms - elapsed_ms)
			else:
				black_ms = max(0, active_ms - elapsed_ms)
			clock = self._clocks.get(summary.game_id)
			if clock is None:
				clock = self._clocks[summary.game_id] = SynchronizedClock(monotonic=self._clock)
			measurement_id = (
				f"{summary.game_id}:details:"
				f"{game.uci_moves[-1] if game.uci_moves else '-'}:"
				f"{summary.white_clock_centiseconds}:{summary.black_clock_centiseconds}:{think}"
			)
			if clock.synchronize(
				ClockMeasurement(
					game_id=summary.game_id,
					white_ms=white_ms,
					black_ms=black_ms,
					active_color=active_color,
					revision=self._revision,
					measurement_id=measurement_id,
					received_at=self._clock(),
					running=True,
					source=ClockSource.OFFICIAL_BROADCAST,
					freshness=ClockFreshness.ESTIMATED,
					history_ply=len(game.uci_moves),
					precision_ms=10,
				)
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
					self._reconcile_clock_locked(accepted)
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
