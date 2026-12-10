"""Framework independent data contracts for official broadcast browsing."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlsplit

from .clock_models import ClockHistoryEntry


class BroadcastEventStatus(str, Enum):
	LIVE = "live"
	UPCOMING = "upcoming"
	COMPLETED = "completed"
	UNKNOWN = "unknown"


class BroadcastRoundStatus(str, Enum):
	LIVE = "live"
	UPCOMING = "upcoming"
	AWAITING_PREVIOUS_ROUND = "awaiting_previous_round"
	COMPLETED = "completed"
	UNKNOWN = "unknown"


class BroadcastGameStatus(str, Enum):
	UNFINISHED = "unfinished"
	WHITE_WON = "white_won"
	BLACK_WON = "black_won"
	DRAW = "draw"
	UNKNOWN = "unknown"


class MetadataCompleteness(str, Enum):
	PREVIEW = "preview"
	COMPLETE = "complete"


class BroadcastLinkKind(str, Enum):
	EVENT = "event"
	ROUND = "round"
	GAME = "game"


@dataclass(frozen=True)
class BroadcastLink:
	kind: BroadcastLinkKind
	tournament_slug: str
	tournament_id: str | None
	round_slug: str | None = None
	round_id: str | None = None
	game_id: str | None = None


_BROADCAST_ID = re.compile(r"^[A-Za-z0-9_-]{8}$")
_BROADCAST_SLUG = re.compile(r"^[A-Za-z0-9-]+$")


def parse_broadcast_url(value: str) -> BroadcastLink:
	"""Parse a copied Lichess broadcast URL without making a network request."""
	if not isinstance(value, str) or len(value) > 2048:
		raise ValueError("Enter a valid Lichess broadcast URL")
	try:
		parsed = urlsplit(value.strip())
		port = parsed.port
	except ValueError as error:
		raise ValueError("Enter a valid Lichess broadcast URL") from error
	if (
		parsed.scheme.casefold() != "https"
		or parsed.hostname not in {"lichess.org", "www.lichess.org"}
		or parsed.username is not None
		or parsed.password is not None
		or port not in {None, 443}
		or parsed.query
		or parsed.fragment
	):
		raise ValueError("Only HTTPS Lichess broadcast URLs are supported")
	parts = [part for part in parsed.path.split("/") if part]
	if not parts or parts[0] != "broadcast":
		raise ValueError("The URL must point to a Lichess broadcast")
	segments = parts[1:]
	if len(segments) == 2 and _BROADCAST_SLUG.fullmatch(segments[0]) and _BROADCAST_ID.fullmatch(segments[1]):
		return BroadcastLink(BroadcastLinkKind.EVENT, segments[0], segments[1])
	if len(segments) == 3 and _BROADCAST_SLUG.fullmatch(segments[0]) and _BROADCAST_SLUG.fullmatch(segments[1]) and _BROADCAST_ID.fullmatch(segments[2]):
		return BroadcastLink(BroadcastLinkKind.ROUND, segments[0], None, segments[1], segments[2])
	if (
		len(segments) == 4
		and _BROADCAST_SLUG.fullmatch(segments[0])
		and _BROADCAST_SLUG.fullmatch(segments[1])
		and _BROADCAST_ID.fullmatch(segments[2])
		and _BROADCAST_ID.fullmatch(segments[3])
	):
		return BroadcastLink(
			BroadcastLinkKind.GAME,
			segments[0],
			None,
			segments[1],
			segments[2],
			segments[3],
		)
	raise ValueError("The URL does not contain a supported broadcast, round or game identity")


@dataclass(frozen=True)
class BroadcastPlayer:
	name: str | None = None
	title: str | None = None
	rating: int | None = None
	fide_id: int | None = None
	federation: str | None = None


@dataclass(frozen=True)
class BroadcastRound:
	id: str
	name: str
	slug: str
	url: str
	ongoing: bool
	starts_at: int | None = None
	finished_at: int | None = None
	awaiting_previous_round: bool = False

	@property
	def status(self) -> BroadcastRoundStatus:
		if self.ongoing:
			return BroadcastRoundStatus.LIVE
		if self.finished_at is not None:
			return BroadcastRoundStatus.COMPLETED
		if self.awaiting_previous_round:
			return BroadcastRoundStatus.AWAITING_PREVIOUS_ROUND
		if self.starts_at is not None:
			return BroadcastRoundStatus.UPCOMING
		return BroadcastRoundStatus.UNKNOWN

@dataclass(frozen=True)
class BroadcastTournament:
	id: str
	name: str
	slug: str
	url: str
	rounds: tuple[BroadcastRound, ...]
	dates: tuple[int, ...] = ()
	description: str | None = None
	default_round_id: str | None = None
	metadata_completeness: MetadataCompleteness = MetadataCompleteness.COMPLETE

	@property
	def status(self) -> BroadcastEventStatus:
		statuses = {round_item.status for round_item in self.rounds}
		if BroadcastRoundStatus.LIVE in statuses:
			return BroadcastEventStatus.LIVE
		if BroadcastRoundStatus.UPCOMING in statuses or BroadcastRoundStatus.AWAITING_PREVIOUS_ROUND in statuses:
			return BroadcastEventStatus.UPCOMING
		if statuses and statuses <= {BroadcastRoundStatus.COMPLETED}:
			return BroadcastEventStatus.COMPLETED
		return BroadcastEventStatus.UNKNOWN

	@property
	def rounds_complete(self) -> bool:
		return self.metadata_completeness is MetadataCompleteness.COMPLETE

@dataclass(frozen=True)
class BroadcastGameSummary:
	game_id: str
	white: BroadcastPlayer = BroadcastPlayer()
	black: BroadcastPlayer = BroadcastPlayer()
	status: BroadcastGameStatus = BroadcastGameStatus.UNKNOWN
	board_number: int | None = None
	white_clock_centiseconds: int | None = None
	black_clock_centiseconds: int | None = None
	think_time_raw: int | float | str | None = None
	last_move: str | None = None
	metadata_completeness: MetadataCompleteness = MetadataCompleteness.PREVIEW
	fen: str | None = None

	@property
	def think_time_seconds(self) -> int | None:
		"""The server's elapsed thinking time for the side to move, in whole seconds.

		The round-detail JSON publishes ``thinkTime`` as the time the side to move has
		spent on the current move; it advances once per second while the clocks in the
		same response stay at their post-move values. Subtracting it from the side to
		move's clock gives the live remaining time without guessing from arrival time.
		"""
		value = self.think_time_raw
		if value is None or isinstance(value, bool):
			return None
		if isinstance(value, str):
			try:
				value = float(value)
			except ValueError:
				return None
		if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
			return None
		return int(value)


@dataclass(frozen=True)
class BroadcastRoundDetails:
	round: BroadcastRound
	games: tuple[BroadcastGameSummary, ...]
	metadata_completeness: MetadataCompleteness = MetadataCompleteness.COMPLETE


@dataclass(frozen=True)
class BroadcastGame:
	game_id: str
	white: str
	black: str
	fen: str
	fens: tuple[str, ...]
	uci_moves: tuple[str, ...]
	last_move_san: str | None
	result: str
	pgn: str
	revision: int = 0
	initial_fen: str | None = None
	starting_turn: str | None = None
	white_title: str | None = None
	black_title: str | None = None
	white_rating: int | None = None
	black_rating: int | None = None
	white_fide_id: int | None = None
	black_fide_id: int | None = None
	white_federation: str | None = None
	black_federation: str | None = None
	white_clock_centiseconds: int | None = None
	black_clock_centiseconds: int | None = None
	board_number: int | None = None
	updated_at: int | None = None
	clock_history: tuple[ClockHistoryEntry, ...] = ()
	time_control: str | None = None
	clock_annotation_plies: tuple[int | None, int | None] | None = None  # White and Black, in FEN ply numbering.

	@property
	def status(self) -> BroadcastGameStatus:
		return {
			"1-0": BroadcastGameStatus.WHITE_WON,
			"0-1": BroadcastGameStatus.BLACK_WON,
			"1/2-1/2": BroadcastGameStatus.DRAW,
			"½-½": BroadcastGameStatus.DRAW,
			"*": BroadcastGameStatus.UNFINISHED,
		}.get(self.result, BroadcastGameStatus.UNKNOWN)


def classify_broadcast_update(existing: BroadcastGame | None, incoming: BroadcastGame) -> str:
	"""Classify a candidate history relative to one confirmed broadcast game."""
	if existing is None:
		return "initial"
	if incoming.game_id != existing.game_id:
		raise ValueError("Broadcast game update belongs to a different game")
	existing_len = len(existing.uci_moves)
	incoming_len = len(incoming.uci_moves)
	if incoming_len >= existing_len and incoming.uci_moves[:existing_len] == existing.uci_moves:
		return "continuation" if incoming_len > existing_len else "metadata"
	return "ambiguous"

@dataclass(frozen=True)
class BroadcastSearchPage:
	query: str
	current_page: int
	max_per_page: int
	previous_page: int | None
	next_page: int | None
	events: tuple[BroadcastTournament, ...]
