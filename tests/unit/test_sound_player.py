from __future__ import annotations

import struct
import threading
import wave

from globalPlugins.accessibleLichess.accessible_lichess.application.sound_events import (
	SoundCue,
	SoundEvent,
	SoundPreferences,
)
from globalPlugins.accessibleLichess.accessible_lichess.ui.sound_assets import SoundAssetResolver
from globalPlugins.accessibleLichess.accessible_lichess.ui.sound_player import NVDAWaveSoundSink, _scale_pcm16

from scripts.generate_chess_sounds import generate


class FakePlayer:
	def __init__(self, channels, sample_rate, bits):
		self.format = (channels, sample_rate, bits)
		self.data = b""
		self.closed = False
		self.stopped = False

	def feed(self, data):
		self.data = data

	def idle(self):
		return None

	def close(self):
		self.closed = True

	def stop(self):
		self.stopped = True


def test_generated_sound_pack_contains_valid_deterministic_wav_cues(tmp_path) -> None:
	first = generate(tmp_path / "first")
	second = generate(tmp_path / "second")
	assert {path.name for path in first} == {path.name for path in second}
	for left, right in zip(first, second, strict=True):
		assert left.read_bytes() == right.read_bytes()
		if left.suffix != ".wav":
			continue
		with wave.open(str(left), "rb") as wav:
			assert wav.getnchannels() == 1
			assert wav.getsampwidth() == 2
			assert wav.getframerate() == 22050
			assert wav.getnframes() > 100


def test_wave_sink_plays_on_worker_scales_volume_and_closes(tmp_path) -> None:
	assets = tmp_path / "bundled"
	generate(assets)
	started = threading.Event()
	fed = threading.Event()
	players = []

	class TrackingPlayer(FakePlayer):
		def feed(self, data):
			super().feed(data)
			fed.set()

	def create_player(*args):
		player = TrackingPlayer(*args)
		players.append(player)
		started.set()
		return player

	sink = NVDAWaveSoundSink(assets, tmp_path / "custom", player_factory=create_player)
	sink.play(SoundEvent("move-1", "workspace-1", SoundCue.MOVE), 0.5)
	assert started.wait(1.0)
	assert fed.wait(1.0)
	sink.close()

	assert players[0].format == (1, 22050, 16)
	assert players[0].data
	assert players[0].closed is True


def test_missing_or_invalid_custom_asset_is_a_safe_noop(tmp_path) -> None:
	created = []
	sink = NVDAWaveSoundSink(tmp_path / "bundled", tmp_path / "custom", player_factory=lambda *args: created.append(args))
	sink.play(SoundEvent("move-1", "workspace-1", SoundCue.MOVE, theme="../../outside"), 0.5)
	sink.play(SoundEvent("move-2", "workspace-1", SoundCue.MOVE, theme="missing"), 0.5)
	sink.close()
	assert created == []


def test_important_result_replaces_queued_move_when_sound_queue_is_full(tmp_path) -> None:
	generate(tmp_path / "bundled")
	started = threading.Event()
	release = threading.Event()

	class BlockingPlayer(FakePlayer):
		def idle(self):
			started.set()
			release.wait(1.0)

	sink = NVDAWaveSoundSink(
		tmp_path / "bundled",
		tmp_path / "custom",
		player_factory=lambda *args: BlockingPlayer(*args),
		queue_limit=1,
	)
	try:
		sink.play(SoundEvent("in-flight", "workspace-1", SoundCue.MOVE), 0.5)
		assert started.wait(1.0)
		sink.play(SoundEvent("queued-move", "workspace-1", SoundCue.MOVE), 0.5)
		sink.play(SoundEvent("result", "workspace-1", SoundCue.VICTORY), 0.5)

		queued = sink._queue.get_nowait()
		assert queued is not None
		assert queued[0].cue is SoundCue.VICTORY
	finally:
		release.set()
		sink.close()


def test_closed_workspace_discards_queued_and_late_sound_events(tmp_path) -> None:
	generate(tmp_path / "bundled")
	started = threading.Event()
	release = threading.Event()

	class BlockingPlayer(FakePlayer):
		def idle(self):
			started.set()
			release.wait(1.0)

	sink = NVDAWaveSoundSink(
		tmp_path / "bundled",
		tmp_path / "custom",
		player_factory=lambda *args: BlockingPlayer(*args),
		queue_limit=2,
	)
	try:
		sink.play(SoundEvent("active", "workspace-a", SoundCue.MOVE), 0.5)
		assert started.wait(1.0)
		sink.play(SoundEvent("queued", "workspace-b", SoundCue.MOVE), 0.5)
		sink.cancel_workspace("workspace-b")
		sink.play(SoundEvent("late", "workspace-b", SoundCue.MOVE), 0.5)
		assert sink._queue.empty()
	finally:
		release.set()
		sink.close()


def test_closing_workspace_stops_its_active_sound(tmp_path) -> None:
	generate(tmp_path / "bundled")
	started = threading.Event()
	release = threading.Event()
	players = []

	class BlockingPlayer(FakePlayer):
		def idle(self):
			started.set()
			release.wait(2.0)

	def create_player(*args):
		player = BlockingPlayer(*args)
		players.append(player)
		return player

	sink = NVDAWaveSoundSink(tmp_path / "bundled", tmp_path / "custom", player_factory=create_player)
	try:
		sink.play(SoundEvent("active", "workspace-a", SoundCue.MOVE), 0.5)
		assert started.wait(1.0)
		sink.cancel_workspace("workspace-a")
		assert players[0].stopped is True
	finally:
		release.set()
		sink.close()


