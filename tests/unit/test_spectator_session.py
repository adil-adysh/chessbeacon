from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import (
	Capability,
	PolicyError,
	PolicyReasonCode,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
	SpectatorAnalysisPositionSource,
	SpectatorCursor,
	parse_spectator_history,
	serialize_spectator_history,
)

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
AFTER_E5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
PGN = '[Event "Test"]\n[White "Alice"]\n[Black "Bob"]\n\n1. e4 e5 *\n'


def test_historical_cursor_stays_put_while_live_position_advances() -> None:
	cursor = SpectatorCursor("abcd1234")
	assert cursor.position_available is False
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	cursor.update_live(_snapshot(AFTER_E5, 2))
	assert cursor.position_available is True
	assert cursor.previous_move() is True
	assert cursor.view.fen == AFTER_E4
	cursor.update_live(_snapshot(AFTER_E5, 2, revision=7))
	assert cursor.view.fen == AFTER_E4
	assert cursor.view.following_live is False
	assert cursor.view.plies_behind_live == 1


def test_cursor_rejects_stale_live_snapshot_without_rolling_back_position_or_revision() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.update_live(_snapshot(AFTER_E5, 2, revision=5))

	cursor.update_live(_snapshot(AFTER_E4, 1, revision=4))

	assert cursor.view.fen == AFTER_E5
	assert cursor.view.ply == 2
	assert cursor.view.revision == 5


def test_first_live_snapshot_without_export_marks_history_reconciliation_required() -> None:
	cursor = SpectatorCursor("abcd1234")

	assert cursor.update_live(_snapshot(AFTER_E5, 2, revision=1)) is True

	assert cursor.view.history_available is False
	assert cursor.view.history_reconciliation_required is True


def test_history_reconciliation_retries_are_generation_fenced_and_honor_retry_after() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.sessions import spectator

	reconciliation_type = getattr(spectator, "HistoryReconciliation", None)
	assert reconciliation_type is not None, "spectator session must own a retry state machine"
	reconciliation = reconciliation_type(max_attempts=4, maximum_delay_seconds=60)
	first = reconciliation.begin(0.0)
	assert first == 1
	assert reconciliation.fail(first, now=0.0) is True
	assert reconciliation.begin(0.99) is None

	second = reconciliation.begin(1.0)
	assert second == 2
	assert reconciliation.is_current(first) is False
	assert reconciliation.is_current(second) is True
	assert reconciliation.fail(second, now=1.0, retry_after_seconds=30) is True
	assert reconciliation.begin(30.99) is None
	third = reconciliation.begin(31.0)
	assert third == 3
	assert reconciliation.fail(first, now=31.0) is False

	reconciliation.cancel()
	assert reconciliation.begin(100.0) is None


def test_live_snapshot_batch_rejects_stale_entries_and_notifies_once_for_final_position() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn(PGN, expected_fen=AFTER_E4)
	cursor.update_live(_snapshot(AFTER_E4, 1, revision=1))
	position_changes = []
	source_changes = []
	cursor.subscribe_position_changes(lambda: position_changes.append(cursor.view.position_id))
	cursor.subscribe_source_changes(lambda: source_changes.append(cursor.view.revision))

	accepted = cursor.update_live_batch((
		_snapshot(AFTER_E5, 2, revision=2),
		_snapshot(AFTER_E4, 1, revision=1),
		_snapshot(AFTER_E5, 2, revision=3),
	))

	assert [snapshot.revision for snapshot in accepted] == [2, 3]
	assert cursor.view.fen == AFTER_E5
	assert cursor.view.revision == 3
	assert len(position_changes) == 1
	assert source_changes == [3]


def test_cursor_last_move_record_tracks_the_displayed_ply() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	cursor.update_live(_snapshot(AFTER_E5, 2))

	assert cursor.last_move_record is not None
	assert cursor.last_move_record.san == "e5"

	cursor.previous_move()
	assert cursor.last_move_record is not None
	assert cursor.last_move_record.san == "e4"

	cursor.first_position()


