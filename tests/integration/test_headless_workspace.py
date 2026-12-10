from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.application.position_sources import (
	SpectatorPositionSource,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_events import (
	FeedbackOrigin,
	SoundCue,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.workspace import (
	WorkspaceEventKind,
	WorkspaceOperation,
)
from globalPlugins.accessibleLichess.accessible_lichess.controller.keyboard import KeyGesture
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator import SpectatorPlayer
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import SpectatorSnapshot
from globalPlugins.accessibleLichess.accessible_lichess.presentation.spectator_live import (
	SpectatorLiveView,
	plan_spectator_live_announcement,
)
from globalPlugins.accessibleLichess.accessible_lichess.sessions.spectator import SpectatorCursor

from tests.support.headless_workspace import HeadlessWorkspaceHarness, ManualMonotonic

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
AFTER_E5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
PGN = '[Event "Live"]\n\n1. e4 e5 *\n'


def _snapshot(fen: str, turns: int, revision: int) -> SpectatorSnapshot:
	return SpectatorSnapshot(
		"live001",
		fen,
		START,
		turns,
		"started",
		None,
		SpectatorPlayer(),
		SpectatorPlayer(),
		"standard",
		None,
		False,
		None,
		None,
		None,
		revision,
	)


def test_headless_harness_composes_live_source_and_workspace_adapters() -> None:
	cursor = SpectatorCursor("live001")
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	cursor.update_live(_snapshot(AFTER_E5, 2, 1))
	source = SpectatorPositionSource(cursor)
	harness = HeadlessWorkspaceHarness(
		source,
		history_navigator=source,
		can_analyze=lambda: True,
		can_use_engine=lambda: True,
	)
	events = []
	harness.workspace.subscribe(events.append)

	try:
		initial = harness.workspace.snapshot()
		assert initial.source_position.fen == AFTER_E5
		assert initial.display_position.position.fen == AFTER_E5
		assert harness.workspace.availability().is_enabled(WorkspaceOperation.HISTORY_NAVIGATION)

		typed = harness.dispatch_text("prev")
		typed_snapshot = harness.workspace.snapshot()
		assert typed.accepted
		assert typed_snapshot.source_position.fen == AFTER_E4

		assert harness.dispatch_text("live").accepted
		keyboard = harness.dispatch_gesture(KeyGesture("PAGEUP"), spectator_mode=True)
		assert keyboard is not None and keyboard.accepted
		keyboard_snapshot = harness.workspace.snapshot()
		assert keyboard_snapshot.source_position.fen == typed_snapshot.source_position.fen
		assert keyboard_snapshot.display_position.position.fen == typed_snapshot.display_position.position.fen
		assert keyboard_snapshot.source_position.revision == initial.source_position.revision
		assert len(events) == 3
		assert events[-1].snapshot.source_position.fen == AFTER_E4

		clock = ManualMonotonic(4.5)
		assert clock() == 4.5
		assert clock.advance(2.25) == 6.75

		harness.close()
		assert harness.workspace_events[-1].kind is WorkspaceEventKind.CLOSED
		assert not harness.dispatch_text("next").accepted
	finally:
		harness.close()
		source.close()


def test_headless_harness_records_production_engine_speech_and_sound_effects() -> None:
	cursor = SpectatorCursor("live001")
	cursor.load_pgn(PGN, expected_fen=AFTER_E5)
	cursor.update_live(_snapshot(AFTER_E5, 2, 1))
	source = SpectatorPositionSource(cursor)
	harness = HeadlessWorkspaceHarness(
		source,
		history_navigator=source,
		can_analyze=lambda: True,
		can_use_engine=lambda: True,
	)
	try:
		assert harness.dispatch_text("line 1(2)").accepted
		assert len(harness.engine_requests) == 1

		announcement = plan_spectator_live_announcement(
			game_id="live001",
			revision=2,
			previous_turns=1,
			previous_fen=AFTER_E4,
			current_turns=2,
			current_fen=AFTER_E5,
			current_move_number=1,
			view=SpectatorLiveView.ANALYSIS,
			move_text="e5",
		)
		assert announcement is not None
		harness.announce(announcement.text)
		assert harness.speech_events == ["Black played e5."]

		move = cursor.last_move_record
		assert move is not None
		assert harness.sound_feedback.moves(
			harness.workspace_id,
			(move,),
			origin=FeedbackOrigin.LIVE,
			move_ids=("live001:ply:2",),
		) == 1
		assert harness.sound_sink.events[0][0].cue is SoundCue.MOVE
	finally:
		harness.close()
		source.close()
