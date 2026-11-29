from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from urllib.parse import quote

from .client import LichessClient, LichessStream
from .transport import Transport, urllib_transport

_TOURNAMENT_ID = re.compile(r"^[A-Za-z0-9]{8}$")


@dataclass(frozen=True)
class ArenaTournament:
	id: str
	name: str
	variant: str | None
	players: int | None
	clock_seconds: int | None
	increment_seconds: int | None

	@property
	def label(self) -> str:
		parts = [self.name]
		if self.variant:
			parts.append(self.variant)
		if self.players is not None:
			parts.append(f"{self.players} players")
		return ", ".join(parts)


@dataclass(frozen=True)
class TournamentGame:
	game_id: str
	white: str | None
	black: str | None
	variant: str | None
	speed: str | None
	rated: bool | None

	@property
	def label(self) -> str:
		white = self.white or "White"
		black = self.black or "Black"
		parts = [f"{white} versus {black}"]
		if self.speed:
			parts.append(self.speed)
		if self.variant and self.variant != "standard":
			parts.append(self.variant)
		if self.rated is not None:
			parts.append("rated" if self.rated else "casual")
		return ", ".join(parts)


@dataclass(frozen=True)
class TournamentWatchEvent:
	kind: str
	tournaments: tuple[ArenaTournament, ...] = ()
	game: TournamentGame | None = None
	processed_games: int | None = None
	error: str | None = None


def parse_tournament_id(value: str) -> str:
	if not isinstance(value, str) or not _TOURNAMENT_ID.fullmatch(value):
		raise ValueError("Enter a valid eight-character tournament ID")
	return value


def parse_active_tournaments(payload: object) -> tuple[ArenaTournament, ...]:
	if not isinstance(payload, Mapping) or not isinstance(payload.get("started"), list):
		raise ValueError("Lichess tournament response is missing its started list")
	tournaments: list[ArenaTournament] = []
	for item in payload["started"]:
		if not isinstance(item, Mapping):
			raise ValueError("Lichess tournament response contains an invalid tournament")
		tournament_id = parse_tournament_id(item.get("id"))
		name = item.get("fullName")
		if not isinstance(name, str) or not name.strip():
			raise ValueError("Lichess tournament response is missing a tournament name")
		variant_data = item.get("variant")
		variant = None
		if variant_data is not None:
			if not isinstance(variant_data, Mapping):
				raise ValueError("Lichess tournament response contains an invalid variant")
			variant_value = variant_data.get("name") or variant_data.get("key")
			if not isinstance(variant_value, str):
				raise ValueError("Lichess tournament response contains an invalid variant name")
			variant = variant_value
		players = _optional_nonnegative_int(item.get("nbPlayers"), "player count")
		clock = item.get("clock")
		if clock is not None and not isinstance(clock, Mapping):
			raise ValueError("Lichess tournament response contains an invalid clock")
		clock_seconds = _optional_nonnegative_int(clock.get("limit"), "clock limit") if clock else None
		increment = _optional_nonnegative_int(clock.get("increment"), "clock increment") if clock else None
		tournaments.append(
			ArenaTournament(tournament_id, name.strip(), variant, players, clock_seconds, increment)
		)
	return tuple(tournaments)


def parse_live_tournament_game(payload: object) -> TournamentGame | None:
	if not isinstance(payload, Mapping):
		raise ValueError("Lichess tournament game must be an object")
	game_id = payload.get("id")
	if not isinstance(game_id, str) or not _TOURNAMENT_ID.fullmatch(game_id):
		raise ValueError("Lichess tournament game has an invalid game ID")
	status = payload.get("status")
	if not isinstance(status, str):
		raise ValueError("Lichess tournament game is missing its status")
	if status != "started":
		return None
	players = payload.get("players", {})
	if not isinstance(players, Mapping):
		raise ValueError("Lichess tournament game has invalid players")
	white = _player_name(players.get("white"), "white")
	black = _player_name(players.get("black"), "black")
	variant = _optional_string(payload.get("variant"), "variant")
	speed = _optional_string(payload.get("speed"), "speed")
	rated = payload.get("rated")
	if rated is not None and not isinstance(rated, bool):
		raise ValueError("Lichess tournament game has invalid rated state")
	return TournamentGame(game_id, white, black, variant, speed, rated)


class LichessTournamentClient:
	"""Public tournament API wrapper. Call methods from worker threads."""

	def __init__(self, *, transport: Transport = urllib_transport, timeout: float = 10.0):
		self._client = LichessClient(transport=transport, timeout=timeout)

	def current_tournaments(self) -> tuple[ArenaTournament, ...]:
		try:
			payload = json.loads(self._client.get_text("/api/tournament", accept="application/json"))
		except json.JSONDecodeError as error:
			raise ValueError("Lichess tournament list contains invalid JSON") from error
		return parse_active_tournaments(payload)

	def live_games(self, tournament_id: str, cancel_event: threading.Event) -> Iterator[TournamentGame]:
		with self.open_live_games_stream(tournament_id) as stream:
			for payload in stream.iter_events(cancel_event):
				game = parse_live_tournament_game(payload)
				if game is not None:
					yield game

	def open_live_games_stream(self, tournament_id: str) -> LichessStream:
		tournament_id = parse_tournament_id(tournament_id)
		path = f"/api/tournament/{quote(tournament_id, safe='')}/games?moves=false&tags=true"
		return self._client.open_stream(path, accept="application/x-ndjson")


