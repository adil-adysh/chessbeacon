"""Probe Lichess game NDJSON streams (/api/stream/game/{id} and /api/stream/event)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import capture_raw_lines, load_optional_token


def probe_public_game_stream(
	game_id: str,
	*,
	duration: float = 15.0,
	read_timeout: float = 10.0,
	max_lines: int = 50,
) -> dict[str, object]:
	capture = capture_raw_lines(
		f"/api/stream/game/{game_id}",
		accept="application/x-ndjson",
		read_timeout=read_timeout,
		max_duration=duration,
		max_lines=max_lines,
	)
	parsed_events = []
	for line in capture.lines:
		if line["empty"]:
			parsed_events.append({"t_ms": line["t_ms"], "kind": "empty_keepalive"})
			continue
		try:
			data = json.loads(line["raw"])
			kind = "description" if "id" in data else "position"
			parsed_events.append({"t_ms": line["t_ms"], "kind": kind, "data": data})
		except json.JSONDecodeError as err:
			parsed_events.append({"t_ms": line["t_ms"], "kind": "invalid_json", "error": str(err), "raw": line["raw"]})
	return {"capture": capture.to_dict(), "parsed_events": parsed_events}


def probe_account_event_stream(
	*,
	duration: float = 12.0,
	read_timeout: float = 10.0,
	max_lines: int = 20,
) -> dict[str, object]:
	token = load_optional_token()
	if not token:
		return {"skipped": True, "reason": "No OAuth token available"}
	capture = capture_raw_lines(
		"/api/stream/event",
		token=token,
		accept="application/x-ndjson",
		read_timeout=read_timeout,
		max_duration=duration,
		max_lines=max_lines,
	)
	return {"capture": capture.to_dict()}


def main() -> int:
	parser = argparse.ArgumentParser(description="Probe Lichess NDJSON game or account streams")
	parser.add_argument("--game-id", help="8-character Lichess game ID for /api/stream/game/{id}")
	parser.add_argument("--account-events", action="store_true", help="Probe /api/stream/event")
	parser.add_argument("--duration", type=float, default=12.0)
	parser.add_argument("--read-timeout", type=float, default=10.0)
	parser.add_argument("--max-lines", type=int, default=40)
	parser.add_argument("--output", type=Path)
	args = parser.parse_args()

	out: dict[str, object] = {}
	if args.game_id:
		out["public_game_stream"] = probe_public_game_stream(
			args.game_id,
			duration=args.duration,
			read_timeout=args.read_timeout,
			max_lines=args.max_lines,
		)
	if args.account_events:
		out["account_events"] = probe_account_event_stream(
			duration=args.duration,
			read_timeout=args.read_timeout,
			max_lines=args.max_lines,
		)
	if not out:
		parser.error("Specify --game-id and/or --account-events")
	rendered = json.dumps(out, indent=2)
	if args.output:
		args.output.write_text(rendered, encoding="utf-8")
	else:
		print(rendered)
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
