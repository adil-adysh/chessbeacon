"""Wording tests for friends, search rows and profiles."""
from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	SynchronizationState,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.social import (
	PerfRating,
	PlayerHit,
	PlayerProfile,
	SocialData,
	SocialPlayer,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.social import (
	format_followed_player,
	format_following_summary,
	format_player_hit,
	format_profile_details,
	format_profile_summary,
	presence_label,
)


def test_followed_player_reports_only_confirmed_presence():
	online = SocialPlayer("alice", "Alice", "IM", online=True)
	assert format_followed_player(online) == "Alice. IM. Online"
	assert presence_label(online) == "Online"
	playing = SocialPlayer("bob", "Bob", online=True, playing=True, game_id="abcd1234")
	assert format_followed_player(playing) == "Bob. Playing a game"
	assert presence_label(playing) == "Playing a game"
	offline = SocialPlayer("carol", "Carol", online=False)
	assert presence_label(offline) == "Offline"
	unknown = SocialPlayer("dave", "Dave")
	assert presence_label(unknown) == "Presence unavailable"


def test_following_summary_counts_and_stale_marker():
	data = SocialData(
		players=(SocialPlayer("a", "A", online=True), SocialPlayer("b", "B", online=False)),
		has_value=True,
		state=SynchronizationState.STALE,
	)
	assert format_following_summary(data) == (
		"2 followed players. 1 online. Showing saved information"
	)


def test_player_hit_and_profile_wording():
	hit = PlayerHit("alice", "Alice", "IM", online=True)
	assert format_player_hit(hit) == "Alice. IM. Online"
	profile = PlayerProfile(
		"alice", "Alice", "IM", online=True,
		ratings=(PerfRating("blitz", 1500, False, 40), PerfRating("rapid", 1600, False, 20)),
		bio="Plays every day.", country="IN", created_at_ms=1_600_000_000_000,
		last_seen_at_ms=1_700_000_000_000, total_games=120,
		url="https://lichess.org/@/Alice",
	)
	assert format_profile_summary(profile, following=True) == (
		"Alice. IM. Online. Blitz 1500, Rapid 1600. Following"
	)
	details = format_profile_details(profile, following=True)
	assert "Blitz: 1500" in details
	assert "Federation: IN" in details
	assert "Account created: 2020-09-13" in details
	assert "Games played: 120" in details
	assert "Biography:" in details
	assert "Relationship: Following" in details
	assert "https://lichess.org/@/Alice" in details


def test_empty_following_summary():
	assert format_following_summary(SocialData(has_value=True)) == "0 followed players"
