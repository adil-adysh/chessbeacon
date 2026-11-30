from __future__ import annotations

import json
import logging
import queue
import threading
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, Protocol

from ..policies.service import PolicyService
from .client import LichessHTTPError, LichessRateLimitError
from .models import OnlineGameSnapshot
from .online_session import AccountRefreshFence, OnlineGameSession

log = logging.getLogger(__name__)


class EventStream(Protocol):
	def iter_events(self, cancel_event: threading.Event | None = None) -> Iterator[dict[str, Any]]: ...

	def close(self) -> None: ...


class AccountEventKind(str, Enum):
	CHALLENGE = "challenge"
	CHALLENGE_CANCELED = "challengeCanceled"
	CHALLENGE_DECLINED = "challengeDeclined"
	GAME_START = "gameStart"
	GAME_FINISH = "gameFinish"


class AccountConnectionState(str, Enum):
	DISCONNECTED = "disconnected"
	CONNECTING = "connecting"
	CONNECTED = "connected"
	RECONNECTING = "reconnecting"
	FAILED = "failed"
	CLOSED = "closed"


def apply_account_stream_state(
	state: AccountConnectionState,
	*,
	refresh_fence: AccountRefreshFence,
	policy_service: PolicyService,
) -> None:
	"""Invalidate stale account refreshes and authorization after stream lifecycle changes."""
	state = AccountConnectionState(state)
	if state in {
		AccountConnectionState.CONNECTING,
		AccountConnectionState.CONNECTED,
		AccountConnectionState.RECONNECTING,
		AccountConnectionState.FAILED,
		AccountConnectionState.CLOSED,
	}:
		refresh_fence.note_activity()
	if state in {
		AccountConnectionState.CONNECTING,
		AccountConnectionState.RECONNECTING,
		AccountConnectionState.FAILED,
		AccountConnectionState.CLOSED,
	}:
		policy_service.mark_account_activity_unknown()


@dataclass(frozen=True)
class AccountEvent:
	kind: AccountEventKind
	entity_id: str
	payload: Mapping[str, Any]
	fingerprint: str


def parse_account_event(data: Mapping[str, Any]) -> AccountEvent | None:
	if not isinstance(data, Mapping):
		raise ValueError("Account stream event must be an object")
	type_value = data.get("type")
	try:
		kind = AccountEventKind(type_value)
	except (ValueError, TypeError):
		return None
	entity_key = "challenge" if kind in {
		AccountEventKind.CHALLENGE,
		AccountEventKind.CHALLENGE_CANCELED,
		AccountEventKind.CHALLENGE_DECLINED,
	} else "game"
	entity = data.get(entity_key)
	if not isinstance(entity, Mapping) or not isinstance(entity.get("id"), str) or not entity["id"]:
		raise ValueError(f"{kind.value} event is missing a valid {entity_key} id")
	fingerprint = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
	return AccountEvent(kind, entity["id"], MappingProxyType(dict(data)), fingerprint)


