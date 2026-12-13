from __future__ import annotations

import io
import threading
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

import chess
import chess.pgn

from ..application.broadcast_models import BroadcastGame
from ..application.clock_models import ClockHistoryEntry
from ..application.pgn_clocks import read_pgn_clocks
from ..chess_core.board import BoardState, MoveRecord
from ..chess_core.pgn import PGNReview
from ..lichess.spectator_stream import SpectatorSnapshot
from ..policies.capabilities import Capability, GameContext, PolicyAction, PolicyError
from ..policies.service import PolicyRequest, PolicyService


@dataclass(frozen=True)
class SpectatorView:
	fen: str
	ply: int
	full_move_number: int
	side_to_move: str
	following_live: bool
	plies_behind_live: int
	history_available: bool
	position_id: str
	revision: int = 0
	latest_history_ply: int | None = None
	history_complete: bool = False
	history_reconciliation_required: bool = False


@dataclass(frozen=True)
class SpectatorHistory:
	fens: tuple[str, ...]
	moves: tuple[str, ...]
	time_control: str | None
	clock_history: tuple[ClockHistoryEntry, ...] = ()


class HistoryReconciliationState(StrEnum):
	REQUIRED = "required"
	FETCHING = "fetching"
	WAITING_FOR_RETRY = "waiting_for_retry"
	COMPLETED = "completed"
	TERMINAL_UNAVAILABLE = "terminally_unavailable"
	CANCELLED = "cancelled"


class HistoryReconciliation:
	"""Session-owned retry policy and generation fence for spectator history export."""

	def __init__(self, *, max_attempts: int = 6, maximum_delay_seconds: float = 300.0):
		if max_attempts < 1 or maximum_delay_seconds <= 0:
			raise ValueError("History reconciliation retry limits must be positive")
		self._lock = threading.RLock()
		self._max_attempts = max_attempts
		self._maximum_delay_seconds = maximum_delay_seconds
		self._state = HistoryReconciliationState.REQUIRED
		self._generation = 0
		self._attempts = 0
		self._retry_at = 0.0

	@property
	def state(self) -> HistoryReconciliationState:
		with self._lock:
			return self._state

	@property
	def retry_at(self) -> float:
		with self._lock:
			return self._retry_at

	def is_fetching(self, generation: int) -> bool:
		with self._lock:
			return generation == self._generation and self._state is HistoryReconciliationState.FETCHING

	def is_current(self, generation: int) -> bool:
		with self._lock:
			return generation == self._generation and self._state is not HistoryReconciliationState.CANCELLED

	def begin(self, now: float) -> int | None:
		with self._lock:
			if self._state is HistoryReconciliationState.WAITING_FOR_RETRY:
				if now < self._retry_at:
					return None
				self._state = HistoryReconciliationState.REQUIRED
			if self._state is not HistoryReconciliationState.REQUIRED:
				return None
			if self._attempts >= self._max_attempts:
				self._state = HistoryReconciliationState.TERMINAL_UNAVAILABLE
				return None
			self._attempts += 1
			self._generation += 1
			self._state = HistoryReconciliationState.FETCHING
			return self._generation

	def fail(
		self,
		generation: int,
		*,
		now: float,
		retry_after_seconds: float | None = None,
		terminal: bool = False,
	) -> bool:
		with self._lock:
			if generation != self._generation or self._state is not HistoryReconciliationState.FETCHING:
				return False
			if terminal or self._attempts >= self._max_attempts:
				self._state = HistoryReconciliationState.TERMINAL_UNAVAILABLE
				return True
			backoff = min(2 ** (self._attempts - 1), self._maximum_delay_seconds)
			rate_limit = max(0.0, retry_after_seconds or 0.0)
			delay = min(max(backoff, rate_limit), self._maximum_delay_seconds)
			self._retry_at = now + delay
			self._state = HistoryReconciliationState.WAITING_FOR_RETRY
			return True

	def complete(self, generation: int) -> bool:
		with self._lock:
			if generation != self._generation or self._state is not HistoryReconciliationState.FETCHING:
				return False
			self._state = HistoryReconciliationState.COMPLETED
			self._attempts = 0
			self._retry_at = 0.0
			return True

	def require(self) -> None:
		with self._lock:
			if self._state in {
				HistoryReconciliationState.CANCELLED,
				HistoryReconciliationState.TERMINAL_UNAVAILABLE,
			}:
				return
			if self._state is HistoryReconciliationState.COMPLETED:
				self._attempts = 0
				self._state = HistoryReconciliationState.REQUIRED
				self._retry_at = 0.0

	def resolve(self) -> None:
		with self._lock:
			if self._state is HistoryReconciliationState.CANCELLED:
				return
			self._generation += 1
			self._state = HistoryReconciliationState.COMPLETED
			self._attempts = 0
			self._retry_at = 0.0

	def cancel(self) -> None:
		with self._lock:
			self._generation += 1
			self._state = HistoryReconciliationState.CANCELLED


