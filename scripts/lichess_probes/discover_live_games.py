"""Discover currently active Arena tournaments, live games, and official broadcasts."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import capture_raw_lines, fetch_json, load_optional_token


def discover(
	*,
	tournament_limit: int = 5,
	games_per_tournament: int = 5,
	broadcast_limit: int = 15,
	use_token: bool = True,
) -> dict[str, object]:
	token = load_optional_token() if use_token else None
	t_status, t_headers, t_body = fetch_json("/api/tournament")
	started = t_body.get("started", []) if isinstance(t_body, dict) else []
	created = t_body.get("created", []) if isinstance(t_body, dict) else []
	finished = t_body.get("finished", []) if isinstance(t_body, dict) else []

	tournaments_out = []
	for t in started[:tournament_limit]:
		tid = t.get("id")
		if not isinstance(tid, str):
			continue
		cap = capture_raw_lines(
			f"/api/tournament/{tid}/games?moves=false&tags=true",
			max_duration=4.0,
			max_lines=max(10, games_per_tournament * 2),
		)
		parsed_games = []
		for entry in cap.lines:
			if entry["empty"]:
				continue
			try:
				obj = json.loads(entry["raw"])
			except json.JSONDecodeError:
				continue
			parsed_games.append(
				{
					"id": obj.get("id"),
					"status": obj.get("status"),
					"variant": obj.get("variant"),
					"speed": obj.get("speed"),
					"rated": obj.get("rated"),
					"keys": sorted(obj.keys()),
				}
			)
		tournaments_out.append(
			{
				"id": tid,
				"fullName": t.get("fullName"),
				"variant": t.get("variant"),
				"nbPlayers": t.get("nbPlayers"),
				"games_stream_status": cap.status_code,
				"games_stream_headers": cap.headers,
				"sample_games": parsed_games[:games_per_tournament],
			}
		)

	b_cap = capture_raw_lines(
		f"/api/broadcast?nb={broadcast_limit}",
		max_duration=6.0,
		max_lines=broadcast_limit + 5,
	)
	broadcasts_out = []
	for entry in b_cap.lines:
		if entry["empty"]:
			continue
		try:
			obj = json.loads(entry["raw"])
		except json.JSONDecodeError:
			continue
		tour = obj.get("tour", {}) if isinstance(obj.get("tour"), dict) else {}
		rounds = obj.get("rounds", []) if isinstance(obj.get("rounds"), list) else []
		broadcasts_out.append(
			{
				"tour_id": tour.get("id"),
				"tour_name": tour.get("name"),
				"defaultRoundId": obj.get("defaultRoundId"),
				"round_count": len(rounds),
				"live_rounds": [
					{"id": r.get("id"), "name": r.get("name"), "ongoing": r.get("ongoing")}
					for r in rounds
					if r.get("ongoing")
				],
				"completed_rounds": [
					{"id": r.get("id"), "name": r.get("name"), "finishedAt": r.get("finishedAt")}
					for r in rounds
					if r.get("finishedAt") is not None
				][:3],
			}
		)

	account_info = None
	if token:
		a_status, a_headers, _a_body = fetch_json("/api/account", token=token)
		p_status, _p_headers, p_body = fetch_json("/api/account/playing?nb=10", token=token)
		account_info = {
			"account_status": a_status,
			"scopes": a_headers.get("X-OAuth-Scopes"),
			"playing_status": p_status,
			"nowPlaying_count": len(p_body.get("nowPlaying", [])) if isinstance(p_body, dict) else None,
		}

	return {
		"tournament_endpoint": {
			"status": t_status,
			"headers": t_headers,
			"started_count": len(started),
			"created_count": len(created),
			"finished_count": len(finished),
		},
		"tournaments": tournaments_out,
		"broadcast_index": {
			"status": b_cap.status_code,
			"headers": b_cap.headers,
			"eof": b_cap.eof_reached,
			"broadcasts": broadcasts_out,
		},
		"account": account_info,
	}


def main() -> int:
	parser = argparse.ArgumentParser(description="Discover live Lichess tournaments, games, and broadcasts")
	parser.add_argument("--tournaments", type=int, default=3)
	parser.add_argument("--games", type=int, default=5)
	parser.add_argument("--broadcasts", type=int, default=15)
	parser.add_argument("--no-auth", action="store_true")
	parser.add_argument("--output", type=Path)
	args = parser.parse_args()

	result = discover(
		tournament_limit=args.tournaments,
		games_per_tournament=args.games,
		broadcast_limit=args.broadcasts,
		use_token=not args.no_auth,
	)
	rendered = json.dumps(result, indent=2)
	if args.output:
		args.output.write_text(rendered, encoding="utf-8")
	else:
		print(rendered)
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
