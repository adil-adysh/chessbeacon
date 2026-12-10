# Invalid Lichess wire data is consistently surfaced as ValueError to parser callers.
# ruff: noqa: TRY004

from __future__ import annotations

import io
import logging
import math
import re
from typing import Any
from urllib.parse import urlencode, urlsplit

import chess
import chess.pgn

from ..application.broadcast_models import (
	BroadcastGame,
	BroadcastGameStatus,
	BroadcastGameSummary,
	BroadcastPlayer,
	BroadcastRound,
	BroadcastRoundDetails,
	BroadcastSearchPage,
	BroadcastTournament,
	MetadataCompleteness,
	classify_broadcast_update,  # noqa: F401 - compatibility re-export
	parse_broadcast_url,  # noqa: F401 - compatibility re-export
)
from ..application.clock_models import ClockHistoryEntry
from ..application.lichess_platform import RequestPriority
from .async_gateway import AsyncLichessApiGateway
from .cache import LichessDataCache
from .client import AuthenticatedLichessClient, LichessClient
from .gateway import LichessApiGateway, RequestIdentity
from .spectator import SpectatorPlayer
from .spectator_stream import SpectatorSnapshot

_BROADCAST_ID = re.compile(r"^[A-Za-z0-9]{8}$")
# A PGN movetext line ends with the game's result token; that is the one place a
# live update is known to be complete without waiting for the next block.
_GAME_RESULT_TOKEN = re.compile(r"(?:^|\s)(?:\*|1-0|0-1|1/2-1/2|½-½)$")

log = logging.getLogger(__name__)


def parse_broadcast_round(data: Any) -> BroadcastRound:
	if not isinstance(data, dict):
		raise ValueError("Lichess broadcast round is not an object")
	round_id = _required_id(data.get("id"), "broadcast round")
	name = _required_text(data.get("name"), "broadcast round name")
	slug = _optional_text(data.get("slug")) or round_id
	url = _lichess_url(data.get("url"), "broadcast round URL")
	ongoing_value = data.get("ongoing", False)
	ongoing = ongoing_value if isinstance(ongoing_value, bool) else False
	starts_at = _safe_timestamp(data.get("startsAt"))
	finished_at = _safe_timestamp(data.get("finishedAt"))
	awaiting_previous = data.get("startsAfterPrevious", False)
	return BroadcastRound(
		round_id,
		name,
		slug,
		url,
		ongoing,
		starts_at,
		finished_at,
		awaiting_previous if isinstance(awaiting_previous, bool) else False,
	)


def parse_official_broadcast(data: Any) -> BroadcastTournament:
	if not isinstance(data, dict) or not isinstance(data.get("tour"), dict):
		raise ValueError("Lichess official broadcast is missing tournament data")
	tour = data["tour"]
	tournament_id = _required_id(tour.get("id"), "broadcast tournament")
	name = _required_text(tour.get("name"), "broadcast tournament name")
	slug = _optional_text(tour.get("slug")) or tournament_id
	url = _lichess_url(tour.get("url"), "broadcast tournament URL")
	rounds_data = data.get("rounds", [])
	if not isinstance(rounds_data, list):
		raise ValueError("Lichess broadcast rounds are not a list")
	rounds = tuple(parse_broadcast_round(item) for item in rounds_data)
	dates_data = tour.get("dates", [])
	if not isinstance(dates_data, list):
		dates_data = []
	dates = tuple(value for value in (_safe_timestamp(item) for item in dates_data) if value is not None)
	description = _optional_text(tour.get("description"))
	default_round_id = data.get("defaultRoundId", tour.get("defaultRoundId"))
	if default_round_id is not None and (not isinstance(default_round_id, str) or not _BROADCAST_ID.fullmatch(default_round_id)):
		default_round_id = None
	return BroadcastTournament(
		tournament_id,
		name,
		slug,
		url,
		rounds,
		dates,
		description,
		default_round_id,
	)


