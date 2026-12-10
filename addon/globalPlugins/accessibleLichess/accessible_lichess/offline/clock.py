from __future__ import annotations

import math
import time
from collections.abc import Callable

from ..application.clock_models import (
	ClockAuthority,
	ClockFreshness,
	ClockReading,
	ClockSource,
	ClockState,
)
from ..sessions.models import ClockSnapshot


class GameClock:
	"""Monotonic, polling clock; callers own one wakeup mechanism per game session."""

	def __init__(
		self,
		initial_seconds: float,
		increment_seconds: float = 0,
		*,
		monotonic: Callable[[], float] = time.monotonic,
	):
		if (
			isinstance(initial_seconds, bool)
			or not isinstance(initial_seconds, (int, float))
			or not math.isfinite(initial_seconds)
			or initial_seconds <= 0
		):
			raise ValueError("Clock initial time must be a finite number greater than zero")
		if (
			isinstance(increment_seconds, bool)
			or not isinstance(increment_seconds, (int, float))
			or not math.isfinite(increment_seconds)
			or increment_seconds < 0
		):
			raise ValueError("Clock increment must be a finite non-negative number")
		self._remaining = {"white": float(initial_seconds), "black": float(initial_seconds)}
		self._increment_seconds = float(increment_seconds)
		self._monotonic = monotonic
		self._active_side: str | None = None
		self._paused = True
		self._started_at: float | None = None
		self._expired_side: str | None = None
		self._reported_flag = False

	def start(self, side: str) -> None:
		self._validate_side(side)
		if self._active_side is not None:
			raise RuntimeError("Clock has already started")
		self._active_side = side
		self._paused = False
		self._started_at = self._monotonic()

	def switch_turn(self, next_side: str) -> bool:
		"""Switch active side and award increment if the active player has not flagged."""
		self._validate_side(next_side)
		now = self._monotonic()
		self._sync(now)
		if self._expired_side is not None:
			return False
		if self._active_side is not None:
			self._remaining[self._active_side] += self._increment_seconds
		self._active_side = next_side
		self._paused = False
		self._started_at = now
		return True

	def pause(self) -> None:
		self._sync()
		self._paused = True
		self._started_at = None

	def resume(self) -> None:
		if self._active_side is None or self._expired_side is not None:
			return
		if self._paused:
			self._paused = False
			self._started_at = self._monotonic()

	def remaining(self, side: str) -> float:
		self._validate_side(side)
		self._sync()
		return self._remaining[side]

	def snapshot(self) -> ClockSnapshot:
		self._sync()
		return ClockSnapshot(
			white_seconds=self._remaining["white"],
			black_seconds=self._remaining["black"],
			active_side=self._active_side,
			paused=self._paused,
			increment_seconds=self._increment_seconds,
		)

	def reading(self, *, game_id: str = "offline", completed: bool = False) -> ClockReading:
		"""Return one atomic :class:`ClockReading` using a single monotonic sample."""
		now = self._monotonic()
		self._sync(now)
		white_ms = max(0, round(self._remaining["white"] * 1000))
		black_ms = max(0, round(self._remaining["black"] * 1000))
		if completed or self._expired_side is not None:
			state = ClockState.COMPLETED
		elif self._paused:
			state = ClockState.PAUSED
		else:
			state = ClockState.RUNNING
		return ClockReading(
			game_id=game_id,
			white_ms=white_ms,
			black_ms=black_ms,
			active_color=self._active_side if state is ClockState.RUNNING else None,
			state=state,
			freshness=ClockFreshness.FRESH,
			source=ClockSource.OFFLINE_LOCAL,
			measurement_id=f"{game_id}:{white_ms}:{black_ms}:{state.value}",
			received_at=now,
			precision_ms=100,
			authority=ClockAuthority.LOCAL_AUTHORITATIVE,
			confirmed_white_ms=white_ms,
			confirmed_black_ms=black_ms,
			observation_age_ms=0,
		)

	def restore(self, snapshot: ClockSnapshot) -> None:
		if not isinstance(snapshot, ClockSnapshot):
			raise TypeError("Clock must be restored from a ClockSnapshot")
		self._remaining = {"white": snapshot.white_seconds, "black": snapshot.black_seconds}
		self._increment_seconds = snapshot.increment_seconds
		self._active_side = snapshot.active_side
		self._paused = True
		self._started_at = None
		self._expired_side = None
		self._reported_flag = False

	def flag_fallen(self) -> str | None:
		self._sync()
		if self._expired_side is None or self._reported_flag:
			return None
		self._reported_flag = True
		return self._expired_side

	@staticmethod
	def _validate_side(side: str) -> None:
		if side not in ("white", "black"):
			raise ValueError("Clock side must be white or black")

	def _sync(self, now: float | None = None) -> None:
		if self._paused or self._active_side is None or self._started_at is None:
			return
		current = self._monotonic() if now is None else now
		elapsed = max(0.0, current - self._started_at)
		self._started_at = current
		self._remaining[self._active_side] = max(0.0, self._remaining[self._active_side] - elapsed)
		if self._remaining[self._active_side] == 0:
			self._expired_side = self._active_side
			self._paused = True
			self._started_at = None