def test_spectator_history_retains_fixed_clock_annotations_by_ply() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
		SpectatorCursor,
		parse_spectator_history,
	)

	history = parse_spectator_history(
		'[Event "Clock history"]\n[White "A"]\n[Black "B"]\n\n'
		'1. e4 {[%clk 0:09:58.50] [%emt 0:00:01.50]} '
		'e5 {[%clk 0:09:57]} *\n'
	)
	cursor = SpectatorCursor("abcd1234")
	assert cursor.load_history(history, expected_fen=AFTER_E5) is True

	white_clock = cursor.clock_at(1)
	assert white_clock is not None
	assert white_clock.white_ms == 598_500
	assert white_clock.black_ms is None
	assert white_clock.move_elapsed_ms == 1_500
	black_clock = cursor.clock_at(2)
	assert black_clock is not None
	assert black_clock.white_ms == 598_500
	assert black_clock.black_ms == 597_000
	assert cursor.last_move_record is None


def test_return_to_live_selects_newest_position_and_full_move_number() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	cursor.update_live(_snapshot(AFTER_E5, 2))
	cursor.previous_move()
	cursor.update_live(_snapshot(AFTER_E5, 2, revision=3))
	assert cursor.return_to_live() is True
	assert cursor.view.fen == AFTER_E5
	assert cursor.view.following_live is True
	assert cursor.view.full_move_number == 2
	assert cursor.view.side_to_move == "white"


def test_live_updates_notify_viewed_source_only_while_following_or_on_return_to_live() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	cursor.update_live(_snapshot(AFTER_E4, 1))
	source = SpectatorAnalysisPositionSource(cursor, ChessController())
	changed = []
	source.subscribe_position_changes(lambda: changed.append(source.engine_position_snapshot()))

	cursor.update_live(_snapshot(AFTER_E5, 2, revision=2))
	assert changed == [(AFTER_E5, source.position_id)]
	changed.clear()
	cursor.previous_move()
	changed.clear()
	pinned = source.engine_position_snapshot()
	cursor.update_live(_snapshot(AFTER_E5, 2, revision=3))
	assert cursor.view.fen == AFTER_E4
	assert source.engine_position_snapshot() == pinned
	assert changed == []

	cursor.return_to_live()
	assert cursor.view.fen == AFTER_E5
	assert changed == [(AFTER_E5, source.position_id)]
	source.close()


def test_stepping_forward_onto_the_newest_move_resumes_following_live() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorHistory

	after_nf3 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"
	cursor = SpectatorCursor("abcd1234")
	history = SpectatorHistory((START, AFTER_E4, AFTER_E5), ("e2e4", "e7e5"), None)
	assert cursor.install_snapshot_with_history(_snapshot(AFTER_E5, 2, revision=1), history) is True

	assert cursor.previous_move() is True
	assert cursor.view.following_live is False

	# Walking forward again to the newest move must not leave the viewer pinned
	# there: moves played from now on have to update the board.
	assert cursor.next_move() is True
	assert cursor.view.ply == 2
	assert cursor.view.following_live is True

	next_history = SpectatorHistory(
		(START, AFTER_E4, AFTER_E5, after_nf3), ("e2e4", "e7e5", "g1f3"), None
	)
	assert cursor.install_snapshot_with_history(_snapshot(after_nf3, 3, revision=2), next_history) is True
	assert cursor.view.ply == 3
	assert cursor.view.fen == after_nf3
	assert cursor.view.following_live is True


def test_jumping_to_the_latest_known_position_keeps_following_live() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	cursor.update_live(_snapshot(AFTER_E5, 2))
	assert cursor.first_position() is True
	assert cursor.view.following_live is False

	assert cursor.latest_position() is True
	assert cursor.view.ply == 2
	assert cursor.view.following_live is True


def test_the_latest_known_position_stays_pinned_when_history_is_incomplete() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.update_live(_snapshot(AFTER_E5, 2))
	assert cursor.load_pgn(PGN, expected_fen=AFTER_E4) is True
	assert cursor.first_position() is True

	assert cursor.latest_position() is True
	assert cursor.view.ply == 1
	assert cursor.view.following_live is False


