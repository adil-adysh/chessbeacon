from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

from globalPlugins.accessibleLichess.accessible_lichess.application.position_sources import (
	OfficialBroadcastPositionSource,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_events import (
	FeedbackOrigin,
	SoundCue,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import (
	broadcast_game_snapshot,
	parse_broadcast_pgn,
)
from globalPlugins.accessibleLichess.accessible_lichess.presentation.spectator_live import (
	plan_spectator_live_announcement,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.broadcast_round import (
	BroadcastRoundSession,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import (
	SpectatorCursor,
	spectator_history_from_broadcast,
)

from tests.support.headless_workspace import HeadlessWorkspaceHarness, ManualMonotonic


class _StreamService:
	def start(self) -> None:
		pass

	def close(self, join_timeout: float = 1.0) -> None:
		pass

	def drain_events(self, limit: int = 256) -> tuple[object, ...]:
		return ()


def _broadcast_game(moves: str, *, result: str = "*"):
	url = "https://lichess.org/broadcast/event/round001/game0001"
	return parse_broadcast_pgn(
		f'[Event "Round"]\n[GameURL "{url}"]\n[White "A"]\n[Black "B"]\n'
		f'[Result "{result}"]\n\n{moves} {result}\n'
	)


def test_broadcast_correction_and_delayed_workspace_consumer_stays_coherent() -> None:
	initial = _broadcast_game(
		"1. e4 {[%clk 0:05:00]} e5 {[%clk 0:04:58]}"
	)
	corrected = _broadcast_game(
		"1. d4 {[%clk 0:04:59]} d5 {[%clk 0:04:57]}"
	)
	continued = _broadcast_game(
		"1. d4 {[%clk 0:04:59]} d5 {[%clk 0:04:57]} "
		"2. c4 {[%clk 0:04:55]}"
	)
	completed = _broadcast_game(
		"1. d4 {[%clk 0:04:59]} d5 {[%clk 0:04:57]} "
		"2. c4 {[%clk 0:04:55]} e6 {[%clk 0:04:53]}",
		result="1-0",
	)

	round_session = BroadcastRoundSession(
		lambda *_args: _StreamService(),
		clock=ManualMonotonic(),
	)
	generation = round_session.open_round(object(), "round001", account_id="spectator")
	accepted_initial = round_session.apply_confirmed_game(initial)
	assert accepted_initial is not None

	cursor = SpectatorCursor(initial.game_id)
	initial_snapshot = broadcast_game_snapshot(accepted_initial)
	assert cursor.install_snapshot_with_history(
		initial_snapshot, spectator_history_from_broadcast(accepted_initial)
	)
	source = OfficialBroadcastPositionSource(cursor)
	harness = HeadlessWorkspaceHarness(
		source,
		history_navigator=source,
		workspace_id="broadcast-workspace",
		can_analyze=lambda: True,
		can_use_engine=lambda: True,
	)
	try:
		assert harness.workspace.snapshot().source_position.fen == initial.fen
		initial_clock = round_session.clock_reading(initial.game_id)
		assert initial_clock is not None and initial_clock.history_ply == 2
		assert initial_clock.white_ms == 300_000
		assert initial_clock.black_ms == 298_000

		assert harness.dispatch_text("analyze").accepted
		old_branch = harness.analysis_modes.active_branch
		assert old_branch is not None
		old_branch.push_notation("Nf3")
		cached_result = SimpleNamespace(fen=old_branch.current_fen, variations=("candidate",))
		old_branch._nodes[old_branch.current_node_id] = replace(
			old_branch.current_node, evaluation=cached_result
		)
		assert harness.dispatch_text("prev").accepted
		assert cursor.view.ply == 1
		assert harness.workspace.history_state is not None
		assert harness.workspace.history_state.current_index == 1

		# The consumer receives the later update only after the correction and move exist.
		accepted_correction = round_session.apply_confirmed_game(
			corrected, allow_correction=True
		)
		assert accepted_correction is not None
		correction_clock = round_session.clock_reading(initial.game_id)
		assert correction_clock is not None and correction_clock.history_ply == 2
		assert correction_clock.white_ms == 299_000
		assert correction_clock.black_ms == 297_000
		assert plan_spectator_live_announcement(
			game_id=initial.game_id,
			revision=accepted_correction.revision,
			previous_turns=len(initial.uci_moves),
			previous_fen=initial.fen,
			current_turns=len(accepted_correction.uci_moves),
			current_fen=accepted_correction.fen,
			current_move_number=2,
			following_live=True,
			analysis_mode=True,
			move_text=accepted_correction.last_move_san,
			source_prefix="broadcast",
		) is None
		assert harness.sound_sink.events == []
		accepted_continued = round_session.apply_stream_events(
			(SimpleNamespace(kind="game", game=continued),), generation=generation
		).games[initial.game_id]
		assert accepted_continued.revision > accepted_correction.revision
		latest_snapshot = broadcast_game_snapshot(accepted_continued)

		# Reconcile the correction first, then let the delayed live consumer catch up.
		assert cursor.replace_snapshot_with_history(
			broadcast_game_snapshot(accepted_correction),
			spectator_history_from_broadcast(accepted_correction),
		)
		assert harness.workspace.history_state is not None
		assert harness.workspace.history_state.current_index <= harness.workspace.history_state.last_index

		assert cursor.install_snapshot_with_history(
			latest_snapshot, spectator_history_from_broadcast(accepted_continued)
		)
		assert cursor.validated_history().moves == accepted_continued.uci_moves
		assert cursor.view.ply <= cursor.view.latest_history_ply
		# The spectator dialog's Live control returns the cursor without leaving Analyze.
		assert cursor.return_to_live()
		assert cursor.view.fen == latest_snapshot.fen
		assert cursor.view.following_live
		new_branch = harness.analysis_modes.activate_source_position()
		assert new_branch is not old_branch
		assert new_branch.root_fen == accepted_continued.fen
		assert harness.analysis_modes.analysis_workspace.owns_branch(old_branch)
		assert old_branch.current_node.evaluation is cached_result
		workspace_snapshot = harness.workspace.snapshot()
		assert workspace_snapshot.source_position.fen == accepted_continued.fen
		assert workspace_snapshot.display_position.position.fen == new_branch.current_fen
		assert workspace_snapshot.display_position.kind.value == "analysis_branch"
		latest_clock = round_session.clock_reading(initial.game_id)
		assert latest_clock is not None and latest_clock.history_ply == 3
		assert latest_clock.white_ms == 295_000
		assert latest_clock.black_ms == 297_000

		announcement = plan_spectator_live_announcement(
			game_id=initial.game_id,
			revision=accepted_continued.revision,
			previous_turns=len(accepted_correction.uci_moves),
			previous_fen=accepted_correction.fen,
			current_turns=latest_snapshot.turns,
			current_fen=latest_snapshot.fen,
			current_move_number=latest_snapshot.move_number,
			following_live=True,
			analysis_mode=True,
			move_text=accepted_continued.last_move_san,
			source_prefix="broadcast",
		)
		assert announcement is not None
		harness.announce(announcement.text)
		assert harness.speech_events.count("White played c4.") == 1

		before_feedback = len(harness.sound_sink.events)
		before_board = BoardState(accepted_correction.fen)
		move_record = before_board.push_uci(accepted_continued.uci_moves[-1])
		assert harness.sound_feedback.moves(
			harness.workspace_id,
			(move_record,),
			origin=FeedbackOrigin.LIVE,
			confirmed=True,
			move_ids=(f"broadcast:{initial.game_id}:ply:3",),
		) == 1
		new_sounds = harness.sound_sink.events[before_feedback:]
		assert len(new_sounds) == 1 and new_sounds[0][0].cue is SoundCue.MOVE
		assert len(accepted_correction.uci_moves) == 2  # correction itself produced no arrival cue

		assert harness.dispatch_text("prev").accepted
		assert cursor.view.ply == 2
		assert cursor.return_to_live()
		assert cursor.view.ply == 3 and cursor.view.following_live

		accepted_completed = round_session.apply_stream_events(
			(SimpleNamespace(kind="game", game=completed),), generation=generation
		).games[initial.game_id]
		assert accepted_completed.result == "1-0"
		completed_clock = round_session.clock_reading(initial.game_id)
		assert completed_clock is not None
		assert completed_clock.history_ply == 4
		assert completed_clock.white_ms == 295_000
		assert completed_clock.black_ms == 293_000
		assert completed_clock.state.value == "completed"

		workspace_event_count = len(harness.workspace_events)
		harness.close()
		round_session.close()
		stale = round_session.apply_stream_events(
			(SimpleNamespace(kind="game", game=continued),), generation=generation
		)
		assert stale.revision == round_session.snapshot().revision
		assert len(harness.workspace_events) == workspace_event_count + 1  # close event only
		assert harness.workspace_events[-1].kind.value == "closed"
		assert len(harness.speech_events) == 2  # Analyze announcement plus one live move
	finally:
		harness.close()
		source.close()