@dataclass(frozen=True)
class HistoryCorrection:
	"""An authoritative replacement boundary, with move plies numbered from one."""

	last_unchanged_ply: int | None
	first_changed_ply: int
	removed_moves: tuple[str, ...]
	replacement_moves: tuple[str, ...]
	initial_position_changed: bool = False

	def __post_init__(self) -> None:
		if self.first_changed_ply < 0:
			raise ValueError("The first changed ply must be nonnegative")
		if self.last_unchanged_ply is not None and self.last_unchanged_ply < 0:
			raise ValueError("The last unchanged ply must be nonnegative or absent")
		object.__setattr__(self, "removed_moves", tuple(self.removed_moves))
		object.__setattr__(self, "replacement_moves", tuple(self.replacement_moves))


def parse_spectator_history(text: str) -> SpectatorHistory:
	"""Parse an exported PGN away from the UI thread."""
	review = PGNReview.from_text(text)
	fens = []
	for ply in range(review.move_count + 1):
		review.seek(ply)
		fens.append(review.fen)
	moves = tuple(record.uci for record in review.move_history)
	game = chess.pgn.read_game(io.StringIO(text))
	clock_history = read_pgn_clocks(game).entries if game is not None else (ClockHistoryEntry(0, None, None),)
	return SpectatorHistory(
		tuple(fens), moves, review.headers.get("TimeControl"), clock_history
	)


def serialize_spectator_history(history: SpectatorHistory, template_pgn: str | None = None) -> str:
	"""Serialize validated cursor history, retaining matching headers and move comments."""
	template = chess.pgn.read_game(io.StringIO(template_pgn or ""))
	game = chess.pgn.Game()
	if template is not None:
		for key, value in template.headers.items():
			if key not in {"FEN", "SetUp"}:
				game.headers[key] = value
	if history.time_control:
		game.headers["TimeControl"] = history.time_control
	if not history.fens:
		return str(game)
	board = chess.Board(history.fens[0])
	if board.fen() != chess.Board().fen():
		game.setup(board)
	old_nodes = iter(template.mainline()) if template is not None else iter(())
	old_node = next(old_nodes, None)
	node = game
	for uci in history.moves:
		move = board.parse_uci(uci)
		node = node.add_variation(move)
		if old_node is not None and old_node.move == move:
			node.comment = old_node.comment
			node.nags.update(old_node.nags)
			old_node = next(old_nodes, None)
		else:
			old_node = None
		board.push(move)
	return game.accept(chess.pgn.StringExporter(headers=True, variations=False, comments=True))


def spectator_history_from_broadcast(game: BroadcastGame) -> SpectatorHistory:
	"""Reuse the broadcast parser's validated positions, moves, and per-ply clocks."""
	if len(game.fens) != len(game.uci_moves) + 1:
		raise ValueError("Broadcast history positions do not align with its moves")
	if game.clock_history and (
		len(game.clock_history) != len(game.fens)
		or any(entry.ply != ply for ply, entry in enumerate(game.clock_history))
	):
		raise ValueError("Broadcast clock observations do not align with history plies")
	return SpectatorHistory(
		tuple(game.fens), tuple(game.uci_moves), game.time_control, tuple(game.clock_history)
	)