def parse_broadcast_search_page(data: Any, *, query: str = "") -> BroadcastSearchPage:
	if not isinstance(data, dict) or not isinstance(data.get("currentPageResults"), list):
		raise ValueError("Lichess broadcast search response is invalid")
	current_page = _required_page(data.get("currentPage"), "current page")
	max_per_page = _required_page(data.get("maxPerPage"), "maximum page size")
	previous_page = _optional_page(data.get("previousPage"), "previous page")
	next_page = _optional_page(data.get("nextPage"), "next page")
	if (previous_page is not None and previous_page >= current_page) or (
		next_page is not None and next_page <= current_page
	):
		raise ValueError("Lichess broadcast search pagination is inconsistent")
	results: dict[str, BroadcastTournament] = {}
	for item in data["currentPageResults"]:
		if not isinstance(item, dict) or not isinstance(item.get("tour"), dict):
			continue
		tour = item["tour"]
		round_data = item.get("round")
		rounds = (parse_broadcast_round(round_data),) if isinstance(round_data, dict) else ()
		tournament_id = _required_id(tour.get("id"), "broadcast tournament")
		previous = results.get(tournament_id)
		if previous is not None and rounds:
			known_round_ids = {round_item.id for round_item in previous.rounds}
			rounds = previous.rounds + tuple(round_item for round_item in rounds if round_item.id not in known_round_ids)
		dates_data = tour.get("dates", [])
		dates = tuple(value for value in (_safe_timestamp(item) for item in dates_data) if value is not None) if isinstance(dates_data, list) else ()
		results[tournament_id] = BroadcastTournament(
			id=tournament_id,
			name=_required_text(tour.get("name"), "broadcast tournament name"),
			slug=_optional_text(tour.get("slug")) or tournament_id,
			url=_lichess_url(tour.get("url"), "broadcast tournament URL"),
			rounds=rounds if rounds else previous.rounds if previous is not None else (),
			dates=tuple(value for value in dates if value is not None),
			description=_optional_text(tour.get("description")),
			metadata_completeness=MetadataCompleteness.PREVIEW,
		)
	return BroadcastSearchPage(query, current_page, max_per_page, previous_page, next_page, tuple(results.values()))


def parse_broadcast_round_details(data: Any) -> BroadcastRoundDetails:
	if not isinstance(data, dict) or not isinstance(data.get("games"), list):
		raise ValueError("Lichess broadcast round details are invalid")
	round_item = parse_broadcast_round(data.get("round"))
	games = tuple(_parse_broadcast_game_summary(item) for item in data["games"])
	return BroadcastRoundDetails(round_item, games)


def _parse_broadcast_game_summary(data: Any) -> BroadcastGameSummary:
	if not isinstance(data, dict):
		raise ValueError("Lichess broadcast game summary is not an object")
	game_id = _required_id(data.get("id"), "broadcast game")
	players_data = data.get("players", [])
	if not isinstance(players_data, list) or len(players_data) > 2:
		players_data = []
	players = tuple(_parse_broadcast_player(item) for item in players_data[:2])
	white = players[0] if players else BroadcastPlayer()
	black = players[1] if len(players) > 1 else BroadcastPlayer()
	status_value = data.get("status")
	status = {
		"*": BroadcastGameStatus.UNFINISHED,
		"1-0": BroadcastGameStatus.WHITE_WON,
		"0-1": BroadcastGameStatus.BLACK_WON,
		"1/2-1/2": BroadcastGameStatus.DRAW,
		"½-½": BroadcastGameStatus.DRAW,
	}.get(status_value, BroadcastGameStatus.UNKNOWN)
	return BroadcastGameSummary(
		game_id,
		white,
		black,
		status,
		white_clock_centiseconds=_clock_centiseconds(white_clock=players_data[0].get("clock") if players_data and isinstance(players_data[0], dict) else None),
		black_clock_centiseconds=_clock_centiseconds(white_clock=players_data[1].get("clock") if len(players_data) > 1 and isinstance(players_data[1], dict) else None),
		think_time_raw=(
			data.get("thinkTime")
			if isinstance(data.get("thinkTime"), (int, float, str))
			and not isinstance(data.get("thinkTime"), bool)
			else None
		),
		last_move=_optional_text(data.get("lastMove")),
	)


def _parse_broadcast_player(data: Any) -> BroadcastPlayer:
	if not isinstance(data, dict):
		return BroadcastPlayer()
	return BroadcastPlayer(
		name=_optional_text(data.get("name")),
		title=_optional_text(data.get("title")),
		rating=_optional_positive_int(data.get("rating")),
		fide_id=_optional_positive_int(data.get("fideId")),
		federation=_optional_text(data.get("fed")),
	)