def test_navigation_backwards_keeps_the_viewer_pinned() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorHistory

	cursor = SpectatorCursor("abcd1234")
	history = SpectatorHistory((START, AFTER_E4, AFTER_E5), ("e2e4", "e7e5"), None)
	assert cursor.install_snapshot_with_history(_snapshot(AFTER_E5, 2, revision=1), history) is True
	assert cursor.previous_move() is True
	assert cursor.view.following_live is False
	assert cursor.view.ply == 1


def test_rolling_back_from_the_end_then_forward_again_refollows_live() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorHistory

	cursor = SpectatorCursor("abcd1234")
	history = SpectatorHistory((START, AFTER_E4, AFTER_E5), ("e2e4", "e7e5"), None)
	assert cursor.install_snapshot_with_history(_snapshot(AFTER_E5, 2, revision=1), history) is True
	# Step back twice from live, then forward to the end and one step beyond.
	assert cursor.previous_move() is True
	assert cursor.previous_move() is True
	assert cursor.next_move() is True
	assert cursor.view.following_live is False
	assert cursor.next_move() is True
	assert cursor.view.following_live is True


def test_spectator_cursor_install_snapshot_with_history_is_atomic_and_preserves_cursor():
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
		SpectatorCursor,
		SpectatorHistory,
	)

	cursor = SpectatorCursor("abcd1234")
	observed: list[tuple[bool, int, bool, int]] = []
	cursor.subscribe_position_changes(
		lambda: observed.append(
			(
				cursor.view.history_available,
				cursor.view.ply,
				cursor.view.following_live,
				cursor.view.plies_behind_live,
			)
		)
	)
	history_1 = SpectatorHistory((START, AFTER_E4, AFTER_E5), ("e2e4", "e7e5"), None)
	assert cursor.install_snapshot_with_history(_snapshot(AFTER_E5, 2, revision=2), history_1) is True
	assert observed == [(True, 2, True, 0)]

	assert cursor.previous_move() is True
	assert cursor.view.ply == 1
	assert cursor.view.following_live is False

	after_nf3 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"
	history_2 = SpectatorHistory((START, AFTER_E4, AFTER_E5, after_nf3), ("e2e4", "e7e5", "g1f3"), None)
	observed.clear()
	assert cursor.install_snapshot_with_history(_snapshot(after_nf3, 3, revision=3), history_2) is True
	assert cursor.view.ply == 1
	assert cursor.view.following_live is False
	assert cursor.view.plies_behind_live == 2
	assert observed == []


def test_spectator_cursor_install_snapshot_with_history_rejects_stale_shorter_updates():
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
		SpectatorCursor,
		SpectatorHistory,
	)

	cursor = SpectatorCursor("abcd1234")
	history_2 = SpectatorHistory((START, AFTER_E4, AFTER_E5), ("e2e4", "e7e5"), None)
	assert cursor.install_snapshot_with_history(_snapshot(AFTER_E5, 2, revision=5), history_2) is True

	history_1 = SpectatorHistory((START, AFTER_E4), ("e2e4",), None)
	assert cursor.install_snapshot_with_history(_snapshot(AFTER_E4, 1, revision=4), history_1) is False
	assert cursor.install_snapshot_with_history(_snapshot(AFTER_E4, 1, revision=6), history_1) is False
	assert cursor.view.ply == 2
	assert cursor.view.fen == AFTER_E5
	assert cursor.view.revision == 5


def test_pinned_live_update_does_not_change_an_independent_analysis_branch() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.engine.branch import AnalysisBranch

	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	cursor.update_live(_snapshot(AFTER_E5, 2))
	branch = AnalysisBranch("lichess:game:abcd1234", cursor.position_id, cursor.view.fen)
	branch_position = (branch.current_fen, branch.current_node_id)
	cursor.previous_move()
	cursor.update_live(_snapshot(AFTER_E5, 2, revision=4))

	assert (branch.current_fen, branch.current_node_id) == branch_position
	assert cursor.view.fen == AFTER_E4


