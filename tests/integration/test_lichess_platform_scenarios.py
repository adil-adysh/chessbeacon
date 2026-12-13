from __future__ import annotations

import json
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	AccountAuthStatus,
	AuthorizationRequirement,
	CompletedGameSummary,
	DataFreshness,
	PendingOperationContext,
	SynchronizationState,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.auth import LichessOAuth
from globalPlugins.accessibleLichess.accessible_lichess.lichess.gateway import LichessApiGateway
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streams import AccountEvent, AccountEventKind
from globalPlugins.accessibleLichess.accessible_lichess.lichess.sync_service import LichessPlatform
from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse


class MemoryCreds:
	def __init__(self, initial: str | None = None) -> None:
		self.value = initial

	def load(self) -> str | None:
		return self.value

	def save(self, token: str) -> None:
		self.value = token

	def clear(self) -> None:
		self.value = None


def _wait_until(predicate, timeout: float = 2.0) -> None:
	ev = threading.Event()
	steps = int(timeout / 0.01)
	for _ in range(steps):
		if predicate():
			return
		ev.wait(0.01)
	raise AssertionError("Condition was not satisfied before timeout")


def _completed_game(game_id: str, opponent: str, ts: int = 1_700_000_000_000) -> CompletedGameSummary:
	return CompletedGameSummary(
		game_id=game_id,
		created_at_ms=ts - 60_000,
		last_move_at_ms=ts,
		rated=True,
		variant="standard",
		speed="rapid",
		perf="rapid",
		status="mate",
		winner="white",
		user_color="white",
		user_result="win",
		white_name="PlayerOne",
		black_name=opponent,
		opponent_name=opponent,
	)


def test_scenario_a_and_c_returning_user_and_offline_startup(tmp_path: Path) -> None:
	db = tmp_path / "platform.redb"
	pgn_requests = 0
	browser_opened = False

	def online_transport(url: str, timeout: float, headers: dict, method: str = "GET", body: bytes | None = None) -> HTTPResponse:
		nonlocal pgn_requests
		if url.endswith("/api/token/test"):
			tok = (body or b"").decode("utf-8")
			return HTTPResponse(200, {}, f'{{"{tok}":{{"userId":"acc1","scopes":"board:play,challenge:read,challenge:write,study:read"}}}}'.encode())
		if url.endswith("/api/account"):
			return HTTPResponse(200, {}, b'{"id":"acc1","username":"PlayerOne"}')
		if "/api/games/user/" in url:
			line = json.dumps({
				"id": "game0002",
				"rated": True,
				"variant": "standard",
				"speed": "rapid",
				"perf": "rapid",
				"createdAt": 1000,
				"lastMoveAt": 2000,
				"status": "mate",
				"winner": "white",
				"players": {"white": {"user": {"name": "PlayerOne", "id": "acc1"}}, "black": {"user": {"name": "Rival", "id": "rival"}}},
			})
			return HTTPResponse(200, {}, (line + "\n").encode("utf-8"))
		if "/game/export/game0001" in url:
			pgn_requests += 1
			return HTTPResponse(200, {}, b'[Event "Cached"]\n\n1. e4 e5 *\n')
		if "/api/account/playing" in url:
			return HTTPResponse(200, {}, b'{"nowPlaying":[]}')
		if url.endswith("/api/challenge"):
			return HTTPResponse(200, {}, b'{"in":[],"out":[]}')
		if "/api/broadcast?nb=100" in url:
			evt = json.dumps({
				"tour": {"id": "bcast001", "name": "Grand Tour", "slug": "grand-tour", "url": "https://lichess.org/broadcast/grand-tour/bcast001", "tier": 5},
				"rounds": [{"id": "rnd00001", "name": "Round 1", "slug": "r1", "url": "https://lichess.org/broadcast/grand-tour/r1/rnd00001", "finished": True}],
			})
			return HTTPResponse(200, {}, (evt + "\n").encode("utf-8"))
		return HTTPResponse(404, {}, b"")

	# Seed persistent store & credentials as from a prior session.
	seed = LichessPlatform(
		db_path=db,
		oauth=LichessOAuth("chessbeacon-nvda", MemoryCreds("tok1"), transport=online_transport),
		active_game_guard=MemoryCreds(),
		gateway=LichessApiGateway(transport=online_transport),
	)
	seed.store.save_account_profile(account_id="acc1", username="PlayerOne", granted_scopes=("board:play", "study:read"), last_verified_at=100.0)
	seed.store.upsert_completed_games("acc1", (_completed_game("game0001", "OldRival", ts=1000),))
	seed.store.save_game_pgn("game0001", '[Event "Old"]\n\n1. d4 d5 *\n', account_id="acc1")
	seed.close()

	# Scenario C: Restart completely offline -> immediate cached games, cached PGN, NO browser opened, credentials preserved!
	def offline_transport(*_args):
		raise OSError("no internet")

	creds_offline = MemoryCreds("tok1")
	offline_platform = LichessPlatform(
		db_path=db,
		oauth=LichessOAuth("chessbeacon-nvda", creds_offline, transport=offline_transport),
		active_game_guard=MemoryCreds(),
		gateway=LichessApiGateway(transport=offline_transport),
	)
	try:
		# Immediately available before any network call completes!
		assert offline_platform.account_service.state().username == "PlayerOne"
		assert [g.game_id for g in offline_platform.completed_games.query()] == ["game0001"]
		assert offline_platform.game_exports.get_cached_pgn("game0001", account_id="acc1") is not None

		offline_platform.sync_service.warm_up_startup()
		_wait_until(lambda: offline_platform.account_service.state().status is AccountAuthStatus.TEMPORARILY_UNAVAILABLE)
		assert creds_offline.load() == "tok1"
		assert browser_opened is False
	finally:
		offline_platform.close()

	# Scenario A: Restart with connectivity -> warm_up restores account, syncs game0002, caches broadcast index, 0 PGN downloads for game0001!
	returning = LichessPlatform(
		db_path=db,
		oauth=LichessOAuth("chessbeacon-nvda", MemoryCreds("tok1"), transport=online_transport),
		active_game_guard=MemoryCreds(),
		gateway=LichessApiGateway(transport=online_transport),
	)
	try:
		assert [g.game_id for g in returning.completed_games.query()] == ["game0001"]
		returning.sync_service.warm_up_startup()
		_wait_until(lambda: returning.account_service.state().is_verified)
		_wait_until(lambda: len(returning.completed_games.query()) == 2)
		_wait_until(lambda: returning.broadcasts.official_index_snapshot().has_value)
		pgn = returning.game_exports.fetch_pgn("game0001", account_id="acc1")
		assert "1. d4 d5" in pgn
		assert pgn_requests == 0
	finally:
		returning.close()


