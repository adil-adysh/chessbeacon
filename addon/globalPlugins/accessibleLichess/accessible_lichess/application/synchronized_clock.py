"""Monotonic extrapolation for server-measured clocks."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from time import monotonic

from .clock_models import (
	ClockFreshness,
	ClockMeasurement,
	ClockReading,
	ClockState,
	compute_remaining_ms,
)


class SynchronizedClock:
	"""Own a single remote game's clock baseline and produce atomic local estimates.

	This service never declares a game result. Reaching zero clamps only the displayed
	estimate; callers still need an authoritative server state to finish a game.
	"""

	def __init__(self, *, monotonic: Callable[[], float] = monotonic):
		self._monotonic = monotonic
		self._lock = threading.RLock()
		self._measurement: ClockMeasurement | None = None
		self._lifecycle: ClockState | None = None
		self._confirmed_white_ms: int | None = None
		self._confirmed_black_ms: int | None = None

	def synchronize(self, measurement: ClockMeasurement) -> bool:
		"""Accept a fresh measurement, rejecting replays, stale corrections and post-terminal updates."""
		if not isinstance(measurement, ClockMeasurement):
			raise TypeError("measurement must be a ClockMeasurement")
		now = self._monotonic()
		with self._lock:
			if self._lifecycle is ClockState.CLOSED:
				return False
			previous = self._measurement
			same_game = previous is not None and (
				previous.game_id == measurement.game_id and previous.source is measurement.source
			)
			if same_game and self._lifecycle is ClockState.COMPLETED:
				return False
			if same_game and previous is not None:
				if measurement.revision < previous.revision:
					return False
				if measurement.measurement_id == previous.measurement_id:
					return False
				recovered_freshness = (
					previous.freshness in {ClockFreshness.STALE, ClockFreshness.RETAINED}
					and measurement.freshness in {ClockFreshness.FRESH, ClockFreshness.ESTIMATED}
				)
				if (
					not recovered_freshness
					and measurement.revision == previous.revision
					and measurement.white_ms == previous.white_ms
					and measurement.black_ms == previous.black_ms
					and measurement.active_color == previous.active_color
					and measurement.running == previous.running
				):
					return False
			elif previous is not None:
				self._lifecycle = None
			stored = replace(
				measurement,
				received_at=now if measurement.received_at is None else measurement.received_at,
			)
			self._measurement = stored
			self._confirmed_white_ms = stored.white_ms
			self._confirmed_black_ms = stored.black_ms
			self._lifecycle = None
			return True

	@property
	def measurement(self) -> ClockMeasurement | None:
		with self._lock:
			return self._measurement

	def reading(self) -> ClockReading | None:
		"""Return both clock values from one monotonic sample."""
		with self._lock:
			measurement = self._measurement
			if measurement is None:
				return None
			now = self._monotonic()
			received_at = measurement.received_at if measurement.received_at is not None else now
			elapsed_ms = max(0, int((now - received_at) * 1000))
			can_decrement = (
				measurement.running is True
				and measurement.active_color is not None
				and measurement.freshness in {ClockFreshness.FRESH, ClockFreshness.ESTIMATED}
				and self._lifecycle not in {
					ClockState.PAUSED,
					ClockState.COMPLETED,
					ClockState.CLOSED,
					ClockState.STALE,
					ClockState.RECONNECTING,
				}
			)
			white_ms = measurement.white_ms
			black_ms = measurement.black_ms
			if can_decrement and measurement.active_color == "white":
				white_ms = compute_remaining_ms(white_ms, elapsed_ms)
			elif can_decrement and measurement.active_color == "black":
				black_ms = compute_remaining_ms(black_ms, elapsed_ms)
			state = self._state_locked(measurement)
			return ClockReading(
				game_id=measurement.game_id,
				white_ms=white_ms,
				black_ms=black_ms,
				active_color=measurement.active_color,
				state=state,
				freshness=measurement.freshness,
				source=measurement.source,
				measurement_id=measurement.measurement_id,
				received_at=received_at,
				precision_ms=measurement.precision_ms,
				history_ply=measurement.history_ply,
				server_timestamp_ms=measurement.server_timestamp_ms,
				confirmed_white_ms=self._confirmed_white_ms,
				confirmed_black_ms=self._confirmed_black_ms,
				observation_age_ms=elapsed_ms,
			)

	def mark_disconnected(self) -> None:
		self.mark_stale()

	def mark_stale(self) -> None:
		self._mark_connection_lost(ClockState.STALE)

	def mark_reconnecting(self) -> None:
		self._mark_connection_lost(ClockState.RECONNECTING)

	def _mark_connection_lost(self, state: ClockState) -> None:
		with self._lock:
			measurement = self._measurement
			if measurement is None:
				return
			if self._lifecycle in {ClockState.COMPLETED, ClockState.CLOSED}:
				return
			now = self._monotonic()
			received_at = measurement.received_at if measurement.received_at is not None else now
			elapsed_ms = max(0, int((now - received_at) * 1000))
			white_ms, black_ms = measurement.white_ms, measurement.black_ms
			if (
				measurement.running is True
				and measurement.freshness in {ClockFreshness.FRESH, ClockFreshness.ESTIMATED}
				and self._lifecycle not in {ClockState.STALE, ClockState.RECONNECTING, ClockState.PAUSED}
			):
				if measurement.active_color == "white":
					white_ms = compute_remaining_ms(white_ms, elapsed_ms)
				elif measurement.active_color == "black":
					black_ms = compute_remaining_ms(black_ms, elapsed_ms)
			# Freeze the estimate at disconnection while preserving confirmed_white_ms/black_ms separately.
			self._measurement = replace(
				measurement,
				white_ms=white_ms,
				black_ms=black_ms,
				received_at=now,
				freshness=ClockFreshness.STALE,
				running=False,
			)
			self._lifecycle = state

	def pause(self) -> None:
		self._freeze(ClockState.PAUSED)

	def finish(self) -> None:
		self._freeze(ClockState.COMPLETED)

	def close(self) -> None:
		self._freeze(ClockState.CLOSED)

	def reset(self) -> None:
		with self._lock:
			self._measurement = None
			self._lifecycle = None
			self._confirmed_white_ms = None
			self._confirmed_black_ms = None

	def _freeze(self, state: ClockState) -> None:
		with self._lock:
			measurement = self._measurement
			if measurement is None:
				self._lifecycle = state
				return
			if self._lifecycle is ClockState.COMPLETED and state is ClockState.COMPLETED:
				return
			now = self._monotonic()
			received_at = measurement.received_at if measurement.received_at is not None else now
			elapsed_ms = max(0, int((now - received_at) * 1000))
			white_ms, black_ms = measurement.white_ms, measurement.black_ms
			if (
				measurement.running is True
				and measurement.freshness in {ClockFreshness.FRESH, ClockFreshness.ESTIMATED}
				and self._lifecycle not in {ClockState.STALE, ClockState.RECONNECTING, ClockState.PAUSED}
			):
				if measurement.active_color == "white":
					white_ms = compute_remaining_ms(white_ms, elapsed_ms)
				elif measurement.active_color == "black":
					black_ms = compute_remaining_ms(black_ms, elapsed_ms)
			self._measurement = replace(
				measurement,
				white_ms=white_ms,
				black_ms=black_ms,
				received_at=now,
				running=False,
			)
			self._lifecycle = state

	def _state_locked(self, measurement: ClockMeasurement) -> ClockState:
		if self._lifecycle is not None:
			return self._lifecycle
		if measurement.freshness is ClockFreshness.STALE:
			return ClockState.STALE
		if measurement.running is None:
			return ClockState.WAITING
		if not measurement.running:
			return ClockState.PAUSED
		if measurement.active_color is None or measurement.freshness in {
			ClockFreshness.ESTIMATED,
			ClockFreshness.RETAINED,
			ClockFreshness.HISTORICAL,
		}:
			return ClockState.ESTIMATED
		return ClockState.RUNNING