def test_missing_or_mismatched_pgn_does_not_create_guessed_history() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.update_live(_snapshot(AFTER_E5, 2))
	assert cursor.view.fen == AFTER_E5
	assert cursor.view.history_available is False
	assert cursor.previous_move() is False
	assert cursor.load_pgn(PGN, expected_fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR b KQkq - 0 1") is False
	assert cursor.view.history_available is False
	assert cursor.view.history_reconciliation_required is True
	assert cursor.view.fen == AFTER_E5


def test_history_is_limited_to_the_latest_server_confirmed_position() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.update_live(_snapshot(AFTER_E4, 1))
	assert cursor.load_pgn(PGN, expected_fen=AFTER_E4) is True
	assert cursor.view.history_available is True
	assert cursor.previous_move() is True
	assert cursor.view.fen == START
	assert cursor.next_move() is True
	assert cursor.view.fen == AFTER_E4
	assert cursor.next_move() is False


def test_missing_stream_move_marks_history_incomplete_and_authoritative_history_recovers_it() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorHistory

	cursor = SpectatorCursor("abcd1234")
	assert cursor.load_pgn(PGN, expected_fen=AFTER_E4) is True
	cursor.update_live(_snapshot(AFTER_E4, 1, revision=1))
	after_nf3 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"
	cursor.update_live(_snapshot(after_nf3, 3, revision=2, last_move="g1f3"))

	assert cursor.view.history_available is True
	assert cursor.view.history_complete is False
	assert cursor.view.history_reconciliation_required is True
	assert cursor.view.latest_history_ply == 1

	history = SpectatorHistory(
		(START, AFTER_E4, AFTER_E5, after_nf3),
		("e2e4", "e7e5", "g1f3"),
		None,
	)
	assert cursor.replace_snapshot_with_history(
		_snapshot(after_nf3, 3, revision=3, last_move="g1f3"), history
	) is True
	assert cursor.view.history_complete is True
	assert cursor.view.history_reconciliation_required is False
	assert cursor.view.latest_history_ply == 3
	assert cursor.previous_move() is True
	assert cursor.view.fen == AFTER_E5


def test_spectator_metadata_update_does_not_mark_complete_history_as_incomplete() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	cursor.update_live(_snapshot(AFTER_E5, 2, revision=1))
	assert cursor.view.history_complete is True

	cursor.update_live(_snapshot(AFTER_E5, 2, revision=2))

	assert cursor.view.history_complete is True
	assert cursor.view.history_reconciliation_required is False


def test_saved_pgn_uses_current_validated_history_and_retains_matching_metadata() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	after_nf3 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"
	history = cursor.validated_history()
	assert history is not None
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorHistory

	updated_history = SpectatorHistory(
		history.fens + (after_nf3,), history.moves + ("g1f3",), history.time_control
	)
	pgn = serialize_spectator_history(updated_history, PGN)
	parsed = parse_spectator_history(pgn)

	assert parsed.moves == ("e2e4", "e7e5", "g1f3")
	assert parsed.fens[-1] == after_nf3
	assert '[White "Alice"]' in pgn


def test_from_position_spectator_games_use_their_standard_chess_fen() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import SpectatorSession

	fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
	session = SpectatorSession("abcd1234")
	assert session.apply_event({
		"id": "abcd1234",
		"variant": {"key": "fromPosition"},
		"fen": fen,
		"turns": 1,
		"status": "started",
	}) is True
	assert session.snapshot is not None
	assert session.snapshot.variant == "fromPosition"
	assert session.snapshot.fen == fen


def test_first_position_and_next_move_navigate_only_validated_export_history() -> None:
	cursor = SpectatorCursor("abcd1234")
	assert cursor.load_pgn(PGN, expected_fen=AFTER_E5) is True
	cursor.update_live(_snapshot(AFTER_E5, 2))
	assert cursor.first_position() is True
	assert cursor.view.fen == START
	assert cursor.next_move() is True
	assert cursor.view.fen == AFTER_E4


def test_spectator_analysis_checks_ownership_and_tracks_only_viewed_position() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	cursor.update_live(_snapshot(AFTER_E5, 2))
	guard = ChessController()
	source = SpectatorAnalysisPositionSource(cursor, guard)
	assert source.source_identity == "lichess:game:abcd1234"
	fired = []
	source.subscribe_position_changes(lambda: fired.append(source.position_id))
	assert source.engine_position_snapshot() == (AFTER_E5, source.position_id)
	cursor.previous_move()
	assert fired == [source.position_id]
	fired.clear()
	cursor.update_live(_snapshot(AFTER_E5, 2, revision=3))
	assert fired == []
	guard.policy_service.mark_account_activity_unknown()
	source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
	guard.policy_service.register_active_competitive_game("other1ab")
	source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
	guard.policy_service.register_active_competitive_game("abcd1234")
	with pytest.raises(PolicyError) as error:
		source.require_capability(Capability.ENGINE_RECOMMENDATIONS)
	assert error.value.reason_code is PolicyReasonCode.ACCOUNT_ACTIVE_COMPETITIVE_GAME
	assert not source.engine_position_is_current(source.position_id)
	source.close()


def test_spectator_analysis_can_target_a_temporary_variation_position() -> None:
	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	cursor.update_live(_snapshot(AFTER_E5, 2))
	source = SpectatorAnalysisPositionSource(cursor, ChessController())
	changes = []
	source.subscribe_position_changes(lambda: changes.append(source.position_id))
	variation_id = f"{cursor.position_id}:pv:2:1:{AFTER_E4}"
	source.set_analysis_position(AFTER_E4, variation_id)
	assert source.engine_position_snapshot() == (AFTER_E4, variation_id)
	assert changes == [variation_id]
	changes.clear()
	cursor.update_live(_snapshot(AFTER_E5, 2, revision=2))
	assert source.engine_position_snapshot() == (AFTER_E4, variation_id)
	assert changes == []
	assert cursor.previous_move() is True
	assert source.engine_position_snapshot() == (AFTER_E4, cursor.position_id)
	assert changes == [cursor.position_id]
	source.set_analysis_position(None, None)
	assert source.engine_position_snapshot() == (AFTER_E4, cursor.position_id)
	source.close()


def test_live_advance_preserves_explicit_analysis_variation_until_user_returns_to_history() -> None:
	from dataclasses import replace

	cursor = SpectatorCursor("abcd1234")
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	cursor.update_live(_snapshot(AFTER_E5, 2))
	source = SpectatorAnalysisPositionSource(cursor, ChessController())
	changes = []
	source.subscribe_position_changes(lambda: changes.append(source.engine_position_snapshot()))
	variation_id = f"{cursor.position_id}:pv:1:1:{AFTER_E4}"
	source.set_analysis_position(AFTER_E4, variation_id)
	changes.clear()
	after_nf3 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"

	cursor.update_live(replace(_snapshot(after_nf3, 3, revision=2), last_move="g1f3"))

	assert cursor.view.fen == after_nf3
	assert source.engine_position_snapshot() == (AFTER_E4, variation_id)
	assert changes == []
	assert cursor.previous_move() is True
	assert source.engine_position_snapshot() == (AFTER_E5, cursor.position_id)
	assert changes == [(AFTER_E5, cursor.position_id)]
	source.close()


def test_replace_snapshot_with_history_clamps_removed_ply_and_preserves_analysis_freeze() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.policies.service import PolicyService
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
		SpectatorAnalysisPositionSource,
		SpectatorCursor,
		SpectatorHistory,
	)

	after_nf3 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"
	cursor = SpectatorCursor("abcd1234")
	initial_history = SpectatorHistory((START, AFTER_E4, AFTER_E5, after_nf3), ("e2e4", "e7e5", "g1f3"), None)
	assert cursor.install_snapshot_with_history(_snapshot(after_nf3, 3, revision=1), initial_history) is True
	assert cursor.previous_move() is True
	assert cursor.view.ply == 2  # AFTER_E5

	source = SpectatorAnalysisPositionSource(cursor, PolicyService())
	variation_id = "abcd1234:variation:1"
	source.set_analysis_position(AFTER_E4, variation_id)

	# Authoritative replacement truncates/diverges at ply 1 (AFTER_E4 -> c5 instead of e5)
	after_c5 = "rnbqkbnr/pp1ppppp/8/2p5/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
	corrected_history = SpectatorHistory((START, AFTER_E4, after_c5), ("e2e4", "c7c5"), None)
	assert cursor.replace_snapshot_with_history(_snapshot(after_c5, 2, revision=2), corrected_history) is True

	# Reviewed ply 2 was on removed line (e7e5), so it clamps to shared prefix ply 1 (AFTER_E4)
	assert cursor.view.ply == 1
	assert cursor.view.fen == AFTER_E4
	assert source.engine_position_snapshot() == (AFTER_E4, cursor.position_id)
	source.close()