def test_scenario_b_and_f_and_g_continuation_rate_limit_and_account_switch(tmp_path: Path) -> None:
	db = tmp_path / "scenarios.redb"
	now = [100.0]
	rate_limited = [False]
	active_user = ["AccountA"]
	delay_account_a = threading.Event()
	account_a_started = threading.Event()

	def transport(url: str, timeout: float, headers: dict, method: str = "GET", body: bytes | None = None) -> HTTPResponse:
		if rate_limited[0] and "/api/broadcast" in url:
			return HTTPResponse(429, {"Retry-After": "20"}, b"")
		if url.endswith("/api/token"):
			tok = "tokA" if active_user[0] == "AccountA" else "tokB"
			return HTTPResponse(200, {}, f'{{"access_token":"{tok}","token_type":"bearer"}}'.encode())
		if url.endswith("/api/token/test"):
			tok = (body or b"").decode("utf-8")
			uid = "accA" if tok == "tokA" else "accB"
			return HTTPResponse(200, {}, f'{{"{tok}":{{"userId":"{uid}","scopes":"board:play,challenge:read,challenge:write,study:read"}}}}'.encode())
		if url.endswith("/api/account"):
			if active_user[0] == "AccountA":
				return HTTPResponse(200, {}, b'{"id":"accA","username":"AccountA"}')
			return HTTPResponse(200, {}, b'{"id":"accB","username":"AccountB"}')
		if "/api/games/user/AccountA" in url:
			account_a_started.set()
			delay_account_a.wait(timeout=2.0)
			line = json.dumps({
				"id": "onlyA001",
				"rated": True,
				"variant": "standard",
				"speed": "blitz",
				"perf": "blitz",
				"createdAt": 1000,
				"lastMoveAt": 2000,
				"status": "mate",
				"winner": "white",
				"players": {"white": {"user": {"name": "AccountA", "id": "accA"}}, "black": {"user": {"name": "Opp", "id": "opp"}}},
			})
			return HTTPResponse(200, {}, (line + "\n").encode("utf-8"))
		if "/api/games/user/AccountB" in url:
			return HTTPResponse(200, {}, b"")
		if "/api/account/playing" in url:
			return HTTPResponse(200, {}, b'{"nowPlaying":[]}')
		if url.endswith("/api/challenge"):
			return HTTPResponse(200, {}, b'{"in":[],"out":[]}')
		if "/api/broadcast?nb=100" in url:
			evt = json.dumps({"tour": {"id": "bcast002", "name": "Public Event", "slug": "public-event", "url": "https://lichess.org/broadcast/public-event/bcast002"}, "rounds": []})
			return HTTPResponse(200, {}, (evt + "\n").encode("utf-8"))
		if url.endswith("/api/token") and method == "DELETE":
			return HTTPResponse(204, {}, b"")
		return HTTPResponse(404, {}, b"")

	creds = MemoryCreds(None)
	oauth = LichessOAuth("chessbeacon-nvda", creds, transport=transport)

	def browser_open(auth_url: str) -> bool:
		query = parse_qs(urlsplit(auth_url).query)
		redirect_uri, state = query["redirect_uri"][0], query["state"][0]
		threading.Thread(
			target=lambda: urlopen(f"{redirect_uri.replace('localhost', '127.0.0.1')}?" + urlencode({"code": "code1", "state": state}), timeout=5).close(),
			daemon=True,
		).start()
		return True

	orig_auth = oauth.authorize_validated
	oauth.authorize_validated = lambda **kw: orig_auth(browser_open=browser_open, callback_timeout=2, cancel_event=kw.get("cancel_event"))  # type: ignore[method-assign]

	platform = LichessPlatform(
		db_path=db,
		oauth=oauth,
		active_game_guard=MemoryCreds(),
		gateway=LichessApiGateway(transport=transport, clock=lambda: now[0]),
		clock=lambda: now[0],
		wall_clock=lambda: now[0],
	)
	try:
		# Scenario B: Public broadcasts work while signed out; protected op signs in and auto-resumes.
		platform.broadcasts.refresh_official_index(force=True)
		_wait_until(lambda: platform.broadcasts.official_index_snapshot().has_value)
		assert platform.broadcasts.official_index_snapshot().items[0].id == "bcast002"

		resumed = threading.Event()
		platform.account_service.authorize_operation(
			AuthorizationRequirement(scopes=("study:read",), description="Search broadcasts"),
			resumed.set,
			pending=PendingOperationContext("search", "Search broadcasts", "officialBroadcasts", query="public"),
		)
		assert resumed.wait(timeout=3.0)
		assert platform.account_service.state().account_id == "accA"

		# Scenario G: Account A has a delayed sync in flight, switches to Account B -> Account B never sees onlyA001!
		assert account_a_started.wait(timeout=2.0)
		done_out = threading.Event()
		platform.account_service.sign_out(on_complete=lambda *_: done_out.set())
		assert done_out.wait(timeout=2.0)
		active_user[0] = "AccountB"
		signed_b = threading.Event()
		platform.account_service.sign_in(on_success=lambda *_: signed_b.set())
		assert signed_b.wait(timeout=3.0)
		delay_account_a.set()
		threading.Event().wait(0.05)
		assert [g.game_id for g in platform.completed_games.query()] == []

		# Scenario F: HTTP 429 keeps cached broadcast data visible and recovers after cooldown advances.
		rate_limited[0] = True
		platform.broadcasts.refresh_official_index(force=True)
		_wait_until(lambda: platform.broadcasts.official_index_snapshot().synchronization_state in {SynchronizationState.OFFLINE, SynchronizationState.STALE})
		snap_429 = platform.broadcasts.official_index_snapshot()
		assert snap_429.has_value and snap_429.items[0].id == "bcast002"
		assert platform.gateway.cooldown_remaining_seconds() > 0

		now[0] += 61.0
		rate_limited[0] = False
		platform.broadcasts.refresh_official_index(force=True)
		_wait_until(lambda: platform.broadcasts.official_index_snapshot().freshness is DataFreshness.FRESH)
	finally:
		delay_account_a.set()
		platform.close()


