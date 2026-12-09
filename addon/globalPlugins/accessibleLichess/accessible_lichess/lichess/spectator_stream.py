from __future__ import annotations

import json
import queue
import threading
from collections import deque
from dataclasses import dataclass, replace
from enum import Enum
from hashlib import sha256
from time import monotonic
from typing import Any

from ..application.clock_models import ClockFreshness, ClockMeasurement, ClockSource
from ..application.synchronized_clock import SynchronizedClock
from .client import LichessRateLimitError
from .spectator import (
	LichessSpectator,
	SpectatorDescription,
	SpectatorPlayer,
	SpectatorPositionUpdate,
	parse_game_id,
	parse_spectator_event,
)
from .streaming.lifecycle import StreamRunner, StreamTerminal, StreamTerminalReason
from .streaming.rate_limit import rate_limit_cooldown
from .streaming.retry_policy import Backoff, RetryPolicy


class SpectatorConnectionState(str, Enum):
	DISCONNECTED = "disconnected"
	CONNECTING = "connecting"
	CONNECTED = "connected"
	RECONNECTING = "reconnecting"
	FAILED = "failed"
	ENDED = "ended"
	CLOSED = "closed"


@dataclass(frozen=True)
class SpectatorSnapshot:
	game_id: str
	fen: str
	initial_fen: str | None
	turns: int
	status: str | None
	last_move: str | None
	last_move_capture: bool | None
	white: SpectatorPlayer
	black: SpectatorPlayer
	variant: str | None
	speed: str | None
	rated: bool | None
	white_centiseconds: int | None
	black_centiseconds: int | None
	revision: int
	winner: str | None = None
	history_fens: tuple[str, ...] = ()
	history_moves: tuple[str, ...] = ()

	@property
	def move_number(self) -> int:
		parts = self.fen.split()
		if len(parts) >= 6:
			try:
				return int(parts[5])
			except ValueError:
				pass
		return self.turns // 2 + 1

	@property
	def side_to_move(self) -> str:
		parts = self.fen.split()
		if len(parts) >= 2 and parts[1] in {"w", "b"}:
			return "white" if parts[1] == "w" else "black"
		return "white" if self.turns % 2 == 0 else "black"


