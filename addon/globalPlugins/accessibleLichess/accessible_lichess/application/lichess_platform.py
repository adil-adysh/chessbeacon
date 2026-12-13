"""Pure-Python contracts for centralized Lichess platform services and repositories."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Generic, Protocol, TypeVar

from .broadcast_models import (
	BroadcastRound,
	BroadcastRoundDetails,
	BroadcastSearchPage,
	BroadcastTournament,
)

T = TypeVar("T")


class RequestPriority(IntEnum):
	"""Network request priority order; lower integer values execute sooner."""

	GAME_ACTION = 1
	RECONCILIATION = 2
	FOREGROUND = 3
	ACTIVE_REFRESH = 4
	WARMUP = 5
	PREFETCH = 6


class DataFreshness(str, Enum):
	"""Freshness classification of a repository dataset snapshot."""

	MISSING = "missing"
	FRESH = "fresh"
	STALE = "stale"
	EXPIRED = "expired"


class SynchronizationState(str, Enum):
	"""Coarse synchronization state exposed to activities and diagnostics."""

	UNLOADED = "unloaded"
	LOADING_INITIAL = "loadingInitial"
	FRESH = "fresh"
	REFRESHING = "refreshing"
	STALE = "stale"
	OFFLINE = "offline"
	PARTIAL = "partial"
	AUTHORIZATION_REQUIRED = "authorizationRequired"
	UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class DatasetPolicy:
	"""Freshness, persistence, and retention policy for one dataset kind."""

	dataset_kind: str
	fresh_ttl_seconds: float
	max_retention_seconds: float | None = None
	persistent: bool = False
	account_partitioned: bool = False
	stale_while_revalidate: bool = True
	stale_if_error: bool = True


@dataclass(frozen=True)
class DataSnapshot(Generic[T]):
	"""Immutable repository state published to UI and application subscribers."""

	items: T
	has_value: bool
	dataset_identity: str
	account_identity: str | None = None
	revision: int = 0
	fetched_at: float | None = None
	freshness: DataFreshness = DataFreshness.MISSING
	synchronization_state: SynchronizationState = SynchronizationState.UNLOADED
	completeness: str = "unknown"
	refresh_in_progress: bool = False
	next_refresh_eligible_at: float | None = None
	last_error: str | None = None
	source: str = "none"


class AccountAuthStatus(str, Enum):
	"""Distinct lifecycle states for centralized Lichess authentication."""

	SIGNED_OUT = "signedOut"
	RESTORING = "restoring"
	VERIFIED = "verified"
	TEMPORARILY_UNAVAILABLE = "temporarilyUnavailable"
	REVOKED_OR_INVALID = "revokedOrInvalid"
	MISSING_PERMISSIONS = "missingPermissions"
	AUTHORIZING = "authorizing"
	DISCONNECTING = "disconnecting"


@dataclass(frozen=True)
class AccountStateSnapshot:
	"""Immutable snapshot of the centralized Lichess account lifecycle."""

	status: AccountAuthStatus = AccountAuthStatus.SIGNED_OUT
	account_id: str | None = None
	username: str | None = None
	perf_ratings: tuple[tuple[str, int], ...] = ()
	granted_scopes: frozenset[str] = field(default_factory=frozenset)
	session_generation: int = 0
	message: str | None = None
	last_verified_at: float | None = None
	pending_operation_label: str | None = None

	@property
	def is_verified(self) -> bool:
		return self.status is AccountAuthStatus.VERIFIED and self.account_id is not None

	@property
	def is_signed_in(self) -> bool:
		return self.status in {
			AccountAuthStatus.VERIFIED,
			AccountAuthStatus.TEMPORARILY_UNAVAILABLE,
		} and self.account_id is not None

	@property
	def has_usable_identity(self) -> bool:
		return self.account_id is not None and self.status in {
			AccountAuthStatus.RESTORING,
			AccountAuthStatus.VERIFIED,
			AccountAuthStatus.TEMPORARILY_UNAVAILABLE,
		}

	def missing_scopes(self, scopes: Iterable[str]) -> frozenset[str]:
		"""Return the requested scopes this session has not been granted."""
		return frozenset(scopes) - self.granted_scopes

	def grants(self, scopes: Iterable[str]) -> bool:
		"""Whether the session holds every scope an operation needs."""
		return not self.missing_scopes(scopes)


@dataclass(frozen=True)
class AuthorizationRequirement:
	"""Operation-level authorization contract without UI or HTTP coupling."""

	scopes: tuple[str, ...] = ()
	require_verified: bool = True
	description: str = ""
	is_mutation: bool = False


@dataclass(frozen=True)
class PendingOperationContext:
	"""Serializable context preserved across contextual sign-in continuation."""

	operation_id: str
	description: str
	activity: str
	query: str = ""
	selected_event_id: str | None = None
	selected_round_id: str | None = None
	selected_game_id: str | None = None
	page: int = 1
	filters: tuple[tuple[str, str], ...] = ()
	is_mutation: bool = False


class CompletedGameSort(str, Enum):
	"""Supported local sort orders for completed Lichess games."""

	RECENT = "recent"
	OLDEST = "oldest"
	OPPONENT = "opponent"


@dataclass(frozen=True)
class CompletedGameSummary:
	"""Indexed metadata for one completed Lichess game in My Games."""

	game_id: str
	created_at_ms: int
	last_move_at_ms: int
	rated: bool
	variant: str
	speed: str
	perf: str
	status: str
	winner: str | None
	user_color: str
	user_result: str
	white_name: str
	black_name: str
	white_rating: int | None = None
	black_rating: int | None = None
	opponent_name: str = ""
	opponent_rating: int | None = None
	opening_eco: str | None = None
	opening_name: str | None = None
	clock_initial_seconds: int | None = None
	clock_increment_seconds: int | None = None
	days_per_turn: int | None = None
	turns: int | None = None
	has_pgn: bool = False


@dataclass(frozen=True)
class CompletedGameFilter:
	"""Local filter criteria applied over synchronized completed games."""

	opponent_query: str = ""
	color: str = "all"
	result: str = "all"
	rated: str = "all"
	speed: str = "all"
	variant: str = "all"
	opening_query: str = ""
	since_ms: int | None = None
	until_ms: int | None = None


@dataclass(frozen=True)
class CompletedGameSyncCursor:
	"""Persistent incremental synchronization state for one account's game history."""

	account_id: str
	newest_ms: int | None = None
	oldest_ms: int | None = None
	exhausted_older: bool = False
	total_synced: int = 0
	last_sync_at: float | None = None


