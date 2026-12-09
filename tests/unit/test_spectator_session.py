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


def _snapshot(fen: str, turns: int, revision: int = 1):
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator import SpectatorPlayer
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import SpectatorSnapshot

	return SpectatorSnapshot(
		"abcd1234", fen, START, turns, "started", None, SpectatorPlayer(), SpectatorPlayer(), "standard", None,
		False, None, None, None, revision,
	)