def _clock_centiseconds(*, white_clock: Any) -> int | None:
	"""Convert Lichess broadcast detail `players[*].clock` (already centiseconds) safely."""
	if isinstance(white_clock, bool) or not isinstance(white_clock, (int, float)):
		return None
	if not math.isfinite(white_clock) or white_clock < 0:
		return None
	return round(white_clock)


def parse_broadcast_pgn(text: str) -> BroadcastGame:
	if not isinstance(text, str) or not text.strip():
		raise ValueError("Lichess broadcast PGN is empty")
	stream = io.StringIO(text)
	try:
		game = chess.pgn.read_game(stream)
	except (ValueError, UnicodeError) as error:
		raise ValueError("Lichess broadcast PGN is invalid") from error
	if game is None:
		raise ValueError("Lichess broadcast PGN contains no game")
	if game.errors:
		raise ValueError("Lichess broadcast PGN contains illegal moves") from game.errors[0]
	if chess.pgn.read_game(stream) is not None:
		raise ValueError("Lichess broadcast PGN update contains more than one game")
	variant = game.headers.get("Variant", "Standard").replace(" ", "").casefold()
	if variant not in {"standard", "fromposition"}:
		raise ValueError("Only standard chess broadcast games are supported")
	game_id = _game_id_from_headers(game.headers)
	try:
		board = game.board()
		initial_fen = board.fen()
		starting_turn = "white" if board.turn else "black"
		fens = [initial_fen]
		moves = []
		last_move = None
		white_clock = None
		black_clock = None
		clock_history = [ClockHistoryEntry(0, None, None)]
		for node in game.mainline():
			move = node.move
			moving_color = board.turn
			last_move = board.san(move)
			moves.append(move.uci())
			board.push(move)
			fens.append(board.fen())
			clock_seconds = node.clock()
			if clock_seconds is not None:
				clock_centiseconds = max(0, round(clock_seconds * 100))
				if moving_color:
					white_clock = clock_centiseconds
				else:
					black_clock = clock_centiseconds
			elapsed = node.emt()
			clock_history.append(
				ClockHistoryEntry(
					len(moves),
					white_clock * 10 if white_clock is not None else None,
					black_clock * 10 if black_clock is not None else None,
					round(elapsed * 1000) if elapsed is not None else None,
				)
			)
		fen = board.fen()
	except (ValueError, AssertionError) as error:
		raise ValueError("Lichess broadcast PGN contains an invalid position") from error
	white = _optional_player_name(game.headers.get("White")) or "White"
	black = _optional_player_name(game.headers.get("Black")) or "Black"
	result = game.headers.get("Result", "*")
	if result not in {"*", "1-0", "0-1", "1/2-1/2", "½-½"}:
		result = "*"
	return BroadcastGame(
		game_id,
		white,
		black,
		fen,
		tuple(fens),
		tuple(moves),
		last_move,
		result,
		text,
		initial_fen=initial_fen,
		starting_turn=starting_turn,
		white_title=_optional_text(game.headers.get("WhiteTitle")),
		black_title=_optional_text(game.headers.get("BlackTitle")),
		white_rating=_optional_positive_int(game.headers.get("WhiteElo")),
		black_rating=_optional_positive_int(game.headers.get("BlackElo")),
		white_fide_id=_optional_positive_int(game.headers.get("WhiteFideId")),
		black_fide_id=_optional_positive_int(game.headers.get("BlackFideId")),
		white_federation=_optional_text(game.headers.get("WhiteFederation") or game.headers.get("WhiteCountry")),
		black_federation=_optional_text(game.headers.get("BlackFederation") or game.headers.get("BlackCountry")),
		white_clock_centiseconds=white_clock,
		black_clock_centiseconds=black_clock,
		clock_history=tuple(clock_history),
		board_number=(
			_optional_positive_int(game.headers.get("Board"))
			or _board_number_from_round_header(game.headers.get("Round"))
		),
	)


