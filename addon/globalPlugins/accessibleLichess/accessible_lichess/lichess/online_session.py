from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from time import monotonic
from typing import Any
from urllib.parse import quote

import chess

from ..application.clock_models import ClockFreshness, ClockMeasurement, ClockSource, ClockState
from ..application.synchronized_clock import SynchronizedClock
from ..policies.capabilities import Capability, GameContext, PolicyAction
from ..policies.service import PolicyRequest, PolicyService
from .client import LichessConnectionError, LichessHTTPError, LichessTimeoutError
from .models import (
	MoveSubmissionState,
	OnlineGameSnapshot,
	OnlineSessionState,
	PendingMove,
	new_move_request_id,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ClockReading:
	white_seconds: float
	black_seconds: float
	increment_seconds: float
	turn: str
	received_at: float
	running: bool = True


@dataclass(frozen=True)
class AccountRefreshToken:
	request_id: int
	activity_revision: int


@dataclass(frozen=True)
class AccountListRefreshToken:
	"""Identify one account-list refresh within one connected-account session."""

	generation: int
	request_id: int


class AccountRefreshFence:
	"""Reject account-list responses superseded by newer refreshes or stream events."""

	def __init__(self):
		self._lock = threading.Lock()
		self._request_id = 0
		self._activity_revision = 0

	def begin(self) -> AccountRefreshToken:
		with self._lock:
			self._request_id += 1
			return AccountRefreshToken(self._request_id, self._activity_revision)

	def note_activity(self) -> None:
		with self._lock:
			self._activity_revision += 1

	def accepts(self, token: AccountRefreshToken) -> bool:
		with self._lock:
			return token == AccountRefreshToken(self._request_id, self._activity_revision)


class AccountListRefreshCoordinator:
	"""Allow one account-list refresh and coalesce later requests into one follow-up."""

	def __init__(self):
		self._lock = threading.Lock()
		self._generation = 0
		self._request_id = 0
		self._active_token: AccountListRefreshToken | None = None
		self._pending = False
		self._pending_force_challenges = False

	def request(self, *, force_challenges: bool) -> bool:
		"""Compatibility wrapper for callers that only need to know whether work started."""
		return self.request_with_token(force_challenges=force_challenges) is not None

	def request_with_token(self, *, force_challenges: bool) -> AccountListRefreshToken | None:
		"""Start a refresh and return its lease, or coalesce it behind the active refresh."""
		with self._lock:
			if self._active_token is not None:
				self._pending = True
				self._pending_force_challenges |= force_challenges
				return None
			self._request_id += 1
			self._active_token = AccountListRefreshToken(self._generation, self._request_id)
			return self._active_token

	def is_current(self, token: AccountListRefreshToken) -> bool:
		with self._lock:
			return token == self._active_token

	def complete(self, token: AccountListRefreshToken | None = None) -> bool | None:
		with self._lock:
			if token is not None and token != self._active_token:
				return None
			if not self._pending:
				self._active_token = None
				return None
			force_challenges = self._pending_force_challenges
			self._active_token = None
			self._pending = False
			self._pending_force_challenges = False
			return force_challenges

	def cancel(self) -> None:
		with self._lock:
			self._generation += 1
			self._active_token = None
			self._pending = False
			self._pending_force_challenges = False


class OnlineClock:
	def __init__(self, monotonic_clock=monotonic):
		self._clock = monotonic_clock
		self._reading: ClockReading | None = None
		self._synchronized = SynchronizedClock(monotonic=monotonic_clock)
		self._revision = 0
		self._lock = threading.RLock()

	def update(
		self,
		white_ms: int,
		black_ms: int,
		increment_seconds: float,
		turn: str,
		*,
		running: bool = True,
		received_at: float | None = None,
	) -> None:
		if (
			min(white_ms, black_ms) < 0
			or increment_seconds < 0
			or turn not in {"white", "black"}
			or not math.isfinite(increment_seconds)
		):
			raise ValueError("invalid server clock values")
		with self._lock:
			self._revision += 1
			current = self._synchronized.reading()
			was_stale = current is not None and (
				current.freshness in {ClockFreshness.STALE, ClockFreshness.RETAINED}
				or current.state in {ClockState.STALE, ClockState.RECONNECTING}
			)
			measurement_id = (
				f"recover:{self._revision}:{white_ms}:{black_ms}:{turn}:{int(running)}"
				if was_stale
				else f"{white_ms}:{black_ms}:{turn}:{int(running)}"
			)
			measurement = ClockMeasurement(
				game_id="online-game",
				white_ms=white_ms,
				black_ms=black_ms,
				active_color=turn,
				revision=self._revision,
				measurement_id=measurement_id,
				received_at=received_at,
				running=running,
				source=ClockSource.ONLINE_BOARD,
				precision_ms=1,
			)
			if not self._synchronized.synchronize(measurement):
				return
			self._reading = ClockReading(
				white_ms / 1000.0,
				black_ms / 1000.0,
				increment_seconds,
				turn,
				self._clock() if received_at is None else received_at,
				running=running,
			)

	@property
	def reading(self) -> ClockReading | None:
		with self._lock:
			return self._reading

	@property
	def remaining_white(self) -> float | None:
		reading = self._synchronized.reading()
		return reading.white_ms / 1000.0 if reading is not None and reading.white_ms is not None else None

	@property
	def remaining_black(self) -> float | None:
		reading = self._synchronized.reading()
		return reading.black_ms / 1000.0 if reading is not None and reading.black_ms is not None else None

	def current_reading(self):
		"""Return the current synchronized pair while preserving ``reading`` compatibility."""
		return self._synchronized.reading()

	def mark_reconnecting(self) -> None:
		self._synchronized.mark_reconnecting()

	def mark_error(self) -> None:
		self._synchronized.mark_disconnected()

	def mark_stale(self) -> None:
		self._synchronized.mark_stale()

	def finish(self) -> None:
		self._synchronized.finish()

	def close(self) -> None:
		self._synchronized.close()

	def reset(self) -> None:
		with self._lock:
			self._reading = None
			self._revision = 0
			self._synchronized.reset()


class OnlineGameSession:
	"""Server-authoritative standard-chess session, called from a worker thread."""

	def __init__(
		self,
		api,
		account_id: str,
		chess_controller=None,
		*,
		policy_service: PolicyService | None = None,
		monotonic=monotonic,
	):
		if not account_id:
			raise ValueError("account_id must not be empty")
		self._api = api
		self._account_id = account_id.casefold()
		self._policy_service = (
			policy_service or getattr(chess_controller, "policy_service", None) or PolicyService()
		)
		self._monotonic = monotonic
		self._clock = OnlineClock(monotonic)
		# Kept as a compatibility argument. Stream workers intentionally never mutate UI/controller state.
		self._initial_fen: str | None = None
		self._increment_seconds = 0.0
		self._board: chess.Board | None = None
		self._snapshot: OnlineGameSnapshot | None = None
		self._pending: PendingMove | None = None
		self._move_requests: dict[str, PendingMove] = {}
		self._state = OnlineSessionState.DISCONNECTED
		self._finalization_requested = False
		self._lock = threading.RLock()
		self._snapshot_listeners: list[Callable[[OnlineGameSnapshot], None]] = []
		self._connection_generation = 0
		self._fresh_full_pending = False

	@property
	def connection_generation(self) -> int:
		with self._lock:
			return self._connection_generation

	def begin_connection(self) -> int:
		"""Start a new stream connection; its first gameFull may correct prior history."""
		with self._lock:
			self._connection_generation += 1
			self._fresh_full_pending = True
			return self._connection_generation

	@property
	def state(self) -> OnlineSessionState:
		with self._lock:
			return self._state

	@property
	def snapshot(self) -> OnlineGameSnapshot | None:
		with self._lock:
			return self._snapshot

	@property
	def clock(self) -> OnlineClock:
		return self._clock

	@property
	def pending_move(self) -> PendingMove | None:
		with self._lock:
			return self._pending

	@property
	def policy_service(self) -> PolicyService:
		return self._policy_service

	def subscribe_snapshot_changes(self, listener: Callable[[OnlineGameSnapshot], None]) -> Callable[[], None]:
		with self._lock:
			if listener not in self._snapshot_listeners:
				self._snapshot_listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._snapshot_listeners:
					self._snapshot_listeners.remove(listener)

		return unsubscribe

	def mark_reconnecting(self) -> None:
		with self._lock:
			if self._state not in {OnlineSessionState.COMPLETED, OnlineSessionState.CLOSED}:
				self._state = OnlineSessionState.RECONNECTING
				self._clock.mark_reconnecting()

	def mark_finalizing(self) -> None:
		"""Fence competitive actions while retaining the last confirmed position."""
		with self._lock:
			if self._state not in {
				OnlineSessionState.COMPLETED, OnlineSessionState.CLOSED,
			}:
				self._finalization_requested = True
				self._state = OnlineSessionState.FINALIZING
				self._clock.mark_stale()

	def mark_error(self) -> None:
		with self._lock:
			if self._state not in {OnlineSessionState.COMPLETED, OnlineSessionState.CLOSED}:
				self._state = OnlineSessionState.ERROR
				self._clock.mark_error()

	def close(self) -> None:
		with self._lock:
			if self._pending is not None and self._pending.state is MoveSubmissionState.SUBMITTING:
				self._replace_pending_state(self._pending, MoveSubmissionState.PENDING_CONFIRMATION)
			self._state = OnlineSessionState.CLOSED
			self._clock.close()
			self._snapshot_listeners.clear()

	def apply_event(self, event: dict[str, Any]) -> bool:
		if not isinstance(event, dict):
			raise ValueError("game stream event must be an object")
		received_at = self._monotonic()
		type_value = event.get("type")
		with self._lock:
			if self._state is OnlineSessionState.CLOSED:
				return False
			if self._finalization_requested:
				state = event.get("state") if type_value == "gameFull" else event
				if (
					self._snapshot is not None
					and isinstance(state, dict)
					and state.get("status") == "started"
				):
					return False
			if (
				self._state is OnlineSessionState.COMPLETED
				and self._snapshot is not None
				and self._snapshot.status != "started"
			):
				return False
			if type_value == "gameFull":
				changed = self._apply_full(event, received_at=received_at)
			elif type_value == "gameState":
				changed = self._apply_state(event, received_at=received_at)
			elif type_value == "opponentGone":
				changed = self._apply_opponent_gone(event)
			else:
				return False
			snapshot = self._snapshot if changed else None
			listeners = tuple(self._snapshot_listeners) if snapshot is not None else ()
		if snapshot is not None:
			for listener in listeners:
				try:
					listener(snapshot)
				except Exception:
					log.exception("Online snapshot listener failed")
		return changed

	def submit_move(
		self,
		uci: str,
		*,
		expected_revision: int | None = None,
		expected_fen: str | None = None,
		expected_moves: tuple[str, ...] | None = None,
	) -> PendingMove:
		with self._lock:
			if self._snapshot is None or self._board is None or self._state is not OnlineSessionState.PLAYING:
				raise ValueError("No active online game")
			if expected_revision is not None and expected_revision != self._snapshot.revision:
				raise ValueError("Online position changed before this move was submitted")
			if expected_fen is not None and expected_fen != self._snapshot.fen:
				raise ValueError("Online position changed before this move was submitted")
			if expected_moves is not None and expected_moves != self._snapshot.moves:
				raise ValueError("Online move history changed before this move was submitted")
			self._policy_service.require(
				PolicyRequest(
					action=PolicyAction.REAL_MOVE_SUBMISSION,
					context=GameContext.ACTIVE_COMPETITIVE_GAME,
					source_capabilities=frozenset({Capability.MOVE_SUBMISSION}),
					position_writable=self._snapshot.status == "started",
					authorization_fresh=self._state is OnlineSessionState.PLAYING,
				)
			)
			if self._pending and self._pending.state in {
				MoveSubmissionState.SUBMITTING,
				MoveSubmissionState.PENDING_CONFIRMATION,
			}:
				raise ValueError("A move is already awaiting server confirmation")
			local_turn = "white" if self._board.turn else "black"
			if local_turn != self._snapshot.player_color:
				raise ValueError("It is not your turn")
			try:
				move = self._board.parse_uci(uci.lower())
			except (ValueError, chess.InvalidMoveError, chess.IllegalMoveError) as error:
				raise ValueError("Move is not legal in the current server position") from error
			if move not in self._board.legal_moves:
				raise ValueError("Move is not legal in the current server position")
			move_uci = move.uci()
			base_moves = self._snapshot.moves
			request_id = new_move_request_id()
			self._pending = PendingMove(move_uci, base_moves, MoveSubmissionState.SUBMITTING, request_id)
			self._move_requests[request_id] = self._pending
			path = f"/api/board/game/{quote(self._snapshot.game_id, safe='')}/move/{move_uci}"
		try:
			self._api.post(path)
		except LichessHTTPError as error:
			with self._lock:
				ambiguous = error.status_code >= 500
				fallback_state = (
					MoveSubmissionState.PENDING_CONFIRMATION if ambiguous else MoveSubmissionState.REJECTED
				)
				current = self._move_requests.get(
					request_id,
					PendingMove(move_uci, base_moves, fallback_state, request_id),
				)
				if current.state is MoveSubmissionState.SUBMITTING:
					current = self._replace_pending_state(current, fallback_state)
				self._move_requests.pop(request_id, None)
				if current.state is MoveSubmissionState.REJECTED and not ambiguous:
					raise
				return current
		except (TimeoutError, OSError, LichessTimeoutError, LichessConnectionError):
			with self._lock:
				current = self._move_requests.get(request_id, PendingMove(move_uci, base_moves, MoveSubmissionState.PENDING_CONFIRMATION, request_id))
				if current.state is MoveSubmissionState.SUBMITTING:
					current = self._replace_pending_state(current, MoveSubmissionState.PENDING_CONFIRMATION)
				self._move_requests.pop(request_id, None)
				return current
		with self._lock:
			current = self._move_requests.get(request_id, PendingMove(move_uci, base_moves, MoveSubmissionState.PENDING_CONFIRMATION, request_id))
			if current.state is MoveSubmissionState.SUBMITTING:
				current = self._replace_pending_state(current, MoveSubmissionState.PENDING_CONFIRMATION)
			self._move_requests.pop(request_id, None)
			return current

	def offer_draw(self) -> None:
		with self._lock:
			snapshot = self._require_playing()
			if snapshot.draw_offered_by == self._opponent_color(snapshot.player_color):
				raise ValueError("The opponent has offered a draw; accept or decline that offer")
			if snapshot.draw_offered_by == snapshot.player_color:
				raise ValueError("You have already offered a draw")
			path = self._game_action_path(snapshot.game_id, "draw/yes")
		self._api.post(path)

	def accept_draw(self) -> None:
		with self._lock:
			snapshot = self._require_playing()
			if snapshot.draw_offered_by != self._opponent_color(snapshot.player_color):
				raise ValueError("There is no opponent draw offer to accept")
			path = self._game_action_path(snapshot.game_id, "draw/yes")
		self._api.post(path)

	def decline_draw(self) -> None:
		with self._lock:
			snapshot = self._require_playing()
			if snapshot.draw_offered_by != self._opponent_color(snapshot.player_color):
				raise ValueError("There is no opponent draw offer to decline")
			path = self._game_action_path(snapshot.game_id, "draw/no")
		self._api.post(path)

	def resign(self, *, confirm: bool) -> None:
		if confirm is not True:
			raise ValueError("Resignation requires explicit confirmation")
		with self._lock:
			snapshot = self._require_playing()
			path = self._game_action_path(snapshot.game_id, "resign")
		self._api.post(path)

	def abort(self, *, confirm: bool) -> None:
		if confirm is not True:
			raise ValueError("Aborting a game requires explicit confirmation")
		with self._lock:
			snapshot = self._require_playing()
			path = self._game_action_path(snapshot.game_id, "abort")
		self._api.post(path)

	def request_takeback(self) -> None:
		with self._lock:
			snapshot = self._require_playing()
			if snapshot.takeback_offered_by == self._opponent_color(snapshot.player_color):
				raise ValueError("The opponent has proposed a takeback; accept or decline that offer")
			if snapshot.takeback_offered_by == snapshot.player_color:
				raise ValueError("You have already proposed a takeback")
			path = self._game_action_path(snapshot.game_id, "takeback/yes")
		self._api.post(path)

	def accept_takeback(self) -> None:
		with self._lock:
			snapshot = self._require_playing()
			if snapshot.takeback_offered_by != self._opponent_color(snapshot.player_color):
				raise ValueError("There is no opponent takeback offer to accept")
			path = self._game_action_path(snapshot.game_id, "takeback/yes")
		self._api.post(path)

	def decline_takeback(self) -> None:
		with self._lock:
			snapshot = self._require_playing()
			if snapshot.takeback_offered_by != self._opponent_color(snapshot.player_color):
				raise ValueError("There is no opponent takeback offer to decline")
			path = self._game_action_path(snapshot.game_id, "takeback/no")
		self._api.post(path)

	def claim_victory(self) -> None:
		with self._lock:
			snapshot = self._require_playing()
			if not snapshot.opponent_gone:
				raise ValueError("Victory can be claimed only after Lichess reports the opponent gone")
			path = self._game_action_path(snapshot.game_id, "claim-victory")
		self._api.post(path)

	def claim_draw(self) -> None:
		with self._lock:
			snapshot = self._require_playing()
			if not snapshot.opponent_gone:
				raise ValueError("A draw can be claimed only after Lichess reports the opponent gone")
			path = self._game_action_path(snapshot.game_id, "claim-draw")
		self._api.post(path)

	@staticmethod
	def _opponent_color(color: str) -> str:
		return "black" if color == "white" else "white"

	@staticmethod
	def _game_action_path(game_id: str, action: str) -> str:
		return f"/api/board/game/{quote(game_id, safe='')}/{action}"

	def _require_playing(self) -> OnlineGameSnapshot:
		if self._snapshot is None or self._state is not OnlineSessionState.PLAYING:
			raise ValueError("This action is unavailable because there is no active game")
		return self._snapshot

	def _replace_pending_state(self, pending: PendingMove, state: MoveSubmissionState) -> PendingMove:
		updated = PendingMove(pending.uci, pending.base_moves, state, pending.request_id)
		if pending.request_id in self._move_requests:
			self._move_requests[pending.request_id] = updated
		if self._pending is not None and self._pending.request_id == pending.request_id:
			self._pending = updated
		return updated

	def _apply_full(self, event: dict[str, Any], *, received_at: float) -> bool:
		game_id = event.get("id")
		variant = event.get("variant")
		if not isinstance(game_id, str) or not game_id or not isinstance(variant, dict):
			raise ValueError("gameFull event is missing game id or variant")
		if variant.get("key") != "standard":
			raise ValueError("Only standard chess games are currently supported")
		white, black = event.get("white"), event.get("black")
		state, clock = event.get("state"), event.get("clock")
		if not all(isinstance(item, dict) for item in (white, black, state)):
			raise ValueError("gameFull event is missing player or state information")
		if clock is None:
			clock = {}
		elif not isinstance(clock, dict):
			raise ValueError("gameFull event contains invalid clock information")
		full_moves = state.get("moves")
		if not isinstance(full_moves, str) or not isinstance(state.get("status"), str):
			raise ValueError("gameFull event contains an invalid game state")
		incoming_moves = tuple(full_moves.split())
		previous_revision = -1
		if self._snapshot is not None and self._snapshot.game_id == game_id:
			if self._snapshot.status != "started":
				return False
			# A shorter or divergent history is only authoritative as the first
			# full snapshot of a new connection. A replayed stale gameFull is not.
			if (
				incoming_moves[: len(self._snapshot.moves)] != self._snapshot.moves
				and not self._fresh_full_pending
			):
				return False
			previous_revision = self._snapshot.revision
		white_id, black_id = white.get("id"), black.get("id")
		if white_id is not None and not isinstance(white_id, str):
			raise ValueError("gameFull event contains an invalid white player id")
		if black_id is not None and not isinstance(black_id, str):
			raise ValueError("gameFull event contains an invalid black player id")
		if isinstance(white_id, str) and self._account_id == white_id.casefold():
			player_color, opponent_data = "white", black
		elif isinstance(black_id, str) and self._account_id == black_id.casefold():
			player_color, opponent_data = "black", white
		elif white_id is None and black_id is None:
			raise ValueError("gameFull event is missing player ids")
		else:
			raise ValueError("Lichess game does not include the connected account")
		initial_fen = event.get("initialFen", "startpos")
		if not isinstance(initial_fen, str):
			raise ValueError("gameFull event contains an invalid initial position")
		initial_fen_value = None if initial_fen == "startpos" else initial_fen
		increment = clock.get("increment", 0)
		if (
			not isinstance(increment, (int, float))
			or isinstance(increment, bool)
			or not math.isfinite(increment)
			or increment < 0
		):
			raise ValueError("gameFull event contains an invalid clock increment")
		increment_seconds = float(increment) / 1000.0
		try:
			board = chess.Board() if initial_fen_value is None else chess.Board(initial_fen_value)
		except ValueError as error:
			raise ValueError("gameFull event contains an invalid FEN") from error
		opponent_label = opponent_data.get("name") or opponent_data.get("id")
		if not opponent_label and isinstance(opponent_data.get("aiLevel"), int):
			opponent_label = f"Stockfish level {opponent_data['aiLevel']}"
		opponent_id = opponent_data.get("id")
		base_snapshot = OnlineGameSnapshot(
			game_id=game_id,
			player_color=player_color,
			opponent=str(opponent_label or "Opponent"),
			variant="standard",
			rated=event.get("rated") is True,
			moves=(),
			fen=board.fen(),
			turn="white" if board.turn else "black",
			status="started",
			winner=None,
			draw_offered_by=None,
			revision=previous_revision,
			initial_fen=initial_fen_value,
			opponent_id=opponent_id if isinstance(opponent_id, str) else None,
			opponent_is_ai=isinstance(opponent_data.get("aiLevel"), int),
		)
		updated = self._build_state(
			state,
			base_snapshot,
			board,
			initial_fen=initial_fen_value,
			increment_seconds=increment_seconds,
		)
		if updated is None:
			return False
		self._initial_fen = initial_fen_value
		self._increment_seconds = increment_seconds
		self._fresh_full_pending = False
		if self._snapshot is not None and self._snapshot.game_id != game_id:
			self._clock.reset()
		self._commit_state(*updated, increment_seconds=self._increment_seconds, received_at=received_at)
		return True

	def _apply_state(self, event: dict[str, Any], *, received_at: float) -> bool:
		if self._snapshot is None or self._initial_fen is None and self._board is None:
			raise ValueError("gameState received before gameFull")
		if self._board is None:
			raise ValueError("gameState received before an authoritative board was created")
		updated = self._build_state(
			event,
			self._snapshot,
			self._board,
			initial_fen=self._initial_fen,
			increment_seconds=self._increment_seconds,
		)
		if updated is None:
			return False
		self._commit_state(*updated, increment_seconds=self._increment_seconds, received_at=received_at)
		return True

	@staticmethod
	def _build_state(
		event: dict[str, Any],
		snapshot: OnlineGameSnapshot,
		base_board: chess.Board,
		*,
		initial_fen: str | None,
		increment_seconds: float,
	) -> tuple[chess.Board, OnlineGameSnapshot, tuple[int, int] | None] | None:
		moves_value = event.get("moves")
		status = event.get("status")
		if not isinstance(moves_value, str) or not isinstance(status, str):
			raise ValueError("gameState event is missing moves or status")
		moves = tuple(moves_value.split())
		if moves[: len(snapshot.moves)] != snapshot.moves or len(moves) < len(snapshot.moves):
			return None
		board = base_board.copy(stack=True)
		try:
			for move in moves[len(snapshot.moves):]:
				board.push_uci(move)
		except (ValueError, chess.InvalidMoveError, chess.IllegalMoveError) as error:
			raise ValueError("gameState contains an invalid server move list") from error
		turn = "white" if board.turn else "black"
		winner_value = event.get("winner")
		if winner_value is not None and winner_value not in {"white", "black"}:
			raise ValueError("gameState contains an invalid winner")
		draw_offer = None
		if event.get("wdraw") is True:
			draw_offer = "white"
		elif event.get("bdraw") is True:
			draw_offer = "black"
		takeback_offer = None
		if event.get("wtakeback") is True:
			takeback_offer = "white"
		elif event.get("btakeback") is True:
			takeback_offer = "black"
		clock_values = event.get("wtime"), event.get("btime")
		clock_is_valid = all(isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in clock_values)
		new_snapshot = OnlineGameSnapshot(
			snapshot.game_id,
			snapshot.player_color,
			snapshot.opponent,
			snapshot.variant,
			snapshot.rated,
			moves,
			board.fen(),
			turn,
			status,
			winner_value,
			draw_offer,
			snapshot.revision + 1,
			initial_fen,
			clock_values[0] / 1000.0 if clock_is_valid else None,
			clock_values[1] / 1000.0 if clock_is_valid else None,
			increment_seconds,
			takeback_offer,
			# gameState does not repeat opponentGone; the separate event owns it.
			opponent_gone=snapshot.opponent_gone,
			opponent_gone_claim_seconds=snapshot.opponent_gone_claim_seconds,
			opponent_id=snapshot.opponent_id,
			opponent_is_ai=snapshot.opponent_is_ai,
		)
		return board, new_snapshot, clock_values if clock_is_valid else None

	def _apply_opponent_gone(self, event: dict[str, Any]) -> bool:
		"""Track the documented opponentGone event so claim actions can appear."""
		gone = event.get("gone")
		if not isinstance(gone, bool):
			raise ValueError("opponentGone event is missing its gone flag")
		claim = event.get("claimWinInSeconds")
		with self._lock:
			if self._snapshot is None:
				return False
			self._snapshot = replace(
				self._snapshot,
				opponent_gone=gone,
				opponent_gone_claim_seconds=claim if type(claim) is int and claim >= 0 else None,
				revision=self._snapshot.revision + 1,
			)
			return True

	def _commit_state(
		self,
		board: chess.Board,
		snapshot: OnlineGameSnapshot,
		clock_values: tuple[int, int] | None,
		*,
		increment_seconds: float,
		received_at: float,
	) -> None:
		self._board = board
		self._snapshot = snapshot
		if clock_values is not None:
			clock_running = snapshot.status == "started"
			self._clock.update(
				clock_values[0],
				clock_values[1],
				increment_seconds,
				snapshot.turn,
				running=clock_running,
				received_at=received_at,
			)
			if not clock_running:
				self._clock.finish()
		elif snapshot.status != "started":
			self._clock.finish()
		else:
			self._clock.mark_stale()
		if self._pending and self._pending.state in {
			MoveSubmissionState.SUBMITTING,
			MoveSubmissionState.PENDING_CONFIRMATION,
		}:
			base = self._pending.base_moves
			if (
				len(snapshot.moves) > len(base)
				and snapshot.moves[: len(base)] == base
				and snapshot.moves[len(base)] == self._pending.uci
			):
				self._replace_pending_state(self._pending, MoveSubmissionState.CONFIRMED)
			elif (
				snapshot.moves[: len(base)] != base
				or len(snapshot.moves) > len(base)
				or snapshot.status != "started"
			):
				self._replace_pending_state(self._pending, MoveSubmissionState.REJECTED)
		self._state = (
			OnlineSessionState.COMPLETED if snapshot.status != "started"
			else OnlineSessionState.FINALIZING if self._finalization_requested
			else OnlineSessionState.PLAYING
		)
		if self._state is OnlineSessionState.FINALIZING:
			self._clock.mark_stale()
