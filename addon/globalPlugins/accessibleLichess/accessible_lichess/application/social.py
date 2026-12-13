"""Friends, following, presence and player discovery application layer.

The repository owns account-scoped data and network scheduling; this module
owns the immutable UI projection and the user operations that must survive
background refreshes (selection, filter, typed search text, focus intent).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from enum import Enum
from threading import RLock
from typing import Protocol

from .lichess_platform import (
	AccountAuthStatus,
	AccountPort,
	AccountStateSnapshot,
	RequestPriority,
	SynchronizationState,
)

log = logging.getLogger(__name__)

FOLLOW_READ_SCOPE = "follow:read"
FOLLOW_WRITE_SCOPE = "follow:write"
SEARCH_MIN_LENGTH = 4


class Presence(str, Enum):
	"""What the last confirmed presence read said about a followed player."""

	UNKNOWN = "unknown"
	ONLINE = "online"
	PLAYING = "playing"
	OFFLINE = "offline"


class SocialFilter(str, Enum):
	ALL = "all"
	ONLINE = "online"
	PLAYING = "playing"


@dataclass(frozen=True)
class SocialPlayer:
	id: str
	username: str
	title: str | None = None
	online: bool | None = None
	playing: bool = False
	game_id: str | None = None

	@property
	def presence(self) -> Presence:
		if self.playing:
			return Presence.PLAYING
		if self.online is True:
			return Presence.ONLINE
		if self.online is False:
			return Presence.OFFLINE
		return Presence.UNKNOWN


@dataclass(frozen=True)
class PlayerHit:
	id: str
	username: str
	title: str | None = None
	online: bool | None = None


@dataclass(frozen=True)
class PerfRating:
	key: str
	rating: int
	provisional: bool = False
	games: int | None = None


@dataclass(frozen=True)
class PlayerProfile:
	id: str
	username: str
	title: str | None = None
	online: bool | None = None
	playing: bool | None = None
	patron: bool = False
	bio: str | None = None
	country: str | None = None
	created_at_ms: int | None = None
	last_seen_at_ms: int | None = None
	total_games: int | None = None
	ratings: tuple[PerfRating, ...] = ()
	url: str = ""


@dataclass(frozen=True)
class SocialData:
	"""Account-scoped following data plus its last confirmed presence."""

	players: tuple[SocialPlayer, ...] = ()
	has_value: bool = False
	account_id: str | None = None
	revision: int = 0
	fetched_at: float | None = None
	presence_fetched_at: float | None = None
	state: SynchronizationState = SynchronizationState.UNLOADED
	last_error: str | None = None
	authorization_required: bool = False
	refresh_in_progress: bool = False

	@property
	def online_count(self) -> int:
		return sum(1 for player in self.players if player.online is True)

	@property
	def playing_count(self) -> int:
		return sum(1 for player in self.players if player.playing)


@dataclass(frozen=True)
class SearchOutcome:
	term: str
	results: tuple[PlayerHit, ...] = ()
	error: str | None = None
	superseded: bool = False


@dataclass(frozen=True)
class ProfileOutcome:
	username: str
	profile: PlayerProfile | None = None
	error: str | None = None
	superseded: bool = False


class SocialPort(Protocol):
	"""Repository contract used by the Friends controller and its tests."""

	def snapshot(self) -> SocialData: ...

	def subscribe(self, listener: Callable[[SocialData], None]) -> Callable[[], None]: ...

	def refresh(self, *, force: bool = False, priority: RequestPriority = RequestPriority.FOREGROUND) -> None: ...

	def refresh_presence(self, *, priority: RequestPriority = RequestPriority.FOREGROUND) -> None: ...

	def follow(self, username: str, *, on_complete: Callable[[str | None], None] | None = None) -> None: ...

	def unfollow(self, username: str, *, on_complete: Callable[[str | None], None] | None = None) -> None: ...

	def search(self, term: str, on_result: Callable[[SearchOutcome], None]) -> None: ...

	def profile(self, username: str, on_result: Callable[[ProfileOutcome], None]) -> None: ...


@dataclass(frozen=True)
class FriendsState:
	"""Everything the Friends view renders, free of wx and network objects."""

	account: AccountStateSnapshot = field(default_factory=AccountStateSnapshot)
	data: SocialData = field(default_factory=SocialData)
	filter: SocialFilter = SocialFilter.ALL
	query: str = ""
	selected_id: str | None = None
	search_term: str = ""
	search_results: tuple[PlayerHit, ...] = ()
	search_in_progress: bool = False
	search_error: str | None = None
	profile: PlayerProfile | None = None
	profile_username: str | None = None
	profile_in_progress: bool = False
	profile_error: str | None = None
	pending_relationship: str | None = None
	status_notice: str | None = None
	closed: bool = False

	@property
	def visible_players(self) -> tuple[SocialPlayer, ...]:
		players = self.data.players
		if self.filter is SocialFilter.ONLINE:
			players = tuple(player for player in players if player.online is True)
		elif self.filter is SocialFilter.PLAYING:
			players = tuple(player for player in players if player.playing)
		query = self.query.strip().lower()
		if query:
			players = tuple(player for player in players if query in player.username.lower())
		return players

	@property
	def selected(self) -> SocialPlayer | None:
		for player in self.visible_players:
			if player.id == self.selected_id:
				return player
		return None

	@property
	def authorization_required(self) -> bool:
		return self.data.authorization_required

	@property
	def can_follow(self) -> bool:
		return self.selected is not None and self.pending_relationship is None

	@property
	def can_watch(self) -> bool:
		selected = self.selected
		return selected is not None and selected.playing and bool(selected.game_id)


class FriendsController:
	"""Own the Friends projection and map user actions onto the shared repository."""

	def __init__(
		self,
		account_port: AccountPort,
		social: SocialPort,
		*,
		dispatch: Callable[[Callable[[], None]], None] | None = None,
		presence_ttl_seconds: float = 60.0,
		wall_clock: Callable[[], float] | None = None,
	) -> None:
		self._account_port = account_port
		self._social = social
		self._dispatch = dispatch
		self._presence_ttl_seconds = presence_ttl_seconds
		self._wall_clock = wall_clock or (lambda: 0.0)
		self._lock = RLock()
		self._listeners: list[Callable[[FriendsState], None]] = []
		self._state = FriendsState(account=account_port.state(), data=social.snapshot())
		self._unsub_account = account_port.subscribe(self._on_account_changed)
		self._unsub_social = social.subscribe(self._on_social_changed)

	def state(self) -> FriendsState:
		with self._lock:
			return self._state

	def subscribe(self, listener: Callable[[FriendsState], None]) -> Callable[[], None]:
		with self._lock:
			if listener not in self._listeners:
				self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def activate(self) -> None:
		"""Show cached data immediately, then refresh what is stale or missing."""
		data = self._social.snapshot()
		account = self._account_port.state()
		self._recompute(data=data, account=account)
		if not account.is_verified:
			return
		if account.missing_scopes((FOLLOW_READ_SCOPE,)):
			# The repository publishes the authorization-required state without
			# calling the network, which also reveals the Authorize action.
			self._social.refresh(force=True, priority=RequestPriority.FOREGROUND)
			return
		self._social.refresh(force=False, priority=RequestPriority.FOREGROUND)
		self._refresh_presence_if_stale(data)

	def refresh(self) -> None:
		account = self._account_port.state()
		if account.status is AccountAuthStatus.RESTORING:
			self._set_notice("Restoring saved Lichess account…")
			return
		if not account.is_verified:
			self._set_notice("Sign in to Lichess from Lichess Account to load followed players.")
			return
		self._social.refresh(force=True, priority=RequestPriority.FOREGROUND)

	def refresh_presence(self) -> None:
		account = self._account_port.state()
		if account.is_verified and not account.missing_scopes((FOLLOW_READ_SCOPE,)):
			self._social.refresh_presence(priority=RequestPriority.FOREGROUND)

	def set_filter(self, value: SocialFilter) -> None:
		with self._lock:
			if self._state.closed:
				return
			selected = self._state.selected_id
			self._state = replace(self._state, filter=value)
			if not any(player.id == selected for player in self._state.visible_players):
				self._state = replace(self._state, selected_id=self._first_visible_id(self._state))
			snapshot = self._state
		self._emit(snapshot)

	def set_query(self, text: str) -> None:
		with self._lock:
			if self._state.closed:
				return
			self._state = replace(self._state, query=text)
			if not any(player.id == self._state.selected_id for player in self._state.visible_players):
				self._state = replace(self._state, selected_id=self._first_visible_id(self._state))
			snapshot = self._state
		self._emit(snapshot)

	def select(self, player_id: str | None) -> None:
		with self._lock:
			if self._state.closed:
				return
			self._state = replace(self._state, selected_id=player_id)
			snapshot = self._state
		self._emit(snapshot)

	def search(self, term: str) -> None:
		term = term.strip()
		if len(term) < SEARCH_MIN_LENGTH:
			self._set_notice(f"Enter at least {SEARCH_MIN_LENGTH} characters to search for a player.")
			return
		account = self._account_port.state()
		if not account.is_verified:
			self._set_notice("Sign in to Lichess to search for players.")
			return
		with self._lock:
			self._state = replace(
				self._state,
				search_term=term,
				search_in_progress=True,
				search_error=None,
			)
			snapshot = self._state
		self._emit(snapshot)
		self._social.search(term, self._on_search_result)

	def clear_search(self) -> None:
		with self._lock:
			self._state = replace(
				self._state,
				search_term="",
				search_results=(),
				search_in_progress=False,
				search_error=None,
			)
			snapshot = self._state
		self._emit(snapshot)

	def open_profile(self, username: str) -> None:
		username = username.strip()
		if not username:
			return
		account = self._account_port.state()
		if not account.is_verified:
			self._set_notice("Sign in to Lichess to open a player profile.")
			return
		with self._lock:
			self._state = replace(
				self._state,
				profile_username=username,
				profile_in_progress=True,
				profile_error=None,
				profile=None,
			)
			snapshot = self._state
		self._emit(snapshot)
		self._social.profile(username, self._on_profile_result)

	def close_profile(self) -> None:
		with self._lock:
			self._state = replace(
				self._state,
				profile=None,
				profile_username=None,
				profile_in_progress=False,
				profile_error=None,
			)
			snapshot = self._state
		self._emit(snapshot)

	def follow(self, username: str | None = None) -> None:
		target = username or (self._state.selected.username if self._state.selected else None)
		if target is None:
			return
		self._change_relationship(target, follow=True)

	def unfollow(self, username: str | None = None) -> None:
		target = username or (self._state.selected.username if self._state.selected else None)
		if target is None:
			return
		self._change_relationship(target, follow=False)

	def _change_relationship(self, username: str, *, follow: bool) -> None:
		account = self._account_port.state()
		if not account.is_verified:
			self._set_notice("Sign in to Lichess to change who you follow.")
			return
		if account.missing_scopes((FOLLOW_WRITE_SCOPE,)):
			self._set_notice(
				"Additional Lichess permission is required to change who you follow. "
				"Authorize Lichess access from the account section."
			)
			return
		action = "follow" if follow else "unfollow"
		with self._lock:
			self._state = replace(
				self._state,
				pending_relationship=action,
				status_notice=f"{'Following' if follow else 'Unfollowing'} {username}…",
			)
			snapshot = self._state
		self._emit(snapshot)
		callback = self._on_relationship_complete
		if follow:
			self._social.follow(username, on_complete=callback)
		else:
			self._social.unfollow(username, on_complete=callback)

	def close(self) -> None:
		with self._lock:
			if self._state.closed:
				return
			self._state = replace(self._state, closed=True)
			self._listeners.clear()
		self._unsub_account()
		self._unsub_social()

	def _refresh_presence_if_stale(self, data: SocialData) -> None:
		if not data.has_value or not data.players:
			return
		fetched = data.presence_fetched_at
		if fetched is None or self._wall_clock() - fetched >= self._presence_ttl_seconds:
			self._social.refresh_presence(priority=RequestPriority.ACTIVE_REFRESH)

	def _on_account_changed(self, account: AccountStateSnapshot) -> None:
		with self._lock:
			if self._state.closed:
				return
			was_authorization_required = self._state.data.authorization_required
			self._state = replace(
				self._state,
				account=account,
				search_results=(),
				search_in_progress=False,
				search_error=None,
				profile=None,
				profile_username=None,
				profile_in_progress=False,
				profile_error=None,
				pending_relationship=None,
				status_notice=None,
			)
		self._recompute(data=self._social.snapshot(), account=account)
		if (
			was_authorization_required
			and account.is_verified
			and not account.missing_scopes((FOLLOW_READ_SCOPE,))
		):
			self._social.refresh(force=True, priority=RequestPriority.FOREGROUND)

	def _on_social_changed(self, data: SocialData) -> None:
		self._recompute(data=data, account=self._account_port.state())

	def _on_search_result(self, outcome: SearchOutcome) -> None:
		if outcome.superseded:
			return
		with self._lock:
			if self._state.closed or outcome.term != self._state.search_term:
				return
			self._state = replace(
				self._state,
				search_results=outcome.results,
				search_in_progress=False,
				search_error=outcome.error,
			)
			snapshot = self._state
		self._emit(snapshot)

	def _on_profile_result(self, outcome: ProfileOutcome) -> None:
		if outcome.superseded:
			return
		with self._lock:
			if self._state.closed:
				return
			if self._state.profile_username and outcome.username.lower() != self._state.profile_username.lower():
				return
			self._state = replace(
				self._state,
				profile=outcome.profile,
				profile_in_progress=False,
				profile_error=outcome.error,
			)
			snapshot = self._state
		self._emit(snapshot)

	def _on_relationship_complete(self, error: str | None) -> None:
		with self._lock:
			if self._state.closed:
				return
			self._state = replace(
				self._state,
				pending_relationship=None,
				status_notice=error or "Following updated.",
			)
			snapshot = self._state
		self._emit(snapshot)

	def _recompute(self, *, data: SocialData, account: AccountStateSnapshot) -> None:
		with self._lock:
			if self._state.closed:
				return
			selected = self._state.selected_id
			filtered = self._visible(data, self._state.filter, self._state.query)
			if not any(player.id == selected for player in filtered):
				selected = filtered[0].id if filtered else None
			self._state = replace(
				self._state,
				account=account,
				data=data,
				selected_id=selected,
			)
			snapshot = self._state
		self._emit(snapshot)

	@staticmethod
	def _visible(data: SocialData, filter_value: SocialFilter, query: str) -> tuple[SocialPlayer, ...]:
		players = data.players
		if filter_value is SocialFilter.ONLINE:
			players = tuple(player for player in players if player.online is True)
		elif filter_value is SocialFilter.PLAYING:
			players = tuple(player for player in players if player.playing)
		query = query.strip().lower()
		if query:
			players = tuple(player for player in players if query in player.username.lower())
		return players

	@staticmethod
	def _first_visible_id(state: FriendsState) -> str | None:
		visible = state.visible_players
		return visible[0].id if visible else None

	def _set_notice(self, text: str) -> None:
		with self._lock:
			if self._state.closed:
				return
			self._state = replace(self._state, status_notice=text)
			snapshot = self._state
		self._emit(snapshot)

	def _emit(self, state: FriendsState) -> None:
		with self._lock:
			listeners = tuple(self._listeners)
		for listener in listeners:
			self._deliver(lambda item=state, target=listener: target(item))

	def _deliver(self, callback: Callable[[], None]) -> None:
		if self._dispatch is not None:
			self._dispatch(callback)
			return
		try:
			callback()
		except Exception:
			log.exception("ChessBeacon: Friends listener failed")


def presence_from_status(online: bool | None, playing: bool, game_id: str | None) -> Presence:
	"""Translate raw presence flags into the displayed state."""
	if playing:
		return Presence.PLAYING
	if online is True:
		return Presence.ONLINE
	if online is False:
		return Presence.OFFLINE
	return Presence.UNKNOWN


def merge_presence(
	players: Iterable[SocialPlayer],
	presence: Iterable[tuple[str, bool, bool, str | None]],
) -> tuple[SocialPlayer, ...]:
	"""Apply confirmed presence rows to followed players by account id.

	Players missing from the presence response keep ``online=None`` so the UI
	can say "presence unavailable" rather than claiming they are offline.
	"""
	by_id = {row[0]: row for row in presence}
	merged = []
	for player in players:
		row = by_id.get(player.id)
		if row is None:
			merged.append(replace(player, online=None, playing=False, game_id=None))
			continue
		_, online, playing, game_id = row
		merged.append(replace(player, online=online, playing=playing, game_id=game_id if playing else None))
	return tuple(merged)
