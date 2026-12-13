from __future__ import annotations

import logging
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from threading import RLock
from typing import Protocol, runtime_checkable

import chess

from ..chess_core.board import BoardState
from ..chess_core.pgn import PGNReview
from ..lichess.models import MoveSubmissionState, OnlineGameSnapshot, OnlineSessionState
from ..lichess.online_session import OnlineGameSession
from ..policies.capabilities import (
	Capability,
	GameContext,
	PolicyAction,
	PolicyError,
	PolicyReasonCode,
	capability_allowed,
)
from ..policies.service import PolicyRequest, PolicyService
from ..sessions.base import GameSession
from ..sessions.models import MoveAccepted, MoveRejected, PlayerKind, PositionChanged, SessionStatus
from ..sessions.spectator import SpectatorCursor
from .interaction_mode import InteractionMode
from .workspace import PositionRef, SourceIdentity

PositionListener = Callable[[PositionRef], None]
Unsubscribe = Callable[[], None]
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class HistoryState:
	"""Read-only cursor bounds for a source's validated move history."""

	current_index: int
	last_index: int
	following_live: bool = False
	available: bool = True
	live_available: bool = False
	complete: bool = True
	first_index: int = 0
	live_index: int | None = None
	reconciliation_required: bool = False
	displayed_detached: bool = False

	def __post_init__(self) -> None:
		if self.current_index < 0 or self.last_index < 0 or self.first_index < 0:
			raise ValueError("History indices must be nonnegative")
		if self.first_index > self.last_index:
			raise ValueError("First history index cannot exceed the latest index")
		if self.live_index is not None and self.live_index < self.last_index:
			raise ValueError("Live position cannot precede the validated history boundary")
		if self.current_index > self.last_index and not (
			self.following_live and self.live_index == self.current_index
		):
			raise ValueError("Displayed position exceeds validated history without following live")

	@property
	def can_previous(self) -> bool:
		return (
			self.available
			and not (self.following_live and not self.complete)
			and (
				self.current_index > self.first_index
			)
		)

	@property
	def can_first(self) -> bool:
		return self.available and self.current_index > self.first_index

	@property
	def can_next(self) -> bool:
		return self.available and self.current_index < self.last_index

	@property
	def can_latest_history(self) -> bool:
		return self.available and self.current_index != self.last_index

	@property
	def can_return_to_live(self) -> bool:
		return self.live_available and not self.following_live


@runtime_checkable
class PositionReader(Protocol):
	@property
	def source_identity(self) -> SourceIdentity: ...

	@property
	def policy_context(self) -> GameContext: ...

	@property
	def capabilities(self) -> frozenset[Capability]: ...

	@property
	def default_mode_intent(self) -> InteractionMode: ...

	@property
	def play_ready(self) -> bool: ...

	@property
	def move_writable(self) -> bool: ...

	@property
	def current_position(self) -> PositionRef: ...

	def subscribe_position_changes(self, listener: PositionListener) -> Unsubscribe: ...


@runtime_checkable
class HistoryNavigator(Protocol):
	@property
	def history_state(self) -> HistoryState: ...

	def previous_position(self) -> bool: ...

	def next_position(self) -> bool: ...

	def first_position(self) -> bool: ...

	def latest_position(self) -> bool: ...

	def return_to_live(self) -> bool: ...


@runtime_checkable
class MoveSubmitter(Protocol):
	@property
	def requires_worker(self) -> bool: ...

	def submit_move(self, uci: str, expected_position: PositionRef) -> str: ...


class _PositionListeners:
	"""Small synchronous publisher; source owners decide how to marshal callbacks."""

	def __init__(self) -> None:
		self._lock = RLock()
		self._listeners: list[PositionListener] = []

	def subscribe(self, listener: PositionListener) -> Unsubscribe:
		with self._lock:
			if listener not in self._listeners:
				self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def publish(self, position: PositionRef) -> None:
		with self._lock:
			listeners = tuple(self._listeners)
		for listener in listeners:
			try:
				listener(position)
			except Exception:
				log.exception("Position source listener failed")

	def clear(self) -> None:
		with self._lock:
			self._listeners.clear()


