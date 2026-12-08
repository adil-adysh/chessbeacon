"""Opt-in read-only live Lichess API tests.

Run explicitly with:
    $env:CHESSBEACON_LIVE_LICHESS_TESTS="1"; python -m pytest tests/integration/test_lichess_live_api.py
"""

from __future__ import annotations

import os
import threading

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import (
	LichessBroadcastClient,
	iter_broadcast_pgn_games,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import (
	AuthenticatedLichessClient,
	LichessClient,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.credentials import WindowsCredentialStore
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator import (
	LichessSpectator,
	parse_spectator_event,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.tournament_watch import (
	LichessTournamentClient,
)

pytestmark = pytest.mark.skipif(
	os.environ.get("CHESSBEACON_LIVE_LICHESS_TESTS") != "1",
	reason="Live Lichess API tests require CHESSBEACON_LIVE_LICHESS_TESTS=1",
)


def _optional_token() -> str | None:
	try:
		return WindowsCredentialStore().load()
	except Exception:  # noqa: BLE001 - live API test is optional without the Windows credential store
		return None


def test_live_arena_discovery_and_public_spectator_stream() -> None:
	tournament_client = LichessTournamentClient(timeout=10.0)
	tournaments = tournament_client.current_tournaments(force_refresh=True)
	standard = next((t for t in tournaments if (t.variant or "").casefold() == "standard"), None)
	if standard is None:
		pytest.skip("No active standard Arena tournament on Lichess right now")

	cancel = threading.Event()
	selected_game = None
	for game in tournament_client.live_games(standard.id, cancel):
		selected_game = game
		cancel.set()
		break
	if selected_game is None:
		pytest.skip("No currently started game found in active Arena tournament")

	spectator = LichessSpectator(timeout=10.0)
	stream_cancel = threading.Event()
	received = []
	with spectator.stream(selected_game.game_id, stream_cancel) as stream:
		for raw in stream.iter_events(stream_cancel):
			received.append(parse_spectator_event(raw))
			if len(received) >= 2:
				stream_cancel.set()
				break
	assert received, "Expected at least the initial spectator description"


def test_live_official_broadcast_discovery_and_pgn_export() -> None:
	public_client = LichessClient(timeout=10.0)
	token = _optional_token()
	auth_client = AuthenticatedLichessClient(token, timeout=10.0) if token else None
	broadcasts = LichessBroadcastClient(public_client, auth_client)

	cancel = threading.Event()
	official = broadcasts.list_official(cancel, force_refresh=True)
	assert official, "Expected at least one official broadcast"

	if auth_client is None:
		pytest.skip("No OAuth token in Credential Manager for authenticated broadcast checks")

	completed_round = next(
		(
			round_item
			for tour in official
			for round_item in tour.rounds
			if round_item.finished_at is not None
		),
		None,
	)
	if completed_round is None:
		pytest.skip("No completed official broadcast round found in top index")

	details = broadcasts.get_round(completed_round.id, force_refresh=True)
	assert details.round.id == completed_round.id
	pgn_games = broadcasts.get_round_pgn(completed_round.id, force_refresh=True)
	assert pgn_games
	assert all(g.game_id for g in pgn_games)
	assert iter_broadcast_pgn_games(pgn_games[0].pgn.splitlines())
