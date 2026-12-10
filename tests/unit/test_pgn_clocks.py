from __future__ import annotations

from io import StringIO

import chess.pgn
from globalPlugins.accessibleLichess.accessible_lichess.application.pgn_clocks import read_pgn_clocks
from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import parse_broadcast_pgn
from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import parse_spectator_history


def test_pgn_clock_reader_preserves_color_precision_and_annotation_position() -> None:
	game = chess.pgn.read_game(StringIO(
		'[FEN "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR b KQkq - 0 40"]\n\n'
		'40... Nf6 {[%clk 0:30:03.127] [%emt 0:00:02.125]} '
		'41. Nf3 {[%emt 0:00:03.2]} Ng8 {[%clk 0:30:03.127]} *\n'
	))
	assert game is not None and not game.errors

	milliseconds = read_pgn_clocks(game)
	centiseconds = read_pgn_clocks(game, precision_ms=10)

	assert [(e.ply, e.white_ms, e.black_ms, e.move_elapsed_ms) for e in milliseconds.entries] == [
		(0, None, None, None), (1, None, 1_803_127, 2125),
		(2, None, 1_803_127, 3200), (3, None, 1_803_127, None),
	]
	assert centiseconds.entries[1].black_ms == 1_803_130
	assert centiseconds.entries[1].move_elapsed_ms == 2125
	assert centiseconds.annotation_plies == milliseconds.annotation_plies == (None, 82)


def test_broadcast_and_spectator_imports_keep_their_clock_precision() -> None:
	pgn = (
		'[Event "Round"]\n[GameURL "https://lichess.org/broadcast/event/round001/game0001"]\n'
		'[TimeControl "300+2"]\n\n1. e4 {[%clk 0:04:59.127] [%emt 0:00:02.125]} e5 *\n'
	)
	broadcast = parse_broadcast_pgn(pgn)
	spectator = parse_spectator_history(pgn)
	assert broadcast.fens == spectator.fens
	assert broadcast.time_control == spectator.time_control == "300+2"
	assert broadcast.white_clock_centiseconds == 29_913
	assert broadcast.clock_annotation_plies == (1, None)
	assert broadcast.clock_history[-1].white_ms == 299_130
	assert spectator.clock_history[-1].white_ms == 299_127
	assert broadcast.clock_history[1].move_elapsed_ms == spectator.clock_history[1].move_elapsed_ms == 2125
	assert broadcast.clock_history[-1].move_elapsed_ms is None
	assert spectator.clock_history[-1].move_elapsed_ms is None