class OfflineGamePositionSource:
	"""Reads an offline session and delegates real moves to its authoritative owner."""

	def __init__(
		self,
		session: GameSession,
		*,
		policy_service: PolicyService | None = None,
		source_id: str | None = None,
		interaction_mode: Callable[[], InteractionMode] | None = None,
	):
		self._session = session
		self._interaction_mode = interaction_mode
		session_policy = getattr(session, "policy_service", None)
		self._policy_service = policy_service or session_policy or PolicyService()
		bind_policy_service = getattr(session, "bind_policy_service", None)
		if callable(bind_policy_service) and session_policy is not self._policy_service:
			bind_policy_service(self._policy_service)
		self._session_id = session.snapshot.session_id
		self._identity = SourceIdentity(source_id or f"offline:{self._session_id}")
		self._lock = RLock()
		self._listeners = _PositionListeners()
		self._closed = False
		self._last_published = self.current_position
		self._move_outcomes: OrderedDict[str, bool] = OrderedDict()
		self._unsubscribe_session = session.subscribe(self._on_session_event)

	@property
	def source_identity(self) -> SourceIdentity:
		return self._identity

	@property
	def requires_worker(self) -> bool:
		return False

	@property
	def policy_context(self) -> GameContext:
		snapshot = self._session.snapshot
		if snapshot.status is SessionStatus.COMPLETED:
			return GameContext.COMPLETED_GAME_REVIEW
		if getattr(getattr(self._session, "settings", None), "analysis_only", False):
			return GameContext.OFFLINE_ANALYSIS
		if (
			snapshot.status in (SessionStatus.PAUSED, SessionStatus.ENGINE_ERROR)
			and PlayerKind.ENGINE in (snapshot.white.kind, snapshot.black.kind)
		):
			return GameContext.OFFLINE_ANALYSIS
		return GameContext.ACTIVE_COMPETITIVE_GAME

	@property
	def capabilities(self) -> frozenset[Capability]:
		capabilities = {
			Capability.BOARD_INSPECTION,
			Capability.HYPOTHETICAL_BRANCH_EDITING,
		}
		snapshot = self._session.snapshot
		if (
			snapshot.status is SessionStatus.COMPLETED
			or getattr(getattr(self._session, "settings", None), "analysis_only", False)
			or PlayerKind.ENGINE in (snapshot.white.kind, snapshot.black.kind)
		):
			capabilities.add(Capability.ENGINE_RECOMMENDATIONS)
		if (
			not getattr(getattr(self._session, "settings", None), "analysis_only", False)
			and snapshot.status is not SessionStatus.COMPLETED
		):
			capabilities.add(Capability.MOVE_SUBMISSION)
		return frozenset(capabilities)

	@property
	def play_ready(self) -> bool:
		"""Whether this incoming offline source can enter Play, independent of prior UI state."""
		snapshot = self._session.snapshot
		return (
			Capability.MOVE_SUBMISSION in self.capabilities
			and snapshot.status in {SessionStatus.ACTIVE, SessionStatus.PAUSED, SessionStatus.ENGINE_ERROR}
		)

	@property
	def move_writable(self) -> bool:
		snapshot = self._session.snapshot
		player = snapshot.white if snapshot.turn == "white" else snapshot.black
		return (
			Capability.MOVE_SUBMISSION in self.capabilities
			and snapshot.status is SessionStatus.ACTIVE
			and player.kind is PlayerKind.HUMAN
		)

	@property
	def default_mode_intent(self) -> InteractionMode:
		return (
			InteractionMode.ANALYZE
			if getattr(getattr(self._session, "settings", None), "analysis_only", False)
			else InteractionMode.PLAY
		)

	@property
	def current_position(self) -> PositionRef:
		snapshot = self._session.snapshot
		if snapshot.session_id != self._session_id:
			raise ValueError("Offline session identity changed")
		return PositionRef(
			self._identity,
			f"offline:{self._session_id}:revision:{snapshot.position_revision}",
			snapshot.fen,
			snapshot.position_revision,
		)

	def subscribe_position_changes(self, listener: PositionListener) -> Unsubscribe:
		return self._listeners.subscribe(listener)

	def submit_move(self, uci: str, expected_position: PositionRef) -> str:
		if self._closed:
			raise ValueError("Position source is closed")
		self._require_play_mode()
		if expected_position.source_id != self._identity:
			raise ValueError("Move position reference belongs to another source")
		snapshot = self._session.snapshot
		policy_service = getattr(self._session, "policy_service", None) or self._policy_service
		policy_service.require(
			PolicyRequest(
				action=PolicyAction.REAL_MOVE_SUBMISSION,
				context=self.policy_context,
				source_capabilities=self.capabilities,
				position_writable=snapshot.status is SessionStatus.ACTIVE,
				authorization_fresh=expected_position == self.current_position,
			)
		)
		return self._session.request_move(uci, expected_position.revision, actor=PlayerKind.HUMAN)

	def move_was_accepted(self, request_id: str) -> bool | None:
		"""Return the authoritative result for one synchronous offline request, if observed."""
		with self._lock:
			return self._move_outcomes.pop(request_id, None)

	def _require_play_mode(self) -> None:
		if (
			self._interaction_mode is None
			or InteractionMode(self._interaction_mode()) is not InteractionMode.PLAY
		):
			raise PolicyError(
				"Real moves can be submitted only in Play mode.",
				PolicyReasonCode.INTERACTION_MODE_RESTRICTED,
			)

	def close(self) -> None:
		with self._lock:
			if self._closed:
				return
			self._closed = True
		self._unsubscribe_session()
		self._listeners.clear()

	def _require_current_position(self, expected_position: PositionRef) -> None:
		if expected_position.source_id != self._identity or expected_position != self.current_position:
			raise ValueError("Move position reference is stale")

	def _on_session_event(self, event) -> None:
		if event.session_id != self._session_id:
			return
		if isinstance(event, (MoveAccepted, MoveRejected)):
			with self._lock:
				self._move_outcomes[event.request_id] = isinstance(event, MoveAccepted)
				self._move_outcomes.move_to_end(event.request_id)
				while len(self._move_outcomes) > 64:
					self._move_outcomes.popitem(last=False)
			return
		if not isinstance(event, PositionChanged):
			return
		position = self.current_position
		with self._lock:
			if self._closed or position.same_analysis_target(self._last_published):
				self._last_published = position
				return
			self._last_published = position
		self._listeners.publish(position)


