# Invalid Lichess wire data is consistently surfaced as ValueError to parser callers.
# ruff: noqa: TRY004

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import chess
import chess.pgn

from .cache import LichessDataCache
from .client import AuthenticatedLichessClient, LichessClient
from .spectator import SpectatorPlayer
from .spectator_stream import SpectatorSnapshot

_BROADCAST_ID = re.compile(r"^[A-Za-z0-9]{8}$")


@dataclass(frozen=True)
class BroadcastRound:
	id: str
	name: str
	slug: str
	url: str
	ongoing: bool
	starts_at: int | None = None
	finished_at: int | None = None

	@property
	def label(self) -> str:
		state = "live" if self.ongoing else "finished" if self.finished_at is not None else "scheduled"
		return f"{self.name}, {state}"


@dataclass(frozen=True)
class BroadcastTournament:
	id: str
	name: str
	slug: str
	url: str
	rounds: tuple[BroadcastRound, ...]
	dates: tuple[int, ...] = ()
	description: str | None = None

	@property
	def label(self) -> str:
		return f"{self.name}, {len(self.rounds)} rounds"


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

	@property
	def label(self) -> str:
		return f"{self.white} versus {self.black}, {self.result}, game {self.game_id}"


def parse_broadcast_round(data: Any) -> BroadcastRound:
	if not isinstance(data, dict):
		raise ValueError("Lichess broadcast round is not an object")
	round_id = _required_id(data.get("id"), "broadcast round")
	name = _required_text(data.get("name"), "broadcast round name")
	slug = _optional_text(data.get("slug")) or round_id
	url = _lichess_url(data.get("url"), "broadcast round URL")
	ongoing = data.get("ongoing", False)
	if not isinstance(ongoing, bool):
		raise ValueError("Lichess broadcast round has an invalid ongoing flag")
	starts_at = _optional_timestamp(data.get("startsAt"), "round start")
	finished_at = _optional_timestamp(data.get("finishedAt"), "round finish")
	return BroadcastRound(round_id, name, slug, url, ongoing, starts_at, finished_at)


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
		raise ValueError("Lichess broadcast dates are not a list")
	dates = tuple(_optional_timestamp(value, "tournament date") for value in dates_data)
	if any(value is None for value in dates):
		raise ValueError("Lichess broadcast contains an invalid tournament date")
	description = tour.get("description")
	if description is not None and not isinstance(description, str):
		raise ValueError("Lichess broadcast description is invalid")
	return BroadcastTournament(tournament_id, name, slug, url, rounds, dates, description)


def parse_broadcast_search_page(data: Any) -> tuple[BroadcastTournament, ...]:
	if not isinstance(data, dict) or not isinstance(data.get("currentPageResults"), list):
		raise ValueError("Lichess broadcast search response is invalid")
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
		results[tournament_id] = BroadcastTournament(
			id=tournament_id,
			name=_required_text(tour.get("name"), "broadcast tournament name"),
			slug=_optional_text(tour.get("slug")) or tournament_id,
			url=_lichess_url(tour.get("url"), "broadcast tournament URL"),
			rounds=rounds if rounds else previous.rounds if previous is not None else (),
			dates=(),
			description=_optional_text(tour.get("description")),
		)
	return tuple(results.values())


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
	variant = game.headers.get("Variant", "Standard").casefold()
	if variant not in {"standard", "fromposition"}:
		raise ValueError("Only standard chess broadcast games are supported")
	game_id = _game_id_from_headers(game.headers)
	try:
		board = game.board()
		fens = [board.fen()]
		moves = []
		last_move = None
		for move in game.mainline_moves():
			last_move = board.san(move)
			moves.append(move.uci())
			board.push(move)
			fens.append(board.fen())
		fen = board.fen()
	except (ValueError, AssertionError) as error:
		raise ValueError("Lichess broadcast PGN contains an invalid position") from error
	white = _optional_text(game.headers.get("White")) or "White"
	black = _optional_text(game.headers.get("Black")) or "Black"
	result = game.headers.get("Result", "*")
	if result not in {"*", "1-0", "0-1", "1/2-1/2", "½-½"}:
		result = "*"
	return BroadcastGame(game_id, white, black, fen, tuple(fens), tuple(moves), last_move, result, text)