def test_correction_after_analysis_anchor_preserves_the_unaffected_anchor() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorHistory

	after_nf3 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"
	after_nc6 = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 2 3"
	history = SpectatorHistory(
		(START, AFTER_E4, AFTER_E5, after_nf3),
		("e2e4", "e7e5", "g1f3"),
		None,
	)
	cursor = SpectatorCursor("abcd1234")
	assert cursor.install_snapshot_with_history(_snapshot(after_nf3, 3, revision=1), history)
	assert cursor.previous_move() is True  # Analysis anchor is the position after ply 2.
	source = SpectatorAnalysisPositionSource(cursor, ChessController())
	source.set_analysis_position(AFTER_E5, "analysis-at-ply-2")

	corrected = SpectatorHistory(
		(START, AFTER_E4, AFTER_E5, after_nc6),
		("e2e4", "e7e5", "b8c6"),
		None,
	)
	assert cursor.replace_snapshot_with_history(_snapshot(after_nc6, 3, revision=2), corrected)

	assert source.engine_position_snapshot() == (AFTER_E5, "analysis-at-ply-2")
	source.close()


def test_correction_at_analysis_anchor_invalidates_the_affected_anchor() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorHistory

	after_d4 = "rnbqkbnr/pppppppp/8/8/3P4/8/PPP1PPPP/RNBQKBNR b KQkq - 0 1"
	old_history = SpectatorHistory((START, AFTER_E4, AFTER_E5), ("e2e4", "e7e5"), None)
	cursor = SpectatorCursor("abcd1234")
	assert cursor.install_snapshot_with_history(_snapshot(AFTER_E5, 2, revision=1), old_history)
	source = SpectatorAnalysisPositionSource(cursor, ChessController())
	source.set_analysis_position(AFTER_E4, "analysis-at-ply-1")

	corrected = SpectatorHistory((START, after_d4), ("d2d4",), None)
	assert cursor.replace_snapshot_with_history(_snapshot(after_d4, 1, revision=2), corrected)

	assert source.engine_position_snapshot() == (after_d4, cursor.position_id)
	source.close()


