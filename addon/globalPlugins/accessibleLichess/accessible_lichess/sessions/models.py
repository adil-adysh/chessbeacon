from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum

from ..chess_core.board import BoardState, MoveRecord


class SessionType(str, Enum):
	OFFLINE = "offline"
	ONLINE = "online"


class SessionStatus(str, Enum):
	ACTIVE = "active"
	PAUSED = "paused"
	ENGINE_ERROR = "engineError"
	COMPLETED = "completed"
	CLOSED = "closed"


class PlayerKind(str, Enum):
	HUMAN = "human"
	ENGINE = "engine"


class SessionAction(str, Enum):
	PAUSE = "pause"
	RESUME = "resume"
	RESTART = "restart"
	UNDO = "undo"
	RESIGN = "resign"
	CLAIM_DRAW = "claimDraw"
	RETRY_ENGINE = "retryEngine"
	CLOSE = "close"


@dataclass(frozen=True)
class PlayerRole:
	color: str
	kind: PlayerKind
	name: str

	def __post_init__(self) -> None:
		if self.color not in ("white", "black"):
			raise ValueError("Player color must be white or black")
		if not isinstance(self.kind, PlayerKind):
			object.__setattr__(self, "kind", PlayerKind(self.kind))
		if not self.name.strip():
			raise ValueError("Player name must not be empty")


@dataclass(frozen=True)
class GameResult:
	result: str
	termination: str
	winner: str | None = None

	def __post_init__(self) -> None:
		if self.result not in ("1-0", "0-1", "1/2-1/2"):
			raise ValueError("Game result must be decisive or a draw")
		if self.winner not in (None, "white", "black"):
			raise ValueError("Winner must be white, black, or None")
		if not self.termination:
			raise ValueError("Termination must not be empty")
		expected_winner = {"1-0": "white", "0-1": "black", "1/2-1/2": None}[self.result]
		if self.winner != expected_winner:
			raise ValueError("Winner must match the recorded game result")


@dataclass(frozen=True)
class ClockSnapshot:
	white_seconds: float
	black_seconds: float
	active_side: str | None
	paused: bool
	increment_seconds: float = 0

	def __post_init__(self) -> None:
		for name, seconds in (
			("white_seconds", self.white_seconds),
			("black_seconds", self.black_seconds),
			("increment_seconds", self.increment_seconds),
		):
			if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds):
				raise ValueError(f"Clock {name} must be a finite number")
		if self.white_seconds < 0 or self.black_seconds < 0:
			raise ValueError("Remaining clock times cannot be negative")
		if self.active_side not in (None, "white", "black"):
			raise ValueError("Active side must be white, black, or None")
		if self.increment_seconds < 0:
			raise ValueError("Clock increment cannot be negative")


@dataclass(frozen=True)
class SessionSnapshot:
	session_id: str
	session_type: SessionType
	position_revision: int
	initial_fen: str
	fen: str
	move_uci: tuple[str, ...]
	move_history: tuple[MoveRecord, ...]
	white: PlayerRole
	black: PlayerRole
	turn: str
	status: SessionStatus
	result: GameResult | None
	actions: frozenset[SessionAction]
	clock: ClockSnapshot | None = None

	def __post_init__(self) -> None:
		if self.position_revision < 0:
			raise ValueError("Position revision cannot be negative")
		if self.turn not in ("white", "black"):
			raise ValueError("Turn must be white or black")
		object.__setattr__(self, "session_type", SessionType(self.session_type))
		object.__setattr__(self, "status", SessionStatus(self.status))
		object.__setattr__(self, "move_uci", tuple(self.move_uci))
		object.__setattr__(self, "move_history", tuple(self.move_history))
		object.__setattr__(self, "actions", frozenset(SessionAction(action) for action in self.actions))

	def to_board_state(self) -> BoardState:
		board = BoardState(self.initial_fen)
		for uci in self.move_uci:
			board.push_uci(uci)
		if board.fen != self.fen:
			raise ValueError("Session snapshot move history does not match its current position")
		return board


@dataclass(frozen=True)
class SessionEvent:
	session_id: str
	position_revision: int


@dataclass(frozen=True)
class MoveAccepted(SessionEvent):
	request_id: str
	move: MoveRecord


@dataclass(frozen=True)
class MoveRejected(SessionEvent):
	request_id: str
	reason: str


@dataclass(frozen=True)
class PositionChanged(SessionEvent):
	snapshot: SessionSnapshot | None = None


@dataclass(frozen=True)
class GameEnded(SessionEvent):
	result: GameResult


@dataclass(frozen=True)
class ClockWarning(SessionEvent):
	side: str
	threshold_seconds: int


@dataclass(frozen=True)
class ClockExpired(SessionEvent):
	side: str
	result: GameResult


@dataclass(frozen=True)
class EngineError(SessionEvent):
	request_id: str
	message: str
	retryable: bool = True


@dataclass(frozen=True)
class SessionClosed(SessionEvent):
	pass