class SpectatorSession:
	"""Thread-safe owner of authoritative public spectator snapshots."""

	def __init__(self, game_id: str, *, monotonic=monotonic):
		self.game_id = parse_game_id(game_id)
		self._monotonic = monotonic
		self._clock = SynchronizedClock(monotonic=monotonic)
		self._lock = threading.RLock()
		self._snapshot: SpectatorSnapshot | None = None
		self._description: SpectatorDescription | None = None
		self._connection_state = SpectatorConnectionState.DISCONNECTED
		self._synchronized = False
		self._fingerprints: deque[str] = deque(maxlen=128)
		self._fingerprint_set: set[str] = set()
		self._history_fens: list[str] = []
		self._history_moves: list[str] = []
		self._history_contiguous = False

	@property
	def snapshot(self) -> SpectatorSnapshot | None:
		with self._lock:
			return self._snapshot

	@property
	def clock_reading(self):
		"""Current estimate for the live delayed spectator stream, if measured."""
		return self._clock.reading()

	@property
	def connection_state(self) -> SpectatorConnectionState:
		with self._lock:
			return self._connection_state

	@property
	def synchronized(self) -> bool:
		"""Whether an authoritative position has arrived for the current connection."""
		with self._lock:
			return self._synchronized

	def mark_synchronized(self) -> None:
		"""Record an authoritative position supplied by the owning adapter."""
		with self._lock:
			self._synchronized = True

	@property
	def game_status(self) -> str | None:
		with self._lock:
			return self._snapshot.status if self._snapshot is not None else (
				self._description.status if self._description is not None else None
			)

	def mark_connecting(self) -> None:
		self._set_connection(SpectatorConnectionState.CONNECTING)

	def mark_connected(self) -> None:
		self._set_connection(SpectatorConnectionState.CONNECTED)

	def mark_reconnecting(self) -> None:
		self._set_connection(SpectatorConnectionState.RECONNECTING)

	def mark_failed(self) -> None:
		self._set_connection(SpectatorConnectionState.FAILED)

	def mark_ended(self) -> None:
		self._set_connection(SpectatorConnectionState.ENDED)

	def close(self) -> None:
		self._set_connection(SpectatorConnectionState.CLOSED)

	def apply_event(self, data: dict[str, Any]) -> bool:
		received_at = self._monotonic()
		parsed = parse_spectator_event(data)
		fingerprint = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
		with self._lock:
			if fingerprint in self._fingerprint_set:
				return False
			previous = self._snapshot
			if isinstance(parsed, SpectatorDescription):
				if parsed.game_id != self.game_id:
					raise ValueError("Lichess spectator stream returned a different game id")
				if parsed.variant is not None and parsed.variant.casefold() not in {"standard", "fromposition"}:
					raise ValueError("Only standard chess spectator games are supported")
				self._description = parsed
				initial_fen = parsed.initial_fen or (previous.initial_fen if previous else None)
				if parsed.fen is None:
					if previous is not None:
						# A turn count without a FEN describes transport metadata, not a
						# coherent new position. Keep the position ply until its FEN arrives.
						new_turns = previous.turns
						new_status = parsed.status if parsed.status is not None else previous.status
						new_winner = parsed.winner if parsed.winner is not None else previous.winner
						new_last_move = parsed.last_move or previous.last_move
						new_white = parsed.white if parsed.white != SpectatorPlayer() else previous.white
						new_black = parsed.black if parsed.black != SpectatorPlayer() else previous.black
						new_variant = parsed.variant or previous.variant
						new_speed = parsed.speed or previous.speed
						new_rated = parsed.rated if parsed.rated is not None else previous.rated
						reported_clock_ply = parsed.turns if parsed.turns is not None else previous.turns
						clock_measurement = self._clock.measurement
						clock_changed = (
							(parsed.white_centiseconds is not None or parsed.black_centiseconds is not None)
							and (
								clock_measurement is None
								or clock_measurement.history_ply != reported_clock_ply
								or (
									parsed.white_centiseconds is not None
									and clock_measurement.white_ms != parsed.white_centiseconds * 10
								)
								or (
									parsed.black_centiseconds is not None
									and clock_measurement.black_ms != parsed.black_centiseconds * 10
								)
							)
						)
						if (
							initial_fen == previous.initial_fen
							and new_turns == previous.turns
							and new_status == previous.status
							and new_winner == previous.winner
							and new_last_move == previous.last_move
							and new_white == previous.white
							and new_black == previous.black
							and new_variant == previous.variant
							and new_speed == previous.speed
							and new_rated == previous.rated
							and not clock_changed
						):
							self._remember_fingerprint(fingerprint)
							return False
						snapshot = replace(
							previous,
							initial_fen=initial_fen,
							turns=new_turns,
							status=new_status,
							winner=new_winner,
							last_move=new_last_move,
							last_move_capture=_capture_from_transition(previous.fen, parsed.last_move) if parsed.last_move else previous.last_move_capture,
							white=new_white,
							black=new_black,
							variant=new_variant,
							speed=new_speed,
							rated=new_rated,
							white_centiseconds=(
								parsed.white_centiseconds
								if parsed.white_centiseconds is not None
								else previous.white_centiseconds
							),
							black_centiseconds=(
								parsed.black_centiseconds
								if parsed.black_centiseconds is not None
								else previous.black_centiseconds
							),
							revision=previous.revision + 1,
						)
						self._snapshot = snapshot
						self._update_clock(
							parsed,
							snapshot,
							fingerprint,
							received_at,
						history_ply=reported_clock_ply,
						)
					self._remember_fingerprint(fingerprint)
					return True
				desc_turns = (
					parsed.turns
					if parsed.turns is not None
					else _turns_from_fen(parsed.fen, initial_fen=initial_fen)
				)
				if (
					previous is not None
					and desc_turns < previous.turns
					and parsed.status in (None, previous.status)
					and parsed.winner in (None, previous.winner)
				):
					return False
				if previous is None:
					self._init_history_from_fen(parsed.fen, parsed.last_move)
				snapshot = SpectatorSnapshot(
					game_id=self.game_id,
					fen=parsed.fen,
					initial_fen=initial_fen,
					turns=max(desc_turns, previous.turns) if previous is not None else desc_turns,
					status=parsed.status if parsed.status is not None else (previous.status if previous else None),
					last_move=parsed.last_move or (previous.last_move if previous else None),
					last_move_capture=(
						_capture_from_transition(previous.fen, parsed.last_move)
						if previous is not None and parsed.last_move
						else previous.last_move_capture if previous is not None else None
					),
					white=parsed.white if parsed.white != SpectatorPlayer() else (previous.white if previous else parsed.white),
					black=parsed.black if parsed.black != SpectatorPlayer() else (previous.black if previous else parsed.black),
					variant=parsed.variant or (previous.variant if previous else "standard"),
					speed=parsed.speed or (previous.speed if previous else None),
					rated=parsed.rated if parsed.rated is not None else (previous.rated if previous else None),
					white_centiseconds=(
						parsed.white_centiseconds
						if parsed.white_centiseconds is not None
						else previous.white_centiseconds if previous else None
					),
					black_centiseconds=(
						parsed.black_centiseconds
						if parsed.black_centiseconds is not None
						else previous.black_centiseconds if previous else None
					),
					revision=(previous.revision + 1) if previous else 1,
					winner=parsed.winner if parsed.winner is not None else (previous.winner if previous else None),
					history_fens=tuple(self._history_fens) if self._history_contiguous else (),
					history_moves=tuple(self._history_moves) if self._history_contiguous else (),
				)
			else:
				if previous is None and self._description is None:
					raise ValueError("Spectator position update arrived before the game description")
				initial_fen = (
					self._description.initial_fen
					if self._description is not None
					else (previous.initial_fen if previous is not None else None)
				)
				incoming_turns = _turns_from_fen(parsed.fen, initial_fen=initial_fen)
				if previous is None:
					description = self._description
					assert description is not None
					self._init_history_from_fen(parsed.fen, parsed.last_move)
					snapshot = SpectatorSnapshot(
						game_id=self.game_id,
						fen=parsed.fen,
						initial_fen=description.initial_fen,
						turns=incoming_turns,
						status=description.status,
						last_move=parsed.last_move,
						last_move_capture=None,
						white=description.white,
						black=description.black,
						variant=description.variant or "standard",
						speed=description.speed,
						rated=description.rated,
						white_centiseconds=parsed.white_centiseconds,
						black_centiseconds=parsed.black_centiseconds,
						revision=1,
						winner=description.winner,
						history_fens=tuple(self._history_fens) if self._history_contiguous else (),
						history_moves=tuple(self._history_moves) if self._history_contiguous else (),
					)
					self._snapshot = snapshot
					self._synchronized = True
					self._update_clock(parsed, snapshot, fingerprint, received_at)
					self._remember_fingerprint(fingerprint)
					return True
				if incoming_turns < previous.turns:
					return False
				if (
					incoming_turns == previous.turns
					and _normalized_fen(parsed.fen) == _normalized_fen(previous.fen)
					and parsed.last_move == previous.last_move
					and parsed.white_centiseconds in (None, previous.white_centiseconds)
					and parsed.black_centiseconds in (None, previous.black_centiseconds)
				):
					return False
				self._advance_history(previous.fen, parsed.fen, parsed.last_move, incoming_turns - previous.turns)
				snapshot = replace(
					previous,
					fen=parsed.fen,
					turns=incoming_turns,
					last_move=parsed.last_move if parsed.last_move is not None else previous.last_move,
					last_move_capture=(
						_capture_from_transition(previous.fen, parsed.last_move)
						if parsed.last_move and incoming_turns > previous.turns
						else previous.last_move_capture
					),
					white_centiseconds=(
						parsed.white_centiseconds if parsed.white_centiseconds is not None else previous.white_centiseconds
					),
					black_centiseconds=(
						parsed.black_centiseconds if parsed.black_centiseconds is not None else previous.black_centiseconds
					),
					revision=previous.revision + 1,
					history_fens=tuple(self._history_fens) if self._history_contiguous else (),
					history_moves=tuple(self._history_moves) if self._history_contiguous else (),
				)
			self._snapshot = snapshot
			self._synchronized = True
			self._update_clock(parsed, snapshot, fingerprint, received_at)
			self._remember_fingerprint(fingerprint)
			return True

	def _update_clock(
		self,
		parsed: SpectatorDescription | SpectatorPositionUpdate,
		snapshot: SpectatorSnapshot,
		fingerprint: str,
		received_at: float,
		*,
		history_ply: int | None = None,
	) -> None:
		white_centiseconds = getattr(parsed, "white_centiseconds", None)
		black_centiseconds = getattr(parsed, "black_centiseconds", None)
		previous = self._clock.measurement
		if white_centiseconds is not None or black_centiseconds is not None:
			measurement_ply = snapshot.turns if history_ply is None else history_ply
			if (
				previous is not None
				and previous.game_id == snapshot.game_id
				and previous.source is ClockSource.PUBLIC_SPECTATOR
				and previous.history_ply is not None
				and previous.history_ply > measurement_ply
			):
				return
			white_ms = (
				white_centiseconds * 10
				if white_centiseconds is not None
				else previous.white_ms if previous is not None else None
			)
			black_ms = (
				black_centiseconds * 10
				if black_centiseconds is not None
				else previous.black_ms if previous is not None else None
			)
			self._clock.synchronize(
				ClockMeasurement(
					game_id=snapshot.game_id,
					white_ms=white_ms,
					black_ms=black_ms,
					# The public API delays ongoing games by three moves; do not present
					# the delayed side-to-move as the current clock owner.
					active_color=None,
					revision=snapshot.revision,
					measurement_id=sha256(fingerprint.encode("utf-8")).hexdigest(),
					received_at=received_at,
				running=False,
					source=ClockSource.PUBLIC_SPECTATOR,
				freshness=ClockFreshness.HISTORICAL,
						history_ply=measurement_ply,
					precision_ms=1000,
				)
			)
		if snapshot.status not in (None, "started", "created"):
			self._clock.finish()

	def _init_history_from_fen(self, fen: str, last_move: str | None) -> None:
		if last_move is not None:
			self._history_fens = []
			self._history_moves = []
			self._history_contiguous = False
			return
		self._history_fens = [_normalized_fen(fen)]
		self._history_moves = []
		self._history_contiguous = True

	def _advance_history(
		self,
		previous_fen: str,
		current_fen: str,
		last_move: str | None,
		ply_delta: int,
	) -> None:
		if ply_delta == 0:
			return
		if not self._history_contiguous or ply_delta != 1 or not last_move or not self._history_fens:
			self._history_contiguous = False
			return
		import chess

		board = chess.Board(previous_fen)
		try:
			move = chess.Move.from_uci(last_move)
			if move not in board.legal_moves:
				self._history_contiguous = False
				return
			board.push(move)
		except ValueError:
			self._history_contiguous = False
			return
		expected = _normalized_fen(current_fen)
		if board.fen() != expected:
			self._history_contiguous = False
			return
		self._history_moves.append(last_move)
		self._history_fens.append(expected)

	def _remember_fingerprint(self, fingerprint: str) -> None:
		if len(self._fingerprints) == self._fingerprints.maxlen:
			self._fingerprint_set.discard(self._fingerprints[0])
		self._fingerprints.append(fingerprint)
		self._fingerprint_set.add(fingerprint)

	def _set_connection(self, state: SpectatorConnectionState) -> None:
		with self._lock:
			self._connection_state = state
			if state is not SpectatorConnectionState.CONNECTED:
				self._synchronized = False
				if state is SpectatorConnectionState.ENDED:
					self._clock.finish()
				elif state is SpectatorConnectionState.CLOSED:
					self._clock.close()
				elif state is SpectatorConnectionState.RECONNECTING:
					self._clock.mark_reconnecting()
				else:
					self._clock.mark_disconnected()


