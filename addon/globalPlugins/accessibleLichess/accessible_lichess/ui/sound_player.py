from __future__ import annotations

import queue
import struct
import threading
import wave
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from ..application.sound_events import SoundCue, SoundEvent, SoundPreferences
from .sound_assets import SoundAssetResolver


class WavePlayerLike:
	def feed(self, data: bytes) -> None: ...

	def idle(self) -> None: ...

	def stop(self) -> None: ...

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
		preferences_provider: Callable[[], SoundPreferences] | None = None,
		queue_limit: int = 8,
	):
		if queue_limit < 1:
			raise ValueError("Sound queue limit must be positive")
		self._bundled_root = Path(bundled_root)
		self._custom_pack_root = Path(custom_pack_root)
		self._player_factory = player_factory or _nvda_player_factory
		self._preferences_provider = preferences_provider
		self._asset_resolver = SoundAssetResolver()
		self._queue: queue.Queue[tuple[SoundEvent, float] | None] = queue.Queue(maxsize=queue_limit)
		self._lock = threading.Lock()
		self._closed = False
		self._cancelled_workspaces: set[str] = set()
		self._active_player: tuple[str, WavePlayerLike] | None = None
		self._worker = threading.Thread(target=self._run, name="ChessBeaconSounds", daemon=True)
		self._worker.start()

	def play(self, event: SoundEvent, volume: float) -> bool:
		if not 0.0 <= volume <= 1.0:
			return False
		with self._lock:
			if self._closed or event.workspace_id in self._cancelled_workspaces:
				return False
			try:
				self._queue.put_nowait((event, volume))
				return True
			except queue.Full:
				important = {
					SoundCue.GAME_START,
					SoundCue.GAME_COMPLETED,
					SoundCue.VICTORY,
					SoundCue.DEFEAT,
					SoundCue.DRAW,
					SoundCue.LOW_TIME,
				}
				if event.cue not in important:
					return False
				queued: list[tuple[SoundEvent, float] | None] = []
				evicted = False
				while True:
					try:
						item = self._queue.get_nowait()
					except queue.Empty:
						break
					if not evicted and item is not None and item[0].cue not in important:
						evicted = True
						continue
					queued.append(item)
				for item in queued:
					self._queue.put_nowait(item)
				if evicted or not self._queue.full():
					self._queue.put_nowait((event, volume))
					return True
				return False

	def cancel_workspace(self, workspace_id: str) -> None:
		"""Stop active playback, drop queued cues and reject late workspace events."""
		with self._lock:
			self._cancelled_workspaces.add(workspace_id)
			retained: list[tuple[SoundEvent, float] | None] = []
			while True:
				try:
					item = self._queue.get_nowait()
				except queue.Empty:
					break
				if item is None or item[0].workspace_id != workspace_id:
					retained.append(item)
			for item in retained:
				self._queue.put_nowait(item)
			if self._active_player is not None and self._active_player[0] == workspace_id:
				self._stop_player(self._active_player[1])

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
			if self._active_player is not None:
				self._stop_player(self._active_player[1])
		self._worker.join(timeout=2.0)

	def _run(self) -> None:
		while True:
			item = self._queue.get()
			if item is None:
				return
			event, volume = item
			with self._lock:
				if event.workspace_id in self._cancelled_workspaces:
					continue
			if self._preferences_provider is not None:
				try:
					preferences = self._preferences_provider()
				except (KeyError, TypeError, ValueError):
					continue
				if not preferences.enabled or preferences.volume == 0:
					continue
				event = replace(
					event,
					theme=preferences.theme,
					custom_pack_path=preferences.custom_pack_path,
				)
				volume = preferences.volume
			path = self._asset_path(event)
			if path is None and event.fallback_to_bundled and event.theme != "chessbeacon":
				path = self._asset_path(replace(event, theme="chessbeacon"))
			if path is None:
				continue
			player = None
			try:
				with wave.open(str(path), "rb") as wav:
					if wav.getsampwidth() != 2:
						continue
					pcm = _scale_pcm16(wav.readframes(wav.getframerate() * 3 // 2), volume)
					player = self._player_factory(wav.getnchannels(), wav.getframerate(), 16)
				with self._lock:
					if self._closed or event.workspace_id in self._cancelled_workspaces:
						continue
					self._active_player = (event.workspace_id, player)
				player.feed(pcm)
				with self._lock:
					if self._closed or event.workspace_id in self._cancelled_workspaces:
						self._stop_player(player)
				player.idle()
			except (OSError, RuntimeError, ValueError, wave.Error, EOFError):
				pass
			finally:
				if player is not None:
					with self._lock:
						if self._active_player is not None and self._active_player[1] is player:
							self._active_player = None
					try:
						player.close()
					except (OSError, RuntimeError, ValueError):
						pass

	@staticmethod
	def _stop_player(player: WavePlayerLike) -> None:
		try:
			player.stop()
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
		except (OSError, TypeError, ValueError):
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