@dataclass(frozen=True)
class PlatformMetricsSnapshot:
	"""Sanitized observability metrics for cache, scheduling, and network usage."""

	cache_hits: int = 0
	cache_misses: int = 0
	stale_cache_hits: int = 0
	persistent_restores: int = 0
	network_requests: int = 0
	deduplicated_requests: int = 0
	refresh_operations: int = 0
	rate_limit_events: int = 0
	failed_refreshes: int = 0
	background_queue_length: int = 0
	active_subscriptions: int = 0
	storage_size_bytes: int = 0
	last_request_duration_ms: float | None = None
	storage_backend: str = "memory"
	storage_degraded_reason: str | None = None


class AccountPort(Protocol):
	"""Application-level view of the centralized Lichess account service."""

	def state(self) -> AccountStateSnapshot: ...

	def subscribe(self, listener: Callable[[AccountStateSnapshot], None]) -> Callable[[], None]: ...

	def restore_saved_account_async(self) -> None: ...

	def sign_in(
		self,
		*,
		on_success: Callable[[AccountStateSnapshot], None] | None = None,
		on_failure: Callable[[str], None] | None = None,
		pending: PendingOperationContext | None = None,
	) -> bool: ...

	def cancel_sign_in(self) -> None: ...

	def sign_out(
		self,
		*,
		on_complete: Callable[[bool, str | None], None] | None = None,
	) -> bool: ...

	def authorize_operation(
		self,
		requirement: AuthorizationRequirement,
		action: Callable[[], None],
		*,
		pending: PendingOperationContext | None = None,
		on_unavailable: Callable[[str], None] | None = None,
	) -> bool: ...


class DataRepositoryPort(Protocol[T]):
	"""Observable cache-first repository contract."""

	def snapshot(self) -> DataSnapshot[T]: ...

	def subscribe(self, listener: Callable[[DataSnapshot[T]], None]) -> Callable[[], None]: ...

	def refresh(self, *, force: bool = False, priority: RequestPriority = RequestPriority.FOREGROUND) -> None: ...

	def invalidate(self) -> None: ...


