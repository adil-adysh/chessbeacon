"""Read recorded clock annotations from a validated PGN mainline."""

from __future__ import annotations

from dataclasses import dataclass

import chess.pgn

from .clock_models import ClockHistoryEntry


@dataclass(frozen=True)
class PGNClockHistory:
	entries: tuple[ClockHistoryEntry, ...]
	# Most recent annotation for White and Black, in absolute FEN ply numbering.
	annotation_plies: tuple[int | None, int | None]


def read_pgn_clocks(game: chess.pgn.Game, *, precision_ms: int = 1) -> PGNClockHistory:
	"""Carry forward recorded balances. Elapsed move time belongs only to its annotated ply."""
	if precision_ms <= 0 or 1000 % precision_ms:
		raise ValueError("PGN clock precision must divide one second into whole intervals")
	units_per_second = 1000 // precision_ms
	starting_ply = game.board().ply()
	entries = [ClockHistoryEntry(0, None, None)]
	white_ms = black_ms = None
	white_ply = black_ply = None
	for ply, node in enumerate(game.mainline(), 1):
		clock_seconds = node.clock()
		if clock_seconds is not None:
			remaining_ms = max(0, round(clock_seconds * units_per_second)) * precision_ms
			absolute_ply = starting_ply + ply
			if absolute_ply % 2:
				white_ms, white_ply = remaining_ms, absolute_ply
			else:
				black_ms, black_ply = remaining_ms, absolute_ply
		elapsed_seconds = node.emt()
		elapsed_ms = round(elapsed_seconds * 1000) if elapsed_seconds is not None else None
		entries.append(ClockHistoryEntry(ply, white_ms, black_ms, elapsed_ms))
	return PGNClockHistory(tuple(entries), (white_ply, black_ply))
