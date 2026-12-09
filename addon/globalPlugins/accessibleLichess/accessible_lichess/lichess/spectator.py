from __future__ import annotations

import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

import chess

from .client import LichessClient, LichessStream
from .transport import Transport, urllib_transport

_GAME_ID = re.compile(r"^[A-Za-z0-9]{8}$")


def parse_game_id(value: str) -> str:
	"""Return an eight-character game id from an id or lichess.org URL."""
	if not isinstance(value, str):
		raise ValueError("Enter a Lichess game ID or URL")
	value = value.strip()
	if _GAME_ID.fullmatch(value):
		return value
	parsed = urlparse(value)
	if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"lichess.org", "www.lichess.org"}:
		raise ValueError("Enter an eight-character game ID or a lichess.org game URL")
	for segment in unquote(parsed.path).split("/"):
		if segment.casefold() not in {"analysis", "study", "broadcast", "broadcasts", "@"} and _GAME_ID.fullmatch(segment):
			return segment
	raise ValueError("The Lichess URL does not contain a game ID")


@dataclass(frozen=True)
class SpectatorPlayer:
	name: str | None = None
	username: str | None = None
	rating: int | None = None
	title: str | None = None


@dataclass(frozen=True)
class SpectatorDescription:
	game_id: str
	fen: str | None
	initial_fen: str | None
	turns: int | None
	status: str | None
	last_move: str | None
	white: SpectatorPlayer
	black: SpectatorPlayer
	variant: str | None
	speed: str | None
	rated: bool | None
	winner: str | None = None
	white_centiseconds: int | None = None
	black_centiseconds: int | None = None

	@property
	def time_control(self) -> str | None:
		return self.speed

	@property
	def white_name(self) -> str | None:
		return self.white.name or self.white.username

	@property
	def black_name(self) -> str | None:
		return self.black.name or self.black.username

	@property
	def white_rating(self) -> int | None:
		return self.white.rating

	@property
	def black_rating(self) -> int | None:
		return self.black.rating


@dataclass(frozen=True)
class SpectatorPositionUpdate:
	fen: str
	last_move: str | None
	white_centiseconds: int | None
	black_centiseconds: int | None

	@property
	def white_seconds(self) -> float | None:
		return self.white_centiseconds / 100.0 if self.white_centiseconds is not None else None

	@property
	def black_seconds(self) -> float | None:
		return self.black_centiseconds / 100.0 if self.black_centiseconds is not None else None


def parse_spectator_event(data: Mapping[str, object]) -> SpectatorDescription | SpectatorPositionUpdate:
	"""Validate one official `/api/stream/game/{id}` NDJSON entry."""
	if not isinstance(data, Mapping):
		raise ValueError("Spectator event must be a JSON object")
	is_description = "id" in data
	fen = data.get("fen")
	raw_initial_fen = data.get("initialFen") if is_description else None
	initial_fen: str | None = None
	if raw_initial_fen is not None:
		if not isinstance(raw_initial_fen, str):
			raise ValueError("Spectator description contains an invalid initial FEN")
		if raw_initial_fen == "startpos":
			initial_fen = None
		else:
			initial_fen = raw_initial_fen
	turns = data.get("turns") if is_description else None
	if turns is not None and (not isinstance(turns, int) or isinstance(turns, bool) or turns < 0):
		raise ValueError("Spectator description contains an invalid turn count")
	if fen is None and is_description and turns in (None, 0):
		if initial_fen is not None:
			fen = initial_fen
		elif raw_initial_fen == "startpos":
			fen = chess.STARTING_FEN
	if fen is None and not is_description:
		raise ValueError("Spectator event is missing a valid FEN")
	if fen is not None:
		if not isinstance(fen, str):
			raise ValueError("Spectator event is missing a valid FEN")
		try:
			board = chess.Board(fen)
		except ValueError as error:
			raise ValueError("Spectator event contains an invalid FEN") from error
		if not board.is_valid():
			raise ValueError("Spectator event contains an invalid FEN")
	last_move = data.get("lastMove", data.get("lm"))
	if last_move is not None:
		if not isinstance(last_move, str):
			raise ValueError("Spectator event contains an invalid last move")
		try:
			move = chess.Move.from_uci(last_move)
		except ValueError as error:
			raise ValueError("Spectator event contains an invalid last move") from error
		if move.uci() != last_move:
			raise ValueError("Spectator event contains an invalid last move")
	white_centiseconds = _optional_clock_seconds_to_centiseconds(data.get("wc"), "white clock")
	black_centiseconds = _optional_clock_seconds_to_centiseconds(data.get("bc"), "black clock")
	if not is_description:
		assert isinstance(fen, str)
		return SpectatorPositionUpdate(fen, last_move, white_centiseconds, black_centiseconds)
	game_id = data.get("id")
	if not isinstance(game_id, str) or not _GAME_ID.fullmatch(game_id):
		raise ValueError("Spectator description is missing a valid game id")
	if initial_fen is not None:
		try:
			initial_board = chess.Board(initial_fen)
		except ValueError as error:
			raise ValueError("Spectator description contains an invalid initial FEN") from error
		if not initial_board.is_valid():
			raise ValueError("Spectator description contains an invalid initial FEN")
	status = _parse_status(data.get("status"))
	winner = data.get("winner")
	if winner is not None and winner not in {"white", "black"}:
		raise ValueError("Spectator description contains an invalid winner")
	variant = data.get("variant")
	variant_key = variant.get("key") if isinstance(variant, Mapping) else None
	if variant_key is not None and not isinstance(variant_key, str):
		raise ValueError("Spectator description contains an invalid variant")
	speed = _optional_string(data.get("speed"), "speed")
	rated = data.get("rated")
	if rated is not None and not isinstance(rated, bool):
		raise ValueError("Spectator description contains an invalid rated flag")
	players = data.get("players")
	if players is not None and not isinstance(players, Mapping):
		raise ValueError("Spectator description contains invalid player data")
	players = players if isinstance(players, Mapping) else {}
	return SpectatorDescription(
		game_id=game_id,
		fen=fen,
		initial_fen=initial_fen,
		turns=turns,
		status=status,
		last_move=last_move,
		white=_parse_player(players.get("white")),
		black=_parse_player(players.get("black")),
		variant=variant_key,
		speed=speed,
		rated=rated,
		winner=winner,
		white_centiseconds=white_centiseconds,
		black_centiseconds=black_centiseconds,
	)


