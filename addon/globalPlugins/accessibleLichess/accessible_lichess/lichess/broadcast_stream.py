from __future__ import annotations

import queue
import threading
from dataclasses import dataclass, replace
from hashlib import sha256
from urllib.parse import quote

from .broadcasts import _BROADCAST_ID, BroadcastGame, iter_broadcast_pgn_games
from .client import AuthenticatedLichessClient, LichessAPIError


@dataclass(frozen=True)
class BroadcastStreamEvent:
	kind: str
	game: BroadcastGame | None = None
	message: str | None = None


class BroadcastRoundStreamService:
	"""Own a background reader for one authenticated Lichess broadcast round."""

	def __init__(
		self,
		client: AuthenticatedLichessClient,
		round_id: str,
		*,
		queue_capacity: int = 256,
	):
		if not isinstance(round_id, str) or not _BROADCAST_ID.fullmatch(round_id):
			raise ValueError("Lichess broadcast round id is invalid")
		if queue_capacity <= 0:
			raise ValueError("queue_capacity must be greater than zero")
		self._client = client
		self.round_id = round_id
		self._queue: queue.Queue[BroadcastStreamEvent] = queue.Queue(queue_capacity)
		self._cancel = threading.Event()
		self._finished = threading.Event()
		self._lock = threading.Lock()
		self._stream = None
		self._thread: threading.Thread | None = None
		self._revisions: dict[str, int] = {}
		self._fingerprints: dict[str, str] = {}

	@property
	def finished(self) -> bool:
		return self._finished.is_set()

	def start(self) -> None:
		with self._lock:
			if self._thread is not None:
				raise RuntimeError("Broadcast round stream has already started")
			if self._cancel.is_set():
				raise RuntimeError("Broadcast round stream is closed")
			self._thread = threading.Thread(
				target=self._run,
				name=f"ChessBeaconBroadcast-{self.round_id}",
				daemon=True,
			)
			self._thread.start()

	def drain_events(self, limit: int = 256) -> tuple[BroadcastStreamEvent, ...]:
		if limit <= 0:
			raise ValueError("limit must be greater than zero")
		events = []
		for _ in range(limit):
			try:
				events.append(self._queue.get_nowait())
			except queue.Empty:
				break
		return tuple(events)

	def close(self, join_timeout: float = 1.0) -> None:
		if join_timeout < 0:
			raise ValueError("join_timeout cannot be negative")
		self._cancel.set()
		with self._lock:
			stream = self._stream
			thread = self._thread
		if stream is not None:
			stream.close()
		if thread is not None and thread is not threading.current_thread():
			thread.join(join_timeout)

	def _run(self) -> None:
		stream = None
		try:
			path = f"/api/stream/broadcast/round/{quote(self.round_id, safe='')}.pgn"
			stream = self._client.open_text_stream(path, accept="application/x-chess-pgn")
			with self._lock:
				if self._cancel.is_set():
					stream.close()
					return
				self._stream = stream
			for game in iter_broadcast_pgn_games(stream.iter_lines()):
				if self._cancel.is_set():
					return
				if not self._publish_game(game):
					return
			if not self._cancel.is_set():
				self._publish(BroadcastStreamEvent("complete"))
		except (LichessAPIError, OSError, TimeoutError, ValueError, PermissionError) as error:
			if not self._cancel.is_set():
				self._publish(BroadcastStreamEvent("error", message=str(error)))
		finally:
			if stream is not None:
				stream.close()
			with self._lock:
				self._stream = None
			self._finished.set()

	def _publish_game(self, game: BroadcastGame) -> bool:
		fingerprint = sha256(game.pgn.encode("utf-8")).hexdigest()
		if self._fingerprints.get(game.game_id) == fingerprint:
			return True
		self._fingerprints[game.game_id] = fingerprint
		revision = self._revisions.get(game.game_id, 0) + 1
		self._revisions[game.game_id] = revision
		return self._publish(BroadcastStreamEvent("game", game=replace(game, revision=revision)))

	def _publish(self, event: BroadcastStreamEvent) -> bool:
		try:
			self._queue.put_nowait(event)
			return True
		except queue.Full:
			self._cancel.set()
			while True:
				try:
					self._queue.get_nowait()
				except queue.Empty:
					break
			self._queue.put_nowait(
				BroadcastStreamEvent("error", message="Broadcast updates exceeded the local queue capacity; reopen the round.")
			)
			return False