def broadcast_game_snapshot(game: BroadcastGame) -> SpectatorSnapshot:
	"""Adapt one validated read-only broadcast game to the shared spectator presentation model."""
	last_move = game.uci_moves[-1] if game.uci_moves else None
	last_move_capture = None
	if last_move is not None and len(game.fens) > 1:
		before_last = chess.Board(game.fens[-2])
		last_move_capture = before_last.is_capture(chess.Move.from_uci(last_move))
	initial_fen = game.initial_fen or (game.fens[0] if game.fens else None)
	variant = (
		"fromPosition"
		if initial_fen is not None and initial_fen != chess.STARTING_FEN
		else "standard"
	)
	return SpectatorSnapshot(
		game_id=game.game_id,
		fen=game.fen,
		initial_fen=initial_fen,
		turns=len(game.uci_moves),
		status="started" if game.result == "*" else "finished",
		last_move=last_move,
		last_move_capture=last_move_capture,
		white=SpectatorPlayer(name=game.white, rating=game.white_rating, title=game.white_title),
		black=SpectatorPlayer(name=game.black, rating=game.black_rating, title=game.black_title),
		variant=variant,
		speed=None,
		rated=None,
		white_centiseconds=game.white_clock_centiseconds,
		black_centiseconds=game.black_clock_centiseconds,
		revision=game.revision,
		history_fens=game.fens,
		history_moves=game.uci_moves,
	)


class BroadcastPgnFramer:
	"""Incremental game-at-a-time framing for Lichess's round PGN stream.

	The stream is line-oriented and a game may be delivered in several updates.
	This framer owns the boundary rules so the synchronous and asynchronous
	readers share them instead of duplicating a parser. A game is emitted as soon
	as its movetext line ends with the result token, and a block also ends at any
	tag line once movetext has begun or at a blank line — so a quiet round
	publishes its snapshot immediately and a missed boundary cannot merge two
	snapshots into one game.

	``strict=True`` (the default, used for one-shot exports) turns a game block
	that cannot be parsed into a ``ValueError``. ``strict=False`` is for the
	*live* round stream: one unparseable update — a variant board, an illegal
	move line, a partially delivered game — must not end a round that is still
	being played, so the block is logged and skipped and the next tag line
	resynchronises the framing. ``skipped`` counts those blocks so a consumer can
	tell "this response was unusable" from "one update was bad".
	"""

	__slots__ = ("_buffer", "_has_moves", "_strict", "skipped")

	def __init__(self, *, strict: bool = True) -> None:
		self._buffer: list[str] = []
		self._has_moves = False
		self._strict = strict
		self.skipped = 0

	def feed(self, raw_line: str) -> tuple[BroadcastGame, ...]:
		"""Feed one raw line; return the games completed by it."""
		# Lichess has been observed sending a repeated snapshot whose first tag
		# line starts with a space, and the live readers drop the blank lines a
		# PGN uses between games. So a block boundary is any tag line once
		# movetext has begun, not the exact ``[Event`` prefix: a missed boundary
		# merges two snapshots and python-chess then reports a legal move as
		# "illegal san" because the move list restarts mid-game.
		line = raw_line.strip()
		completed: list[BroadcastGame] = []
		if line.startswith("[") and self._has_moves and self._buffer:
			completed.extend(self._flush())
		if line:
			self._buffer.append(line)
			if not line.startswith("[") and not line.startswith("{"):
				self._has_moves = True
				# A round stream can sit silent for minutes between moves, so a
				# finished game must be published as soon as its result token
				# arrives. Waiting for the next block (or for a blank line the
				# reader drops) leaves the first snapshot buffered and the dialog
				# "waiting for round games" while the game is already visible.
				if _GAME_RESULT_TOKEN.search(line):
					completed.extend(self._flush())
				# A round stream can sit silent for minutes between moves, so a
				# finished game must be published as soon as its result token
				# arrives. Waiting for the next block (or for a blank line the
				# reader drops) leaves the first snapshot buffered and the dialog
				# "waiting for round games" while the game is already visible.

		elif self._has_moves and self._buffer:
			completed.extend(self._flush())
		return tuple(completed)

	def close(self) -> tuple[BroadcastGame, ...]:
		"""Flush any buffered game at end of stream."""
		if not self._buffer:
			return ()
		return self._flush()

	def _flush(self) -> tuple[BroadcastGame, ...]:
		buffer, self._buffer = self._buffer, []
		self._has_moves = False
		try:
			game = _parse_buffer(buffer)
		except ValueError:
			if self._strict:
				raise
			self.skipped += 1
			log.warning(
				"Skipping an unparseable Lichess broadcast PGN update; the round stream stays open"
			)
			return ()
		return (game,) if game is not None else ()


def iter_broadcast_pgn_games(lines, *, strict: bool = True):
	"""Frame game-at-a-time PGN updates from Lichess's round text stream."""
	framer = BroadcastPgnFramer(strict=strict)
	for raw_line in lines:
		yield from framer.feed(raw_line)
	yield from framer.close()


