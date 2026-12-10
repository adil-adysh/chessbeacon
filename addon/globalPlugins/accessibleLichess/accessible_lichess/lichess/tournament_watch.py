from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote

from ..application.lichess_platform import RequestPriority
from .cache import LichessDataCache
from .client import LichessClient, LichessStream
from .gateway import LichessApiGateway, RequestIdentity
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
	request_id: int | None = None
	tournament_id: str | None = None


@dataclass
class _DiscoveryRequest:
	request_id: int
	kind: str
	cancel: threading.Event
	tournament_id: str | None = None
	stream: LichessStream | None = None
	thread: threading.Thread | None = None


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


class TournamentDiscoveryPort(Protocol):
	"""What the Watch Live dialog needs from a discovery implementation.

	Both ``TournamentDiscoveryService`` (daemon threads) and
	``AsyncTournamentDiscoveryService`` (runtime tasks) satisfy this, so the UI
	never branches on the execution model. ``nonblocking_close`` says whether
	``close()`` may be called inline on NVDA's UI thread.
	"""

	nonblocking_close: bool

	def refresh_tournaments(self, *, force_refresh: bool = False) -> int: ...

	def refresh_games(self, tournament_id: str) -> int: ...

	def cancel_games(self) -> None: ...

	def drain_events(self, limit: int = 64) -> tuple[TournamentWatchEvent, ...]: ...

	def close(self) -> None: ...


