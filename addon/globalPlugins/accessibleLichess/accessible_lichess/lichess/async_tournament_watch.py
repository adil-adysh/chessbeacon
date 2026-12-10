"""Coroutine-owned Arena discovery: the tournament index and the live-game stream.

``TournamentDiscoveryService`` in :mod:`accessible_lichess.lichess.tournament_watch`
runs every refresh on a new daemon thread and hands a blocked stream close to
yet another thread. This module keeps the same public surface (monotonic request
ids, ``drain_events``, latest-request-wins per kind) but the work itself is one
runtime task per request:

    refresh -> runtime task -> async HTTP -> publish immutable events

Cancelling a quiet arena stream is therefore ``task.cancel()``; the response is
closed by the coroutine that owns it, so no retirement thread is involved.

The event queue stays a thread-safe ``queue.Queue`` because the consumer is the
wx timer on NVDA's UI thread, which cannot await. Publishing never blocks the
event loop (see ``_publish``).

These requests deliberately do not go through ``LichessApiGateway`` yet: that
scheduler still owns worker threads, and calling it here would put a blocking
call back on the loop. The index read is public, infrequent (15-second freshness)
and single-flight through the shared cache, so the gateway's 429 coordination is
not needed for it; discovery moves onto the gateway once the gateway itself is a
coroutine scheduler.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import queue
import threading
from dataclasses import dataclass
from urllib.parse import quote

from ..application.lichess_platform import RequestPriority
from ..application.runtime import ApplicationRuntime, Submission
from .cache import LichessDataCache
from .gateway import RequestIdentity
from .tournament_watch import (
	ArenaTournament,
	TournamentWatchEvent,
	parse_active_tournaments,
	parse_live_tournament_game,
	parse_tournament_id,
)

_INDEX_CACHE_KEY = ("public", "arena-tournaments", "started")
_INDEX_TTL_SECONDS = 15.0
_REQUEST_FAILURES = (OSError, RuntimeError, TimeoutError, ValueError, AttributeError, TypeError)
_INDEX_IDENTITY = RequestIdentity(
	method="GET",
	endpoint="/api/tournament",
	accept="application/json",
	account_partition="public",
	auth_partition="public",
	semantics="read",
)


class AsyncLichessTournamentClient:
	"""Coroutine tournament API, cache-first, sharing the platform memory cache.

	The 15-second fresh window is the same one the threading client uses, so a
	cached tournament list is served without a request even across the two
	implementations, and a superseded refresh cannot commit its result
	(``begin_refresh`` / ``put_if_current`` carry the generation).

	With a gateway the index read is scheduled like every other finite request
	(priority, single-flight and the shared 429 cooldown); without one it goes
	straight to the client, which is what the runtime-less fallback does.
	"""

	def __init__(
		self,
		client,
		*,
		cache: LichessDataCache | None = None,
		gateway=None,
	) -> None:
		self._client = client
		self._cache = cache or LichessDataCache()
		self._gateway = gateway

	def begin_tournament_refresh(self) -> int:
		return self._cache.begin_refresh(_INDEX_CACHE_KEY)

	async def _fetch_index(self) -> str:
		if self._gateway is None:
			return await self._client.get_text("/api/tournament", accept="application/json")
		return await self._gateway.execute(
			_INDEX_IDENTITY,
			lambda: self._client.get_text("/api/tournament", accept="application/json"),
			priority=RequestPriority.FOREGROUND,
		)

	async def current_tournaments(
		self,
		*,
		force_refresh: bool = False,
		refresh_generation: int | None = None,
	) -> tuple[ArenaTournament, ...]:
		cached = self._cache.get_fresh(_INDEX_CACHE_KEY)
		if cached is not None and not force_refresh:
			return cached.value
		generation = (
			refresh_generation if refresh_generation is not None else self.begin_tournament_refresh()
		)
		raw = await self._fetch_index()
		try:
			payload = json.loads(raw)
		except json.JSONDecodeError as error:
			raise ValueError("Lichess tournament list contains invalid JSON") from error
		tournaments = parse_active_tournaments(payload)
		self._cache.put_if_current(
			_INDEX_CACHE_KEY,
			generation,
			tournaments,
			ttl_seconds=_INDEX_TTL_SECONDS,
		)
		return tournaments

	def open_live_games_stream(self, tournament_id: str):
		"""Return the NDJSON event iterator; closing it closes the HTTP response."""
		tournament_id = parse_tournament_id(tournament_id)
		path = f"/api/tournament/{quote(tournament_id, safe='')}/games?moves=false&tags=true"
		return self._client.iter_ndjson(path, accept="application/x-ndjson")


@dataclass
class _DiscoveryRequest:
	request_id: int
	kind: str
	tournament_id: str | None = None
	submission: Submission | None = None


class AsyncTournamentDiscoveryService:
	"""Arena discovery as runtime tasks, with the threading service's event contract.

	``refresh_tournaments`` and ``refresh_games`` return a request id immediately
	and never touch the network on the calling thread. ``close()`` is
	non-blocking: ``nonblocking_close`` tells the dialog it may call it inline
	instead of handing the close to a daemon thread.
	"""

	nonblocking_close = True

	def __init__(
		self,
		client: AsyncLichessTournamentClient,
		runtime: ApplicationRuntime,
		*,
		queue_limit: int = 64,
	) -> None:
		if queue_limit < 1:
			raise ValueError("invalid tournament discovery settings")
		self._client = client
		self._runtime = runtime
		self._events: queue.Queue[TournamentWatchEvent] = queue.Queue(maxsize=queue_limit)
		self._lock = threading.Lock()
		self._done = threading.Event()
		self._done.set()
		self._closed = False
		self._next_request_id = 0
		self._requests: dict[int, _DiscoveryRequest] = {}
		self._latest_request: dict[str, int] = {}
		self._dropped_events = 0

	# -- public surface (parity with TournamentDiscoveryService) ---------

	@property
	def dropped_events(self) -> int:
		"""Events discarded because the UI had not drained the queue (diagnostic)."""
		return self._dropped_events

	@property
	def pending_requests(self) -> int:
		with self._lock:
			return len(self._requests)

	def refresh_tournaments(self, *, force_refresh: bool = False) -> int:
		# The cache generation is decided on the calling thread so a newer refresh
		# always wins the commit, exactly as in the threading implementation.
		generation = self._client.begin_tournament_refresh()
		return self._start(
			"tournaments",
			None,
			lambda request: self._load_tournaments(request, force_refresh, generation),
			"ChessBeaconLichessTournaments",
		)

	def refresh_games(self, tournament_id: str) -> int:
		tournament_id = parse_tournament_id(tournament_id)
		return self._start(
			"games",
			tournament_id,
			lambda request: self._load_games(request, tournament_id),
			"ChessBeaconLichessTournamentGames",
		)

	def cancel_games(self) -> None:
		self._cancel_latest("games")

	def drain_events(self, limit: int = 64) -> tuple[TournamentWatchEvent, ...]:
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
		"""Cancel every request; the owning coroutines close their responses."""
		with self._lock:
			if self._closed:
				return
			self._closed = True
			requests = tuple(self._requests.values())
			self._latest_request.clear()
		for request in requests:
			if request.submission is not None:
				request.submission.cancel()
		with self._lock:
			if not self._requests:
				self._done.set()

	# -- submission ------------------------------------------------------

	def _start(self, kind: str, tournament_id: str | None, target, name: str) -> int:
		superseded = None
		with self._lock:
			if self._closed:
				raise RuntimeError("tournament discovery service is closed")
			old_id = self._latest_request.get(kind)
			old = self._requests.get(old_id) if old_id is not None else None
			self._next_request_id += 1
			request = _DiscoveryRequest(self._next_request_id, kind, tournament_id)
			self._requests[request.request_id] = request
			self._latest_request[kind] = request.request_id
			self._done.clear()
			superseded = old
		if superseded is not None:
			self._cancel(superseded)
		try:
			submission = self._runtime.submit(
				lambda: self._run(request, target),
				name=name,
				owner="lichess.async_tournament_watch",
			)
		except RuntimeError:
			# Admission refused (runtime quiescing or gone): undo the registration so
			# the service does not look busy forever.
			with self._lock:
				self._requests.pop(request.request_id, None)
				if self._latest_request.get(kind) == request.request_id:
					self._latest_request.pop(kind, None)
				if not self._requests:
					self._done.set()
			raise
		with self._lock:
			request.submission = submission
		return request.request_id

	def _cancel_latest(self, kind: str) -> None:
		with self._lock:
			request_id = self._latest_request.pop(kind, None)
			request = self._requests.get(request_id) if request_id is not None else None
		if request is not None:
			self._cancel(request)

	@staticmethod
	def _cancel(request: _DiscoveryRequest) -> None:
		submission = request.submission
		if submission is not None:
			submission.cancel()

	# -- request lifecycle -----------------------------------------------

	async def _run(self, request: _DiscoveryRequest, target) -> None:
		try:
			await target(request)
		except asyncio.CancelledError:
			# Cancellation is a normal end of a superseded or closing request.
			raise
		except _REQUEST_FAILURES as error:
			if self._request_is_current(request):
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

	async def _load_tournaments(
		self,
		request: _DiscoveryRequest,
		force_refresh: bool,
		generation: int,
	) -> None:
		tournaments = await self._client.current_tournaments(
			force_refresh=force_refresh,
			refresh_generation=generation,
		)
		if not self._request_is_current(request):
			return
		self._publish(
			request,
			TournamentWatchEvent(
				"tournaments",
				tournaments=tournaments,
				request_id=request.request_id,
			),
		)
		self._publish(
			request,
			TournamentWatchEvent("tournaments_complete", request_id=request.request_id),
		)

	async def _load_games(self, request: _DiscoveryRequest, tournament_id: str) -> None:
		seen: set[str] = set()
		processed = 0
		# ``aclosing`` guarantees the response is closed when this task is cancelled
		# or when the loop stops iterating early.
		async with contextlib.aclosing(
			self._client.open_live_games_stream(tournament_id)
		) as stream:
			async for payload in stream:
				if not self._request_is_current(request):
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
		if self._request_is_current(request):
			self._publish(
				request,
				TournamentWatchEvent(
					"games_complete",
					processed_games=processed,
					request_id=request.request_id,
					tournament_id=tournament_id,
				),
			)

	def _publish(self, request: _DiscoveryRequest, event: TournamentWatchEvent) -> None:
		if not self._request_is_current(request):
			return
		try:
			self._events.put_nowait(event)
			return
		except queue.Full:
			pass
		# The consumer drains on the UI thread, so the loop must never wait here.
		# Discard the oldest event instead: the newest events of the current request
		# (progress, completion, errors) are the ones the dialog still needs, and a
		# stale queue entry can only describe a superseded request.
		try:
			self._events.get_nowait()
		except queue.Empty:
			pass
		else:
			self._dropped_events += 1
		try:
			self._events.put_nowait(event)
		except queue.Full:
			self._dropped_events += 1

	def _request_is_current(self, request: _DiscoveryRequest) -> bool:
		with self._lock:
			return (
				not self._closed
				and self._latest_request.get(request.kind) == request.request_id
			)