class PGNReviewPositionSource:
	"""Read-only navigation over one imported PGN mainline cursor."""

	def __init__(self, review: PGNReview, *, source_id: str | None = None, fork_review: bool = True):
		self._review = review.fork() if fork_review else review
		identity = f"pgn:{uuid.uuid4().hex}" if source_id is None else source_id
		self._identity = SourceIdentity(identity)
		self._cursor_identity = uuid.uuid4().hex
		self._listeners = _PositionListeners()
		self._closed = False
		self._last_published = self.current_position

	@property
	def source_identity(self) -> SourceIdentity:
		return self._identity

	@property
	def policy_context(self) -> GameContext:
		return GameContext.COMPLETED_GAME_REVIEW

	@property
	def default_mode_intent(self) -> InteractionMode:
		return InteractionMode.ANALYZE

	@property
	def play_ready(self) -> bool:
		return False

	@property
	def move_writable(self) -> bool:
		return False

	@property
	def capabilities(self) -> frozenset[Capability]:
		return frozenset(
			{
				Capability.BOARD_INSPECTION,
				Capability.SOURCE_HISTORY_NAVIGATION,
				Capability.HYPOTHETICAL_BRANCH_EDITING,
				Capability.ENGINE_RECOMMENDATIONS,
			}
		)

	@property
	def current_position(self) -> PositionRef:
		return PositionRef(
			self._identity,
			f"{self._cursor_identity}:ply:{self._review.index}",
			self._review.fen,
		)

	@property
	def history_state(self) -> HistoryState:
		return HistoryState(self._review.index, self._review.move_count)

	def analysis_prefetch_positions(self) -> tuple[tuple[chess.Board, str], ...]:
		"""Return the immediately adjacent validated positions for quiet cache warming."""
		current = self._review.index
		return tuple(
			(self._review.board_at(ply), f"{self._identity.source_id}:prefetch:{ply}")
			for ply in (current + 1, current - 1)
			if 0 <= ply <= self._review.move_count
		)

	def subscribe_position_changes(self, listener: PositionListener) -> Unsubscribe:
		return self._listeners.subscribe(listener)

	def previous_position(self) -> bool:
		return self._navigate(self._review.previous_move)

	def next_position(self) -> bool:
		return self._navigate(self._review.next_move)

	def first_position(self) -> bool:
		if self._review.index == 0:
			return False
		self._review.seek(0)
		self._publish_position()
		return True

	def latest_position(self) -> bool:
		if self._review.index == self._review.move_count:
			return False
		self._review.seek(self._review.move_count)
		self._publish_position()
		return True

	def return_to_live(self) -> bool:
		return False

	def close(self) -> None:
		if self._closed:
			return
		self._closed = True
		self._listeners.clear()

	def _navigate(self, action: Callable[[], object | None]) -> bool:
		if action() is None:
			return False
		self._publish_position()
		return True

	def _publish_position(self) -> None:
		if self._closed:
			return
		position = self.current_position
		if not position.same_analysis_target(self._last_published):
			self._last_published = position
			self._listeners.publish(position)