def confirm_broadcast_correction(round_pgn_text: str, candidate: BroadcastGame) -> BroadcastGame | None:
	"""Confirm an ambiguous broadcast game update against an authoritative round PGN."""
	for game in iter_broadcast_pgn_games(round_pgn_text.splitlines()):
		if game.game_id == candidate.game_id and game.uci_moves == candidate.uci_moves:
			return game
	return None


class LichessBroadcastClient:
	"""Official broadcast discovery and authenticated search."""

	def __init__(
		self,
		public_client: LichessClient,
		authenticated_client: AuthenticatedLichessClient | None = None,
		*,
		cache: LichessDataCache | None = None,
		account_id: str | None = None,
		gateway: LichessApiGateway | None = None,
	):
		self._public_client = public_client
		self._authenticated_client = authenticated_client
		self._cache = cache or LichessDataCache()
		self._account_id = account_id
		self._gateway = gateway

	def _run_read(
		self,
		*,
		endpoint: str,
		params: tuple[tuple[str, str], ...] = (),
		accept: str = "application/json",
		auth_partition: str = "public",
		work,
		priority: RequestPriority = RequestPriority.FOREGROUND,
		cancel_event=None,
	):
		if self._gateway is None:
			return work()
		account_partition = (
			self._account_id
			if auth_partition != "public" and self._account_id
			else "public"
		)
		identity = RequestIdentity(
			method="GET",
			endpoint=endpoint,
			params=params,
			accept=accept,
			account_partition=account_partition,
			auth_partition=auth_partition,
			semantics="read",
		)
		return self._gateway.execute(
			identity,
			work,
			priority=priority,
			deduplicable=True,
			cancel_event=cancel_event,
		)

	def list_official(self, cancel_event, *, force_refresh: bool = False) -> tuple[BroadcastTournament, ...]:
		cache_key = ("public", "official-broadcasts")
		cached = self._cache.get_fresh(cache_key)
		if cached is not None and not force_refresh:
			return cached.value
		generation = self._cache.begin_refresh(cache_key)
		items = self._run_read(
			endpoint="/api/broadcast",
			params=(("nb", "100"),),
			accept="application/x-ndjson",
			auth_partition="public",
			work=lambda: tuple(self._public_client.iter_ndjson("/api/broadcast?nb=100", cancel_event)),
			cancel_event=cancel_event,
		)
		result = tuple(parse_official_broadcast(item) for item in items)
		if not cancel_event.is_set():
			self._cache.put_if_current(cache_key, generation, result, ttl_seconds=300)
		return result

	def get_tournament(self, tournament_id: str, *, force_refresh: bool = False) -> BroadcastTournament:
		tournament_id = _required_id(tournament_id, "broadcast tournament")
		client = self._authenticated_client
		if client is None:
			raise PermissionError("Connect a Lichess account with the study:read scope to load broadcast details")
		cache_key = self._detail_cache_key("tournament", tournament_id)
		cached = self._cache.get_fresh(cache_key)
		if cached is not None and not force_refresh:
			return cached.value
		generation = self._cache.begin_refresh(cache_key)
		payload = self._run_read(
			endpoint=f"/api/broadcast/{tournament_id}",
			auth_partition="study:read",
			work=lambda: client.get_json(f"/api/broadcast/{tournament_id}"),
		)
		result = parse_official_broadcast(payload)
		self._cache.put_if_current(cache_key, generation, result, ttl_seconds=300)
		return result

	def get_round(self, round_id: str, *, force_refresh: bool = False) -> BroadcastRoundDetails:
		round_id = _required_id(round_id, "broadcast round")
		client = self._authenticated_client
		if client is None:
			raise PermissionError("Connect a Lichess account with the study:read scope to load broadcast details")
		cache_key = self._detail_cache_key("round", round_id)
		cached = self._cache.get_fresh(cache_key)
		if cached is not None and not force_refresh:
			return cached.value
		generation = self._cache.begin_refresh(cache_key)
		path = f"/api/broadcast/-/-/{round_id}"
		payload = self._run_read(
			endpoint=path,
			auth_partition="study:read",
			work=lambda: client.get_json(path),
		)
		result = parse_broadcast_round_details(payload)
		self._cache.put_if_current(cache_key, generation, result, ttl_seconds=120)
		return result

	def get_round_pgn(self, round_id: str, *, force_refresh: bool = False) -> tuple[BroadcastGame, ...]:
		round_id = _required_id(round_id, "broadcast round")
		client = self._authenticated_client
		if client is None:
			raise PermissionError("Connect a Lichess account with the study:read scope to export broadcast PGN")
		cache_key = self._detail_cache_key("round-pgn", round_id)
		cached = self._cache.get_fresh(cache_key)
		if cached is not None and not force_refresh:
			return cached.value
		generation = self._cache.begin_refresh(cache_key)
		path = f"/api/broadcast/round/{round_id}.pgn?clocks=1"
		text = self._run_read(
			endpoint=f"/api/broadcast/round/{round_id}.pgn",
			params=(("clocks", "1"),),
			accept="application/x-chess-pgn",
			auth_partition="study:read",
			work=lambda: client.get_text(path, accept="application/x-chess-pgn"),
		)
		games = tuple(iter_broadcast_pgn_games(text.splitlines()))
		if text.strip() and not games:
			raise ValueError("Lichess broadcast round PGN contains no valid games")
		self._cache.put_if_current(cache_key, generation, games, ttl_seconds=120)
		return games

	def search(
		self,
		query: str,
		page: int = 1,
		*,
		force_refresh: bool = False,
	) -> BroadcastSearchPage:
		if self._authenticated_client is None:
			raise PermissionError("Connect a Lichess account with the study:read scope to search all broadcasts")
		if not isinstance(query, str) or not query.strip() or len(query.strip()) > 100:
			raise ValueError("Broadcast search must contain 1 to 100 characters")
		if not isinstance(page, int) or not 1 <= page <= 20:
			raise ValueError("Broadcast search page must be from 1 to 20")
		normalized_query = query.strip()
		account_key = self._account_id or f"client:{id(self._authenticated_client)}"
		cache_key = (
			"account",
			account_key,
			"broadcast-search",
			normalized_query.casefold(),
			str(page),
		)
		cached = self._cache.get_fresh(cache_key)
		if cached is not None and not force_refresh:
			return cached.value
		generation = self._cache.begin_refresh(cache_key)
		path = "/api/broadcast/search?" + urlencode({"q": normalized_query, "page": page})
		client = self._authenticated_client
		payload = self._run_read(
			endpoint="/api/broadcast/search",
			params=(("page", str(page)), ("q", normalized_query)),
			auth_partition="study:read",
			work=lambda: client.get_json(path),
		)
		result = parse_broadcast_search_page(payload, query=normalized_query)
		self._cache.put_if_current(cache_key, generation, result, ttl_seconds=60)
		return result

	def _detail_cache_key(self, kind: str, identity: str) -> tuple[str, ...]:
		account = self._account_id or f"client:{id(self._authenticated_client)}"
		return ("account", account, "broadcast", kind, identity)