def test_history_extension_is_not_reported_as_an_authoritative_correction() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorHistory

	history = SpectatorHistory((START, AFTER_E4, AFTER_E5), ("e2e4", "e7e5"), None)
	cursor = SpectatorCursor("abcd1234")
	assert cursor.install_snapshot_with_history(_snapshot(AFTER_E5, 2, revision=1), history)
	corrections = []
	cursor.subscribe_history_corrections(corrections.append)
	board = BoardState(AFTER_E5)
	board.push_uci("g1f3")
	after_nf3 = board.fen
	extended = SpectatorHistory(
		(START, AFTER_E4, AFTER_E5, after_nf3),
		("e2e4", "e7e5", "g1f3"),
		None,
	)

	assert cursor.replace_snapshot_with_history(_snapshot(after_nf3, 3, revision=2), extended)

	assert corrections == []


def test_stream_history_extension_adds_explicit_unavailable_clock_entry() -> None:
	history = parse_spectator_history(
		'[Event "Clock history"]\n\n'
		'1. e4 {[%clk 0:09:58]} e5 {[%clk 0:09:57]} *\n'
	)
	cursor = SpectatorCursor("abcd1234")
	assert cursor.install_snapshot_with_history(_snapshot(history.fens[-1], 2), history)

	from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState

	board = BoardState(history.fens[-1])
	board.push_uci("g1f3")
	assert cursor.update_live(_snapshot(board.fen, 3, revision=2, last_move="g1f3")) is True

	entry = cursor.clock_at(3)
	assert entry is not None
	assert entry.ply == 3
	assert entry.white_ms is None
	assert entry.black_ms is None


