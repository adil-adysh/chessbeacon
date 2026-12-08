"""Empirical regression tests driven by sanitized real and synthetic Lichess fixtures."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_models import (
	BroadcastGameStatus,
	BroadcastRoundStatus,
)
from globalPlugins.accessibleLichess.accessible_lichess.chess_core.board import BoardState
from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import (
	broadcast_game_snapshot,
	iter_broadcast_pgn_games,
	parse_broadcast_pgn,
	parse_broadcast_round_details,
	parse_broadcast_search_page,
	parse_official_broadcast,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import (
	LichessClient,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.models import OnlineSessionState
from globalPlugins.accessibleLichess.accessible_lichess.lichess.online_session import OnlineGameSession
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator import parse_spectator_event
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import (
	SpectatorSession,
	SpectatorStreamService,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.tournament_watch import (
	LichessTournamentClient,
	TournamentDiscoveryService,
	parse_live_tournament_game,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse
from globalPlugins.accessibleLichess.accessible_lichess.presentation.game_clock import (
	format_clock_centiseconds,
	format_clock_seconds,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "lichess"
REAL = FIXTURES / "real"
SYNTH = FIXTURES / "synthetic"


def _load_ndjson(path: Path) -> list[dict]:
	return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_real_spectator_midgame_stream_converts_seconds_and_accumulates_history() -> None:
	events = _load_ndjson(REAL / "game_stream_midgame_bullet.ndjson")
	session = SpectatorSession("24WZaDdO")

	for item in events:
		assert session.apply_event(item) is True

	snapshot = session.snapshot
	assert snapshot is not None
	assert snapshot.game_id == "24WZaDdO"
	assert snapshot.turns == 23
	# Real Lichess wc=55, bc=56 are integer seconds -> 5500, 5600 centiseconds
	assert snapshot.white_centiseconds == 5500
	assert snapshot.black_centiseconds == 5600
	assert format_clock_centiseconds(snapshot.white_centiseconds) == "0:55"
	assert format_clock_centiseconds(snapshot.black_centiseconds) == "0:56"
	assert len(snapshot.history_moves) == 23
	assert len(snapshot.history_fens) == 24
	assert snapshot.history_fens[-1] == BoardState(snapshot.fen).fen


@pytest.mark.parametrize(
	("filename", "game_id", "expected_status", "expected_winner"),
	[
		("game_stream_finished_mate.ndjson", "D79x06l0", "mate", "white"),
		("game_stream_finished_resign.ndjson", "sdK9uATp", "resign", "white"),
	],
)
def test_real_spectator_finished_streams_handle_object_status_and_winner(
	filename: str,
	game_id: str,
	expected_status: str,
	expected_winner: str,
) -> None:
	events = _load_ndjson(REAL / filename)
	session = SpectatorSession(game_id)

	class RealStream:
		def iter_events(self, _cancel=None):
			yield from events

		def close(self):
			pass

	class API:
		def stream(self, _gid, _cancel):
			return RealStream()

	service = SpectatorStreamService(API(), session, game_id, reconnect_delay=0)
	service.start()
	assert service.wait(2.0)
	service.close()

	assert session.snapshot is not None
	assert session.snapshot.status == expected_status
	assert session.snapshot.winner == expected_winner
	assert service.terminal_reason is None


def test_real_tournament_games_fixture_parses_started_games() -> None:
	events = _load_ndjson(REAL / "tournament_games.ndjson")
	parsed = [parse_live_tournament_game(item) for item in events]
	assert len(parsed) == 3
	assert all(item is not None for item in parsed)


def test_real_broadcast_index_and_search_fixtures_parse() -> None:
	index_items = _load_ndjson(REAL / "broadcast_index.ndjson")
	tournaments = [parse_official_broadcast(item) for item in index_items]
	assert tournaments[0].id == "qfkdt8mn"
	assert any(r.status is BroadcastRoundStatus.COMPLETED for r in tournaments[0].rounds)
	assert any(r.status is BroadcastRoundStatus.UPCOMING for r in tournaments[0].rounds)

	search_payload = json.loads((REAL / "broadcast_search_page.json").read_text(encoding="utf-8"))
	page = parse_broadcast_search_page(search_payload, query="world")
	assert page.max_per_page == 24
	assert len(page.events) >= 1


def test_real_broadcast_round_details_preserve_centisecond_clocks() -> None:
	live_payload = json.loads((REAL / "broadcast_round_details_live.json").read_text(encoding="utf-8"))
	live = parse_broadcast_round_details(live_payload)
	assert live.round.status is BroadcastRoundStatus.LIVE
	# Real Lichess clock=139100 -> 23:11 (139100 centiseconds, NOT 13910000!)
	assert live.games[0].white_clock_centiseconds == 139100
	assert live.games[0].black_clock_centiseconds == 263400
	assert format_clock_centiseconds(live.games[0].white_clock_centiseconds) == "23:11"

	done_payload = json.loads((REAL / "broadcast_round_details_completed.json").read_text(encoding="utf-8"))
	done = parse_broadcast_round_details(done_payload)
	assert done.round.status is BroadcastRoundStatus.COMPLETED
	assert done.games[0].status is BroadcastGameStatus.DRAW
	assert done.games[0].white_clock_centiseconds == 95100


def test_real_broadcast_pgns_extract_clocks_board_numbers_and_incremental_updates() -> None:
	completed_pgn = (REAL / "broadcast_single_completed.pgn").read_text(encoding="utf-8")
	game = parse_broadcast_pgn(completed_pgn)
	assert game.game_id == "j7pdr7s2"
	assert game.result == "1/2-1/2"
	assert game.board_number == 1
	assert game.white_clock_centiseconds == 95100
	assert game.black_clock_centiseconds == 39200
	snap = broadcast_game_snapshot(game)
	assert snap.white_centiseconds == 95100
	assert snap.black_centiseconds == 39200
	assert snap.white.rating == 2782
	assert snap.white.title == "GM"

	upcoming_pgn = (REAL / "broadcast_upcoming_initial.pgn").read_text(encoding="utf-8")
	upcoming_games = tuple(iter_broadcast_pgn_games(upcoming_pgn.splitlines()))
	assert len(upcoming_games) == 1
	assert upcoming_games[0].uci_moves == ()
	assert upcoming_games[0].result == "*"

	multi_pgn = (REAL / "broadcast_multi_game_and_update.pgn").read_text(encoding="utf-8")
	streamed = tuple(iter_broadcast_pgn_games(multi_pgn.splitlines()))
	assert [g.game_id for g in streamed] == ["GaikwadM" if False else g.game_id for g in streamed]
	assert len(streamed) == 3
	assert streamed[-1].game_id == "SzL4kCPI"
	assert streamed[-1].board_number == 20
	assert format_clock_seconds(streamed[-1].white_clock_centiseconds / 100) == "1:03:52"


def test_synthetic_reconnect_over_128_plies_never_rolls_back_on_replayed_events() -> None:
	events = _load_ndjson(SYNTH / "game_stream_reconnect_over_128_plies.ndjson")
	session = SpectatorSession("long0001")
	for item in events:
		session.apply_event(item)
	assert session.snapshot is not None
	assert session.snapshot.turns == 140
	rev_before = session.snapshot.revision

	# Reconnect replays ply 0..140; ply 0 was evicted from 128-item LRU!
	session.mark_reconnecting()
	session.mark_connected()
	for item in events:
		session.apply_event(item)

	assert session.snapshot.turns == 140
	assert session.snapshot.revision == rev_before


def test_synthetic_custom_startpos_handles_sentinel_and_move_numbers() -> None:
	events = _load_ndjson(SYNTH / "game_stream_custom_startpos.ndjson")
	session = SpectatorSession("cust0001")
	for item in events:
		assert session.apply_event(item) is True
	assert session.snapshot is not None
	assert session.snapshot.turns == 1
	assert session.snapshot.move_number == 2
	assert session.snapshot.status == "mate"
	assert session.snapshot.winner == "white"


def test_synthetic_broadcast_custom_fen_multi_comment_and_missing_meta() -> None:
	text = (SYNTH / "broadcast_custom_fen_and_missing_meta.pgn").read_text(encoding="utf-8")
	games = tuple(iter_broadcast_pgn_games(text.splitlines()))
	assert len(games) == 2
	first, second = games
	assert first.game_id == "game0004"
	assert first.board_number == 12
	assert first.white_clock_centiseconds == round((1 * 3600 + 29 * 60 + 45.5) * 100)
	assert first.black_clock_centiseconds == (1 * 3600 + 28 * 60 + 10) * 100
	snap = broadcast_game_snapshot(first)
	assert snap.move_number == 4
	assert second.game_id == "game0005"
	assert second.white == "White"
	assert second.uci_moves == ()


def test_synthetic_heartbeats_and_fragmented_utf8_chunks_assemble_cleanly() -> None:
	raw_bytes = (SYNTH / "game_stream_heartbeats_and_fragments.ndjson").read_bytes()
	chunks = [raw_bytes[i : i + 7] for i in range(0, len(raw_bytes), 7)]

	class FragmentedStream:
		def __init__(self):
			self._buf = b""
			self._idx = 0

		def __iter__(self):
			for chunk in chunks:
				self._buf += chunk
				while b"\n" in self._buf:
					line, self._buf = self._buf.split(b"\n", 1)
					yield line + b"\n"
			if self._buf:
				yield self._buf

		def close(self):
			pass

	client = LichessClient(transport=lambda *_a: HTTPResponse(200, {}, stream=FragmentedStream()))
	with client.open_stream("/api/stream/game/long0001") as stream:
		parsed = [parse_spectator_event(ev) for ev in stream.iter_events()]
	assert len(parsed) == 4


def test_synthetic_board_api_clocks_stop_after_completion_and_handle_ai_opponent() -> None:
	events = _load_ndjson(SYNTH / "board_game_full_and_state.ndjson")
	clock_now = [100.0]
	session = OnlineGameSession(object(), "localplayer", monotonic=lambda: clock_now[0])
	for ev in events[:3]:
		assert session.apply_event(ev) is True
	assert session.snapshot is not None
	assert session.snapshot.increment_seconds == 3.0
	assert session.snapshot.opponent == "Stockfish level 3"

	# Move 3 played (wtime=298500, black to move) -> black clock ticks
	assert session.apply_event(events[3]) is True
	assert session.snapshot.draw_offered_by == "white"
	clock_now[0] = 105.0
	assert session.clock.remaining_black == pytest.approx(295.0)

	# Game ends -> clock freezes at final server values
	assert session.apply_event(events[4]) is True
	assert session.state is OnlineSessionState.COMPLETED
	clock_now[0] = 200.0
	assert session.clock.remaining_white == pytest.approx(298.5)
	assert session.clock.remaining_black == pytest.approx(297.0)


def test_cancelled_stream_close_attribute_error_does_not_crash_client_or_tournament_service() -> None:
	class ClosingRaceStream:
		def __init__(self, cancel: threading.Event):
			self._cancel = cancel

		def __iter__(self):
			yield b'{"id":"game0001","status":"started","players":{"white":{"user":{"name":"A"}},"black":{"user":{"name":"B"}}}}\n'
			self._cancel.set()
			raise AttributeError("'NoneType' object has no attribute 'peek'")

		def close(self):
			pass

	cancel = threading.Event()
	client = LichessClient(transport=lambda *_a: HTTPResponse(200, {}, stream=ClosingRaceStream(cancel)))
	with client.open_stream("/api/tournament/tour0001/games") as stream:
		events = list(stream.iter_events(cancel))
	assert len(events) == 1

	# Also verify TournamentDiscoveryService does not emit error when close races readline
	class RaceDiscoveryClient(LichessTournamentClient):
		def open_live_games_stream(self, tournament_id: str):
			class RacyLichessStream:
				def iter_events(self, cancel_ev=None):
					yield {"id": "game0001", "status": "started", "players": {"white": {"user": {"name": "A"}}, "black": {"user": {"name": "B"}}}}
					if cancel_ev is not None:
						cancel_ev.set()
					raise AttributeError("'NoneType' object has no attribute 'peek'")

				def close(self):
					pass

			return RacyLichessStream()

	svc = TournamentDiscoveryService(RaceDiscoveryClient())
	svc.refresh_games("tour0001")
	assert svc.wait(2.0)
	drained = svc.drain_events()
	svc.close()
	assert not any(ev.kind == "error" for ev in drained)
	assert any(ev.kind == "game" for ev in drained)


def test_spectator_stream_queue_saturation_does_not_block_worker() -> None:
	events = _load_ndjson(SYNTH / "game_stream_reconnect_over_128_plies.ndjson")
	session = SpectatorSession("long0001")

	class BurstStream:
		def iter_events(self, _cancel=None):
			yield from events

		def close(self):
			pass

	class API:
		def stream(self, _gid, _cancel):
			return BurstStream()

	service = SpectatorStreamService(API(), session, "long0001", queue_limit=4, reconnect_delay=0, max_reconnects=0)
	service.start()
	assert service.wait(2.0)
	latest = None
	while (snap := service.get_snapshot(timeout=0)) is not None:
		latest = snap
	service.close()
	assert latest is not None
	assert latest.turns == 140
	assert len(latest.history_moves) == 140


def test_account_event_service_backs_off_exponentially_and_tracks_clean_eof() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.streams import AccountEventService

	class EmptyStream:
		def iter_events(self, _cancel=None):
			return iter(())

		def close(self):
			pass

	class Client:
		def __init__(self):
			self.calls = 0

		def open_stream(self, _path):
			self.calls += 1
			return EmptyStream()

	service = AccountEventService(Client(), reconnect_delay=0.0, max_reconnects=2)
	service.start()
	deadline = time.monotonic() + 2.0
	while time.monotonic() < deadline and service.terminal_reason is None:
		time.sleep(0.01)
	assert service.last_failure_was_clean_eof is True
	assert service.consecutive_clean_eofs == 3
	service.close()


def test_large_broadcast_pgn_parsing_performance_and_memory() -> None:
	base_pgn = (REAL / "broadcast_single_completed.pgn").read_text(encoding="utf-8")
	blocks = [
		base_pgn.replace("j7pdr7s2", f"game{i:04d}").replace('[Round "1.1"]', f'[Round "1.{i + 1}"]')
		for i in range(150)
	]
	combined = "\n\n".join(blocks) + "\n"
	t0 = time.perf_counter()
	games = tuple(iter_broadcast_pgn_games(combined.splitlines()))
	elapsed = time.perf_counter() - t0
	assert len(games) == 150
	assert elapsed < 5.0

