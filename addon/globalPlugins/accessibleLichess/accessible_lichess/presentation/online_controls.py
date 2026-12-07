"""Project online account and game state into native control availability.

The online session snapshot and challenge lists are authoritative. These helpers keep
the dialog from inventing parallel rules for draw offers, resignation and challenge
actions.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..lichess.models import OnlineGameSnapshot

__all__ = [
	"ChallengeControls",
	"OnlineGameControls",
	"project_challenge_controls",
	"project_online_game_controls",
]

_ONLINE_GAME_ACTIVE_STATUS = "started"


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