class SpectatorStreamService:
	"""Owns one public spectator stream worker and a bounded snapshot queue."""

	def __init__(
		self,
		client: LichessSpectator,
		session: SpectatorSession,
		game_id: str,
		*,
		queue_limit: int = 64,
		reconnect_delay: float = 1.0,
		max_reconnects: int | None = None,
		join_timeout: float = 2.0,
	):
		if queue_limit < 1 or reconnect_delay < 0 or join_timeout <= 0:
			raise ValueError("invalid spectator stream settings")
		if max_reconnects is not None and max_reconnects < 0:
			raise ValueError("max_reconnects cannot be negative")
		self._client = client
		self.session = session
		self._game_id = parse_game_id(game_id)
		self._events: queue.Queue[SpectatorSnapshot] = queue.Queue(maxsize=queue_limit)
		self._reconnect_delay = reconnect_delay
		self._max_reconnects = max_reconnects
		self._join_timeout = join_timeout
		self._cancel = threading.Event()
		self._done = threading.Event()
		self._lock = threading.Lock()
		self._active_stream = None
		self._thread: threading.Thread | None = None
		self._terminal_reason: StreamTerminalReason | None = None

	def start(self) -> None:
		with self._lock:
			if self._thread is not None:
				return
			self.session.mark_connecting()
			self._thread = threading.Thread(target=self._run, name="ChessBeacon-LichessSpectator", daemon=True)
			self._thread.start()

	@property
	def terminal_reason(self) -> StreamTerminalReason | None:
		with self._lock:
			return self._terminal_reason

	def get_snapshot(self, timeout: float | None = None) -> SpectatorSnapshot | None:
		try:
			return self._events.get(timeout=timeout)
		except queue.Empty:
			return None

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
		self.session.close()

	def _run(self) -> None:
		policy = RetryPolicy(
			max_consecutive_failures=self._max_reconnects,
			base_delay=self._reconnect_delay,
			max_delay=max(30.0, self._reconnect_delay),
			backoff=Backoff.EXPONENTIAL,
			rate_limit_floor=60.0,
		)

		def open_stream():
			stream = self._client.stream(self._game_id, self._cancel)
			with self._lock:
				self._active_stream = stream
			return stream

		def close_stream(stream) -> None:
			stream.close()
			with self._lock:
				if self._active_stream is stream:
					self._active_stream = None

		def consume(stream) -> bool:
			for event in _stream_events(stream, self._cancel):
				if self._cancel.is_set():
					return False
				if self.session.apply_event(event):
					snapshot = self.session.snapshot
					if snapshot is not None:
						self._publish(snapshot)
					if self.session.game_status not in (None, "started", "created"):
						self.session.mark_ended()
						return True
			return False

		def on_retrying(_attempt: int, _delay: float, _failure) -> None:
			self.session.mark_reconnecting()

		def on_terminal(terminal: StreamTerminal) -> None:
			with self._lock:
				self._terminal_reason = terminal.reason
			self.session.mark_failed()

		try:
			StreamRunner(
				cancel=self._cancel,
				policy=policy,
				open_stream=open_stream,
				consume=consume,
				close_stream=close_stream,
				on_opened=self.session.mark_connected,
				on_retrying=on_retrying,
				on_terminal=on_terminal,
				sleep=self._wait_for_retry,
			).run()
		finally:
			self._done.set()

	def _publish(self, snapshot: SpectatorSnapshot) -> None:
		while not self._cancel.is_set():
			try:
				self._events.put_nowait(snapshot)
				return
			except queue.Full:
				try:
					self._events.get_nowait()
				except queue.Empty:
					continue

	def _wait_for_retry(self, delay: float) -> bool:
		return self._cancel.wait(delay)


