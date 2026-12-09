"""Compare two public broadcast clock snapshots without modifying a game."""

from __future__ import annotations

import argparse
import json
import time
from urllib.request import Request, urlopen


def sample_round(round_id: str) -> dict:
	request = Request(
		f"https://lichess.org/api/broadcast/-/-/{round_id}",
		headers={"Accept": "application/json", "User-Agent": "ChessBeacon clock probe"},
	)
	with urlopen(request, timeout=15) as response:
		payload = json.loads(response.read())
	if not isinstance(payload, dict) or not isinstance(payload.get("games"), list):
		raise TypeError("Lichess returned an invalid broadcast round response")
	return payload


def selected_game(payload: dict, game_id: str | None) -> dict:
	games = [game for game in payload["games"] if isinstance(game, dict)]
	game = next((item for item in games if item.get("id") == game_id), None) if game_id else None
	if game is None and games and game_id is None:
		game = games[0]
	if game is None:
		raise ValueError(f"No game {game_id or ''} found in this round")
	players = game.get("players", [])
	clocks = [
		player.get("clock") if isinstance(player, dict) and isinstance(player.get("clock"), (int, float)) else None
		for player in players[:2]
	]
	clocks.extend([None] * (2 - len(clocks)))
	return {
		"game_id": game.get("id"),
		"status": game.get("status"),
		"fen": game.get("fen"),
		"last_move": game.get("lastMove"),
		"clock_values_raw": clocks,
		"think_time_raw": game.get("thinkTime"),
	}


def main() -> int:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--round-id", required=True, help="Public eight-character Lichess broadcast round ID")
	parser.add_argument("--game-id", help="Optional game ID from that round (defaults to the first game)")
	parser.add_argument("--interval", type=float, default=10, help="Seconds between exactly two snapshots (minimum 10)")
	args = parser.parse_args()
	if len(args.round_id) != 8 or not args.round_id.isalnum():
		parser.error("--round-id must be an eight-character Lichess ID")
	if args.interval < 10:
		parser.error("--interval must be at least 10 seconds to keep this probe conservative")
	first = selected_game(sample_round(args.round_id), args.game_id)
	started = time.monotonic()
	time.sleep(args.interval)
	second = selected_game(sample_round(args.round_id), args.game_id)
	print(
		json.dumps(
			{
				"round_id": args.round_id,
				"sample_interval_seconds": round(time.monotonic() - started, 2),
				"sample_count": 2,
				"samples": [first, second],
				"clock_values_changed": first["clock_values_raw"] != second["clock_values_raw"],
				"think_time_changed": first["think_time_raw"] != second["think_time_raw"],
				"note": "Raw fields only; this probe does not infer units or the running side.",
			},
			indent=2,
		)
	)
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