class CompletedGamesRepositoryPort(Protocol):
	"""Repository contract for incremental completed-game metadata browsing."""

	def snapshot(self) -> DataSnapshot[tuple[CompletedGameSummary, ...]]: ...

	def sync_cursor(self) -> CompletedGameSyncCursor | None: ...

	def subscribe(
		self,
		listener: Callable[[DataSnapshot[tuple[CompletedGameSummary, ...]]], None],
	) -> Callable[[], None]: ...

	def query(
		self,
		criteria: CompletedGameFilter = ...,
		sort: CompletedGameSort = CompletedGameSort.RECENT,
		*,
		limit: int | None = None,
		offset: int = 0,
	) -> tuple[CompletedGameSummary, ...]: ...

	def refresh_recent(
		self,
		*,
		force: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> None: ...

	def load_older(self, *, batch_size: int = 50) -> None: ...


class GameExportRepositoryPort(Protocol):
	"""Repository contract for validated completed-game PGN caching.

	Both execution models are declared because the composition root decides which
	one exists: a platform with a runtime offers the coroutine download, and a
	platform without one keeps the synchronous method.
	"""

	@property
	def supports_async(self) -> bool: ...

	def get_cached_pgn(self, game_id: str, *, account_id: str | None = None) -> str | None: ...

	def fetch_pgn(
		self,
		game_id: str,
		*,
		account_id: str | None = None,
		force_refresh: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> str: ...

	async def fetch_pgn_async(
		self,
		game_id: str,
		*,
		account_id: str | None = None,
		force_refresh: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> str: ...


class BroadcastRepositoryPort(Protocol):
	"""Repository contract for normalized official broadcast discovery and details."""

	def official_index_snapshot(self) -> DataSnapshot[tuple[BroadcastTournament, ...]]: ...

	def subscribe_official_index(
		self,
		listener: Callable[[DataSnapshot[tuple[BroadcastTournament, ...]]], None],
	) -> Callable[[], None]: ...

	def refresh_official_index(
		self,
		*,
		force: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> None: ...

	def cached_tournament(self, tournament_id: str) -> BroadcastTournament | None: ...

	def cached_round_details(self, round_id: str) -> BroadcastRoundDetails | None: ...

	def cached_round(self, round_id: str) -> BroadcastRound | None: ...

	def cached_search(self, query: str, page: int = 1) -> BroadcastSearchPage | None: ...


class PlatformSyncPort(Protocol):
	"""Application-level warm-up and synchronization service."""

	def warm_up_startup(self) -> None: ...

	def schedule_account_sync(self, *, force: bool = False) -> None: ...

	def clear_downloaded_data(self, *, include_game_library: bool = False) -> int: ...

	def metrics(self) -> PlatformMetricsSnapshot: ...

	def close(self) -> None: ...


def validate_completed_game_id(game_id: str) -> str:
	"""Validate an 8-character alphanumeric Lichess game identifier."""
	cleaned = game_id.strip()
	# ASCII only, like the NDJSON parser and the API itself: ``isalnum`` alone also
	# accepts accented letters, which would build a URL the parser refuses later.
	if len(cleaned) != 8 or not cleaned.isascii() or not cleaned.isalnum():
		raise ValueError("Game ID must be an 8-character alphanumeric Lichess identifier.")
	return cleaned


def filter_and_sort_completed_games(
	games: Iterable[CompletedGameSummary],
	criteria: CompletedGameFilter | None = None,
	sort: CompletedGameSort = CompletedGameSort.RECENT,
) -> tuple[CompletedGameSummary, ...]:
	"""Filter and sort completed-game summaries deterministically in memory."""
	criteria = criteria or CompletedGameFilter()
	opponent_q = criteria.opponent_query.strip().casefold()
	opening_q = criteria.opening_query.strip().casefold()
	color_filter = criteria.color.casefold()
	result_filter = criteria.result.casefold()
	rated_filter = criteria.rated.casefold()
	speed_filter = criteria.speed.casefold()
	variant_filter = criteria.variant.casefold()

	matched: list[CompletedGameSummary] = []
	for game in games:
		if opponent_q and opponent_q not in game.opponent_name.casefold():
			continue
		if color_filter not in {"", "all"} and game.user_color.casefold() != color_filter:
			continue
		if result_filter not in {"", "all"} and game.user_result.casefold() != result_filter:
			continue
		if rated_filter == "rated" and not game.rated:
			continue
		if rated_filter == "casual" and game.rated:
			continue
		if speed_filter not in {"", "all"} and game.speed.casefold() != speed_filter:
			continue
		if variant_filter not in {"", "all"} and game.variant.casefold() != variant_filter:
			continue
		if opening_q:
			opening_text = f"{game.opening_eco or ''} {game.opening_name or ''}".casefold()
			if opening_q not in opening_text:
				continue
		if criteria.since_ms is not None and game.last_move_at_ms < criteria.since_ms:
			continue
		if criteria.until_ms is not None and game.last_move_at_ms > criteria.until_ms:
			continue
		matched.append(game)

	if sort is CompletedGameSort.OLDEST:
		matched.sort(key=lambda item: (item.last_move_at_ms, item.created_at_ms, item.game_id))
	elif sort is CompletedGameSort.OPPONENT:
		matched.sort(key=lambda item: (item.opponent_name.casefold(), -item.last_move_at_ms, item.game_id))
	else:
		matched.sort(key=lambda item: (-item.last_move_at_ms, -item.created_at_ms, item.game_id))
	return tuple(matched)
