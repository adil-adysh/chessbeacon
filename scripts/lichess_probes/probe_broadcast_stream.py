"""Probe Lichess official broadcast endpoints and round PGN streams."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import capture_raw_lines, fetch_json, fetch_text, load_optional_token


def probe_broadcast_round(
	round_id: str,
	*,
	tournament_id: str | None = None,
	duration: float = 15.0,
	read_timeout: float = 12.0,
	max_lines: int = 400,
	include_public_check: bool = True,
) -> dict[str, object]:
	token = load_optional_token()
	out: dict[str, object] = {"round_id": round_id, "has_token": bool(token)}

	if tournament_id:
		t_auth_status, t_auth_hdrs, t_auth_body = fetch_json(f"/api/broadcast/{tournament_id}", token=token)
		out["tournament_detail"] = {"status": t_auth_status, "headers": t_auth_hdrs, "body": t_auth_body}
		if include_public_check and token:
			t_pub_status, _, _ = fetch_json(f"/api/broadcast/{tournament_id}", token=None)
			out["tournament_detail_unauthenticated_status"] = t_pub_status

	r_status, r_hdrs, r_body = fetch_json(f"/api/broadcast/-/-/{round_id}", token=token)
	out["round_detail"] = {"status": r_status, "headers": r_hdrs, "body": r_body}
	if include_public_check and token:
		r_pub_status, _, _ = fetch_json(f"/api/broadcast/-/-/{round_id}", token=None)
		out["round_detail_unauthenticated_status"] = r_pub_status

	pgn_status, pgn_hdrs, pgn_body = fetch_text(
		f"/api/broadcast/round/{round_id}.pgn?clocks=1",
		token=token,
		accept="application/x-chess-pgn",
	)
	out["round_pgn_export"] = {
		"status": pgn_status,
		"headers": pgn_hdrs,
		"byte_len": len(pgn_body.encode("utf-8")),
		"body_preview": pgn_body[:4000],
	}

	stream_cap = capture_raw_lines(
		f"/api/stream/broadcast/round/{round_id}.pgn",
		token=token,
		accept="application/x-chess-pgn",
		read_timeout=read_timeout,
		max_duration=duration,
		max_lines=max_lines,
	)
	out["round_pgn_stream"] = stream_cap.to_dict()
	if include_public_check and token:
		pub_stream = capture_raw_lines(
			f"/api/stream/broadcast/round/{round_id}.pgn",
			token=None,
			accept="application/x-chess-pgn",
			read_timeout=4.0,
			max_duration=4.0,
			max_lines=20,
		)
		out["round_pgn_stream_unauthenticated"] = {
			"status_code": pub_stream.status_code,
			"headers": pub_stream.headers,
			"line_count": len(pub_stream.lines),
		}
	return out


def main() -> int:
	parser = argparse.ArgumentParser(description="Probe Lichess broadcast detail, PGN export, and stream")
	parser.add_argument("round_id", help="8-character broadcast round ID")
	parser.add_argument("--tournament-id", help="Optional 8-character broadcast tournament ID")
	parser.add_argument("--duration", type=float, default=15.0)
	parser.add_argument("--read-timeout", type=float, default=12.0)
	parser.add_argument("--max-lines", type=int, default=400)
	parser.add_argument("--output", type=Path)
	args = parser.parse_args()

	out = probe_broadcast_round(
		args.round_id,
		tournament_id=args.tournament_id,
		duration=args.duration,
		read_timeout=args.read_timeout,
		max_lines=args.max_lines,
	)
	rendered = json.dumps(out, indent=2)
	if args.output:
		args.output.write_text(rendered, encoding="utf-8")
	else:
		print(rendered)
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