class AccountEventService:
	"""Owns the authenticated account-event stream on a cancellable worker thread."""

	def __init__(
		self,
		client,
		*,
		queue_limit: int = 128,
		reconnect_delay: float = 1.0,
		max_reconnects: int | None = None,
		join_timeout: float = 2.0,
		dedupe_limit: int = 512,
		on_publish: Callable[[AccountEvent], None] | None = None,
		on_state_change: Callable[[AccountConnectionState], None] | None = None,
	):
		if queue_limit < 1 or reconnect_delay < 0 or join_timeout <= 0 or dedupe_limit < 1:
			raise ValueError("invalid account stream limits")
		if max_reconnects is not None and max_reconnects < 0:
			raise ValueError("max_reconnects cannot be negative")
		self._client = client
		self._events: queue.Queue[AccountEvent] = queue.Queue(maxsize=queue_limit)
		self._reconnect_delay = reconnect_delay
		self._max_reconnects = max_reconnects
		self._join_timeout = join_timeout
		self._on_publish = on_publish
		self._on_state_change = on_state_change
		self._seen: deque[tuple[AccountEventKind, str, str]] = deque(maxlen=dedupe_limit)
		self._seen_set: set[tuple[AccountEventKind, str, str]] = set()
		self._cancel = threading.Event()
		self._lock = threading.Lock()
		self._active_stream: EventStream | None = None
		self._thread: threading.Thread | None = None
		self._state = AccountConnectionState.DISCONNECTED

	@property
	def state(self) -> AccountConnectionState:
		with self._lock:
			return self._state

	def start(self) -> None:
		with self._lock:
			if self._thread is not None:
				return
			thread = threading.Thread(target=self._run, name="ChessBeacon-LichessEvents", daemon=True)
			self._thread = thread
		self._set_state(AccountConnectionState.CONNECTING)
		thread.start()

	def get_event(self, timeout: float | None = None) -> AccountEvent | None:
		if timeout is not None and timeout < 0:
			raise ValueError("timeout cannot be negative")
		try:
			return self._events.get(timeout=timeout)
		except queue.Empty:
			return None

	def close(self) -> None:
		self._cancel.set()
		with self._lock:
			stream = self._active_stream
			thread = self._thread
			changed = self._set_state_locked(AccountConnectionState.CLOSED)
		if changed:
			self._notify_state_change(AccountConnectionState.CLOSED)
		if stream is not None:
			stream.close()
		if thread is not None and thread is not threading.current_thread():
			thread.join(self._join_timeout)

	def _run(self) -> None:
		reconnects = 0
		while not self._cancel.is_set():
			stream: EventStream | None = None
			reconnect_delay = self._reconnect_delay
			try:
				stream = self._client.open_stream("/api/stream/event")
				with self._lock:
					self._active_stream = stream
					changed = self._set_state_locked(AccountConnectionState.CONNECTED)
				if changed:
					self._notify_state_change(AccountConnectionState.CONNECTED)
				for data in stream.iter_events(self._cancel):
					if self._cancel.is_set():
						return
					try:
						event = parse_account_event(data)
					except ValueError:
						continue
					if event is not None:
						self._publish(event)
				if self._cancel.is_set():
					return
			except LichessRateLimitError as error:
				reconnect_delay = _rate_limit_delay(error, self._reconnect_delay)
			except LichessHTTPError:
				self._set_state(AccountConnectionState.FAILED)
				return
			except (OSError, TimeoutError, RuntimeError):
				pass
			finally:
				if stream is not None:
					stream.close()
				with self._lock:
					if self._active_stream is stream:
						self._active_stream = None
			if self._cancel.is_set():
				return
			reconnects += 1
			if self._max_reconnects is not None and reconnects > self._max_reconnects:
				self._set_state(AccountConnectionState.FAILED)
				return
			self._set_state(AccountConnectionState.RECONNECTING)
			if self._cancel.wait(reconnect_delay):
				return

	def _set_state(self, state: AccountConnectionState) -> None:
		with self._lock:
			changed = self._set_state_locked(state)
		if changed:
			self._notify_state_change(state)

	def _set_state_locked(self, state: AccountConnectionState) -> bool:
		if self._state is state:
			return False
		self._state = state
		return True

	def _notify_state_change(self, state: AccountConnectionState) -> None:
		if self._on_state_change is not None:
			try:
				self._on_state_change(state)
			except Exception:
				log.exception("Account stream state listener failed")

	def _publish(self, event: AccountEvent) -> None:
		key = (event.kind, event.entity_id, event.fingerprint)
		if key in self._seen_set:
			return
		if self._on_publish is not None:
			self._on_publish(event)
		while not self._cancel.is_set():
			try:
				self._events.put(event, timeout=0.05)
				if len(self._seen) == self._seen.maxlen:
					self._seen_set.discard(self._seen[0])
					self._seen.popleft()
				self._seen.append(key)
				self._seen_set.add(key)
				return
			except queue.Full:
				continue


