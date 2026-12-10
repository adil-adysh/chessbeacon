from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace

import chess

from ..application.clock_models import (
	ClockAuthority,
	ClockFreshness,
	ClockReading,
	ClockSource,
	ClockState,
)
from ..chess_core.board import BoardState, MoveRecord, record_move
from ..offline.clock import GameClock
from ..offline.game_settings import GameSettings, OpponentKind
from ..policies.capabilities import Capability, GameContext, PolicyAction
from ..policies.service import PolicyRequest, PolicyService
from .base import SessionEventBus
from .models import (
	ClockExpired,
	ClockSnapshot,
	EngineError,
	GameEnded,
	GameResult,
	MoveAccepted,
	MoveRejected,
	PlayerKind,
	PlayerRole,
	PositionChanged,
	SessionAction,
	SessionClosed,
	SessionSnapshot,
	SessionStatus,
	SessionType,
)


@dataclass(frozen=True)
class RestoredSessionState:
	"""Validated historical state used to rebuild a saved game without replaying it as play."""

	initial_fen: str
	moves: tuple[str, ...]
	clock_history: tuple[ClockSnapshot | None, ...]
	clock: ClockSnapshot | None

	def __post_init__(self) -> None:
		object.__setattr__(self, "moves", tuple(self.moves))
		object.__setattr__(self, "clock_history", tuple(self.clock_history))
		if not isinstance(self.initial_fen, str) or not self.initial_fen.strip():
			raise ValueError("Restored session state requires an initial FEN")
		if any(not isinstance(move, str) or not move.strip() for move in self.moves):
			raise ValueError("Restored move history must contain UCI move text")
		if len(self.clock_history) != len(self.moves):
			raise ValueError("Clock history length must match the restored move history")
		if self.clock is not None and not isinstance(self.clock, ClockSnapshot):
			raise TypeError("Restored clock must be a ClockSnapshot")
		if any(entry is not None and not isinstance(entry, ClockSnapshot) for entry in self.clock_history):
			raise TypeError("Restored clock history must contain ClockSnapshot values")