class OnlineGamePositionSource:
	"""Reads confirmed online history while preserving server ownership and live-follow."""

	def __init__(
		self,
		session: OnlineGameSession,
		*,
		game_id: str,
		source_id: str | None = None,
		interaction_mode: Callable[[], InteractionMode] | None = None,
	):
		if not game_id:
			raise ValueError("game_id must not be empty")
		snapshot = session.snapshot
		if snapshot is None or snapshot.game_id != game_id:
			raise ValueError("Online session does not contain the requested game")
		self._session = session
		self._interaction_mode = interaction_mode
		self._game_id = game_id
		self._identity = SourceIdentity(source_id or f"lichess:online:{game_id}")
		self._lock = RLock()
		self._snapshot = snapshot
		self._fens = self._history_fens(snapshot)
		self._viewed_ply: int | None = None
		self._listeners = _PositionListeners()
		self._closed = False
		self._last_published = self.current_position
		self._unsubscribe_session = session.subscribe_snapshot_changes(self._on_snapshot_changed)

	@property
	def source_identity(self) -> SourceIdentity:
		return self._identity

	@property
	def requires_worker(self) -> bool:
		return True

	@property
	def policy_context(self) -> GameContext:
		with self._lock:
			completed = self._snapshot.status != "started"
		activity = self._session.policy_service.account_activity
		if (
			completed
			and not activity.active_game_ids
			and (not activity.relevant or activity.authoritative)
		):
			return GameContext.COMPLETED_GAME_REVIEW
		return GameContext.ACTIVE_COMPETITIVE_GAME

	@property
	def default_mode_intent(self) -> InteractionMode:
		return InteractionMode.PLAY if self.play_ready else InteractionMode.VIEW

	@property
	def play_ready(self) -> bool:
		with self._lock:
			return (
				self._viewed_ply is None
				and self._session.state is OnlineSessionState.PLAYING
				and self._snapshot.status == "started"
			)

	def displayed_fen_for(self, snapshot: OnlineGameSnapshot) -> str | None:
		"""Project the cursor onto one immutable snapshot instead of reading newer source state."""
		if snapshot.game_id != self._game_id:
			return None
		with self._lock:
			if self._closed:
				return None
			viewed_ply = self._viewed_ply
		if viewed_ply is None:
			return snapshot.fen
		fens = self._history_fens(snapshot)
		return fens[viewed_ply] if viewed_ply < len(fens) else None

	@property
	def move_writable(self) -> bool:
		with self._lock:
			pending = self._session.pending_move
			return (
				self._viewed_ply is None
				and self._session.state is OnlineSessionState.PLAYING
				and self._snapshot.status == "started"
				and ("white" if chess.Board(self._snapshot.fen).turn else "black") == self._snapshot.player_color
				and (
					pending is None
					or pending.state not in {
						MoveSubmissionState.SUBMITTING,
						MoveSubmissionState.PENDING_CONFIRMATION,
					}
				)
			)

	@property
	def capabilities(self) -> frozenset[Capability]:
		capabilities = {Capability.BOARD_INSPECTION, Capability.SOURCE_HISTORY_NAVIGATION}
		if self.move_writable:
			capabilities.add(Capability.MOVE_SUBMISSION)
		context = self.policy_context
		for capability in (
			Capability.ENGINE_RECOMMENDATIONS,
			Capability.HYPOTHETICAL_BRANCH_EDITING,
		):
			if capability_allowed(context, capability):
				capabilities.add(capability)
		return frozenset(capabilities)

	@property
	def current_position(self) -> PositionRef:
		with self._lock:
			index = len(self._fens) - 1 if self._viewed_ply is None else self._viewed_ply
			fen = self._fens[index]
			cursor_id = (
				f"online:{self._game_id}:live:{index}:{fen}"
				if self._viewed_ply is None
				else f"online:{self._game_id}:ply:{index}:{fen}"
			)
			return PositionRef(self._identity, cursor_id, fen, self._snapshot.revision)

	@property
	def history_state(self) -> HistoryState:
		with self._lock:
			latest = len(self._fens) - 1
			current = latest if self._viewed_ply is None else self._viewed_ply
			return HistoryState(
				current,
				latest,
				following_live=self._viewed_ply is None,
				live_available=True,
				live_index=latest,
				displayed_detached=self._viewed_ply is not None,
			)

	def analysis_prefetch_positions(self) -> tuple[tuple[chess.Board, str], ...]:
		"""Return adjacent confirmed history positions with their full legal move stack."""
		with self._lock:
			latest = len(self._fens) - 1
			current = latest if self._viewed_ply is None else self._viewed_ply
			initial_fen = self._snapshot.initial_fen
			moves = self._snapshot.moves
			identity = self._identity.source_id
		positions = []
		for ply in (current + 1, current - 1):
			if not 0 <= ply <= latest:
				continue
			board = chess.Board(initial_fen) if initial_fen else chess.Board()
			for uci in moves[:ply]:
				board.push_uci(uci)
			positions.append((board, f"{identity}:prefetch:{ply}"))
		return tuple(positions)

	def move_at(self, ply: int):
		"""Return the validated move that produced a confirmed online ply."""
		with self._lock:
			if not 0 < ply <= len(self._snapshot.moves):
				return None
			initial_fen = self._snapshot.initial_fen
			moves = self._snapshot.moves[:ply]
		board = BoardState(initial_fen) if initial_fen else BoardState()
		record = None
		for uci in moves:
			record = board.push_uci(uci)
		return record

	def subscribe_position_changes(self, listener: PositionListener) -> Unsubscribe:
		return self._listeners.subscribe(listener)

	def submit_move(self, uci: str, expected_position: PositionRef) -> str:
		if (
			self._interaction_mode is None
			or InteractionMode(self._interaction_mode()) is not InteractionMode.PLAY
		):
			raise PolicyError(
				"Real moves can be submitted only in Play mode.",
				PolicyReasonCode.INTERACTION_MODE_RESTRICTED,
			)
		with self._lock:
			current_position = self.current_position
			if (
				expected_position.source_id != self._identity
				or not expected_position.same_analysis_target(current_position)
			):
				raise ValueError("Move position reference is stale")
			if self._viewed_ply is not None:
				raise ValueError("Moves can be submitted only from the live position")
			expected_fen = self._snapshot.fen
			expected_moves = self._snapshot.moves
		pending = self._session.submit_move(
			uci,
			expected_fen=expected_fen,
			expected_moves=expected_moves,
		)
		return pending.request_id

	def previous_position(self) -> bool:
		with self._lock:
			state = self._history_state_locked()
			if not state.can_previous:
				return False
			self._viewed_ply = (
				state.last_index
				if state.following_live and state.live_index is not None and state.live_index > state.last_index
				else state.current_index - 1
			)
		self._publish_position()
		return True

	def next_position(self) -> bool:
		with self._lock:
			state = self._history_state_locked()
			if self._viewed_ply is None or not state.can_next:
				return False
			self._viewed_ply += 1
		self._publish_position()
		return True

	def first_position(self) -> bool:
		with self._lock:
			if self._viewed_ply == 0:
				return False
			self._viewed_ply = 0
		self._publish_position()
		return True

	def latest_position(self) -> bool:
		with self._lock:
			latest = len(self._fens) - 1
			if self._viewed_ply == latest:
				return False
			self._viewed_ply = latest
		self._publish_position()
		return True

	def return_to_live(self) -> bool:
		with self._lock:
			if self._viewed_ply is None:
				return False
			self._viewed_ply = None
		self._publish_position()
		return True

	def close(self) -> None:
		with self._lock:
			if self._closed:
				return
			self._closed = True
		self._unsubscribe_session()
		self._listeners.clear()

	def _history_state_locked(self) -> HistoryState:
		latest = len(self._fens) - 1
		current = latest if self._viewed_ply is None else self._viewed_ply
		return HistoryState(
			current,
			latest,
			following_live=self._viewed_ply is None,
			live_available=True,
			live_index=latest,
			displayed_detached=self._viewed_ply is not None,
		)

	@staticmethod
	def _history_fens(snapshot: OnlineGameSnapshot) -> tuple[str, ...]:
		board = chess.Board(snapshot.initial_fen) if snapshot.initial_fen else chess.Board()
		fens = [board.fen()]
		try:
			for uci in snapshot.moves:
				board.push_uci(uci)
				fens.append(board.fen())
		except (ValueError, chess.InvalidMoveError, chess.IllegalMoveError) as error:
			raise ValueError("Online snapshot contains an invalid server move history") from error
		if board.fen() != snapshot.fen:
			raise ValueError("Online snapshot FEN does not match its server move history")
		return tuple(fens)

	def _on_snapshot_changed(self, snapshot: OnlineGameSnapshot) -> None:
		if snapshot.game_id != self._game_id:
			return
		fens = self._history_fens(snapshot)
		with self._lock:
			if self._closed or snapshot.revision <= self._snapshot.revision:
				return
			self._snapshot = snapshot
			self._fens = fens
			if self._viewed_ply is not None:
				self._viewed_ply = min(self._viewed_ply, len(fens) - 1)
		self._publish_position()

	def _publish_position(self) -> None:
		with self._lock:
			if self._closed:
				return
			position = self.current_position
			if position.same_analysis_target(self._last_published):
				self._last_published = position
				return
			self._last_published = position
		self._listeners.publish(position)


