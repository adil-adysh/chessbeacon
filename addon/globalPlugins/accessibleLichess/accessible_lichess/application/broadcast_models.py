"""Framework independent data contracts for official broadcast browsing."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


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
	metadata_completeness: MetadataCompleteness = MetadataCompleteness.PREVIEW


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