def test_sound_sink_shutdown_stops_active_playback_and_joins_worker(tmp_path) -> None:
	generate(tmp_path / "bundled")
	started = threading.Event()
	release = threading.Event()
	players = []

	class BlockingPlayer(FakePlayer):
		def idle(self):
			started.set()
			release.wait(2.0)

		def stop(self):
			super().stop()
			release.set()

	def create_player(*args):
		player = BlockingPlayer(*args)
		players.append(player)
		return player

	sink = NVDAWaveSoundSink(tmp_path / "bundled", tmp_path / "custom", player_factory=create_player)
	sink.play(SoundEvent("active", "workspace-a", SoundCue.MOVE), 0.5)
	try:
		assert started.wait(1.0)
	finally:
		sink.close()

	assert players[0].stopped is True
	assert players[0].closed is True
	assert not sink._worker.is_alive()


def test_playback_failure_closes_player_and_does_not_block_later_cues(tmp_path) -> None:
	generate(tmp_path / "bundled")
	second_cue_finished = threading.Event()
	players = []

	class FailingPlayer(FakePlayer):
		def feed(self, data):
			raise OSError("audio device unavailable")

	class TrackingPlayer(FakePlayer):
		def idle(self):
			second_cue_finished.set()

	def create_player(*args):
		player_type = FailingPlayer if not players else TrackingPlayer
		player = player_type(*args)
		players.append(player)
		return player

	sink = NVDAWaveSoundSink(tmp_path / "bundled", tmp_path / "custom", player_factory=create_player)
	try:
		sink.play(SoundEvent("failure", "workspace-a", SoundCue.MOVE), 0.5)
		sink.play(SoundEvent("later", "workspace-a", SoundCue.CAPTURE), 0.5)
		assert second_cue_finished.wait(1.0)
	finally:
		sink.close()

	assert players[0].closed is True
	assert players[1].data
	assert players[1].closed is True


def test_queued_sound_uses_current_preferences_when_playback_begins(tmp_path) -> None:
	generate(tmp_path / "bundled")
	started = threading.Event()
	release = threading.Event()
	players = []
	preferences = [SoundPreferences(volume=1.0)]

	class BlockingPlayer(FakePlayer):
		def idle(self):
			started.set()
			release.wait(1.0)

	sink = NVDAWaveSoundSink(
		tmp_path / "bundled",
		tmp_path / "custom",
		player_factory=lambda *args: players.append(BlockingPlayer(*args)) or players[-1],
		preferences_provider=lambda: preferences[0],
		queue_limit=2,
	)
	try:
		sink.play(SoundEvent("active", "workspace-1", SoundCue.MOVE), 1.0)
		assert started.wait(1.0)
		sink.play(SoundEvent("queued", "workspace-1", SoundCue.CAPTURE), 1.0)
		preferences[0] = SoundPreferences(enabled=False, volume=0.0)
	finally:
		release.set()
		sink.close()

	assert len(players) == 1


def test_queued_sound_uses_current_theme_and_volume_when_playback_begins(tmp_path) -> None:
	bundled = tmp_path / "bundled"
	custom = tmp_path / "custom-pack"
	generate(bundled)
	generate(custom)
	started = threading.Event()
	release = threading.Event()
	queued_played = threading.Event()
	players = []
	preferences = [SoundPreferences(volume=1.0)]

	class BlockingPlayer(FakePlayer):
		def idle(self):
			if len(players) == 1:
				started.set()
				release.wait(1.0)

		def feed(self, data):
			super().feed(data)
			if len(players) == 2:
				queued_played.set()

	sink = NVDAWaveSoundSink(
		bundled,
		tmp_path / "named-packs",
		player_factory=lambda *args: players.append(BlockingPlayer(*args)) or players[-1],
		preferences_provider=lambda: preferences[0],
		queue_limit=2,
	)
	try:
		sink.play(SoundEvent("active", "workspace-1", SoundCue.MOVE), 1.0)
		assert started.wait(1.0)
		sink.play(SoundEvent("queued", "workspace-1", SoundCue.CAPTURE), 1.0)
		preferences[0] = SoundPreferences(volume=0.25, theme="custom", custom_pack_path=str(custom))
	finally:
		release.set()
		try:
			assert queued_played.wait(1.0)
		finally:
			sink.close()

	custom_capture = SoundAssetResolver().resolve(custom, SoundCue.CAPTURE)
	assert custom_capture is not None
	with wave.open(str(custom_capture), "rb") as wav:
		custom_pcm = wav.readframes(wav.getframerate() * 3 // 2)
	assert len(players) == 2
	assert players[1].data == _scale_pcm16(custom_pcm, 0.25)


def test_pcm_volume_scaling_keeps_silence_and_clips_valid_samples() -> None:
	samples = struct.pack("<hhh", -10000, 0, 20000)

	assert _scale_pcm16(samples, 0.5) == struct.pack("<hhh", -5000, 0, 10000)
	assert _scale_pcm16(samples, 0.0) == bytes(len(samples))


def test_missing_custom_navigation_cue_uses_bundled_audio_on_worker(tmp_path) -> None:
	bundled = tmp_path / "bundled"
	generate(bundled)
	fed = threading.Event()

	class TrackingPlayer(FakePlayer):
		def feed(self, data):
			super().feed(data)
			fed.set()

	sink = NVDAWaveSoundSink(bundled, tmp_path / "custom", player_factory=TrackingPlayer)
	try:
		event = SoundEvent(
			"boundary", "workspace", SoundCue.BOUNDARY, theme="missing", fallback_to_bundled=True,
		)
		assert sink.play(event, 0.7) is True
		assert fed.wait(1.0)
	finally:
		sink.close()
	assert sink.play(event, 0.7) is False
