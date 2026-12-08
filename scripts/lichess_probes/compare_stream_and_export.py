"""Compare live stream positions against PGN and JSON exports on Lichess."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import capture_raw_lines, fetch_json, fetch_text, load_optional_token


def compare_game(game_id: str, *, duration: float = 5.0) -> dict[str, object]:
	stream = capture_raw_lines(
		f"/api/stream/game/{game_id}",
		accept="application/x-ndjson",
		read_timeout=duration,
		max_duration=duration,
		max_lines=20,
	)
	pgn_status, pgn_hdrs, pgn_text = fetch_text(
		f"/game/export/{game_id}",
		accept="application/x-chess-pgn",
	)
	json_status, json_hdrs, json_body = fetch_json(f"/game/export/{game_id}")
	return {
		"game_id": game_id,
		"stream": stream.to_dict(),
		"pgn_export": {"status": pgn_status, "headers": pgn_hdrs, "body": pgn_text},
		"json_export": {"status": json_status, "headers": json_hdrs, "body": json_body},
	}


def compare_broadcast_round(round_id: str, *, duration: float = 5.0) -> dict[str, object]:
	token = load_optional_token()
	detail_status, detail_hdrs, detail_body = fetch_json(f"/api/broadcast/-/-/{round_id}", token=token)
	pgn_status, pgn_hdrs, pgn_text = fetch_text(
		f"/api/broadcast/round/{round_id}.pgn?clocks=1",
		token=token,
		accept="application/x-chess-pgn",
	)
	pgn_noclk_status, _, pgn_noclk_text = fetch_text(
		f"/api/broadcast/round/{round_id}.pgn",
		token=token,
		accept="application/x-chess-pgn",
	)
	stream = capture_raw_lines(
		f"/api/stream/broadcast/round/{round_id}.pgn",
		token=token,
		accept="application/x-chess-pgn",
		read_timeout=duration,
		max_duration=duration,
		max_lines=300,
	)
	return {
		"round_id": round_id,
		"round_detail": {"status": detail_status, "headers": detail_hdrs, "body": detail_body},
		"round_pgn_clocks": {"status": pgn_status, "headers": pgn_hdrs, "body": pgn_text[:8000]},
		"round_pgn_no_clocks": {"status": pgn_noclk_status, "body": pgn_noclk_text[:4000]},
		"round_stream": stream.to_dict(),
	}


def main() -> int:
	parser = argparse.ArgumentParser(description="Compare Lichess streams against export endpoints")
	parser.add_argument("--game-id", help="8-character public game ID")
	parser.add_argument("--round-id", help="8-character broadcast round ID")
	parser.add_argument("--output", type=Path)
	args = parser.parse_args()

	out: dict[str, object] = {}
	if args.game_id:
		out["game_comparison"] = compare_game(args.game_id)
	if args.round_id:
		out["broadcast_comparison"] = compare_broadcast_round(args.round_id)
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
