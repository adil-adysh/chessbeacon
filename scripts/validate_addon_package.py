from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

REQUIRED_ENTRIES = {
	"manifest.ini",
	"globalPlugins/accessibleLichess/__init__.py",
	"globalPlugins/accessibleLichess/accessible_lichess/chess_core/board.py",
	"globalPlugins/accessibleLichess/accessible_lichess/controller/controller.py",
	"globalPlugins/accessibleLichess/accessible_lichess/engine/__init__.py",
	"globalPlugins/accessibleLichess/accessible_lichess/engine/models.py",
	"globalPlugins/accessibleLichess/accessible_lichess/engine/configuration.py",
	"globalPlugins/accessibleLichess/accessible_lichess/engine/service.py",
	"globalPlugins/accessibleLichess/accessible_lichess/engine/controller.py",
	"globalPlugins/accessibleLichess/accessible_lichess/engine/variation.py",
	"globalPlugins/accessibleLichess/accessible_lichess/presentation/move_speech.py",
	"globalPlugins/accessibleLichess/accessible_lichess/presentation/engine_feedback.py",
	"globalPlugins/accessibleLichess/accessible_lichess/presentation/line_document.py",
	"globalPlugins/accessibleLichess/accessible_lichess/lichess/client.py",
	"globalPlugins/accessibleLichess/vendor/chess/__init__.py",
	"globalPlugins/accessibleLichess/vendor/chess/LICENSE.txt",
	"globalPlugins/accessibleLichess/vendor/redb/__init__.py",
	"globalPlugins/accessibleLichess/vendor/redb/redb.pyd",
	"globalPlugins/accessibleLichess/vendor/redb/LICENSE-APACHE",
	"globalPlugins/accessibleLichess/vendor/redb/LICENSE-MIT",
	"globalPlugins/accessibleLichess/vendor/pytz/__init__.py",
	"globalPlugins/accessibleLichess/vendor/pytz/LICENSE.txt",
	"globalPlugins/accessibleLichess/vendor/pytz/zoneinfo/Asia/Kolkata",
	"globalPlugins/accessibleLichess/vendor/pytz/zoneinfo/UTC",
	"doc/python-chess-LICENSE.txt",
	"doc/redb-LICENSE-APACHE.txt",
	"doc/redb-LICENSE-MIT.txt",
	"doc/pytz-LICENSE.txt",
	"doc/en/readme.html",
	"doc/en/engine_integration.html",
	"globalPlugins/accessibleLichess/sounds/chessbeacon/soundpack.json",
	"globalPlugins/accessibleLichess/sounds/chessbeacon/LICENSE.txt",
}

REQUIRED_SOUND_CUES = {
	"move", "capture", "castle", "promotion", "check", "game_start", "game_completed",
	"victory", "defeat", "draw", "illegal_move", "low_time",
	"move_back", "capture_back", "castle_back", "promotion_back", "check_back", "boundary",
}


def validate_package(package: Path) -> None:
	with zipfile.ZipFile(package) as archive:
		entries = set(archive.namelist())
		missing = REQUIRED_ENTRIES - entries
		if missing:
			raise ValueError("Package is missing required files: " + ", ".join(sorted(missing)))
		bad_bytecode = [entry for entry in entries if "__pycache__" in entry or entry.endswith(".pyc")]
		if bad_bytecode:
			raise ValueError("Package contains Python bytecode: " + ", ".join(sorted(bad_bytecode)))
		manifest = archive.read("manifest.ini").decode("utf-8")
		if "name = accessibleLichess" not in manifest:
			raise ValueError("Package manifest does not identify Accessible Lichess")
		sound_manifest = json.loads(
			archive.read("globalPlugins/accessibleLichess/sounds/chessbeacon/soundpack.json")
		)
		if sound_manifest.get("version") != 1 or set(sound_manifest.get("events", {})) != REQUIRED_SOUND_CUES:
			raise ValueError("Bundled sound manifest has an incomplete or unsupported cue list")
		for cue, filename in sound_manifest["events"].items():
			if not isinstance(filename, str) or "/" in filename or "\\" in filename or not filename.endswith(".wav"):
				raise ValueError(f"Bundled sound cue has an invalid WAV filename: {cue}")
			entry = f"globalPlugins/accessibleLichess/sounds/chessbeacon/{filename}"
			if entry not in entries:
				raise ValueError(f"Package is missing bundled sound cue: {cue}")
			if archive.getinfo(entry).file_size > 2 * 1024 * 1024:
				raise ValueError(f"Bundled sound cue exceeds 2 MiB: {cue}")


def main() -> int:
	packages = sorted(Path.cwd().glob("*.nvda-addon"))
	if len(packages) != 1:
		print(f"Expected exactly one .nvda-addon file in {Path.cwd()}, found {len(packages)}", file=sys.stderr)
		return 1
	try:
		validate_package(packages[0])
	except (OSError, ValueError, zipfile.BadZipFile) as error:
		print(f"Package validation failed: {error}", file=sys.stderr)
		return 1
	print(f"Validated {packages[0].name}")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