class TournamentDiscoveryService:
	"""Fetch tournament lists and games away from the UI thread."""

	def __init__(self, client: LichessTournamentClient, *, queue_limit: int = 64, join_timeout: float = 2.0):
		import queue

		if queue_limit < 1 or join_timeout <= 0:
			raise ValueError("invalid tournament discovery settings")
		self._client = client
		self._events = queue.Queue(maxsize=queue_limit)
		self._join_timeout = join_timeout
		self._lock = threading.Lock()
		self._cancel = threading.Event()
		self._done = threading.Event()
		self._done.set()
		self._active_stream: LichessStream | None = None
		self._thread: threading.Thread | None = None

	def refresh_tournaments(self) -> None:
		self._start(self._load_tournaments, "ChessBeacon-LichessTournaments")

	def refresh_games(self, tournament_id: str) -> None:
		tournament_id = parse_tournament_id(tournament_id)
		self._start(
			lambda cancel: self._load_games(tournament_id, cancel), "ChessBeacon-LichessTournamentGames"
		)

	def drain_events(self, limit: int = 64) -> tuple[TournamentWatchEvent, ...]:
		import queue

		if limit < 1:
			raise ValueError("limit must be positive")
		events = []
		for _ in range(limit):
			try:
				events.append(self._events.get_nowait())
			except queue.Empty:
				break
		return tuple(events)

	def wait(self, timeout: float | None = None) -> bool:
		return self._done.wait(timeout)

	def close(self) -> None:
		self._cancel.set()
		with self._lock:
			stream = self._active_stream
			thread = self._thread
		if stream is not None:
			stream.close()
		if thread is not None and thread is not threading.current_thread():
			thread.join(self._join_timeout)

	def _start(self, target, name: str) -> None:
		with self._lock:
			if self._thread is not None and self._thread.is_alive():
				raise RuntimeError("a tournament request is already running")
			self._cancel = threading.Event()
			self._done.clear()
			self._thread = threading.Thread(
				target=self._run,
				args=(target, self._cancel),
				name=name,
				daemon=True,
			)
			self._thread.start()

	def _run(self, target, cancel: threading.Event) -> None:
		try:
			target(cancel)
		except (OSError, RuntimeError, TimeoutError, ValueError) as error:
			if not cancel.is_set():
				self._publish(TournamentWatchEvent("error", error=str(error)))
		finally:
			self._done.set()

	def _load_tournaments(self, cancel: threading.Event) -> None:
		tournaments = self._client.current_tournaments()
		if not cancel.is_set():
			self._publish(TournamentWatchEvent("tournaments", tournaments=tournaments))
			self._publish(TournamentWatchEvent("tournaments_complete"))

	def _load_games(self, tournament_id: str, cancel: threading.Event) -> None:
		stream = self._client.open_live_games_stream(tournament_id)
		with self._lock:
			self._active_stream = stream
			cancelled_while_opening = self._cancel.is_set() or cancel.is_set()
		if cancelled_while_opening:
			stream.close()
			return
		seen: set[str] = set()
		processed = 0
		try:
			for payload in stream.iter_events(cancel):
				if cancel.is_set():
					return
				processed += 1
				game = parse_live_tournament_game(payload)
				if game is not None and game.game_id not in seen:
					seen.add(game.game_id)
					self._publish(TournamentWatchEvent("game", game=game))
				elif processed % 50 == 0:
					self._publish(TournamentWatchEvent("progress", processed_games=processed))
			if not cancel.is_set():
				self._publish(TournamentWatchEvent("games_complete", processed_games=processed))
		finally:
			stream.close()
			with self._lock:
				if self._active_stream is stream:
					self._active_stream = None

	def _publish(self, event: TournamentWatchEvent) -> None:
		import queue

		while not self._cancel.is_set():
			try:
				self._events.put(event, timeout=0.05)
				return
			except queue.Full:
				continue


def _player_name(value: object, color: str) -> str | None:
	if value is None:
		return None
	if not isinstance(value, Mapping):
		raise ValueError(f"Lichess tournament game has invalid {color} player")
	user = value.get("user")
	if user is None:
		return None
	if not isinstance(user, Mapping):
		raise ValueError(f"Lichess tournament game has invalid {color} user")
	name = user.get("name")
	if name is None:
		return None
	if not isinstance(name, str):
		raise ValueError(f"Lichess tournament game has invalid {color} name")
	return name


def _optional_string(value: object, label: str) -> str | None:
	if value is None:
		return None
	if not isinstance(value, str):
		raise ValueError(f"Lichess tournament game has invalid {label}")
	return value


def _optional_nonnegative_int(value: object, label: str) -> int | None:
	if value is None:
		return None
	if not isinstance(value, int) or isinstance(value, bool) or value < 0:
		raise ValueError(f"Lichess tournament response has invalid {label}")
	return value
