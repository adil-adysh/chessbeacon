from __future__ import annotations

import queue
import struct
import threading
import wave
from collections.abc import Callable
from pathlib import Path

from ..application.sound_events import SoundEvent
from .sound_assets import SoundAssetResolver


class WavePlayerLike:
	def feed(self, data: bytes) -> None: ...

	def idle(self) -> None: ...

	def close(self) -> None: ...


WavePlayerFactory = Callable[[int, int, int], WavePlayerLike]


class NVDAWaveSoundSink:
	"""Bounded asynchronous WAV playback using the NVDA-owned audio output device."""

	def __init__(
		self,
		bundled_root: Path,
		custom_pack_root: Path,
		*,
		player_factory: WavePlayerFactory | None = None,
		queue_limit: int = 8,
	):
		if queue_limit < 1:
			raise ValueError("Sound queue limit must be positive")
		self._bundled_root = Path(bundled_root)
		self._custom_pack_root = Path(custom_pack_root)
		self._player_factory = player_factory or _nvda_player_factory
		self._asset_resolver = SoundAssetResolver()
		self._queue: queue.Queue[tuple[SoundEvent, float] | None] = queue.Queue(maxsize=queue_limit)
		self._lock = threading.Lock()
		self._closed = False
		self._worker = threading.Thread(target=self._run, name="ChessBeaconSounds", daemon=True)
		self._worker.start()

	def play(self, event: SoundEvent, volume: float) -> None:
		if not 0.0 <= volume <= 1.0:
			return
		with self._lock:
			if self._closed:
				return
			try:
				self._queue.put_nowait((event, volume))
			except queue.Full:
				return

	def close(self) -> None:
		with self._lock:
			if self._closed:
				return
			self._closed = True
			while True:
				try:
					self._queue.put_nowait(None)
					break
				except queue.Full:
					try:
						self._queue.get_nowait()
					except queue.Empty:
						continue
		self._worker.join(timeout=2.0)

	def _run(self) -> None:
		while True:
			item = self._queue.get()
			if item is None:
				return
			event, volume = item
			path = self._asset_path(event)
			if path is None:
				continue
			player = None
			try:
				with wave.open(str(path), "rb") as wav:
					if wav.getsampwidth() != 2:
						continue
					pcm = _scale_pcm16(wav.readframes(wav.getframerate() * 3 // 2), volume)
					player = self._player_factory(wav.getnchannels(), wav.getframerate(), 16)
				player.feed(pcm)
				player.idle()
			except (OSError, RuntimeError, ValueError):
				pass
			finally:
				if player is not None:
					try:
						player.close()
					except (OSError, RuntimeError, ValueError):
						pass

	def _asset_path(self, event: SoundEvent) -> Path | None:
		if event.theme == "chessbeacon":
			root = self._bundled_root
		elif event.theme == "custom" and event.custom_pack_path:
			root = Path(event.custom_pack_path)
		elif event.theme and all(char.isalnum() or char in "-_" for char in event.theme):
			root = self._custom_pack_root / event.theme
		else:
			return None
		try:
			return self._asset_resolver.resolve(root, event.cue)
		except (OSError, ValueError):
			return None


def _scale_pcm16(data: bytes, volume: float) -> bytes:
	"""Apply a master scalar to signed 16-bit PCM without changing sample timing."""
	if volume == 1.0:
		return data
	result = bytearray(len(data))
	for offset in range(0, len(data) - 1, 2):
		(sample,) = struct.unpack_from("<h", data, offset)
		scaled = max(-32768, min(32767, round(sample * volume)))
		struct.pack_into("<h", result, offset, scaled)
	return bytes(result)


def _nvda_player_factory(channels: int, sample_rate: int, bits_per_sample: int) -> WavePlayerLike:
	import nvwave

	return nvwave.WavePlayer(
		channels,
		sample_rate,
		bits_per_sample,
		wantDucking=False,
	)
