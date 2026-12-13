"""Accessible wording for friends, search results and player profiles."""

from __future__ import annotations

from datetime import UTC, datetime

from ..application.lichess_platform import SynchronizationState
from ..application.social import (
	FriendsState,
	PerfRating,
	PlayerHit,
	PlayerProfile,
	SocialData,
	SocialPlayer,
)

__all__ = [
	"format_followed_player",
	"format_following_summary",
	"format_friends_state_summary",
	"format_player_hit",
	"format_profile_details",
	"format_profile_summary",
	"presence_label",
]

_PERF_LABELS = {
	"ultraBullet": "UltraBullet",
	"bullet": "Bullet",
	"blitz": "Blitz",
	"rapid": "Rapid",
	"classical": "Classical",
	"correspondence": "Correspondence",
	"chess960": "Chess960",
	"crazyhouse": "Crazyhouse",
	"antichess": "Antichess",
	"atomic": "Atomic",
	"horde": "Horde",
	"kingOfTheHill": "King of the Hill",
	"racingKings": "Racing Kings",
	"threeCheck": "Three-check",
}


def presence_label(player: SocialPlayer | PlayerProfile | PlayerHit) -> str:
	"""Describe only confirmed presence; never invent offline for unknown data."""
	playing = bool(getattr(player, "playing", False))
	online = getattr(player, "online", None)
	if playing:
		return "Playing a game"
	if online is True:
		return "Online"
	if online is False:
		return "Offline"
	return "Presence unavailable"


def format_followed_player(player: SocialPlayer) -> str:
	parts = [player.username]
	if player.title:
		parts.append(player.title)
	parts.append(presence_label(player))
	return ". ".join(parts)


def format_following_summary(data: SocialData) -> str:
	if not data.has_value:
		if data.last_error:
			return data.last_error
		return "Followed players have not been loaded yet."
	parts = [f"{len(data.players)} followed players"]
	if data.online_count:
		parts.append(f"{data.online_count} online")
	if data.playing_count:
		parts.append(f"{data.playing_count} playing")
	if data.state is SynchronizationState.STALE:
		parts.append("Showing saved information")
	return ". ".join(parts)


def format_player_hit(hit: PlayerHit) -> str:
	parts = [hit.username]
	if hit.title:
		parts.append(hit.title)
	parts.append(presence_label(hit))
	return ". ".join(parts)


def format_profile_summary(profile: PlayerProfile, *, following: bool = False) -> str:
	"""One concise line: name, title, presence, top ratings, relationship."""
	parts = [profile.username]
	if profile.title:
		parts.append(profile.title)
	parts.append(presence_label(profile))
	ratings = _top_ratings(profile.ratings)
	if ratings:
		parts.append(ratings)
	if following:
		parts.append("Following")
	elif profile.patron:
		parts.append("Patron")
	return ". ".join(parts)


def _top_ratings(ratings: tuple[PerfRating, ...]) -> str:
	ranked = [rating for rating in ratings if rating.games != 0][:4]
	return ", ".join(
		f"{_PERF_LABELS.get(rating.key, rating.key)} {rating.rating}"
		for rating in ranked
	)


def format_profile_details(profile: PlayerProfile, *, following: bool = False) -> str:
	lines = [profile.username]
	if profile.title:
		lines.append(f"Title: {profile.title}")
	lines.append(f"Presence: {presence_label(profile)}")
	if profile.ratings:
		lines.append("Ratings:")
		for rating in profile.ratings:
			if rating.games == 0:
				continue
			provisional = " provisional" if rating.provisional else ""
			games = f", {rating.games} games" if rating.games is not None else ""
			lines.append(
				f"  {_PERF_LABELS.get(rating.key, rating.key)}: {rating.rating}{provisional}{games}"
			)
	if profile.country:
		lines.append(f"Federation: {profile.country}")
	if profile.created_at_ms:
		lines.append(f"Account created: {_date(profile.created_at_ms)}")
	if profile.last_seen_at_ms:
		lines.append(f"Last seen: {_date(profile.last_seen_at_ms)}")
	if profile.total_games is not None:
		lines.append(f"Games played: {profile.total_games}")
	if profile.bio:
		lines.append("Biography:")
		lines.append(profile.bio)
	lines.append(f"Relationship: {'Following' if following else 'Not following'}")
	if profile.url:
		lines.append(f"Lichess profile: {profile.url}")
	return "\n".join(lines)


def _date(timestamp_ms: int) -> str:
	return datetime.fromtimestamp(timestamp_ms / 1000.0, tz=UTC).strftime("%Y-%m-%d")


def format_friends_state_summary(state: FriendsState) -> str:
	"""Short status line for the dialog, without repeating the whole list."""
	if state.authorization_required:
		return "Additional Lichess permission is required to see followed players."
	if state.status_notice:
		return state.status_notice
	if state.data.refresh_in_progress:
		return "Refreshing followed players…"
	return format_following_summary(state.data)
