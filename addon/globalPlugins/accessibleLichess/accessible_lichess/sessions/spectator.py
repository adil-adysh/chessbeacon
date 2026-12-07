from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass

import chess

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


@dataclass(frozen=True)
class SpectatorHistory:
	fens: tuple[str, ...]
	moves: tuple[str, ...]
	time_control: str | None


def parse_spectator_history(text: str) -> SpectatorHistory:
	"""Parse an exported PGN away from the UI thread."""
	review = PGNReview.from_text(text)
	fens = []
	for ply in range(review.move_count + 1):
		review.seek(ply)
		fens.append(review.fen)
	moves = tuple(record.uci for record in review.move_history)
	return SpectatorHistory(tuple(fens), moves, review.headers.get("TimeControl"))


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
		self._history_available = False
		self._viewed_ply: int | None = None
		self._listeners: list[Callable[[], None]] = []
		self._source_listeners: list[Callable[[], None]] = []

	@property
	def view(self) -> SpectatorView:
		with self._lock:
			if self._snapshot is None:
				raise RuntimeError("No spectator position is available")
			live = self._snapshot
			following_live = self._viewed_ply is None
			ply = live.turns if following_live else self._viewed_ply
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
			return False
		with self._lock:
			before = self._current_position_id_locked()
			self._fens = list(history.fens[: confirmed_ply + 1])
			self._moves = list(history.moves[:confirmed_ply])
			self._history_available = True
			after = self._current_position_id_locked()
		listeners = tuple(self._listeners) if before != after else ()
		self._notify(listeners)
		return True

	def install_snapshot_with_history(self, snapshot: SpectatorSnapshot, history: SpectatorHistory) -> bool:
		if snapshot.game_id != self.game_id:
			raise ValueError("Spectator snapshot belongs to a different game")
		confirmed_fen = BoardState(snapshot.fen).fen
		try:
			confirmed_ply = max(index for index, fen in enumerate(history.fens) if fen == confirmed_fen)
		except ValueError:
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
			self._history_available = True
			self._snapshot = snapshot
			after = self._current_position_id_locked()
			listeners = tuple(self._listeners) if before != after else ()
			source_listeners = tuple(self._source_listeners)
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
		with self._lock:
			previous = self._snapshot
			if previous is not None and snapshot.revision < previous.revision:
				return False
			before = self._current_position_id_locked()
			if self._viewed_ply is not None:
				old_fens = self._fens
				old_moves = self._moves
				shared_prefix = 0
				while (
					shared_prefix < len(old_moves)
					and shared_prefix < len(new_moves)
					and old_moves[shared_prefix] == new_moves[shared_prefix]
					and old_fens[shared_prefix + 1] == new_fens[shared_prefix + 1]
				):
					shared_prefix += 1
				if self._viewed_ply > shared_prefix:
					if (
						self._viewed_ply < len(old_fens)
						and self._viewed_ply < len(new_fens)
						and old_fens[self._viewed_ply] == new_fens[self._viewed_ply]
					):
						pass
					else:
						self._viewed_ply = shared_prefix
				if self._viewed_ply >= len(new_fens):
					self._viewed_ply = len(new_fens) - 1
			self._fens = new_fens
			self._moves = new_moves
			self._history_available = True
			self._snapshot = snapshot
			after = self._current_position_id_locked()
			listeners = tuple(self._listeners) if before != after else ()
			source_listeners = tuple(self._source_listeners)
		self._notify(listeners)
		self._notify(source_listeners)
		return True

	def update_live(self, snapshot: SpectatorSnapshot) -> None:
		if snapshot.game_id != self.game_id:
			raise ValueError("Spectator snapshot belongs to a different game")
		BoardState(snapshot.fen)
		with self._lock:
			before = self._current_position_id_locked()
			previous = self._snapshot
			if previous is not None and self._history_available and snapshot.revision > previous.revision:
				self._extend_history_locked(previous, snapshot)
			self._snapshot = snapshot
			after = self._current_position_id_locked()
			listeners = tuple(self._listeners) if before != after else ()
			source_listeners = tuple(self._source_listeners)
		self._notify(listeners)
		self._notify(source_listeners)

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
		self._notify(listeners)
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
			self._viewed_ply = current + 1
			listeners = tuple(self._listeners) if before != self._current_position_id_locked() else ()
		self._notify(listeners)
		return True

	def first_position(self) -> bool:
		with self._lock:
			if not self._history_available:
				return False
			before = self._current_position_id_locked()
			self._viewed_ply = 0
			listeners = tuple(self._listeners) if before != self._current_position_id_locked() else ()
		self._notify(listeners)
		return True

	def latest_position(self) -> bool:
		with self._lock:
			if not self._history_available or self._snapshot is None:
				return False
			ply = min(self._snapshot.turns, len(self._fens) - 1)
			before = self._current_position_id_locked()
			self._viewed_ply = ply
			listeners = tuple(self._listeners) if before != self._current_position_id_locked() else ()
		self._notify(listeners)
		return True

	def return_to_live(self) -> bool:
		with self._lock:
			if self._snapshot is None:
				return False
			before = self._current_position_id_locked()
			self._viewed_ply = None
			listeners = tuple(self._listeners) if before != self._current_position_id_locked() else ()
		self._notify(listeners)
		return True

	def _extend_history_locked(self, previous: SpectatorSnapshot, current: SpectatorSnapshot) -> None:
		if not current.last_move or not self._fens or self._fens[-1] != previous.fen:
			return
		board = chess.Board(previous.fen)
		try:
			board.push_uci(current.last_move)
		except (ValueError, chess.IllegalMoveError):
			return
		if board.fen() != BoardState(current.fen).fen:
			return
		self._moves.append(current.last_move)
		self._fens.append(board.fen())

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
		self._listeners: list[Callable[[], None]] = []
		self._unsubscribe_cursor = cursor.subscribe_position_changes(self._on_cursor_changed)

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
			listeners = tuple(self._listeners)
		self._notify(listeners)

	def close(self) -> None:
		self._unsubscribe_cursor()

	def _on_cursor_changed(self) -> None:
		with self._lock:
			self._analysis_fen = None
			self._analysis_position_id = None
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

	def engine_position_is_current(self, position_id: str) -> bool:
		try:
			self.require_capability(Capability.ENGINE_RECOMMENDATIONS)
		except PolicyError:
			return False
		return position_id == self.position_id