class OnlineGameStreamService:
	"""Runs a game NDJSON stream off-thread and publishes reconciled snapshots."""

	def __init__(
		self,
		client,
		session: OnlineGameSession,
		game_id: str,
		*,
		queue_limit: int = 128,
		reconnect_delay: float = 1.0,
		max_reconnects: int | None = None,
		join_timeout: float = 2.0,
	):
		if not game_id or queue_limit < 1 or reconnect_delay < 0 or join_timeout <= 0:
			raise ValueError("invalid game stream settings")
		if max_reconnects is not None and max_reconnects < 0:
			raise ValueError("max_reconnects cannot be negative")
		self._client = client
		self._session = session
		self._game_id = game_id
		self._snapshots: queue.Queue[OnlineGameSnapshot] = queue.Queue(maxsize=queue_limit)
		self._reconnect_delay = reconnect_delay
		self._max_reconnects = max_reconnects
		self._join_timeout = join_timeout
		self._cancel = threading.Event()
		self._lock = threading.Lock()
		self._active_stream: EventStream | None = None
		self._thread: threading.Thread | None = None

	def start(self) -> None:
		with self._lock:
			if self._thread is not None:
				return
			self._thread = threading.Thread(target=self._run, name="ChessBeacon-LichessGame", daemon=True)
			self._thread.start()

	def get_snapshot(self, timeout: float | None = None) -> OnlineGameSnapshot | None:
		if timeout is not None and timeout < 0:
			raise ValueError("timeout cannot be negative")
		try:
			return self._snapshots.get(timeout=timeout)
		except queue.Empty:
			return None

	def close(self) -> None:
		self._cancel.set()
		with self._lock:
			stream = self._active_stream
			thread = self._thread
		if stream is not None:
			stream.close()
		if thread is not None and thread is not threading.current_thread():
			thread.join(self._join_timeout)
		self._session.close()

	def _run(self) -> None:
		reconnects = 0
		path = f"/api/board/game/stream/{self._game_id}"
		while not self._cancel.is_set():
			stream: EventStream | None = None
			reconnect_delay = self._reconnect_delay
			try:
				stream = self._client.open_stream(path)
				with self._lock:
					self._active_stream = stream
				for event in stream.iter_events(self._cancel):
					if self._cancel.is_set():
						return
					if event.get("type") == "gameFull" and event.get("id") != self._game_id:
						raise ValueError("Lichess game stream returned a different game id")
					if self._session.apply_event(event):
						snapshot = self._session.snapshot
						if snapshot is not None:
							self._publish(snapshot)
				if self._cancel.is_set():
					return
			except ValueError:
				self._session.mark_error()
				return
			except LichessRateLimitError as error:
				self._session.mark_reconnecting()
				reconnect_delay = _rate_limit_delay(error, self._reconnect_delay)
			except LichessHTTPError:
				self._session.mark_error()
				return
			except (OSError, TimeoutError, RuntimeError):
				self._session.mark_reconnecting()
			finally:
				if stream is not None:
					stream.close()
				with self._lock:
					if self._active_stream is stream:
						self._active_stream = None
			if self._cancel.is_set():
				return
			reconnects += 1
			if self._max_reconnects is not None and reconnects > self._max_reconnects:
				self._session.mark_error()
				return
			self._session.mark_reconnecting()
			if self._cancel.wait(reconnect_delay):
				return

	def _publish(self, snapshot: OnlineGameSnapshot) -> None:
		while not self._cancel.is_set():
			try:
				self._snapshots.put(snapshot, timeout=0.05)
				return
			except queue.Full:
				continue


def _rate_limit_delay(error: LichessRateLimitError, fallback: float) -> float:
	try:
		return max(fallback, float(error.retry_after)) if error.retry_after is not None else max(fallback, 60.0)
	except ValueError:
		return max(fallback, 60.0)