def test_authoritative_history_replacement_replaces_clock_entries_by_ply() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorHistory

	old = parse_spectator_history(
		'[Event "Old line"]\n\n1. e4 {[%clk 0:09:58]} e5 {[%clk 0:09:57]} *\n'
	)
	corrected = parse_spectator_history(
		'[Event "Corrected line"]\n\n1. d4 {[%clk 0:09:59] [%emt 0:00:01]} '
		'd5 {[%clk 0:09:58]} *\n'
	)
	cursor = SpectatorCursor("abcd1234")
	assert cursor.install_snapshot_with_history(_snapshot(old.fens[-1], 2), old)
	assert cursor.clock_at(1) is not None
	assert cursor.clock_at(1).white_ms == 598_000

	assert cursor.replace_snapshot_with_history(
		_snapshot(corrected.fens[-1], 2, revision=2), corrected
	)
	assert cursor.view.fen == corrected.fens[-1]
	assert cursor.clock_at(1) is not None
	assert cursor.clock_at(1).white_ms == 599_000
	assert cursor.clock_at(1).move_elapsed_ms == 1_000
	assert cursor.clock_at(2) is not None
	assert cursor.clock_at(2).black_ms == 598_000

	without_clocks = SpectatorHistory(corrected.fens, corrected.moves, corrected.time_control)
	assert cursor.replace_snapshot_with_history(
		_snapshot(corrected.fens[-1], 2, revision=3), without_clocks
	)
	assert cursor.clock_at(1) is not None
	assert cursor.clock_at(1).white_ms is None


def test_official_broadcast_history_projection_preserves_parsed_clock_annotations() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import parse_broadcast_pgn
	from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
		spectator_history_from_broadcast,
	)

	game = parse_broadcast_pgn(
		'[Event "Round 1"]\n'
		'[GameURL "https://lichess.org/broadcast/event/round001/game0001"]\n'
		'[White "A"]\n[Black "B"]\n[TimeControl "300+2"]\n[Result "*"]\n\n'
		'1. e4 {[%clk 0:04:58.25] [%emt 0:00:01.75]} '
		'e5 {[%clk 0:04:57]} *\n'
	)
	history = spectator_history_from_broadcast(game)

	assert history.fens == game.fens
	assert history.moves == game.uci_moves
	assert history.clock_history == game.clock_history
	assert history.clock_history[1].white_ms == 298_250
	assert history.clock_history[1].move_elapsed_ms == 1_750
	assert history.clock_history[2].black_ms == 297_000
	reloaded = parse_spectator_history(serialize_spectator_history(history, game.pgn))
	assert reloaded.clock_history == history.clock_history


def test_incomplete_live_position_description_does_not_claim_starting_position() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.presentation.position_subject import (
		describe_position_without_move,
	)

	assert describe_position_without_move(
		ply=35,
		side_to_move="black",
		following_live=True,
		history_available=True,
		history_complete=False,
	) == "Latest confirmed position. Black to move. Earlier move history is incomplete."
	assert describe_position_without_move(
		ply=0,
		side_to_move="white",
		following_live=False,
		history_available=True,
		history_complete=True,
	) == "Starting position. White to move."


def _snapshot(fen: str, turns: int, revision: int = 1, last_move: str | None = None):
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator import SpectatorPlayer
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import SpectatorSnapshot

	return SpectatorSnapshot(
		"abcd1234", fen, START, turns, "started", last_move, SpectatorPlayer(), SpectatorPlayer(), "standard", None,
		False, None, None, None, revision,
	)
