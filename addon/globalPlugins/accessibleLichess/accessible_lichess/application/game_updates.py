from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .workspace import PositionRef


class GameUpdateKind(str, Enum):
	INITIAL_SYNC = "initial_sync"
	NEW_CONFIRMED_MOVE = "new_confirmed_move"
	MULTIPLE_CONFIRMED_MOVES = "multiple_confirmed_moves"
	METADATA_ONLY = "metadata_only"
	METADATA_CHANGED = "metadata_changed"
	CLOCK_ONLY = "clock_only"
	CLOCK_CHANGED = "clock_changed"
	HISTORY_AVAILABILITY_CHANGED = "history_availability_changed"
	AUTHORITATIVE_HISTORY_CORRECTION = "authoritative_history_correction"
	RECONNECTED = "reconnected"
	CONNECTION_LOST = "connection_lost"
	GAME_RESULT_CHANGED = "game_result_changed"
	SOURCE_REPLACED = "source_replaced"
	DUPLICATE = "duplicate"
	STALE = "stale"


@dataclass(frozen=True)
class GameUpdateState:
	"""Validated immutable source state used for transport-independent update classification."""

	position: PositionRef
	revision: int
	moves: tuple[str, ...]
	history_available: bool = True
	clocks: tuple[int | None, int | None] = (None, None)
	metadata: tuple[str, ...] = ()
	result: str | None = None
	connected: bool = True

	def __post_init__(self) -> None:
		if self.revision < 0:
			raise ValueError("Game update revisions must be nonnegative")
		if len(self.clocks) != 2 or any(value is not None and value < 0 for value in self.clocks):
			raise ValueError("Clock values must be two nonnegative values or None")
		object.__setattr__(self, "moves", tuple(self.moves))
		object.__setattr__(self, "metadata", tuple(self.metadata))
		object.__setattr__(self, "clocks", tuple(self.clocks))


@dataclass(frozen=True)
class GameUpdate:
	"""Semantic changes between accepted source snapshots; categories can coexist."""

	kinds: frozenset[GameUpdateKind]
	previous_position: PositionRef | None
	current_position: PositionRef
	previous_revision: int | None
	current_revision: int
	confirmed_moves: tuple[str, ...] = ()

	def __post_init__(self) -> None:
		object.__setattr__(self, "kinds", frozenset(GameUpdateKind(kind) for kind in self.kinds))
		object.__setattr__(self, "confirmed_moves", tuple(self.confirmed_moves))


def classify_game_update(
	previous: GameUpdateState | None,
	current: GameUpdateState,
	*,
	reconnected: bool = False,
) -> GameUpdate:
	"""Classify a newer accepted snapshot without treating revision as position identity."""
	if previous is None:
		return GameUpdate(
			frozenset({GameUpdateKind.INITIAL_SYNC}),
			None,
			current.position,
			None,
			current.revision,
		)

	if current.position.source_id != previous.position.source_id:
		return GameUpdate(
			frozenset({GameUpdateKind.SOURCE_REPLACED}),
			previous.position,
			current.position,
			previous.revision,
			current.revision,
		)

	if current.revision < previous.revision:
		return GameUpdate(
			frozenset({GameUpdateKind.STALE}),
			previous.position,
			current.position,
			previous.revision,
			current.revision,
		)

	if current.revision == previous.revision:
		if current == previous:
			kind = GameUpdateKind.DUPLICATE
		else:
			kind = GameUpdateKind.STALE
		return GameUpdate(
			frozenset({kind}),
			previous.position,
			current.position,
			previous.revision,
			current.revision,
		)

	kinds: set[GameUpdateKind] = set()
	confirmed_moves: tuple[str, ...] = ()
	if current.moves != previous.moves:
		if len(current.moves) > len(previous.moves) and current.moves[: len(previous.moves)] == previous.moves:
			confirmed_moves = current.moves[len(previous.moves) :]
			kinds.add(
				GameUpdateKind.NEW_CONFIRMED_MOVE
				if len(confirmed_moves) == 1
				else GameUpdateKind.MULTIPLE_CONFIRMED_MOVES
			)
		else:
			kinds.add(GameUpdateKind.AUTHORITATIVE_HISTORY_CORRECTION)
	elif not current.position.same_analysis_target(previous.position):
		kinds.add(GameUpdateKind.AUTHORITATIVE_HISTORY_CORRECTION)

	if current.history_available != previous.history_available:
		kinds.add(GameUpdateKind.HISTORY_AVAILABILITY_CHANGED)
	clock_changed = current.clocks != previous.clocks
	metadata_changed = current.metadata != previous.metadata
	if clock_changed:
		kinds.add(GameUpdateKind.CLOCK_CHANGED)
	if metadata_changed:
		kinds.add(GameUpdateKind.METADATA_CHANGED)
	if current.result != previous.result:
		kinds.add(GameUpdateKind.GAME_RESULT_CHANGED)
	if previous.connected and not current.connected:
		kinds.add(GameUpdateKind.CONNECTION_LOST)
	if reconnected or (not previous.connected and current.connected):
		kinds.add(GameUpdateKind.RECONNECTED)
	if clock_changed and kinds == {GameUpdateKind.CLOCK_CHANGED}:
		kinds.add(GameUpdateKind.CLOCK_ONLY)
	if metadata_changed and kinds == {GameUpdateKind.METADATA_CHANGED}:
		kinds.add(GameUpdateKind.METADATA_ONLY)

	if not kinds:
		kinds.add(GameUpdateKind.DUPLICATE)
	return GameUpdate(
		frozenset(kinds),
		previous.position,
		current.position,
		previous.revision,
		current.revision,
		confirmed_moves,
	)
