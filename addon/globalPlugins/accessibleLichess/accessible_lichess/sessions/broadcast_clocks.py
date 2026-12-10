"""Clock state and source-specific rules for official broadcast games."""

from __future__ import annotations

from collections.abc import Callable

import chess

from ..application.broadcast_models import BroadcastGame, BroadcastGameSummary
from ..application.clock_models import ClockFreshness, ClockMeasurement, ClockReading, ClockSource
from ..application.synchronized_clock import SynchronizedClock
from ..chess_core.time_control import TimeControl, parse_pgn_time_control

_MILLISECONDS_PER_CENTISECOND = 10


def _side_to_move(fen: str) -> str | None:
	turn = fen.split()[1:2]
	if turn == ["w"]:
		return "white"
	if turn == ["b"]:
		return "black"
	return None


def _awaiting_period_clock(game: BroadcastGame, control: TimeControl) -> bool:
	"""Detect a retained annotation from before either player's next period."""
	if game.clock_annotation_plies is None or not any(stage.moves for stage in control.stages):
		return False
	try:
		ply = chess.Board(game.fen).ply()
	except ValueError:
		return False
	next_moves = ((ply + 1) // 2 + 1, ply // 2 + 1)
	return any(
		observed is not None and control.period_index((observed + 1) // 2 + 1) < control.period_index(next_move)
		for observed, next_move in zip(game.clock_annotation_plies, next_moves, strict=True)
	)


class BroadcastRoundClocks:
	"""One clock per confirmed game, serialized by the owning round session."""

	def __init__(self, clock: Callable[[], float]) -> None:
		self._clock = clock
		self._clocks: dict[str, SynchronizedClock] = {}

	def reading(self, game_id: str) -> ClockReading | None:
		clock = self._clocks.get(game_id)
		return clock.reading() if clock is not None else None

	def clear(self) -> None:
		self._clocks.clear()

	def reconcile_correction(self, game: BroadcastGame) -> None:
		"""Re-anchor the broadcast estimate to a corrected authoritative history."""
		game_id = game.game_id
		revision = game.revision
		clock = self._clocks.get(game_id)
		white_cs, black_cs = game.white_clock_centiseconds, game.black_clock_centiseconds
		if game.result not in (None, "*"):
			if clock is None:
				self.install_completed(game)
			else:
				clock.finish()
			return
		if white_cs is None or black_cs is None:
			if clock is not None:
				clock.mark_stale()
			return
		if clock is None:
			clock = self._clocks[game_id] = SynchronizedClock(monotonic=self._clock)
		active_color = _side_to_move(game.fen)
		if active_color is None:
			clock.mark_stale()
			return
		control = parse_pgn_time_control(game.time_control)
		if control is not None and (
			not control.supports_countdown_estimate or _awaiting_period_clock(game, control)
		):
			active_color = None
		clock.synchronize(
			ClockMeasurement(
				game_id=game_id,
				white_ms=white_cs * _MILLISECONDS_PER_CENTISECOND,
				black_ms=black_cs * _MILLISECONDS_PER_CENTISECOND,
				active_color=active_color,
				revision=revision,
				measurement_id=f"{game_id}:correction:{revision}:{len(game.uci_moves)}",
				received_at=self._clock(),
				running=True if active_color else None,
				source=ClockSource.OFFICIAL_BROADCAST,
				freshness=ClockFreshness.ESTIMATED if active_color else ClockFreshness.RETAINED,
				history_ply=len(game.uci_moves),
				precision_ms=_MILLISECONDS_PER_CENTISECOND,
			)
		)

	def install_completed(self, game: object) -> None:
		game_id = getattr(game, "game_id", None)
		if not isinstance(game_id, str) or not game_id:
			return
		white_cs = getattr(game, "white_clock_centiseconds", None)
		black_cs = getattr(game, "black_clock_centiseconds", None)
		white_ms = white_cs * _MILLISECONDS_PER_CENTISECOND if isinstance(white_cs, int) and white_cs >= 0 else None
		black_ms = black_cs * _MILLISECONDS_PER_CENTISECOND if isinstance(black_cs, int) and black_cs >= 0 else None
		history = tuple(getattr(game, "clock_history", ()))
		if white_ms is None and black_ms is None and history:
			last = history[-1]
			white_ms = getattr(last, "white_ms", None)
			black_ms = getattr(last, "black_ms", None)
		if white_ms is None and black_ms is None:
			return
		moves = tuple(getattr(game, "uci_moves", ()))
		clock = self._clocks[game_id] = SynchronizedClock(monotonic=self._clock)
		clock.synchronize(
			ClockMeasurement(
				game_id=game_id,
				white_ms=white_ms,
				black_ms=black_ms,
				active_color=None,
				revision=getattr(game, "revision", 0),
				measurement_id=f"{game_id}:completed:{len(moves)}:{white_ms}:{black_ms}",
				received_at=self._clock(),
				running=False,
				source=ClockSource.OFFICIAL_BROADCAST,
				freshness=ClockFreshness.RETAINED,
				history_ply=len(moves),
				precision_ms=_MILLISECONDS_PER_CENTISECOND,
			)
		)
		clock.finish()

	def apply_pgn(self, game: object, previous: object | None, *, received_at: object = None) -> None:
		game_id = getattr(game, "game_id", None)
		if not isinstance(game_id, str):
			return
		clock = self._clocks.get(game_id)
		completed = getattr(game, "result", None) not in (None, "*")
		white_centiseconds = getattr(game, "white_clock_centiseconds", None)
		black_centiseconds = getattr(game, "black_clock_centiseconds", None)
		moves = tuple(getattr(game, "uci_moves", ()))
		previous_moves = tuple(getattr(previous, "uci_moves", ())) if previous is not None else ()
		new_move = (
			previous is not None
			and len(moves) > len(previous_moves)
			and moves[: len(previous_moves)] == previous_moves
		)
		if white_centiseconds is None and black_centiseconds is None:
			if completed and clock is not None:
				clock.finish()
			elif clock is not None and new_move:
				clock.mark_stale()
			return
		if clock is None:
			clock = self._clocks[game_id] = SynchronizedClock(monotonic=self._clock)
		prior = clock.measurement
		white_ms = white_centiseconds * _MILLISECONDS_PER_CENTISECOND if white_centiseconds is not None else (
			prior.white_ms if prior is not None else None
		)
		black_ms = black_centiseconds * _MILLISECONDS_PER_CENTISECOND if black_centiseconds is not None else (
			prior.black_ms if prior is not None else None
		)
		same_position = (
			isinstance(previous, BroadcastGame) and moves == previous_moves
			and getattr(game, "fen", None) == previous.fen
		)
		if prior is not None and prior.running is True and not completed and same_position:
			# PGN values are post-move. Replaying unchanged annotations must preserve
			# a newer round-detail observation, including its elapsed thinking time.
			if white_centiseconds == previous.white_clock_centiseconds:
				white_ms = prior.white_ms
			if black_centiseconds == previous.black_clock_centiseconds:
				black_ms = prior.black_ms
		# PGN clocks are post-move values. Start from receipt time when the running
		# side changes or receives a new value. Paused-side updates keep its anchor.
		active_color = None if completed else _side_to_move(getattr(game, "fen", ""))
		if active_color and isinstance(game, BroadcastGame):
			control = parse_pgn_time_control(game.time_control)
			if control is not None:
				if not control.supports_countdown_estimate:
					active_color = None
				elif _awaiting_period_clock(game, control):
					# A clock sample for this exact position already resolves the missing PGN data.
					if (
						same_position and prior is not None and prior.running is True
						and prior.measurement_id.startswith(f"{game_id}:details:")
					):
						return
					active_color = None
		running = False if completed else (True if active_color is not None else None)
		if not isinstance(received_at, (int, float)) or isinstance(received_at, bool):
			received_at = self._clock()
		if prior is not None and active_color is not None and prior.active_color == active_color:
			prior_active_ms = prior.white_ms if active_color == "white" else prior.black_ms
			new_active_ms = white_ms if active_color == "white" else black_ms
			if prior_active_ms == new_active_ms and prior.received_at is not None:
				received_at = prior.received_at
		measurement_id = f"{game_id}:{len(moves)}:{white_ms}:{black_ms}:{active_color}"
		clock.synchronize(
			ClockMeasurement(
				game_id=game_id,
				white_ms=white_ms,
				black_ms=black_ms,
				active_color=active_color,
				revision=getattr(game, "revision", 0),
				measurement_id=measurement_id,
				received_at=float(received_at),
				running=running,
				source=ClockSource.OFFICIAL_BROADCAST,
				freshness=(
					ClockFreshness.RETAINED if active_color is None else ClockFreshness.ESTIMATED
				),
				history_ply=len(moves),
				precision_ms=_MILLISECONDS_PER_CENTISECOND,
			)
		)
		if completed:
			clock.finish()

	def mark_connection_lost(self, *, reconnecting: bool = False) -> None:
		for clock in self._clocks.values():
			if reconnecting:
				clock.mark_reconnecting()
			else:
				clock.mark_disconnected()

	def close(self) -> None:
		for clock in self._clocks.values():
			clock.close()

	def apply_details(
		self, game: BroadcastGame, summary: BroadcastGameSummary, *, revision: int, received_at: float
	) -> bool:
		"""Re-anchor from a round-detail sample of the exact confirmed position."""
		if game.game_id != summary.game_id or game.result not in (None, "*"):
			return False
		if summary.fen is None:
			return False
		# The same UCI move can occur more than once, including in a repeated position.
		if summary.last_move != (game.uci_moves[-1] if game.uci_moves else None):
			return False
		try:
			if chess.Board(summary.fen).fen() != game.fen:
				return False
		except ValueError:
			return False
		white_ms = (
			summary.white_clock_centiseconds * _MILLISECONDS_PER_CENTISECOND
			if summary.white_clock_centiseconds is not None
			else None
		)
		black_ms = (
			summary.black_clock_centiseconds * _MILLISECONDS_PER_CENTISECOND
			if summary.black_clock_centiseconds is not None
			else None
		)
		active_color = _side_to_move(game.fen)
		if active_color is None:
			return False
		control = parse_pgn_time_control(game.time_control)
		think = summary.think_time_seconds
		if control is not None and not control.supports_countdown_estimate:
			active_color = None
			if white_ms is None and black_ms is None:
				return False
		else:
			active_ms = white_ms if active_color == "white" else black_ms
			if active_ms is None or think is None:
				return False
			remaining = max(0, active_ms - think * 1000)
			if active_color == "white":
				white_ms = remaining
			else:
				black_ms = remaining
		clock = self._clocks.get(summary.game_id)
		if clock is None:
			clock = self._clocks[summary.game_id] = SynchronizedClock(monotonic=self._clock)
		measurement_id = (
			f"{summary.game_id}:details:"
			f"{len(game.uci_moves)}:{summary.last_move}:"
			f"{summary.white_clock_centiseconds}:{summary.black_clock_centiseconds}:{think}:{active_color}"
		)
		return clock.synchronize(
			ClockMeasurement(
				game_id=summary.game_id,
				white_ms=white_ms,
				black_ms=black_ms,
				active_color=active_color,
				revision=revision,
				measurement_id=measurement_id,
				received_at=received_at,
				running=True if active_color else None,
				source=ClockSource.OFFICIAL_BROADCAST,
				freshness=ClockFreshness.ESTIMATED if active_color else ClockFreshness.RETAINED,
				history_ply=len(game.uci_moves),
				precision_ms=_MILLISECONDS_PER_CENTISECOND,
			)
		)
