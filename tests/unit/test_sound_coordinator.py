from __future__ import annotations

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_coordinator import SoundCoordinator
from globalPlugins.accessibleLichess.accessible_lichess.application.sound_events import (
	SoundCue,
	SoundEvent,
	SoundPreferences,
)


class Sink:
	def __init__(self):
		self.events = []

	def play(self, event, volume):
		self.events.append((event, volume))


def event(event_id: str, workspace: str = "workspace-1") -> SoundEvent:
	return SoundEvent(event_id, workspace, SoundCue.MOVE)


def test_confirmed_move_event_is_played_once_across_duplicate_callbacks() -> None:
	sink = Sink()
	coordinator = SoundCoordinator(sink)
	move = event("game-1:ply-4:e7e5")

	assert coordinator.emit(move, SoundPreferences()) is True
	assert coordinator.emit(move, SoundPreferences()) is False
	assert len(sink.events) == 1


def test_same_event_in_another_workspace_is_independent() -> None:
	sink = Sink()
	coordinator = SoundCoordinator(sink)

	assert coordinator.emit(event("game-1:ply-4:e7e5", "viewer-a"), SoundPreferences()) is True
	assert coordinator.emit(event("game-1:ply-4:e7e5", "viewer-b"), SoundPreferences()) is True
	assert len(sink.events) == 2


def test_muted_events_are_not_queued_or_deduplicated() -> None:
	sink = Sink()
	coordinator = SoundCoordinator(sink)
	preferences = SoundPreferences(enabled=False)

	assert coordinator.emit(event("move-1"), preferences) is False
	assert coordinator.emit(event("move-1"), SoundPreferences()) is True
	assert len(sink.events) == 1


def test_event_history_is_bounded_and_invalid_capacity_is_rejected() -> None:
	sink = Sink()
	coordinator = SoundCoordinator(sink, history_limit=2)
	for index in range(3):
		coordinator.emit(event(f"move-{index}"), SoundPreferences())

	assert coordinator.emit(event("move-0"), SoundPreferences()) is True
	assert len(sink.events) == 4
	with pytest.raises(ValueError):
		SoundCoordinator(sink, history_limit=0)


def test_closed_workspace_rejects_late_sound_callbacks() -> None:
	sink = Sink()
	coordinator = SoundCoordinator(sink)
	coordinator.cancel_workspace("workspace-1")

	assert coordinator.emit(event("late"), SoundPreferences()) is False
	assert sink.events == []


def test_unavailable_sink_returns_false_without_deduplicating() -> None:
	class ToggleSink(Sink):
		def __init__(self) -> None:
			super().__init__()
			self.available = False

		def play(self, sound, volume) -> bool:
			if not self.available:
				return False
			super().play(sound, volume)
			return True

	sink = ToggleSink()
	coordinator = SoundCoordinator(sink)

	assert coordinator.emit(event("step-1"), SoundPreferences()) is False
	assert sink.events == []
	sink.available = True
	assert coordinator.emit(event("step-1"), SoundPreferences()) is True
	assert len(sink.events) == 1