class SpectatorPositionSource:
	"""Read-only history and live-follow adapter for an Arena spectator cursor."""

	def __init__(self, cursor: SpectatorCursor, *, source_id: str | None = None):
		self._cursor = cursor
		self._identity = SourceIdentity(source_id or f"lichess:arena:{cursor.game_id}")
		self._lock = RLock()
		self._listeners = _PositionListeners()
		self._closed = False
		self._last_published = self.current_position
		self._unsubscribe_position = cursor.subscribe_position_changes(self._on_cursor_position_changed)
		self._unsubscribe_source = cursor.subscribe_source_changes(self._on_source_changed)

	@property
	def source_identity(self) -> SourceIdentity:
		return self._identity

	@property
	def policy_context(self) -> GameContext:
		return GameContext.LIVE_SPECTATOR

	@property
	def default_mode_intent(self) -> InteractionMode:
		return InteractionMode.VIEW

	@property
	def play_ready(self) -> bool:
		return False

	@property
	def move_writable(self) -> bool:
		return False

	@property
	def capabilities(self) -> frozenset[Capability]:
		return frozenset(
			{
				Capability.BOARD_INSPECTION,
				Capability.SOURCE_HISTORY_NAVIGATION,
				Capability.HYPOTHETICAL_BRANCH_EDITING,
				Capability.ENGINE_RECOMMENDATIONS,
			}
		)

	@property
	def current_position(self) -> PositionRef:
		view = self._cursor.view
		return PositionRef(
			self._identity,
			view.position_id,
			view.fen,
			view.revision,
		)

	@property
	def history_state(self) -> HistoryState:
		view = self._cursor.view
		last = view.latest_history_ply if view.latest_history_ply is not None else view.ply
		live = view.ply + view.plies_behind_live
		return HistoryState(
			view.ply,
			last,
			following_live=view.following_live,
			available=view.history_available,
			live_available=True,
			complete=view.history_complete,
			live_index=live,
			reconciliation_required=view.history_reconciliation_required,
			displayed_detached=not view.following_live,
		)

	def analysis_prefetch_positions(self) -> tuple[tuple[chess.Board, str], ...]:
		"""Return adjacent validated spectator-history positions, if history is available."""
		history = self._cursor.validated_history()
		if history is None:
			return ()
		view = self._cursor.view
		current = view.ply
		positions = []
		for ply in (current + 1, current - 1):
			if not 0 <= ply < len(history.fens):
				continue
			board = chess.Board(history.fens[0])
			for uci in history.moves[:ply]:
				board.push_uci(uci)
			positions.append((board, f"{self._identity.source_id}:prefetch:{ply}"))
		return tuple(positions)

	def subscribe_position_changes(self, listener: PositionListener) -> Unsubscribe:
		return self._listeners.subscribe(listener)

	def previous_position(self) -> bool:
		return self._cursor.previous_move()

	def next_position(self) -> bool:
		return self._cursor.next_move()

	def first_position(self) -> bool:
		return self._cursor.first_position()

	def latest_position(self) -> bool:
		return self._cursor.latest_position()

	def return_to_live(self) -> bool:
		return self._cursor.return_to_live()

	def close(self) -> None:
		with self._lock:
			if self._closed:
				return
			self._closed = True
		self._unsubscribe_position()
		self._unsubscribe_source()
		self._listeners.clear()

	def _on_cursor_position_changed(self) -> None:
		self._publish_position()

	def _on_source_changed(self) -> None:
		self._publish_position()

	def _publish_position(self) -> None:
		with self._lock:
			if self._closed:
				return
			position = self.current_position
			if position.same_analysis_target(self._last_published):
				self._last_published = position
				return
			self._last_published = position
		self._listeners.publish(position)


class OfficialBroadcastPositionSource(SpectatorPositionSource):
	"""Read-only broadcast game source using the spectator cursor implementation."""

	def __init__(self, cursor: SpectatorCursor, *, source_id: str | None = None):
		super().__init__(cursor, source_id=source_id)
		self._identity = SourceIdentity(source_id or f"lichess:broadcast:{cursor.game_id}")
		self._last_published = self.current_position