class LichessSpectator:
	"""Unauthenticated access to the public spectator stream and game export."""

	def __init__(self, *, transport: Transport | None = None, timeout: float = 10.0):
		self._client = LichessClient(transport=transport or urllib_transport, timeout=timeout)

	def stream(self, game_id: str, cancel_event: threading.Event | None = None) -> LichessStream:
		game_id = parse_game_id(game_id)
		return self._client.open_stream(f"/api/stream/game/{game_id}")

	def export_pgn(self, game_id: str) -> str:
		game_id = parse_game_id(game_id)
		return self._client.get_text(f"/game/export/{game_id}", accept="application/x-chess-pgn")


def _parse_player(value: object) -> SpectatorPlayer:
	if value is None:
		return SpectatorPlayer()
	if not isinstance(value, Mapping):
		raise ValueError("Spectator description contains invalid player data")
	user = value.get("user")
	if user is not None and not isinstance(user, Mapping):
		raise ValueError("Spectator description contains invalid player user data")
	user = user if isinstance(user, Mapping) else {}
	name = _optional_string(user.get("name"), "player name")
	username = _optional_string(user.get("id"), "player id")
	title = _optional_string(user.get("title"), "player title")
	rating = value.get("rating")
	if rating is not None and (not isinstance(rating, int) or isinstance(rating, bool) or rating < 0):
		raise ValueError("Spectator description contains an invalid player rating")
	return SpectatorPlayer(name, username, rating, title)


def _parse_status(value: object) -> str | None:
	if value is None:
		return None
	if isinstance(value, str):
		return value
	if isinstance(value, Mapping):
		status_id = value.get("id")
		if status_id is not None and (not isinstance(status_id, int) or isinstance(status_id, bool)):
			raise ValueError("Spectator description contains an invalid status")
		name = value.get("name")
		if not isinstance(name, str) or not name:
			raise ValueError("Spectator description contains an invalid status")
		return name
	raise ValueError("Spectator description contains an invalid status")


def _optional_string(value: object, label: str) -> str | None:
	if value is not None and not isinstance(value, str):
		raise ValueError(f"Spectator description contains an invalid {label}")
	return value


def _optional_clock_seconds_to_centiseconds(value: object, label: str) -> int | None:
	"""Convert `/api/stream/game/{id}` `wc`/`bc` integer seconds to centiseconds."""
	if value is None:
		return None
	if isinstance(value, bool) or not isinstance(value, (int, float)):
		raise ValueError(f"Spectator event contains an invalid {label}")
	import math

	if not math.isfinite(value) or value < 0:
		raise ValueError(f"Spectator event contains an invalid {label}")
	return round(value * 100)