class SpectatorCursor:
	"""Independent review cursor over export history and the latest live snapshot."""

	def __init__(self, game_id: str):
		if not isinstance(game_id, str) or not game_id:
			raise ValueError("game_id must not be empty")
		self.game_id = game_id
		self._lock = threading.RLock()
		self._snapshot: SpectatorSnapshot | None = None
		self._fens: list[str] = []
		self._moves: list[str] = []
		self._clock_history: tuple[ClockHistoryEntry, ...] = ()
		self._history_available = False
		self._history_reconciliation_required = False
		self.history_reconciliation = HistoryReconciliation()
		self._viewed_ply: int | None = None
		self._listeners: list[Callable[[], None]] = []
		self._source_listeners: list[Callable[[], None]] = []
		self._navigation_listeners: list[Callable[[], None]] = []
		self._correction_listeners: list[Callable[[HistoryCorrection], None]] = []

	@property
	def view(self) -> SpectatorView:
		with self._lock:
			if self._snapshot is None:
				raise RuntimeError("No spectator position is available")
			live = self._snapshot
			following_live = self._viewed_ply is None
			ply = live.turns if self._viewed_ply is None else self._viewed_ply
			fen = live.fen if following_live or not self._history_available else self._fens[ply]
			board = chess.Board(fen)
			position_id = f"{self.game_id}:{ply}:{fen}"
			return SpectatorView(
				fen=fen,
				ply=ply,
				full_move_number=board.fullmove_number,
				side_to_move="white" if board.turn else "black",
				following_live=following_live,
				plies_behind_live=max(0, live.turns - ply),
				history_available=self._history_available,
				position_id=position_id,
				revision=live.revision,
				latest_history_ply=len(self._fens) - 1 if self._history_available else None,
				history_complete=(
					self._history_available
					and len(self._fens) == live.turns + 1
					and self._fens[-1] == live.fen
				),
				history_reconciliation_required=self._history_reconciliation_required,
			)

	@property
	def position_available(self) -> bool:
		"""Whether the delayed spectator stream has published its first board position."""
		with self._lock:
			return self._snapshot is not None

	@property
	def fen(self) -> str:
		return self.view.fen

	@property
	def position_id(self) -> str:
		return self.view.position_id

	@property
	def last_move_record(self) -> MoveRecord | None:
		"""The move that produced the displayed position, from the export history."""
		with self._lock:
			if self._snapshot is None or not self._history_available:
				return None
			ply = self._snapshot.turns if self._viewed_ply is None else self._viewed_ply
			return self.move_record_at(ply)

	def move_record_at(self, ply: int) -> MoveRecord | None:
		"""Return the validated move record that produced ``ply`` in the export history."""
		with self._lock:
			if self._snapshot is None or not self._history_available:
				return None
			if ply <= 0 or ply > len(self._moves) or ply >= len(self._fens):
				return None
			try:
				return BoardState(self._fens[ply - 1]).push_uci(self._moves[ply - 1])
			except (ValueError, chess.IllegalMoveError):
				return None

	def subscribe_position_changes(self, listener: Callable[[], None]) -> Callable[[], None]:
		with self._lock:
			self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def subscribe_source_changes(self, listener: Callable[[], None]) -> Callable[[], None]:
		"""Subscribe to every newer server snapshot, including while history is pinned."""
		with self._lock:
			if listener not in self._source_listeners:
				self._source_listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._source_listeners:
					self._source_listeners.remove(listener)

		return unsubscribe

	def subscribe_navigation_changes(self, listener: Callable[[], None]) -> Callable[[], None]:
		"""Subscribe to explicit user history navigation, not incoming live updates."""
		with self._lock:
			self._navigation_listeners.append(listener)
		return lambda: self._remove_listener(self._navigation_listeners, listener)

	def subscribe_history_corrections(
		self, listener: Callable[[HistoryCorrection], None]
	) -> Callable[[], None]:
		"""Subscribe to validated authoritative history replacements."""
		with self._lock:
			self._correction_listeners.append(listener)
		return lambda: self._remove_listener(self._correction_listeners, listener)

	def _remove_listener(self, listeners: list, listener: Callable) -> None:
		with self._lock:
			if listener in listeners:
				listeners.remove(listener)

	def load_pgn(self, text: str, *, expected_fen: str) -> bool:
		try:
			history = parse_spectator_history(text)
		except ValueError:
			return False
		return self.load_history(history, expected_fen=expected_fen)

	def load_history(self, history: SpectatorHistory, *, expected_fen: str) -> bool:
		try:
			confirmed_fen = BoardState(expected_fen).fen
			confirmed_ply = max(index for index, fen in enumerate(history.fens) if fen == confirmed_fen)
		except ValueError:
			with self._lock:
				if self._snapshot is not None:
					self._history_reconciliation_required = True
			self._sync_history_reconciliation()
			return False
		with self._lock:
			before = self._current_position_id_locked()
			self._fens = list(history.fens[: confirmed_ply + 1])
			self._moves = list(history.moves[:confirmed_ply])
			self._clock_history = self._clock_entries_through(history, confirmed_ply)
			self._history_available = True
			self._history_reconciliation_required = confirmed_ply != self._snapshot.turns if self._snapshot else False
			after = self._current_position_id_locked()
		listeners = tuple(self._listeners) if before != after else ()
		self._sync_history_reconciliation()
		self._notify(listeners)
		return True

	def clock_at(self, ply: int) -> ClockHistoryEntry | None:
		with self._lock:
			if not self._history_available or not 0 <= ply < len(self._clock_history):
				return None
			return self._clock_history[ply]

	def validated_history(self) -> SpectatorHistory | None:
		"""Return a snapshot of currently validated positions and moves, if any."""
		with self._lock:
			if not self._history_available:
				return None
			return SpectatorHistory(
				tuple(self._fens), tuple(self._moves), None, self._clock_history
			)

	def install_snapshot_with_history(self, snapshot: SpectatorSnapshot, history: SpectatorHistory) -> bool:
		if snapshot.game_id != self.game_id:
			raise ValueError("Spectator snapshot belongs to a different game")
		confirmed_fen = BoardState(snapshot.fen).fen
		try:
			confirmed_ply = max(index for index, fen in enumerate(history.fens) if fen == confirmed_fen)
		except ValueError:
			with self._lock:
				if self._snapshot is not None and snapshot.revision >= self._snapshot.revision:
					self._history_reconciliation_required = True
			self._sync_history_reconciliation()
			return False
		with self._lock:
			previous = self._snapshot
			if previous is not None:
				if snapshot.revision < previous.revision:
					return False
				if snapshot.turns < previous.turns:
					return False
				if self._history_available and confirmed_ply + 1 < len(self._fens):
					return False
			before = self._current_position_id_locked()
			self._fens = list(history.fens[: confirmed_ply + 1])
			self._moves = list(history.moves[:confirmed_ply])
			self._clock_history = self._clock_entries_through(history, confirmed_ply)
			self._history_available = True
			self._history_reconciliation_required = confirmed_ply != snapshot.turns
			self._snapshot = snapshot
			after = self._current_position_id_locked()
			listeners = tuple(self._listeners) if before != after else ()
			source_listeners = tuple(self._source_listeners)
		self._sync_history_reconciliation()
		self._notify(listeners)
		self._notify(source_listeners)
		return True

	def replace_snapshot_with_history(self, snapshot: SpectatorSnapshot, history: SpectatorHistory) -> bool:
		"""Atomically replace the authoritative snapshot and history, preserving or clamping reviewed ply."""
		if snapshot.game_id != self.game_id:
			raise ValueError("Spectator snapshot belongs to a different game")
		confirmed_fen = BoardState(snapshot.fen).fen
		try:
			confirmed_ply = max(index for index, fen in enumerate(history.fens) if fen == confirmed_fen)
		except ValueError:
			return False
		new_fens = list(history.fens[: confirmed_ply + 1])
		new_moves = list(history.moves[:confirmed_ply])
		new_clock_history = self._clock_entries_through(history, confirmed_ply)
		with self._lock:
			previous = self._snapshot
			if previous is not None and snapshot.revision < previous.revision:
				return False
			before = self._current_position_id_locked()
			had_history = self._history_available
			old_moves = self._moves
			old_fens = self._fens
			initial_position_changed = bool(old_fens) and old_fens[0] != new_fens[0]
			shared_prefix = 0
			while (
				not initial_position_changed
				and shared_prefix < len(old_moves)
				and shared_prefix < len(new_moves)
				and old_moves[shared_prefix] == new_moves[shared_prefix]
				and old_fens[shared_prefix + 1] == new_fens[shared_prefix + 1]
			):
				shared_prefix += 1
			extension = (
				had_history
				and not initial_position_changed
				and len(new_moves) > len(old_moves)
				and new_moves[: len(old_moves)] == old_moves
				and new_fens[: len(old_fens)] == old_fens
			)
			correction = None
			if had_history and (
				initial_position_changed
				or ((old_moves != new_moves or old_fens != new_fens) and not extension)
			):
				correction = HistoryCorrection(
					last_unchanged_ply=None if initial_position_changed else shared_prefix,
					first_changed_ply=0 if initial_position_changed else shared_prefix + 1,
					removed_moves=tuple(old_moves[shared_prefix:]),
					replacement_moves=tuple(new_moves[shared_prefix:]),
					initial_position_changed=initial_position_changed,
				)
			if self._viewed_ply is not None:
				if self._viewed_ply > shared_prefix:
					if (
						self._viewed_ply < len(self._fens)
						and self._viewed_ply < len(new_fens)
						and self._fens[self._viewed_ply] == new_fens[self._viewed_ply]
					):
						pass
					else:
						self._viewed_ply = shared_prefix
				if self._viewed_ply >= len(new_fens):
					self._viewed_ply = len(new_fens) - 1
			self._fens = new_fens
			self._moves = new_moves
			self._clock_history = new_clock_history
			self._history_available = True
			self._history_reconciliation_required = confirmed_ply != snapshot.turns
			self._snapshot = snapshot
			after = self._current_position_id_locked()
			listeners = tuple(self._listeners) if before != after else ()
			source_listeners = tuple(self._source_listeners)
			correction_listeners = tuple(self._correction_listeners) if correction is not None else ()
		self._sync_history_reconciliation()
		self._notify(listeners)
		self._notify(source_listeners)
		if correction is not None:
			for listener in correction_listeners:
				listener(correction)
		return True

	@staticmethod
	def _clock_entries_through(history: SpectatorHistory, ply: int) -> tuple[ClockHistoryEntry, ...]:
		by_ply = {entry.ply: entry for entry in history.clock_history if entry.ply <= ply}
		return tuple(by_ply.get(index, ClockHistoryEntry(index, None, None)) for index in range(ply + 1))

	def update_live(self, snapshot: SpectatorSnapshot) -> bool:
		return bool(self.update_live_batch((snapshot,)))

	def update_live_batch(self, snapshots: tuple[SpectatorSnapshot, ...]) -> tuple[SpectatorSnapshot, ...]:
		"""Apply an ordered UI batch atomically and notify each subscriber at most once."""
		if not snapshots:
			return ()
		for snapshot in snapshots:
			if snapshot.game_id != self.game_id:
				raise ValueError("Spectator snapshot belongs to a different game")
			BoardState(snapshot.fen)
		with self._lock:
			before = self._current_position_id_locked()
			accepted: list[SpectatorSnapshot] = []
			for snapshot in snapshots:
				previous = self._snapshot
				if previous is not None and (
					snapshot.revision <= previous.revision or snapshot.turns < previous.turns
				):
					continue
				if previous is not None and self._history_available:
					if (
						snapshot.turns == previous.turns
						and BoardState(snapshot.fen).fen == BoardState(previous.fen).fen
					):
						pass
					elif not self._extend_history_locked(previous, snapshot):
						self._history_reconciliation_required = True
					else:
						self._history_reconciliation_required = False
				self._snapshot = snapshot
				if self._history_available:
					self._history_reconciliation_required = not (
						self._snapshot.turns == len(self._fens) - 1
						and BoardState(self._fens[-1]).fen == BoardState(self._snapshot.fen).fen
					)
				else:
					self._history_reconciliation_required = True
				accepted.append(snapshot)
			after = self._current_position_id_locked()
			listeners = tuple(self._listeners) if accepted and before != after else ()
			source_listeners = tuple(self._source_listeners) if accepted else ()
		self._sync_history_reconciliation()
		self._notify(listeners)
		self._notify(source_listeners)
		return tuple(accepted)

	def _sync_history_reconciliation(self) -> None:
		with self._lock:
			required = self._history_reconciliation_required
		if required:
			self.history_reconciliation.require()
		else:
			self.history_reconciliation.resolve()

	def previous_move(self) -> bool:
		with self._lock:
			if not self._history_available:
				return False
			if self._viewed_ply is None and self._snapshot is not None:
				if not self._fens or self._fens[-1] != self._snapshot.fen:
					return False
				current = self._snapshot.turns
			else:
				current = self._viewed_ply
			if current is None or current <= 0:
				return False
			before = self._current_position_id_locked()
			self._viewed_ply = current - 1
			listeners = tuple(self._listeners) if before != self._current_position_id_locked() else ()
			navigation_listeners = tuple(self._navigation_listeners)
		self._notify(listeners)
		self._notify(navigation_listeners)
		return True

	def next_move(self) -> bool:
		with self._lock:
			if not self._history_available:
				return False
			if self._viewed_ply is None and self._snapshot is not None:
				if not self._fens or self._fens[-1] != self._snapshot.fen:
					return False
				current = self._snapshot.turns
			else:
				current = self._viewed_ply
			if current is None or current >= len(self._fens) - 1:
				return False
			before = self._current_position_id_locked()
			# Stepping through history keeps the viewer pinned, even on the newest
			# move: the pinned view is what shows confirmed historical clocks, and
			# resuming live is an explicit Home/Return to Live action.
			self._viewed_ply = current + 1
			listeners = tuple(self._listeners) if before != self._current_position_id_locked() else ()
			navigation_listeners = tuple(self._navigation_listeners)
		self._notify(listeners)
		self._notify(navigation_listeners)
		return True

	def first_position(self) -> bool:
		with self._lock:
			if not self._history_available:
				return False
			before = self._current_position_id_locked()
			self._viewed_ply = 0
			listeners = tuple(self._listeners) if before != self._current_position_id_locked() else ()
			navigation_listeners = tuple(self._navigation_listeners)
		self._notify(listeners)
		self._notify(navigation_listeners)
		return True

	def latest_position(self) -> bool:
		with self._lock:
			if not self._history_available or self._snapshot is None:
				return False
			ply = min(self._snapshot.turns, len(self._fens) - 1)
			before = self._current_position_id_locked()
			# End means the latest position confirmed by PGN history, which stays
			# pinned so its clocks are the confirmed historical readings; Home is
			# the explicit way back to the following, live-clock view.
			self._viewed_ply = ply
			listeners = tuple(self._listeners) if before != self._current_position_id_locked() else ()
			navigation_listeners = tuple(self._navigation_listeners)
		self._notify(listeners)
		self._notify(navigation_listeners)
		return True

	def return_to_live(self) -> bool:
		with self._lock:
			if self._snapshot is None:
				return False
			before = self._current_position_id_locked()
			self._viewed_ply = None
			listeners = tuple(self._listeners) if before != self._current_position_id_locked() else ()
			navigation_listeners = tuple(self._navigation_listeners)
		self._notify(listeners)
		self._notify(navigation_listeners)
		return True

	def _extend_history_locked(self, previous: SpectatorSnapshot, current: SpectatorSnapshot) -> bool:
		if not current.last_move or not self._fens or self._fens[-1] != previous.fen:
			return False
		board = chess.Board(previous.fen)
		try:
			board.push_uci(current.last_move)
		except (ValueError, chess.IllegalMoveError):
			return False
		if board.fen() != BoardState(current.fen).fen:
			return False
		self._moves.append(current.last_move)
		self._fens.append(board.fen())
		self._clock_history = (
			*self._clock_history,
			ClockHistoryEntry(len(self._fens) - 1, None, None),
		)
		return True

	def _current_fen_locked(self) -> str | None:
		if self._snapshot is None:
			return None
		if self._viewed_ply is not None and self._history_available:
			return self._fens[self._viewed_ply]
		return self._snapshot.fen

	def _current_position_id_locked(self) -> str | None:
		if self._snapshot is None:
			return None
		ply = self._snapshot.turns if self._viewed_ply is None else self._viewed_ply
		fen = self._current_fen_locked()
		return f"{self.game_id}:{ply}:{fen}"

	@staticmethod
	def _notify(listeners: tuple[Callable[[], None], ...]) -> None:
		for listener in listeners:
			listener()


