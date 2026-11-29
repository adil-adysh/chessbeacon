from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class OnlineSessionState(str, Enum):
	DISCONNECTED = "disconnected"
	AUTHENTICATING = "authenticating"
	CONNECTED = "connected"
	SEEKING = "seeking"
	CHALLENGING = "challenging"
	WAITING_FOR_GAME = "waitingForGame"
	PLAYING = "playing"
	RECONNECTING = "reconnecting"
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
	draw_offered_by: str | None\n