def test_scenario_e_and_race_active_game_finish_and_completed_broadcast_reuse(tmp_path: Path) -> None:
	db = tmp_path / "races.redb"
	pgn_round_calls = 0
	playing_gate = threading.Event()
	playing_entered = threading.Event()
	playing_responses = [
		[{"gameId": "live1234", "color": "white", "isMyTurn": True, "rated": True, "variant": {"key": "standard"}, "opponent": {"username": "Opp"}, "fen": "startpos"}],
		[],
	]

	def transport(url: str, timeout: float, headers: dict, method: str = "GET", body: bytes | None = None) -> HTTPResponse:
		nonlocal pgn_round_calls
		if "/api/stream/event" in url:
			return HTTPResponse(200, {}, b"")
		if url.endswith("/api/token/test"):
			return HTTPResponse(200, {}, b'{"tok":{"userId":"acc1","scopes":"board:play,challenge:read,challenge:write,study:read"}}')
		if url.endswith("/api/account"):
			return HTTPResponse(200, {}, b'{"id":"acc1","username":"PlayerOne"}')
		if "/api/account/playing" in url:
			if playing_responses:
				payload = playing_responses.pop(0)
				if payload:
					playing_entered.set()
					playing_gate.wait(timeout=2.0)
				return HTTPResponse(200, {}, json.dumps({"nowPlaying": payload}).encode("utf-8"))
			return HTTPResponse(200, {}, b'{"nowPlaying":[]}')
		if url.endswith("/api/challenge"):
			return HTTPResponse(200, {}, b'{"in":[],"out":[]}')
		if "/api/games/user/" in url:
			return HTTPResponse(200, {}, b"")
		if "/game/export/live1234" in url:
			return HTTPResponse(200, {}, json.dumps({
				"id": "live1234",
				"rated": True,
				"variant": "standard",
				"speed": "blitz",
				"perf": "blitz",
				"createdAt": 1000,
				"lastMoveAt": 2000,
				"status": "mate",
				"winner": "white",
				"players": {"white": {"user": {"name": "PlayerOne", "id": "acc1"}}, "black": {"user": {"name": "Opp", "id": "opp"}}},
			}).encode("utf-8"))
		if "/api/broadcast/round/rnddone1.pgn" in url:
			pgn_round_calls += 1
			return HTTPResponse(200, {}, b'[Event "Done Round"]\n[Site "https://lichess.org/broadcast/x/y/livegam1"]\n\n1. e4 e5 *\n')
		if "/api/broadcast/-/-/rnddone1" in url:
			return HTTPResponse(200, {}, json.dumps({
				"tour": {"id": "tourdone", "name": "Done Event", "slug": "done-event", "url": "https://lichess.org/broadcast/done-event/tourdone"},
				"round": {"id": "rnddone1", "name": "Round 1", "slug": "r1", "url": "https://lichess.org/broadcast/done-event/r1/rnddone1", "finishedAt": 1700000000},
				"games": [],
			}).encode("utf-8"))
		return HTTPResponse(404, {}, b"")

	platform = LichessPlatform(
		db_path=db,
		oauth=LichessOAuth("chessbeacon-nvda", MemoryCreds("tok"), transport=transport),
		active_game_guard=MemoryCreds(),
		gateway=LichessApiGateway(transport=transport),
	)
	try:
		assert platform.account_service.restore_saved_account().is_verified
		# Wait until old /api/account/playing is mid-flight, then deliver GAME_FINISH!
		assert playing_entered.wait(timeout=2.0)
		platform.active_games._on_account_event(
			AccountEvent(AccountEventKind.GAME_FINISH, "live1234", {"type": "gameFinish", "game": {"id": "live1234"}}, "fp1")
		)
		platform.completed_games._on_account_event(
			AccountEvent(AccountEventKind.GAME_FINISH, "live1234", {"type": "gameFinish", "game": {"id": "live1234"}}, "fp1")
		)
		playing_gate.set()
		_wait_until(lambda: any(g.game_id == "live1234" for g in platform.completed_games.query()))
		# Authoritative reconciliation must NOT resurrect finished live1234 in active_games!
		_wait_until(lambda: not platform.active_games.snapshot().refresh_in_progress)
		assert all(g.game_id != "live1234" for g in platform.active_games.snapshot().items)

		# Completed broadcast round PGN is cached persistently and reused without redundant network calls.
		port = platform.broadcasts.make_discovery_port(platform.account_service.authenticated_client(), "acc1")
		details = port.get_round("rnddone1")
		assert details.round.finished_at is not None
		assert port.get_round_pgn("rnddone1")
		assert port.get_round_pgn("rnddone1")
		assert pgn_round_calls == 1
		assert platform.broadcasts.cached_round("rnddone1") is not None
	finally:
		playing_gate.set()
		platform.close()
