"""Immutable online activity facts aggregated from existing authorities."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ..lichess.models import MoveSubmissionState, OnlineSessionState
from .interaction_mode import InteractionMode

__all__ = [
	"AccountActivityState",
	"GameLifecycle",
	"GameOrigin",
	"MatchmakingState",
	"OnlineActivitySnapshot",
	"OnlineSurface",
]


class AccountActivityState(str, Enum):
	SIGNED_OUT = "signed_out"
	CONNECTING = "connecting"
	SYNCHRONIZING = "synchronizing"
	READY = "ready"
	RECONNECTING = "reconnecting"
	FAILED = "failed"


class GameLifecycle(str, Enum):
	NONE = "none"
	CONNECTING = "connecting"
	ACTIVE = "active"
	FINALIZING = "finalizing"
	COMPLETED = "completed"


class GameOrigin(str, Enum):
	"""How the open game was created, for contextual post-game actions."""

	UNKNOWN = "unknown"
	MATCHMAKING = "matchmaking"
	CHALLENGE = "challenge"
	COMPUTER = "computer"
	RESUMED = "resumed"


class MatchmakingState(str, Enum):
	IDLE = "idle"
	CONFIGURING = "configuring"
	SEARCHING = "searching"
	CANCELING = "canceling"
	MATCH_FOUND = "match_found"
	FAILED = "failed"


class OnlineSurface(str, Enum):
	PLAY_ONLINE = "online"
	REVIEW_ANALYZE = "reviewAnalyze"
	OTHER = "other"


@dataclass(frozen=True)
class OnlineActivitySnapshot:
	"""A validated point-in-time join; services remain the owners of mutable state."""

	account: AccountActivityState
	authenticated: bool
	current_activity: OnlineSurface
	game: GameLifecycle
	selected_game_id: str | None
	current_game_id: str | None
	game_connection: OnlineSessionState | None
	matchmaking: MatchmakingState
	has_position_source: bool
	historical_position: bool
	interaction_mode: InteractionMode
	player_color: str | None
	turn: str | None
	pending_move: MoveSubmissionState | None
	pending_action: str | None
	draw_offer_by: str | None
	challenge_repository_fresh: bool
	active_games_fresh: bool
	policy_allows_move: bool
	position_source_id: str | None = None
	game_result: str | None = None
	can_export_completed_game: bool = False
	policy_allows_analysis: bool = False
	final_sync_pending: bool = False
	completed_export_pending: bool = False
	game_origin: GameOrigin = GameOrigin.UNKNOWN
	review_available: bool = False
	rematch_available: bool = False
	find_another_available: bool = False
	follow_opponent_available: bool = False
	open_game_page_available: bool = False
	opponent_gone: bool = False
	claim_eligible: bool = False

	def __post_init__(self) -> None:
		if self.account is AccountActivityState.READY and not self.authenticated:
			raise ValueError("A ready account must be authenticated")
		if self.account is AccountActivityState.SIGNED_OUT and self.authenticated:
			raise ValueError("A signed-out account cannot be authenticated")
		if self.game in {GameLifecycle.ACTIVE, GameLifecycle.COMPLETED} and not self.has_position_source:
			raise ValueError("A tracked online game requires its position source")
		if self.game is GameLifecycle.NONE and self.current_game_id is not None:
			raise ValueError("A current game identity requires a game lifecycle")
		if self.game is not GameLifecycle.NONE and not self.current_game_id:
			raise ValueError("A tracked game requires its identity")
		if self.game is GameLifecycle.NONE and self.game_connection is not None:
			raise ValueError("A game connection requires a tracked game")
		if not self.has_position_source and self.position_source_id is not None:
			raise ValueError("A position source identity requires a position source")
		if self.has_position_source and not self.position_source_id:
			raise ValueError("An online position source requires its identity")
		if self.game is GameLifecycle.COMPLETED and not self.game_result:
			raise ValueError("A completed game requires its authoritative result")
		if self.player_color not in {None, "white", "black"} or self.turn not in {None, "white", "black"}:
			raise ValueError("Online player color and turn must be white or black")
		if self.draw_offer_by not in {None, "white", "black"}:
			raise ValueError("Draw offer identity must be white or black")
		if any((
			self.review_available,
			self.rematch_available,
			self.find_another_available,
			self.follow_opponent_available,
			self.open_game_page_available,
		)) and self.game is not GameLifecycle.COMPLETED:
			raise ValueError("Post-game actions require a completed game")

	@property
	def player_to_move(self) -> bool:
		return self.player_color is not None and self.player_color == self.turn
