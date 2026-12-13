from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from uuid import uuid4


class OnlineSessionState(str, Enum):
	DISCONNECTED = "disconnected"
	AUTHENTICATING = "authenticating"
	CONNECTED = "connected"
	SEEKING = "seeking"
	CHALLENGING = "challenging"
	WAITING_FOR_GAME = "waitingForGame"
	PLAYING = "playing"
	RECONNECTING = "reconnecting"
	FINALIZING = "finalizing"
	COMPLETED = "completed"
	ERROR = "error"
	CLOSED = "closed"


class MoveSubmissionState(str, Enum):
	READY = "ready"
	SUBMITTING = "submitting"
	PENDING_CONFIRMATION = "pendingConfirmation"
	CONFIRMED = "confirmed"
	REJECTED = "rejected"


@dataclass(frozen=True)
class PendingMove:
	uci: str
	base_moves: tuple[str, ...]
	state: MoveSubmissionState
	request_id: str = ""


@dataclass(frozen=True)
class OnlineGameSnapshot:
	game_id: str
	player_color: str
	opponent: str
	variant: str
	rated: bool
	moves: tuple[str, ...]
	fen: str
	turn: str
	status: str
	winner: str | None
	draw_offered_by: str | None
	revision: int = 0
	initial_fen: str | None = None
	white_seconds: float | None = None
	black_seconds: float | None = None
	increment_seconds: float = 0.0
	takeback_offered_by: str | None = None
	opponent_gone: bool = False
	opponent_gone_claim_seconds: int | None = None
	opponent_id: str | None = None
	opponent_is_ai: bool = False


def new_move_request_id() -> str:
	return uuid4().hex
