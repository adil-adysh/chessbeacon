"""Generate ChessBeacon's original procedural WAV sound cues (GPL-3.0-or-later)."""

from __future__ import annotations

import argparse
import json
import math
import struct
import wave
from pathlib import Path

SAMPLE_RATE = 22050
PEAK = 0.72


def _tone(frequency: float, duration: float, *, delay: float = 0.0, gain: float = 1.0) -> tuple[float, float, float]:
	return frequency, duration, delay, gain


def _sounds() -> dict[str, tuple[tuple[float, float, float, float], ...]]:
	return {
		"move": (_tone(1150, 0.075, gain=0.72), _tone(1780, 0.035, delay=0.004, gain=0.22)),
		"capture": (_tone(690, 0.11, gain=0.75), _tone(970, 0.055, delay=0.028, gain=0.4)),
		"castle": (_tone(1000, 0.06), _tone(1450, 0.06, delay=0.105)),
		"promotion": (
			_tone(640, 0.085), _tone(820, 0.085, delay=0.07),
			_tone(1040, 0.085, delay=0.14), _tone(1320, 0.13, delay=0.21),
		),
		"check": (_tone(510, 0.1), _tone(510, 0.1, delay=0.16)),
		"move_back": (_tone(920, 0.065, gain=0.7), _tone(620, 0.045, delay=0.022, gain=0.45)),
		"capture_back": (_tone(860, 0.065, gain=0.72), _tone(520, 0.07, delay=0.028, gain=0.5)),
		"castle_back": (_tone(1350, 0.055), _tone(900, 0.06, delay=0.095)),
		"promotion_back": (
			_tone(1220, 0.075), _tone(960, 0.075, delay=0.06),
			_tone(760, 0.075, delay=0.12), _tone(580, 0.11, delay=0.18),
		),
		"check_back": (_tone(620, 0.08), _tone(460, 0.09, delay=0.11)),
		"boundary": (_tone(240, 0.05, gain=0.65), _tone(180, 0.05, delay=0.04, gain=0.42)),
		"game_start": (_tone(760, 0.11), _tone(1120, 0.16, delay=0.1)),
		"game_completed": (_tone(760, 0.12), _tone(570, 0.19, delay=0.12)),
		"victory": (_tone(740, 0.1), _tone(930, 0.1, delay=0.09), _tone(1180, 0.21, delay=0.18)),
		"defeat": (_tone(780, 0.11), _tone(540, 0.21, delay=0.11)),
		"draw": (_tone(760, 0.13), _tone(760, 0.13, delay=0.16)),
		"illegal_move": (_tone(260, 0.12), _tone(210, 0.11, delay=0.08)),
		"low_time": (_tone(880, 0.09), _tone(660, 0.09, delay=0.13), _tone(880, 0.09, delay=0.26)),
	}


def synthesize(cues: tuple[tuple[float, float, float, float], ...]) -> bytes:
	"""Synthesize short, enveloped tones without samples or third-party packages."""
	duration = max(delay + length for _frequency, length, delay, _gain in cues) + 0.025
	frame_count = int(SAMPLE_RATE * duration)
	frames = bytearray()
	for frame in range(frame_count):
		time = frame / SAMPLE_RATE
		sample = 0.0
		for frequency, length, delay, gain in cues:
			elapsed = time - delay
			if 0.0 <= elapsed < length:
				envelope = math.exp(-elapsed * (19.0 if frequency < 800 else 25.0))
				fundamental = math.sin(2.0 * math.pi * frequency * elapsed)
				harmonic = math.sin(2.0 * math.pi * frequency * 2.73 * elapsed) * 0.18
				sample += (fundamental + harmonic) * envelope * gain
		value = max(-1.0, min(1.0, sample * PEAK))
		frames.extend(struct.pack("<h", int(value * 32767)))
	return bytes(frames)


def generate(output: Path) -> tuple[Path, ...]:
	output.mkdir(parents=True, exist_ok=True)
	paths = []
	for name, cues in _sounds().items():
		path = output / f"{name}.wav"
		with wave.open(str(path), "wb") as wav:
			wav.setnchannels(1)
			wav.setsampwidth(2)
			wav.setframerate(SAMPLE_RATE)
			wav.writeframes(synthesize(cues))
		paths.append(path)
	manifest = {
		"version": 1,
		"events": {name: f"{name}.wav" for name in _sounds()},
	}
	manifest_path = output / "soundpack.json"
	manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
	paths.append(manifest_path)
	return tuple(paths)


def main() -> None:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument(
		"--output",
		type=Path,
		default=Path("addon/globalPlugins/accessibleLichess/sounds/chessbeacon"),
	)
	args = parser.parse_args()
	for path in generate(args.output):
		print(path)


if __name__ == "__main__":
	main()
