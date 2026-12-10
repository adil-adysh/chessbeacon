from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.time_control import parse_pgn_time_control
from globalPlugins.accessibleLichess.accessible_lichess.presentation.game_clock import format_time_control


@pytest.mark.parametrize(
	("tag", "label"),
	[
		("120'/40m + 30'/end, 30/move from move 41", "120 minutes for 40 moves, then 30 minutes + 30 seconds per move"),
		("40/7200:20/3600:900+30", "120 minutes for 40 moves, then 60 minutes for 20 moves, then 15 minutes + 30 seconds per move"),
		("1800+30", "30 minutes + 30 seconds per move"),
		("300+2.5d", "5 minutes with a 2.5 second delay"),
		("*180", "3-minute hourglass"),
		("-", "No time limit"),
	],
)
def test_time_controls_have_readable_labels(tag: str, label: str) -> None:
	assert format_time_control(tag) == label


@pytest.mark.parametrize("tag", [None, "", "?", "300+nan", "300+2+4", "40/7200:0/10", "300:600", "120'/40m + 30'/end, 30/move from move 40"])
def test_unknown_or_invalid_time_controls_stay_unavailable(tag: str | None) -> None:
	assert parse_pgn_time_control(tag) is None


def test_stages_are_counted_per_player() -> None:
	control = parse_pgn_time_control("40/7200:20/3600:900+30")
	assert control is not None
	assert [control.period_index(n) for n in (40, 41, 60, 61)] == [0, 1, 1, 2]
	repeated = parse_pgn_time_control("40/7200:20/3600")
	assert repeated is not None
	assert [repeated.period_index(n) for n in (40, 41, 60, 61, 81)] == [0, 1, 1, 2, 3]