class OfflineGameSession:
	"""Owns authoritative state and lifecycle for one local offline chess game."""

	def __init__(
		self,
		settings: GameSettings,
		*,
		session_id: str | None = None,
		random_color: Callable[[], bool] | None = None,
		monotonic: Callable[[], float] = time.monotonic,
		initial_fen: str | None = None,
		policy_service: PolicyService | None = None,
		restore: RestoredSessionState | None = None,
	):
		if restore is not None and initial_fen is not None:
			raise ValueError("A restored session cannot also take an initial FEN")
		self._settings = settings
		self._policy_service = policy_service or PolicyService()
		self._session_id = session_id or uuid.uuid4().hex
		self._monotonic = monotonic
		self._initial_board = BoardState(restore.initial_fen if restore is not None else initial_fen)
		self._board = BoardState(self._initial_board.board)
		self._human_color = settings.resolve_human_color(random_color)
		self._white = self._player_role("white")
		self._black = self._player_role("black")
		self._revision = 0
		self._status = SessionStatus.ACTIVE
		self._result: GameResult | None = None
		self._events = SessionEventBus()
		self._lock = threading.RLock()
		self._undo_stack: list[tuple[chess.Board, ClockSnapshot | None]] = []
		self._clock_history: list[ClockSnapshot | None] = []
		self._clock = (
			GameClock(settings.initial_seconds, settings.increment_seconds, monotonic=monotonic)
			if settings.initial_seconds is not None
			else None
		)
		if restore is None:
			if self._clock is not None:
				self._clock.start(self._side(self._board.board.turn))
		else:
			self._apply_restored_state(restore)
		with self._lock:
			events: list = []
			self._finish_on_board_outcome(events)
			self._publish(events)

	@classmethod
	def restore(
		cls,
		settings: GameSettings,
		*,
		state: RestoredSessionState,
		session_id: str | None = None,
		random_color: Callable[[], bool] | None = None,
		monotonic: Callable[[], float] = time.monotonic,
		policy_service: PolicyService | None = None,
	) -> OfflineGameSession:
		"""Rebuild a saved game without replaying it as live play or starting a clock."""
		if not isinstance(state, RestoredSessionState):
			raise TypeError("state must be a RestoredSessionState")
		return cls(
			settings,
			session_id=session_id,
			random_color=random_color,
			monotonic=monotonic,
			policy_service=policy_service,
			restore=state,
		)

	@property
	def snapshot(self) -> SessionSnapshot:
		with self._lock:
			return self._snapshot()

	@property
	def settings(self) -> GameSettings:
		return self._settings

	@property
	def policy_service(self) -> PolicyService:
		return self._policy_service

	def bind_policy_service(self, policy_service: PolicyService) -> None:
		if not isinstance(policy_service, PolicyService):
			raise TypeError("policy_service must be a PolicyService")
		with self._lock:
			if self._revision and self._policy_service is not policy_service:
				raise ValueError("Cannot replace the policy authority after moves have been accepted")
			self._policy_service = policy_service

	@property
	def clock_history(self) -> tuple[ClockSnapshot | None, ...]:
		with self._lock:
			return tuple(self._clock_history)

	def persistence_state(self) -> tuple[SessionSnapshot, GameSettings, tuple[ClockSnapshot | None, ...]]:
		"""Return one consistent immutable view for background save work."""
		with self._lock:
			return self._snapshot(), self._settings, tuple(self._clock_history)

	@property
	def events(self) -> SessionEventBus:
		return self._events

	def subscribe(self, listener: Callable) -> Callable[[], None]:
		return self._events.subscribe(listener)

	def request_move(
		self,
		uci: str,
		expected_revision: int,
		actor: PlayerKind = PlayerKind.HUMAN,
	) -> str:
		request_id = uuid.uuid4().hex
		with self._lock:
			events: list = []
			if self._expire_flagfall(events):
				events.append(MoveRejected(self._session_id, self._revision, request_id, "The game ended on time."))
			else:
				decision = self._policy_service.evaluate(
					PolicyRequest(
						action=PolicyAction.REAL_MOVE_SUBMISSION,
						context=GameContext.OFFLINE_ANALYSIS,
						source_capabilities=frozenset({Capability.MOVE_SUBMISSION}),
						position_writable=self._status is SessionStatus.ACTIVE,
						authorization_fresh=expected_revision == self._revision,
					)
				)
			if not events and not decision.allowed:
				events.append(MoveRejected(self._session_id, self._revision, request_id, decision.explanation))
			elif not events and expected_revision != self._revision:
				events.append(MoveRejected(self._session_id, self._revision, request_id, "The position changed before this move was applied."))
			elif not events and self._status is not SessionStatus.ACTIVE:
				events.append(MoveRejected(self._session_id, self._revision, request_id, "The game is not active."))
			elif not events:
				try:
					actor = PlayerKind(actor)
					expected_actor = self._role_for_color(self._side(self._board.board.turn)).kind
					if actor is not expected_actor:
						raise ValueError("It is not this player's turn.")
					# Validate legality before touching the clock so invalid moves never switch turns.
					self._board.board.parse_uci(uci)
					undo_clock = self._clock.snapshot() if self._clock else None
					if self._clock is not None:
						next_side = "black" if self._board.board.turn else "white"
						if not self._clock.switch_turn(next_side):
							self._expire_flagfall(events)
							events.append(MoveRejected(self._session_id, self._revision, request_id, "The game ended on time."))
							self._publish(events)
							return request_id
					self._undo_stack.append((self._board.board.copy(stack=True), undo_clock))
					move = self._board.push_uci(uci)
					events.append(MoveAccepted(self._session_id, self._revision + 1, request_id, move))
					if self._clock is not None:
						self._clock_history.append(self._clock.snapshot())
					else:
						self._clock_history.append(None)
					self._revision += 1
					self._finish_on_board_outcome(events)
					if self._status is SessionStatus.ACTIVE:
						self._expire_flagfall(events)
					events.append(PositionChanged(self._session_id, self._revision, self._snapshot()))
				except (TypeError, ValueError) as error:
					if self._undo_stack and self._undo_stack[-1][0].fen() == self._board.fen:
						self._undo_stack.pop()
					events.append(MoveRejected(self._session_id, self._revision, request_id, str(error)))
			self._publish(events)
		return request_id

	def perform_action(self, action: SessionAction) -> None:
		action = SessionAction(action)
		with self._lock:
			if action not in self._snapshot().actions:
				raise ValueError(f"Action {action.value} is not available in this game state")
			events: list = []
			if action is SessionAction.PAUSE:
				self._status = SessionStatus.PAUSED
				if self._clock is not None:
					self._clock.pause()
			elif action is SessionAction.RESUME:
				self._status = SessionStatus.ACTIVE
				if self._clock is not None:
					self._clock.resume()
			elif action is SessionAction.RESTART:
				self._board = BoardState(self._initial_board.board)
				self._undo_stack.clear()
				self._clock_history.clear()
				self._result = None
				self._status = SessionStatus.ACTIVE
				self._revision += 1
				self._reset_clock()
				self._finish_on_board_outcome(events)
			elif action is SessionAction.UNDO:
				self._undo()
			elif action is SessionAction.RESIGN:
				self._resign(events)
			elif action is SessionAction.CLAIM_DRAW:
				self._claim_draw(events)
			elif action is SessionAction.RETRY_ENGINE:
				self._status = SessionStatus.ACTIVE
				if self._clock is not None:
					self._clock.resume()
			elif action is SessionAction.CLOSE:
				self._status = SessionStatus.CLOSED
				if self._clock is not None:
					self._clock.pause()
				events.append(SessionClosed(self._session_id, self._revision))
			if action is not SessionAction.CLOSE:
				events.append(PositionChanged(self._session_id, self._revision, self._snapshot()))
			self._publish(events)

	def engine_failed(self, request_id: str, message: str) -> None:
		with self._lock:
			if self._status is not SessionStatus.ACTIVE:
				return
			self._status = SessionStatus.ENGINE_ERROR
			if self._clock is not None:
				self._clock.pause()
			events = [
				EngineError(self._session_id, self._revision, request_id, message),
				PositionChanged(self._session_id, self._revision, self._snapshot()),
			]
			self._publish(events)

	def clock_reading(self) -> ClockReading:
		with self._lock:
			if self._clock is None:
				return ClockReading(
					game_id=self._session_id,
					white_ms=None,
					black_ms=None,
					active_color=None,
					state=ClockState.UNAVAILABLE,
					freshness=ClockFreshness.UNAVAILABLE,
					source=ClockSource.OFFLINE_LOCAL,
					measurement_id=f"{self._session_id}:untimed",
					received_at=0.0,
					precision_ms=1,
					authority=ClockAuthority.NONE,
					untimed=True,
				)
			return self._clock.reading(
				game_id=self._session_id,
				completed=self._status is not SessionStatus.ACTIVE and self._status is not SessionStatus.PAUSED,
			)

	def poll_clock(self) -> None:
		with self._lock:
			events: list = []
			self._expire_flagfall(events)
			self._publish(events)

	def restore_clock_snapshot(self, snapshot: ClockSnapshot) -> None:
		"""Restore saved time and leave the clock paused, as offline games resume from a save."""
		if not isinstance(snapshot, ClockSnapshot):
			raise TypeError("Clock must be restored from a ClockSnapshot")
		with self._lock:
			if self._clock is None:
				raise ValueError("This game has no clock")
			if self._status in (SessionStatus.CLOSED, SessionStatus.COMPLETED):
				raise ValueError("Clock cannot be restored for a closed or completed game")
			self._clock.restore(snapshot)
			self._status = SessionStatus.PAUSED
			self._publish([PositionChanged(self._session_id, self._revision, self._snapshot())])

	def restore_clock_history(self, history: tuple[ClockSnapshot | None, ...]) -> None:
		"""Restore per-move clock annotations from a saved PGN before play resumes."""
		if not isinstance(history, tuple) or any(
			snapshot is not None and not isinstance(snapshot, ClockSnapshot) for snapshot in history
		):
			raise TypeError("Clock history must be a tuple of ClockSnapshot values")
		with self._lock:
			if len(history) != len(self._board.board.move_stack):
				raise ValueError("Clock history length must match the move history")
			self._clock_history = list(history)
			if self._clock is not None:
				initial = ClockSnapshot(
					self._settings.initial_seconds,
					self._settings.initial_seconds,
					self._side(self._initial_board.board.turn),
					True,
					self._settings.increment_seconds,
				)
				last_known = initial
				for index, (board, _clock_snapshot) in enumerate(self._undo_stack):
					before_move = initial if index == 0 else self._clock_history[index - 1] or last_known
					self._undo_stack[index] = (board, before_move)
					last_known = self._clock_history[index] or last_known

	def _apply_restored_state(self, state: RestoredSessionState) -> None:
		"""Rebuild board, move history, undo stack and clock without generating gameplay."""
		has_clock_data = state.clock is not None or any(entry is not None for entry in state.clock_history)
		if has_clock_data and self._clock is None:
			raise ValueError("Saved clock data requires clock settings")

		# Everything is rebuilt into locals first: a rejection leaves no half-restored state.
		board = BoardState(state.initial_fen)
		undo_stack: list[tuple[chess.Board, ClockSnapshot | None]] = []
		last_known = self._initial_clock_snapshot()
		for index, uci in enumerate(state.moves):
			before_clock = last_known if index == 0 else (state.clock_history[index - 1] or last_known)
			undo_stack.append((board.board.copy(stack=True), before_clock))
			board.push_uci(uci)
			entry = state.clock_history[index]
			if entry is not None and entry.active_side not in (None, board.side_to_move):
				raise ValueError("Saved clock history does not match the restored position")
			last_known = entry or last_known

		side_to_move = board.side_to_move
		if self._clock is not None:
			clock = state.clock or self._initial_clock_snapshot()
			assert clock is not None  # a session clock always has time control settings
			if clock.active_side is None:
				clock = replace(clock, active_side=side_to_move)
			elif clock.active_side != side_to_move:
				raise ValueError("Saved clock active side does not match the restored position")
			self._clock.restore(clock)

		self._board = board
		self._undo_stack = undo_stack
		self._clock_history = list(state.clock_history)
		self._status = SessionStatus.PAUSED

	def _initial_clock_snapshot(self) -> ClockSnapshot | None:
		if self._clock is None or self._settings.initial_seconds is None:
			return None
		return ClockSnapshot(
			self._settings.initial_seconds,
			self._settings.initial_seconds,
			self._side(self._initial_board.board.turn),
			True,
			self._settings.increment_seconds,
		)

	def close(self) -> None:
		with self._lock:
			if self._status is SessionStatus.CLOSED:
				return
			self._status = SessionStatus.CLOSED
			if self._clock is not None:
				self._clock.pause()
			self._publish([SessionClosed(self._session_id, self._revision)])

	def _snapshot(self) -> SessionSnapshot:
		moves, history = self._move_history()
		return SessionSnapshot(
			session_id=self._session_id,
			session_type=SessionType.OFFLINE,
			position_revision=self._revision,
			initial_fen=self._initial_board.fen,
			fen=self._board.fen,
			move_uci=moves,
			move_history=history,
			white=self._white,
			black=self._black,
			turn=self._board.side_to_move,
			status=self._status,
			result=self._result,
			actions=frozenset(self._available_actions()),
			clock=self._clock.snapshot() if self._clock is not None else None,
		)

	def _available_actions(self) -> set[SessionAction]:
		if self._status is SessionStatus.CLOSED:
			return set()
		actions = {SessionAction.CLOSE}
		if self._status is SessionStatus.ACTIVE:
			actions.update((SessionAction.PAUSE, SessionAction.RESIGN, SessionAction.RESTART))
			if self._undo_stack:
				actions.add(SessionAction.UNDO)
			if self._board.board.can_claim_draw():
				actions.add(SessionAction.CLAIM_DRAW)
		elif self._status is SessionStatus.PAUSED:
			actions.update((SessionAction.RESUME, SessionAction.RESIGN, SessionAction.RESTART))
			if self._undo_stack:
				actions.add(SessionAction.UNDO)
			if self._board.board.can_claim_draw():
				actions.add(SessionAction.CLAIM_DRAW)
		elif self._status is SessionStatus.ENGINE_ERROR:
			actions.update((SessionAction.RETRY_ENGINE, SessionAction.RESIGN, SessionAction.RESTART))
		elif self._status is SessionStatus.COMPLETED:
			actions.add(SessionAction.RESTART)
		return actions

	def _move_history(self) -> tuple[tuple[str, ...], tuple[MoveRecord, ...]]:
		board = self._initial_board.board.copy(stack=False)
		moves = tuple(move.uci() for move in self._board.board.move_stack)
		history: list[MoveRecord] = []
		for move in self._board.board.move_stack:
			history.append(record_move(board, move))
			board.push(move)
		return moves, tuple(history)

	def _undo(self) -> None:
		move_count = 2 if self._settings.opponent is OpponentKind.ENGINE else 1
		move_count = min(move_count, len(self._undo_stack))
		for _ in range(move_count):
			board, clock_snapshot = self._undo_stack.pop()
			self._board = BoardState(board)
			if self._clock_history:
				self._clock_history.pop()
		self._result = None
		was_active = self._status is SessionStatus.ACTIVE
		self._status = SessionStatus.ACTIVE if was_active or self._status is SessionStatus.ENGINE_ERROR else SessionStatus.PAUSED
		self._revision += 1
		if self._clock is not None and clock_snapshot is not None:
			self._clock.restore(clock_snapshot)
			if self._status is SessionStatus.ACTIVE:
				self._clock.resume()

	def _resign(self, events: list) -> None:
		resigning_side = self._human_color if self._settings.opponent is OpponentKind.ENGINE else self._board.side_to_move
		winner = "black" if resigning_side == "white" else "white"
		self._finish(GameResult("0-1" if winner == "black" else "1-0", "resignation", winner), events)

	def _claim_draw(self, events: list) -> None:
		if self._board.board.can_claim_fifty_moves():
			termination = "fifty-move rule"
		else:
			termination = "threefold repetition"
		self._finish(GameResult("1/2-1/2", termination), events)

	def _finish_on_board_outcome(self, events: list) -> None:
		outcome = self._board.board.outcome(claim_draw=False)
		if outcome is None:
			return
		winner = self._side(outcome.winner) if outcome.winner is not None else None
		result = outcome.result()
		termination = outcome.termination.name.lower().replace("_", " ")
		self._finish(GameResult(result, termination, winner), events)

	def _expire_flagfall(self, events: list) -> bool:
		if self._clock is None or self._status is not SessionStatus.ACTIVE:
			return False
		flagged_side = self._clock.flag_fallen()
		if flagged_side is None:
			return False
		opponent = "black" if flagged_side == "white" else "white"
		can_mate = not self._board.board.has_insufficient_material(opponent == "white")
		if can_mate:
			result = GameResult("0-1" if opponent == "black" else "1-0", "time forfeit", opponent)
		else:
			result = GameResult("1/2-1/2", "time forfeit")
		events.append(ClockExpired(self._session_id, self._revision, flagged_side, result))
		self._finish(result, events)
		events.append(PositionChanged(self._session_id, self._revision, self._snapshot()))
		return True

	def _finish(self, result: GameResult, events: list | None = None) -> None:
		self._result = result
		self._status = SessionStatus.COMPLETED
		if self._clock is not None:
			self._clock.pause()
		if events is not None:
			events.append(GameEnded(self._session_id, self._revision, result))

	def _reset_clock(self) -> None:
		if self._settings.initial_seconds is None:
			self._clock = None
			return
		self._clock = GameClock(
			self._settings.initial_seconds,
			self._settings.increment_seconds,
			monotonic=self._monotonic,
		)
		self._clock.start(self._board.side_to_move)

	def _player_role(self, side: str) -> PlayerRole:
		if self._settings.opponent is OpponentKind.HUMAN:
			return PlayerRole(side, PlayerKind.HUMAN, self._settings.white_name if side == "white" else self._settings.black_name)
		is_human = side == self._human_color
		name = (self._settings.white_name if side == "white" else self._settings.black_name) if is_human else "Stockfish"
		return PlayerRole(side, PlayerKind.HUMAN if is_human else PlayerKind.ENGINE, name)

	def _role_for_color(self, side: str) -> PlayerRole:
		return self._white if side == "white" else self._black

	@staticmethod
	def _side(color: chess.Color) -> str:
		return "white" if color else "black"

	def _publish(self, events: list) -> None:
		for event in events:
			self._events.publish(event)
