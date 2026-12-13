"""Central notification permissions and priority for online chess events.

Preferences are deliberately conservative: game-critical events always speak,
challenges and offers speak by default, and followed-player presence is silent
until the user opts in. Presence is additionally suppressed during the user's
own active game and during the initial synchronization so opening Friends does
not produce a burst of "now online" announcements.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from dataclasses import dataclass
from enum import Enum

__all__ = [
	"NotificationKind",
	"NotificationPreferences",
	"NotificationPreferencesStore",
	"NotificationPriority",
	"priority_for",
	"should_notify",
]


class NotificationKind(str, Enum):
	INCOMING_CHALLENGE = "incomingChallenge"
	CHALLENGE_ACCEPTED = "challengeAccepted"
	CHALLENGE_DECLINED = "challengeDeclined"
	GAME_START = "gameStart"
	OPPONENT_MOVE = "opponentMove"
	OPPONENT_DISCONNECT = "opponentDisconnect"
	DRAW_OFFER = "drawOffer"
	TAKEBACK_OFFER = "takebackOffer"
	REMATCH_REQUEST = "rematchRequest"
	CORRESPONDENCE_TURN = "correspondenceTurn"
	FRIEND_ONLINE = "friendOnline"
	FRIEND_PLAYING = "friendPlaying"


class NotificationPriority(str, Enum):
	"""Speech priority classes, mapped to NVDA priorities by the UI layer."""

	CRITICAL = "critical"
	HIGH = "high"
	NORMAL = "normal"
	LOW = "low"
	SILENT = "silent"


@dataclass(frozen=True)
class NotificationPreferences:
	incoming_challenge: bool = True
	challenge_accepted: bool = True
	challenge_declined: bool = True
	game_start: bool = True
	opponent_move: bool = True
	opponent_disconnect: bool = True
	draw_offer: bool = True
	takeback_offer: bool = True
	rematch_request: bool = True
	correspondence_turn: bool = True
	friend_online: bool = False
	friend_playing: bool = False


_PREFERENCE_FOR_KIND = {
	NotificationKind.INCOMING_CHALLENGE: "incoming_challenge",
	NotificationKind.CHALLENGE_ACCEPTED: "challenge_accepted",
	NotificationKind.CHALLENGE_DECLINED: "challenge_declined",
	NotificationKind.GAME_START: "game_start",
	NotificationKind.OPPONENT_MOVE: "opponent_move",
	NotificationKind.OPPONENT_DISCONNECT: "opponent_disconnect",
	NotificationKind.DRAW_OFFER: "draw_offer",
	NotificationKind.TAKEBACK_OFFER: "takeback_offer",
	NotificationKind.REMATCH_REQUEST: "rematch_request",
	NotificationKind.CORRESPONDENCE_TURN: "correspondence_turn",
	NotificationKind.FRIEND_ONLINE: "friend_online",
	NotificationKind.FRIEND_PLAYING: "friend_playing",
}

_PRIORITY = {
	NotificationKind.GAME_START: NotificationPriority.CRITICAL,
	NotificationKind.OPPONENT_MOVE: NotificationPriority.HIGH,
	NotificationKind.OPPONENT_DISCONNECT: NotificationPriority.HIGH,
	NotificationKind.CHALLENGE_ACCEPTED: NotificationPriority.HIGH,
	NotificationKind.INCOMING_CHALLENGE: NotificationPriority.NORMAL,
	NotificationKind.DRAW_OFFER: NotificationPriority.HIGH,
	NotificationKind.TAKEBACK_OFFER: NotificationPriority.HIGH,
	NotificationKind.REMATCH_REQUEST: NotificationPriority.NORMAL,
	NotificationKind.CHALLENGE_DECLINED: NotificationPriority.NORMAL,
	NotificationKind.CORRESPONDENCE_TURN: NotificationPriority.HIGH,
	NotificationKind.FRIEND_ONLINE: NotificationPriority.LOW,
	NotificationKind.FRIEND_PLAYING: NotificationPriority.LOW,
}


def priority_for(kind: NotificationKind) -> NotificationPriority:
	return _PRIORITY[kind]


def should_notify(
	preferences: NotificationPreferences,
	kind: NotificationKind,
	*,
	game_active: bool = False,
	initial_sync: bool = False,
) -> bool:
	"""Decide whether an event may speak in the current activity context."""
	if kind in {NotificationKind.FRIEND_ONLINE, NotificationKind.FRIEND_PLAYING} and (game_active or initial_sync):
		return False
	field = _PREFERENCE_FOR_KIND[kind]
	return bool(getattr(preferences, field))


def correspondence_turns_started(
	previous: dict[str, bool] | None,
	current: dict[str, bool],
) -> tuple[str, ...]:
	"""Return game ids that newly became the user's turn.

	A game absent from the previous snapshot is a discovery, not a turn change:
	it may already have been waiting for the user before ChessBeacon saw it.
	Only a game confirmed as *not* the user's turn before is announced.
	"""
	if previous is None:
		return ()
	return tuple(
		game_id for game_id, is_my_turn in current.items()
		if is_my_turn and previous.get(game_id) is False
	)


class NotificationPreferencesStore:
	"""Preferences backed by a mutable NVDA config subsection."""

	def __init__(self, values: MutableMapping[str, object]):
		self._values = values

	def current(self) -> NotificationPreferences:
		defaults = NotificationPreferences()
		return NotificationPreferences(
			**{
				field: bool(self._values.get(_CONFIG_KEYS[field], getattr(defaults, field)))
				for field in _CONFIG_KEYS
			}
		)

	def update(self, **changes: object) -> NotificationPreferences:
		if changes.keys() - set(_CONFIG_KEYS):
			raise ValueError("Unknown notification preference")
		for field, value in changes.items():
			self._values[_CONFIG_KEYS[field]] = bool(value)
		return self.current()


_CONFIG_KEYS = {
	"incoming_challenge": "incomingChallenge",
	"challenge_accepted": "challengeAccepted",
	"challenge_declined": "challengeDeclined",
	"game_start": "gameStart",
	"opponent_move": "opponentMove",
	"opponent_disconnect": "opponentDisconnect",
	"draw_offer": "drawOffer",
	"takeback_offer": "takebackOffer",
	"rematch_request": "rematchRequest",
	"correspondence_turn": "correspondenceTurn",
	"friend_online": "friendOnline",
	"friend_playing": "friendPlaying",
}
