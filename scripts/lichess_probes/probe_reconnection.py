"""Probe reconnection replay behavior on Lichess public game and broadcast streams."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import capture_raw_lines, load_optional_token


def probe_game_reconnection(
	game_id: str,
	*,
	first_duration: float = 4.0,
	gap_seconds: float = 4.0,
	second_duration: float = 6.0,
) -> dict[str, object]:
	first = capture_raw_lines(
		f"/api/stream/game/{game_id}",
		accept="application/x-ndjson",
		read_timeout=first_duration,
		max_duration=first_duration,
		max_lines=30,
	)
	time.sleep(gap_seconds)
	second = capture_raw_lines(
		f"/api/stream/game/{game_id}",
		accept="application/x-ndjson",
		read_timeout=second_duration,
		max_duration=second_duration,
		max_lines=30,
	)
	return {"game_id": game_id, "first_connection": first.to_dict(), "second_connection": second.to_dict()}


def probe_broadcast_reconnection(
	round_id: str,
	*,
	first_duration: float = 4.0,
	gap_seconds: float = 4.0,
	second_duration: float = 6.0,
) -> dict[str, object]:
	token = load_optional_token()
	first = capture_raw_lines(
		f"/api/stream/broadcast/round/{round_id}.pgn",
		token=token,
		accept="application/x-chess-pgn",
		read_timeout=first_duration,
		max_duration=first_duration,
		max_lines=300,
	)
	time.sleep(gap_seconds)
	second = capture_raw_lines(
		f"/api/stream/broadcast/round/{round_id}.pgn",
		token=token,
		accept="application/x-chess-pgn",
		read_timeout=second_duration,
		max_duration=second_duration,
		max_lines=300,
	)
	return {"round_id": round_id, "first_connection": first.to_dict(), "second_connection": second.to_dict()}


def main() -> int:
	parser = argparse.ArgumentParser(description="Probe stream reconnection replay behavior")
	parser.add_argument("--game-id", help="8-character public game ID")
	parser.add_argument("--round-id", help="8-character broadcast round ID")
	parser.add_argument("--gap", type=float, default=3.0)
	parser.add_argument("--output", type=Path)
	args = parser.parse_args()

	out: dict[str, object] = {}
	if args.game_id:
		out["game_reconnection"] = probe_game_reconnection(args.game_id, gap_seconds=args.gap)
	if args.round_id:
		out["broadcast_reconnection"] = probe_broadcast_reconnection(args.round_id, gap_seconds=args.gap)
	if not out:
		parser.error("Specify --game-id and/or --round-id")
	rendered = json.dumps(out, indent=2)
	if args.output:
		args.output.write_text(rendered, encoding="utf-8")
	else:
		print(rendered)
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