class AsyncLichessBroadcastClient:
	"""Coroutine official-broadcast client for the browser and the index refresh.

	The public index needs no credential; the tournament, round, PGN and search
	reads need the account's ``study:read`` token, which the transport supplies as
	an authenticated coroutine client. Both this client and
	:class:`LichessBroadcastClient` use the platform's shared memory cache and the
	same cache keys, TTLs and refresh generations, so the two implementations
	cannot disagree about freshness, and every read is cancellable by the task
	that owns it.
	"""

	_OFFICIAL_CACHE_KEY = ("public", "official-broadcasts")
	_OFFICIAL_TTL_SECONDS = 300.0
	_TOURNAMENT_TTL_SECONDS = 300.0
	_ROUND_TTL_SECONDS = 120.0
	_SEARCH_TTL_SECONDS = 60.0

	def __init__(
		self,
		public_client,
		*,
		authenticated_client=None,
		cache: LichessDataCache | None = None,
		gateway: AsyncLichessApiGateway | None = None,
		account_id: str | None = None,
	):
		self._public_client = public_client
		self._authenticated_client = authenticated_client
		self._cache = cache or LichessDataCache()
		self._gateway = gateway
		self._account_id = account_id

	async def _read(
		self,
		*,
		endpoint: str,
		params: tuple[tuple[str, str], ...] = (),
		accept: str = "application/json",
		auth_partition: str = "public",
		work,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	):
		"""Run one finite read through the coroutine scheduler."""
		if self._gateway is None:
			return await work()
		account_partition = (
			self._account_id
			if auth_partition != "public" and self._account_id
			else "public"
		)
		return await self._gateway.execute(
			RequestIdentity(
				method="GET",
				endpoint=endpoint,
				params=params,
				accept=accept,
				account_partition=account_partition,
				auth_partition=auth_partition,
				semantics="read",
			),
			work,
			priority=priority,
			deduplicable=True,
		)

	def _require_authenticated(self):
		client = self._authenticated_client
		if client is None:
			raise PermissionError(
				"Connect a Lichess account with the study:read scope to load broadcast details"
			)
		return client

	def _detail_cache_key(self, kind: str, identity: str) -> tuple[str, ...]:
		account = self._account_id or f"client:{id(self._authenticated_client)}"
		return ("account", account, "broadcast", kind, identity)

	async def list_official(
		self,
		*,
		force_refresh: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> tuple[BroadcastTournament, ...]:
		"""Read the public official-broadcast index."""
		cached = self._cache.get_fresh(self._OFFICIAL_CACHE_KEY)
		if cached is not None and not force_refresh:
			return cached.value
		generation = self._cache.begin_refresh(self._OFFICIAL_CACHE_KEY)
		path = "/api/broadcast?nb=100"

		async def read() -> tuple[BroadcastTournament, ...]:
			items = []
			async for payload in self._public_client.iter_ndjson(path):
				items.append(parse_official_broadcast(payload))
			return tuple(items)

		result = await self._read(
			endpoint="/api/broadcast",
			params=(("nb", "100"),),
			accept="application/x-ndjson",
			work=read,
			priority=priority,
		)
		self._cache.put_if_current(
			self._OFFICIAL_CACHE_KEY,
			generation,
			result,
			ttl_seconds=self._OFFICIAL_TTL_SECONDS,
		)
		return result

	async def get_tournament(
		self,
		tournament_id: str,
		*,
		force_refresh: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> BroadcastTournament:
		"""Read one official broadcast tournament's details."""
		tournament_id = _required_id(tournament_id, "broadcast tournament")
		client = self._require_authenticated()
		cache_key = self._detail_cache_key("tournament", tournament_id)
		cached = self._cache.get_fresh(cache_key)
		if cached is not None and not force_refresh:
			return cached.value
		generation = self._cache.begin_refresh(cache_key)
		path = f"/api/broadcast/{tournament_id}"
		payload = await self._read(
			endpoint=path,
			auth_partition="study:read",
			work=lambda: client.get_json(path),
			priority=priority,
		)
		result = parse_official_broadcast(payload)
		self._cache.put_if_current(
			cache_key, generation, result, ttl_seconds=self._TOURNAMENT_TTL_SECONDS
		)
		return result

	async def get_round(
		self,
		round_id: str,
		*,
		force_refresh: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> BroadcastRoundDetails:
		"""Read one broadcast round's details."""
		round_id = _required_id(round_id, "broadcast round")
		client = self._require_authenticated()
		cache_key = self._detail_cache_key("round", round_id)
		cached = self._cache.get_fresh(cache_key)
		if cached is not None and not force_refresh:
			return cached.value
		generation = self._cache.begin_refresh(cache_key)
		path = f"/api/broadcast/-/-/{round_id}"
		payload = await self._read(
			endpoint=path,
			auth_partition="study:read",
			work=lambda: client.get_json(path),
			priority=priority,
		)
		result = parse_broadcast_round_details(payload)
		self._cache.put_if_current(
			cache_key, generation, result, ttl_seconds=self._ROUND_TTL_SECONDS
		)
		return result

	async def get_round_pgn(
		self,
		round_id: str,
		*,
		force_refresh: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> tuple[BroadcastGame, ...]:
		"""Read a broadcast round's complete PGN (one game per board)."""
		round_id = _required_id(round_id, "broadcast round")
		client = self._require_authenticated()
		cache_key = self._detail_cache_key("round-pgn", round_id)
		cached = self._cache.get_fresh(cache_key)
		if cached is not None and not force_refresh:
			return cached.value
		generation = self._cache.begin_refresh(cache_key)
		path = f"/api/broadcast/round/{round_id}.pgn?clocks=1"
		text = await self._read(
			endpoint=f"/api/broadcast/round/{round_id}.pgn",
			params=(("clocks", "1"),),
			accept="application/x-chess-pgn",
			auth_partition="study:read",
			work=lambda: client.get_text(path, accept="application/x-chess-pgn"),
			priority=priority,
		)
		games = tuple(iter_broadcast_pgn_games(text.splitlines()))
		if text.strip() and not games:
			raise ValueError("Lichess broadcast round PGN contains no valid games")
		self._cache.put_if_current(
			cache_key, generation, games, ttl_seconds=self._ROUND_TTL_SECONDS
		)
		return games

	async def search(
		self,
		query: str,
		page: int = 1,
		*,
		force_refresh: bool = False,
		priority: RequestPriority = RequestPriority.FOREGROUND,
	) -> BroadcastSearchPage:
		"""Search all official broadcasts; the pagination contract mirrors the thread client."""
		client = self._require_authenticated()
		if not isinstance(query, str) or not query.strip() or len(query.strip()) > 100:
			raise ValueError("Broadcast search must contain 1 to 100 characters")
		if not isinstance(page, int) or not 1 <= page <= 20:
			raise ValueError("Broadcast search page must be from 1 to 20")
		normalized_query = query.strip()
		account_key = self._account_id or f"client:{id(client)}"
		cache_key = (
			"account",
			account_key,
			"broadcast-search",
			normalized_query.casefold(),
			str(page),
		)
		cached = self._cache.get_fresh(cache_key)
		if cached is not None and not force_refresh:
			return cached.value
		generation = self._cache.begin_refresh(cache_key)
		path = "/api/broadcast/search?" + urlencode({"q": normalized_query, "page": page})
		payload = await self._read(
			endpoint="/api/broadcast/search",
			params=(("page", str(page)), ("q", normalized_query)),
			auth_partition="study:read",
			work=lambda: client.get_json(path),
			priority=priority,
		)
		result = parse_broadcast_search_page(payload, query=normalized_query)
		self._cache.put_if_current(
			cache_key, generation, result, ttl_seconds=self._SEARCH_TTL_SECONDS
		)
		return result


def _parse_buffer(lines: list[str]) -> BroadcastGame | None:
	text = "\n".join(lines).strip()
	if not text:
		return None
	return parse_broadcast_pgn(text + "\n")


def _game_id_from_headers(headers) -> str:
	for key in ("GameURL", "Site"):
		value = headers.get(key)
		if isinstance(value, str):
			parts = [part for part in urlsplit(value).path.split("/") if part]
			if parts and _BROADCAST_ID.fullmatch(parts[-1]):
				return parts[-1]
	raise ValueError("Lichess broadcast PGN is missing a valid game id")


def _required_id(value: Any, label: str) -> str:
	if not isinstance(value, str) or not _BROADCAST_ID.fullmatch(value):
		raise ValueError(f"Lichess {label} id is invalid")
	return value


def _required_text(value: Any, label: str) -> str:
	if not isinstance(value, str) or not value.strip():
		raise ValueError(f"Lichess {label} is invalid")
	return value.strip()


def _optional_text(value: Any) -> str | None:
	return value.strip() if isinstance(value, str) and value.strip() else None


def _optional_player_name(value: Any) -> str | None:
	text = _optional_text(value)
	return None if text in (None, "?") else text


def _safe_timestamp(value: Any) -> int | None:
	if value is None:
		return None
	if isinstance(value, bool) or not isinstance(value, int) or value < 0:
		return None
	return value


def _required_page(value: Any, label: str) -> int:
	if isinstance(value, bool) or not isinstance(value, int) or value < 1:
		raise ValueError(f"Lichess broadcast search {label} is invalid")
	return value


def _optional_page(value: Any, label: str) -> int | None:
	if value is None:
		return None
	return _required_page(value, label)


def _optional_positive_int(value: Any) -> int | None:
	if isinstance(value, bool):
		return None
	try:
		parsed = int(value)
	except (TypeError, ValueError):
		return None
	return parsed if parsed > 0 else None


def _board_number_from_round_header(value: Any) -> int | None:
	"""Extract the board number from Lichess broadcast `[Round "10.20"]` headers."""
	if not isinstance(value, str) or "." not in value:
		return None
	suffix = value.rsplit(".", 1)[-1].strip()
	return _optional_positive_int(suffix)


def _lichess_url(value: Any, label: str) -> str:
	if not isinstance(value, str):
		raise ValueError(f"Lichess {label} is invalid")
	parts = urlsplit(value)
	if parts.scheme != "https" or parts.hostname != "lichess.org" or parts.username or parts.password:
		raise ValueError(f"Lichess {label} is invalid")
	return value
