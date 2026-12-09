"""Framework-independent contracts for locally presented chess clock readings."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ClockSource(str, Enum):
	ONLINE_BOARD = "onlineBoard"
	PUBLIC_SPECTATOR = "publicSpectator"
	ARENA_SPECTATOR = "arenaSpectator"
	OFFICIAL_BROADCAST = "officialBroadcast"


class ClockFreshness(str, Enum):
	FRESH = "fresh"
	ESTIMATED = "estimated"
	RETAINED = "retained"
	STALE = "stale"
	HISTORICAL = "historical"
	UNAVAILABLE = "unavailable"


class ClockState(str, Enum):
	UNAVAILABLE = "unavailable"
	WAITING = "waiting"
	RUNNING = "running"
	PAUSED = "paused"
	ESTIMATED = "estimated"
	STALE = "stale"
	RECONNECTING = "reconnecting"
	COMPLETED = "completed"
	CLOSED = "closed"


@dataclass(frozen=True)
class ClockHistoryEntry:
	"""A fixed pair of clock values recorded at one confirmed ply."""

	ply: int
	white_ms: int | None
	black_ms: int | None
	move_elapsed_ms: int | None = None

	def __post_init__(self) -> None:
		if not isinstance(self.ply, int) or isinstance(self.ply, bool) or self.ply < 0:
			raise ValueError("clock history ply must be a non-negative integer")
		for value in (self.white_ms, self.black_ms, self.move_elapsed_ms):
			if value is not None and (
				not isinstance(value, int) or isinstance(value, bool) or value < 0
			):
				raise ValueError("historical clock values must be non-negative integer milliseconds")


@dataclass(frozen=True)
class ClockMeasurement:
	"""One pair of server clock values, normalized to integer milliseconds.

	``received_at`` is in the local monotonic clock domain. A server timestamp, when
	available, remains a separate wall/server-clock value and is never subtracted from it.
	"""

	game_id: str
	white_ms: int | None
	black_ms: int | None
	active_color: str | None
	revision: int
	measurement_id: str
	received_at: float | None
	running: bool | None
	source: ClockSource
	freshness: ClockFreshness = ClockFreshness.FRESH
	server_timestamp_ms: int | None = None
	history_ply: int | None = None
	precision_ms: int = 1

	def __post_init__(self) -> None:
		if not isinstance(self.game_id, str) or not self.game_id:
			raise ValueError("clock game identity must not be empty")
		if not isinstance(self.measurement_id, str) or not self.measurement_id:
			raise ValueError("clock measurement identity must not be empty")
		for value in (self.white_ms, self.black_ms):
			if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
				raise ValueError("clock times must be non-negative integer milliseconds or unavailable")
		if self.active_color not in {None, "white", "black"}:
			raise ValueError("active clock color must be white, black, or unknown")
		if not isinstance(self.revision, int) or isinstance(self.revision, bool) or self.revision < 0:
			raise ValueError("clock revision must be a non-negative integer")
		if self.received_at is not None and self.received_at < 0:
			raise ValueError("monotonic receipt time must be non-negative")
		if self.running not in {None, True, False}:
			raise ValueError("clock running state must be true, false, or unknown")
		if self.server_timestamp_ms is not None and self.server_timestamp_ms < 0:
			raise ValueError("server timestamp must be non-negative")
		if self.history_ply is not None and self.history_ply < 0:
			raise ValueError("history ply must be non-negative")
		if self.precision_ms < 1:
			raise ValueError("clock precision must be at least one millisecond")


@dataclass(frozen=True)
class ClockReading:
	"""An atomic pair of current clock values and its provenance."""

	game_id: str
	white_ms: int | None
	black_ms: int | None
	active_color: str | None
	state: ClockState
	freshness: ClockFreshness
	source: ClockSource
	measurement_id: str
	received_at: float
	precision_ms: int
	history_ply: int | None = None
	server_timestamp_ms: int | None = None

	@property
	def estimated(self) -> bool:
		return self.freshness in {ClockFreshness.ESTIMATED, ClockFreshness.STALE, ClockFreshness.RETAINED}
