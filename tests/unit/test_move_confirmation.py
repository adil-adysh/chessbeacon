import chess
from globalPlugins.accessibleLichess.accessible_lichess.presentation.move_confirmation import (
	confirmed_move_record,
	describe_confirmation,
)

START = chess.STARTING_FEN
# The same knight move appears twice; only the recorded index identifies the submission.
DUPLICATE_HISTORY = ("g1f3", "g8f6", "f3g1", "f6g8", "e2e4", "e7e5", "g1f3")


def test_confirmation_uses_the_submission_index_not_the_first_matching_move() -> None:
	second = confirmed_move_record(
		initial_fen=START,
		moves=DUPLICATE_HISTORY,
		base_moves=DUPLICATE_HISTORY[:6],
		pending_uci="g1f3",
	)
	first = confirmed_move_record(
		initial_fen=START,
		moves=DUPLICATE_HISTORY,
		base_moves=(),
		pending_uci="g1f3",
	)
	assert second is not None and first is not None
	assert second.move_number == 4
	assert first.move_number == 1
	assert second.to_square == first.to_square == "f3"


def test_confirmation_announces_number_color_and_move() -> None:
	record = confirmed_move_record(
		initial_fen=START,
		moves=("e2e4",),
		base_moves=(),
		pending_uci="e2e4",
	)
	assert record is not None
	assert describe_confirmation(record) == "Move 1, White pawn from e2 to e4: confirmed."


def test_confirmation_rejects_a_history_that_no_longer_matches_the_submission() -> None:
	assert confirmed_move_record(
		initial_fen=START,
		moves=("e2e4", "e7e5"),
		base_moves=("e2e4",),
		pending_uci="d2d4",
	) is None
	assert confirmed_move_record(
		initial_fen=START,
		moves=("e2e4",),
		base_moves=(),
		pending_uci="d2d4",
	) is None
	assert confirmed_move_record(
		initial_fen=START,
		moves=("e2e4", "e7e5"),
		base_moves=("d2d4",),
		pending_uci="e7e5",
	) is None


def test_confirmation_rejects_an_index_outside_the_history() -> None:
	assert confirmed_move_record(
		initial_fen=START,
		moves=("e2e4",),
		base_moves=("e2e4",),
		pending_uci="e2e4",
	) is None