class SpectatorAnalysisPositionSource:
	"""Authorize spectator analysis by the actual watched source."""

	capabilities = frozenset(
		{
			Capability.BOARD_INSPECTION,
			Capability.SOURCE_HISTORY_NAVIGATION,
			Capability.HYPOTHETICAL_BRANCH_EDITING,
			Capability.ENGINE_RECOMMENDATIONS,
		}
	)

	def __init__(self, cursor: SpectatorCursor, account_guard):
		self._cursor = cursor
		self._account_guard = account_guard
		self._policy_service: PolicyService = getattr(account_guard, "policy_service", account_guard)
		self._lock = threading.RLock()
		self._analysis_fen: str | None = None
		self._analysis_position_id: str | None = None
		self._analysis_anchor_ply: int | None = None
		self._listeners: list[Callable[[], None]] = []
		self._unsubscribe_cursor = cursor.subscribe_position_changes(self._on_cursor_changed)
		self._unsubscribe_navigation = cursor.subscribe_navigation_changes(self._on_navigation)
		self._unsubscribe_correction = cursor.subscribe_history_corrections(self._on_history_correction)

	@property
	def context(self) -> GameContext:
		if self._cursor.game_id in self._policy_service.active_competitive_game_ids:
			return GameContext.ACTIVE_COMPETITIVE_GAME
		return GameContext.LIVE_SPECTATOR

	@property
	def fen(self) -> str:
		with self._lock:
			return self._position_locked()[0]

	@property
	def source_identity(self) -> str:
		return f"lichess:game:{self._cursor.game_id}"

	@property
	def position_id(self) -> str:
		with self._lock:
			return self._position_locked()[1]

	@property
	def workspace_revision(self) -> int | None:
		with self._lock:
			if self._analysis_fen is not None:
				return None
		return self._cursor.view.revision

	def _position_locked(self) -> tuple[str, str]:
		if self._analysis_fen is not None and self._analysis_position_id is not None:
			return self._analysis_fen, self._analysis_position_id
		view = self._cursor.view
		return view.fen, view.position_id

	def subscribe_position_changes(self, listener: Callable[[], None]) -> Callable[[], None]:
		with self._lock:
			self._listeners.append(listener)

		def unsubscribe() -> None:
			with self._lock:
				if listener in self._listeners:
					self._listeners.remove(listener)

		return unsubscribe

	def set_analysis_position(self, fen: str | None, position_id: str | None) -> None:
		if (fen is None) != (position_id is None):
			raise ValueError("analysis FEN and position ID must be set or cleared together")
		if fen is not None:
			BoardState(fen)
		with self._lock:
			if self._analysis_fen == fen and self._analysis_position_id == position_id:
				return
			self._analysis_fen = fen
			self._analysis_position_id = position_id
			self._analysis_anchor_ply = self._cursor.view.ply if fen is not None else None
			listeners = tuple(self._listeners)
		self._notify(listeners)

	def close(self) -> None:
		self._unsubscribe_cursor()
		self._unsubscribe_navigation()
		self._unsubscribe_correction()

	def _on_cursor_changed(self) -> None:
		with self._lock:
			if self._analysis_fen is not None:
				return
			listeners = tuple(self._listeners)
		self._notify(listeners)

	def _on_navigation(self) -> None:
		with self._lock:
			if self._analysis_fen is None:
				return
			self._analysis_fen = None
			self._analysis_position_id = None
			self._analysis_anchor_ply = None
			listeners = tuple(self._listeners)
		self._notify(listeners)

	def _on_history_correction(self, correction: HistoryCorrection) -> None:
		with self._lock:
			if self._analysis_fen is None or self._analysis_anchor_ply is None:
				return
			if self._analysis_anchor_ply < correction.first_changed_ply:
				return
			self._analysis_fen = None
			self._analysis_position_id = None
			self._analysis_anchor_ply = None
			listeners = tuple(self._listeners)
		self._notify(listeners)

	@staticmethod
	def _notify(listeners: tuple[Callable[[], None], ...]) -> None:
		for listener in listeners:
			listener()

	def require_capability(self, capability: Capability) -> None:
		self._policy_service.require(
			PolicyRequest(
				action=PolicyAction.CAPABILITY_ACCESS,
				context=self.context,
				source_capabilities=self.capabilities,
				capability=capability,
			)
		)

	@property
	def policy_service(self) -> PolicyService:
		return self._policy_service

	def engine_position_snapshot(self) -> tuple[str, str]:
		self.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		with self._lock:
			return self._position_locked()

	def analysis_prefetch_positions(self) -> tuple[tuple[chess.Board, str], ...]:
		"""Return adjacent positions from confirmed spectator history when available."""
		with self._lock:
			if self._analysis_fen is not None:
				return ()
		history = self._cursor.validated_history()
		if history is None:
			return ()
		view = self._cursor.view
		positions = []
		for ply in (view.ply + 1, view.ply - 1):
			if not 0 <= ply < len(history.fens):
				continue
			board = chess.Board(history.fens[0])
			for uci in history.moves[:ply]:
				board.push_uci(uci)
			positions.append((board, f"{self.source_identity}:prefetch:{ply}"))
		return tuple(positions)

	def engine_position_is_current(self, position_id: str) -> bool:
		try:
			self.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		except PolicyError:
			return False
		return position_id == self.position_id