def broadcast_game_snapshot(game: BroadcastGame) -> SpectatorSnapshot:
	"""Adapt one validated read-only broadcast game to the shared spectator presentation model."""
	last_move = game.uci_moves[-1] if game.uci_moves else None
	last_move_capture = None
	if last_move is not None and len(game.fens) > 1:
		before_last = chess.Board(game.fens[-2])
		last_move_capture = before_last.is_capture(chess.Move.from_uci(last_move))
	return SpectatorSnapshot(
		game_id=game.game_id,
		fen=game.fen,
		initial_fen=game.fens[0] if game.fens else None,
		turns=len(game.uci_moves),
		status="started" if game.result == "*" else "finished",
		last_move=last_move,
		last_move_capture=last_move_capture,
		white=SpectatorPlayer(name=game.white),
		black=SpectatorPlayer(name=game.black),
		variant="standard",
		speed=None,
		rated=None,
		white_centiseconds=None,
		black_centiseconds=None,
		revision=game.revision,
	)


def iter_broadcast_pgn_games(lines):
	"""Frame game-at-a-time PGN updates from Lichess's round text stream."""
	buffer: list[str] = []
	has_moves = False
	for raw_line in lines:
		line = raw_line.rstrip("\r\n")
		if line.startswith('[Event ') and has_moves:
			game = _parse_buffer(buffer)
			if game is not None:
				yield game
			buffer = []
			has_moves = False
		if line.strip():
			buffer.append(line)
			if not line.startswith("[") and not line.startswith("{"):
				has_moves = True
		elif has_moves and buffer:
			game = _parse_buffer(buffer)
			if game is not None:
				yield game
			buffer = []
			has_moves = False
	if buffer:
		game = _parse_buffer(buffer)
		if game is not None:
			yield game


def classify_broadcast_update(existing: BroadcastGame | None, incoming: BroadcastGame) -> str:
	"""Classify a streamed broadcast game update relative to the current game."""
	if existing is None:
		return "initial"
	if incoming.game_id != existing.game_id:
		raise ValueError("Broadcast game update belongs to a different game")
	existing_len = len(existing.uci_moves)
	incoming_len = len(incoming.uci_moves)
	if incoming_len >= existing_len and incoming.uci_moves[:existing_len] == existing.uci_moves:
		if incoming_len > existing_len:
			return "continuation"
		return "metadata"
	return "ambiguous"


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
	):
		self._public_client = public_client
		self._authenticated_client = authenticated_client
		self._cache = cache or LichessDataCache()
		self._account_id = account_id

	def list_official(self, cancel_event, *, force_refresh: bool = False) -> tuple[BroadcastTournament, ...]:
		cache_key = ("public", "official-broadcasts")
		cached = self._cache.get_fresh(cache_key)
		if cached is not None and not force_refresh:
			return cached.value
		items = self._public_client.iter_ndjson("/api/broadcast?nb=100", cancel_event)
		result = tuple(parse_official_broadcast(item) for item in items)
		if not cancel_event.is_set():
			self._cache.put(cache_key, result, ttl_seconds=300)
		return result

	def search(
		self,
		query: str,
		page: int = 1,
		*,
		force_refresh: bool = False,
	) -> tuple[BroadcastTournament, ...]:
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
		path = "/api/broadcast/search?" + urlencode({"q": normalized_query, "page": page})
		result = parse_broadcast_search_page(self._authenticated_client.get_json(path))
		self._cache.put(cache_key, result, ttl_seconds=60)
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


def _optional_timestamp(value: Any, label: str) -> int | None:
	if value is None:
		return None
	if isinstance(value, bool) or not isinstance(value, int) or value < 0:
		raise ValueError(f"Lichess {label} timestamp is invalid")
	return value


def _lichess_url(value: Any, label: str) -> str:
	if not isinstance(value, str):
		raise ValueError(f"Lichess {label} is invalid")
	parts = urlsplit(value)
	if parts.scheme != "https" or parts.hostname != "lichess.org" or parts.username or parts.password:
		raise ValueError(f"Lichess {label} is invalid")
	return value
