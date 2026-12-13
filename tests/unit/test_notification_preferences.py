"""Central notification permissions and priorities."""
from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.notifications import (
	NotificationKind,
	NotificationPreferences,
	NotificationPreferencesStore,
	NotificationPriority,
	priority_for,
	should_notify,
)


def test_game_events_speak_by_default_and_friend_presence_is_silent():
	prefs = NotificationPreferences()
	assert should_notify(prefs, NotificationKind.GAME_START)
	assert should_notify(prefs, NotificationKind.INCOMING_CHALLENGE)
	assert should_notify(prefs, NotificationKind.DRAW_OFFER)
	assert not should_notify(prefs, NotificationKind.FRIEND_ONLINE)
	assert not should_notify(prefs, NotificationKind.FRIEND_PLAYING)


def test_friend_presence_is_suppressed_during_a_game_and_initial_sync():
	prefs = NotificationPreferences(friend_online=True, friend_playing=True)
	assert should_notify(prefs, NotificationKind.FRIEND_ONLINE)
	assert not should_notify(prefs, NotificationKind.FRIEND_ONLINE, game_active=True)
	assert not should_notify(prefs, NotificationKind.FRIEND_ONLINE, initial_sync=True)
	assert not should_notify(prefs, NotificationKind.FRIEND_PLAYING, game_active=True)


def test_priority_order_covers_every_event():
	assert priority_for(NotificationKind.GAME_START) is NotificationPriority.CRITICAL
	assert priority_for(NotificationKind.OPPONENT_MOVE) is NotificationPriority.HIGH
	assert priority_for(NotificationKind.INCOMING_CHALLENGE) is NotificationPriority.NORMAL
	assert priority_for(NotificationKind.FRIEND_ONLINE) is NotificationPriority.LOW
	for kind in NotificationKind:
		assert priority_for(kind) in set(NotificationPriority)


def test_store_reads_defaults_updates_and_rejects_unknown_keys():
	values = {}
	store = NotificationPreferencesStore(values)
	assert store.current() == NotificationPreferences()
	updated = store.update(incoming_challenge=False, friend_online=True)
	assert updated.incoming_challenge is False
	assert updated.friend_online is True
	assert values["incomingChallenge"] is False
	assert values["friendOnline"] is True
	with pytest.raises(ValueError, match="Unknown"):
		store.update(does_not_exist=True)
