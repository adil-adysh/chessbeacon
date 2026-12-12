"""Project online account and game state into native control availability.

The online session snapshot and challenge lists are authoritative. These helpers keep
the dialog from inventing parallel rules for draw offers, resignation and challenge
actions.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..lichess.challenges import ChallengeSummary
from ..lichess.models import OnlineGameSnapshot

__all__ = [
	"ChallengeControls",
	"OnlineGameControls",
	"project_challenge_controls",
	"project_online_game_controls",
]

_ONLINE_GAME_ACTIVE_STATUS = "started"


@dataclass(frozen=True)
class ChallengeFilter:
	opponent: str = ""
	minimum_rating: int | None = None
	maximum_rating: int | None = None
	game_format: str | None = None
	rated: bool | None = None

	def matches(self, challenge: ChallengeSummary) -> bool:
		rating = challenge.opponent_rating
		return (
			self.opponent.casefold().strip() in challenge.opponent.casefold()
			and (self.minimum_rating is None or rating is not None and rating >= self.minimum_rating)
			and (self.maximum_rating is None or rating is not None and rating <= self.maximum_rating)
			and self.game_format in (None, challenge.time_control_type, challenge.speed)
			and self.rated in (None, challenge.rated)
		)


def format_challenge_row(challenge: ChallengeSummary, direction: str) -> str:
	parts = [f"{direction}: {challenge.opponent}"]
	if challenge.opponent_rating is not None:
		parts.append(f"rating {challenge.opponent_rating}")
	if challenge.speed:
		parts.append(challenge.speed.capitalize())
	if challenge.initial_seconds is not None and challenge.increment_seconds is not None:
		minutes, seconds = divmod(challenge.initial_seconds, 60)
		clock = f"{minutes}:{seconds:02d}" if seconds else f"{minutes} minutes"
		parts.append(f"{clock} plus {challenge.increment_seconds} seconds")
	elif challenge.time_control_type == "correspondence":
		if challenge.days_per_turn is not None:
			days = "day" if challenge.days_per_turn == 1 else "days"
			parts.append(f"{challenge.days_per_turn} {days} per turn")
	elif challenge.time_control_type == "unlimited":
		parts.append("No clock")
	parts.extend((challenge.variant.capitalize(), "rated" if challenge.rated else "casual"))
	return ", ".join(parts)


@dataclass(frozen=True)
class OnlineGameControls:
	offer_draw_visible: bool
	offer_draw_enabled: bool
	accept_draw_visible: bool
	accept_draw_enabled: bool
	decline_draw_visible: bool
	decline_draw_enabled: bool
	resign_visible: bool
	resign_enabled: bool


def project_online_game_controls(
	snapshot: OnlineGameSnapshot | None,
	*,
	connected: bool,
	busy: bool,
) -> OnlineGameControls:
	"""Derive draw and resignation affordances from the authoritative game snapshot."""
	active = (
		connected
		and snapshot is not None
		and snapshot.status == _ONLINE_GAME_ACTIVE_STATUS
	)
	if not active:
		return OnlineGameControls(
			offer_draw_visible=False,
			offer_draw_enabled=False,
			accept_draw_visible=False,
			accept_draw_enabled=False,
			decline_draw_visible=False,
			decline_draw_enabled=False,
			resign_visible=False,
			resign_enabled=False,
		)
	incoming_offer = (
		snapshot.draw_offered_by is not None
		and snapshot.draw_offered_by != snapshot.player_color
	)
	offer_available = snapshot.draw_offered_by is None and not busy
	return OnlineGameControls(
		offer_draw_visible=True,
		offer_draw_enabled=offer_available,
		accept_draw_visible=incoming_offer,
		accept_draw_enabled=incoming_offer and not busy,
		decline_draw_visible=incoming_offer,
		decline_draw_enabled=incoming_offer and not busy,
		resign_visible=True,
		resign_enabled=not busy,
	)


@dataclass(frozen=True)
class ChallengeControls:
	create_visible: bool
	create_enabled: bool
	accept_enabled: bool
	decline_enabled: bool
	cancel_enabled: bool


def project_challenge_controls(
	*,
	selected_challenge_id: str | None,
	incoming_challenge_ids: frozenset[str],
	outgoing_challenge_ids: frozenset[str],
	busy: bool,
	connected: bool = True,
) -> ChallengeControls:
	"""Bind challenge actions to a selection that belongs to the right direction."""
	selected = selected_challenge_id
	return ChallengeControls(
		create_visible=connected,
		create_enabled=connected and not busy,
		accept_enabled=not busy and selected is not None and selected in incoming_challenge_ids,
		decline_enabled=not busy and selected is not None and selected in incoming_challenge_ids,
		cancel_enabled=not busy and selected is not None and selected in outgoing_challenge_ids,
	)