class LichessTournamentClient:
	"""Public tournament API wrapper. Call methods from worker threads."""

	def __init__(
		self,
		*,
		transport: Transport = urllib_transport,
		timeout: float = 10.0,
		cache: LichessDataCache | None = None,
		gateway: LichessApiGateway | None = None,
	):
		self._client = LichessClient(transport=transport, timeout=timeout)
		self._cache = cache or LichessDataCache()
		self._gateway = gateway

	def current_tournaments(
		self,
		*,
		force_refresh: bool = False,
		refresh_generation: int | None = None,
	) -> tuple[ArenaTournament, ...]:
		cache_key = ("public", "arena-tournaments", "started")
		generation = refresh_generation
		cached = self._cache.get_fresh(cache_key)
		if cached is not None and not force_refresh:
			return cached.value
		if generation is None:
			generation = self._cache.begin_refresh(cache_key)
		try:
			if self._gateway is not None:
				raw = self._gateway.execute(
					RequestIdentity(
						method="GET",
						endpoint="/api/tournament",
						accept="application/json",
						account_partition="public",
						auth_partition="public",
						semantics="read",
					),
					lambda: self._client.get_text("/api/tournament", accept="application/json"),
					priority=RequestPriority.FOREGROUND,
				)
			else:
				raw = self._client.get_text("/api/tournament", accept="application/json")
			payload = json.loads(raw)
		except json.JSONDecodeError as error:
			raise ValueError("Lichess tournament list contains invalid JSON") from error
		tournaments = parse_active_tournaments(payload)
		self._cache.put_if_current(cache_key, generation, tournaments, ttl_seconds=15)
		return tournaments

	def begin_tournament_refresh(self) -> int:
		return self._cache.begin_refresh(("public", "arena-tournaments", "started"))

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

	nonblocking_close = False

	def __init__(self, client: LichessTournamentClient, *, queue_limit: int = 64, join_timeout: float = 2.0):
		import queue

		if queue_limit < 1 or join_timeout <= 0:
			raise ValueError("invalid tournament discovery settings")
		self._client = client
		self._events = queue.Queue(maxsize=queue_limit)
		self._join_timeout = join_timeout
		self._lock = threading.Lock()
		self._done = threading.Event()
		self._done.set()
		self._closed = False
		self._next_request_id = 0
		self._requests: dict[int, _DiscoveryRequest] = {}
		self._latest_request: dict[str, int] = {}

	def refresh_tournaments(self, *, force_refresh: bool = False) -> int:
		generation = self._client.begin_tournament_refresh()
		return self._start(
			"tournaments",
			None,
			lambda request: self._load_tournaments(request, force_refresh, generation),
			"ChessBeacon-LichessTournaments",
		)

	def refresh_games(self, tournament_id: str) -> int:
		tournament_id = parse_tournament_id(tournament_id)
		return self._start(
			"games",
			tournament_id,
			lambda request: self._load_games(request, tournament_id),
			"ChessBeacon-LichessTournamentGames",
		)

	def cancel_games(self) -> None:
		self._cancel_latest("games")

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
		with self._lock:
			self._closed = True
			requests = tuple(self._requests.values())
			self._latest_request.clear()
			streams = []
			threads = []
			for request in requests:
				request.cancel.set()
				if request.stream is not None:
					streams.append(request.stream)
				if request.thread is not None:
					threads.append(request.thread)
		for stream in streams:
			self._close_stream_async(stream)
		for thread in threads:
			if thread is not threading.current_thread():
				thread.join(self._join_timeout)
		with self._lock:
			if not self._requests:
				self._done.set()

	def _start(self, kind: str, tournament_id: str | None, target, name: str) -> int:
		old_stream = None
		start_error = None
		with self._lock:
			if self._closed:
				raise RuntimeError("tournament discovery service is closed")
			old_id = self._latest_request.get(kind)
			old_request = self._requests.get(old_id) if old_id is not None else None
			if old_request is not None:
				old_request.cancel.set()
				old_stream = old_request.stream
			self._next_request_id += 1
			request = _DiscoveryRequest(
				self._next_request_id,
				kind,
				threading.Event(),
				tournament_id,
			)
			self._requests[request.request_id] = request
			self._latest_request[kind] = request.request_id
			self._done.clear()
			request.thread = threading.Thread(
				target=self._run,
				args=(request, target),
				name=name,
				daemon=True,
			)
			try:
				request.thread.start()
			except RuntimeError as error:
				request.cancel.set()
				self._requests.pop(request.request_id, None)
				if self._latest_request.get(kind) == request.request_id:
					self._latest_request.pop(kind, None)
				if not self._requests:
					self._done.set()
				start_error = error
		if old_stream is not None:
			self._close_stream_async(old_stream)
		if start_error is not None:
			raise start_error
		return request.request_id

	def _cancel_latest(self, kind: str) -> None:
		stream = None
		with self._lock:
			request_id = self._latest_request.pop(kind, None)
			request = self._requests.get(request_id) if request_id is not None else None
			if request is not None:
				request.cancel.set()
				stream = request.stream
		if stream is not None:
			self._close_stream_async(stream)

	def _run(self, request: _DiscoveryRequest, target) -> None:
		try:
			target(request)
		except (OSError, RuntimeError, TimeoutError, ValueError, AttributeError, TypeError) as error:
			if not request.cancel.is_set():
				self._publish(
					request,
					TournamentWatchEvent(
						"error",
						error=str(error),
						request_id=request.request_id,
						tournament_id=request.tournament_id,
					),
				)
		finally:
			with self._lock:
				self._requests.pop(request.request_id, None)
				if not self._requests:
					self._done.set()

	def _load_tournaments(
		self,
		request: _DiscoveryRequest,
		force_refresh: bool,
		generation: int,
	) -> None:
		tournaments = self._client.current_tournaments(
			force_refresh=force_refresh,
			refresh_generation=generation,
		)
		if not request.cancel.is_set():
			self._publish(
				request,
				TournamentWatchEvent("tournaments", tournaments=tournaments, request_id=request.request_id),
			)
			self._publish(
				request,
				TournamentWatchEvent("tournaments_complete", request_id=request.request_id),
			)

	def _load_games(self, request: _DiscoveryRequest, tournament_id: str) -> None:
		stream = self._client.open_live_games_stream(tournament_id)
		with self._lock:
			request.stream = stream
			cancelled_while_opening = self._closed or request.cancel.is_set()
		if cancelled_while_opening:
			stream.close()
			return
		seen: set[str] = set()
		processed = 0
		try:
			for payload in stream.iter_events(request.cancel):
				if request.cancel.is_set():
					return
				processed += 1
				game = parse_live_tournament_game(payload)
				if game is not None and game.game_id not in seen:
					seen.add(game.game_id)
					self._publish(
						request,
						TournamentWatchEvent(
							"game",
							game=game,
							request_id=request.request_id,
							tournament_id=tournament_id,
						),
					)
				elif processed % 50 == 0:
					self._publish(
						request,
						TournamentWatchEvent(
							"progress",
							processed_games=processed,
							request_id=request.request_id,
							tournament_id=tournament_id,
						),
					)
			if not request.cancel.is_set():
				self._publish(
					request,
					TournamentWatchEvent(
						"games_complete",
						processed_games=processed,
						request_id=request.request_id,
						tournament_id=tournament_id,
					),
				)
		finally:
			stream.close()
			with self._lock:
				if request.stream is stream:
					request.stream = None

	def _publish(self, request: _DiscoveryRequest, event: TournamentWatchEvent) -> None:
		import queue

		while self._request_is_current(request):
			try:
				self._events.put(event, timeout=0.05)
				return
			except queue.Full:
				continue

	def _request_is_current(self, request: _DiscoveryRequest) -> bool:
		with self._lock:
			return (
				not self._closed
				and not request.cancel.is_set()
				and self._latest_request.get(request.kind) == request.request_id
			)

	@staticmethod
	def _close_stream_async(stream: LichessStream) -> None:
		threading.Thread(target=stream.close, name="ChessBeaconTournamentStreamClose", daemon=True).start()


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