def _stream_events(stream: object, cancel: threading.Event):
	if callable(getattr(stream, "iter_events", None)):
		for event in stream.iter_events(cancel):
			if cancel.is_set():
				return
			if not isinstance(event, dict):
				raise ValueError("Spectator stream event must be an object")
			yield event
		return
	for event in stream:
		if cancel.is_set():
			return
		if not isinstance(event, dict):
			raise ValueError("Spectator stream event must be an object")
		yield event


def _normalized_fen(fen: str) -> str:
	import chess

	return chess.Board(fen).fen()


def _ply_from_fen(fen: str) -> int:
	import chess

	board = chess.Board(fen)
	return (board.fullmove_number - 1) * 2 + (board.turn == chess.BLACK)


def _turns_from_fen(fen: str, *, initial_fen: str | None = None) -> int:
	ply = _ply_from_fen(fen)
	if initial_fen is None:
		return ply
	return max(0, ply - _ply_from_fen(initial_fen))


def _capture_from_transition(previous_fen: str, last_move: str) -> bool | None:
	import chess

	board = chess.Board(previous_fen)
	try:
		move = chess.Move.from_uci(last_move)
		if move not in board.legal_moves:
			return None
		return board.is_capture(move)
	except ValueError:
		return None


def _rate_limit_delay(error: LichessRateLimitError, fallback: float) -> float:
	return rate_limit_cooldown(error.retry_after, floor=max(60.0, fallback))
