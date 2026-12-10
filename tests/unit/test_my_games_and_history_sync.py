from __future__ import annotations

import json
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	CompletedGameFilter,
	CompletedGameSort,
	validate_completed_game_id,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.my_games import MyGamesController
from globalPlugins.accessibleLichess.accessible_lichess.application.operations import OperationCoordinator
from globalPlugins.accessibleLichess.accessible_lichess.lichess.auth import LichessOAuth
from globalPlugins.accessibleLichess.accessible_lichess.lichess.game_history import (
	parse_user_game_ndjson_summary,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.gateway import LichessApiGateway
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streams import AccountEvent, AccountEventKind
from globalPlugins.accessibleLichess.accessible_lichess.lichess.sync_service import LichessPlatform
from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse
from globalPlugins.accessibleLichess.accessible_lichess.presentation.my_games import (
	describe_completed_game_details,
	format_completed_game_summary,
)


class MemoryCredentials:
	def __init__(self, value: str | None = "tok") -> None:
		self.value = value

	def load(self) -> str | None:
		return self.value

	def save(self, token: str) -> None:
		self.value = token

	def clear(self) -> None:
		self.value = None


def _ndjson_line(
	game_id: str,
	*,
	ts: int,
	white: str = "MeUser",
	black: str = "dala-1300",
	winner: str | None = "black",
	speed: str = "classical",
	rated: bool = True,
) -> str:
	obj = {
		"id": game_id,
		"rated": rated,
		"variant": "standard",
		"speed": speed,
		"perf": speed,
		"createdAt": ts - 120_000,
		"lastMoveAt": ts,
		"status": "mate" if winner else "draw",
		"players": {
			"white": {"user": {"name": white, "id": white.casefold()}, "rating": 1500},
			"black": {"user": {"name": black, "id": black.casefold()}, "rating": 1520},
		},
		"opening": {"eco": "C50", "name": "Italian Game"},
		"clock": {"initial": 1800, "increment": 0},
	}
	if winner:
		obj["winner"] = winner
	return json.dumps(obj)


def test_completed_game_id_validation_matches_the_wire_format() -> None:
	# The parser and the API accept exactly eight ASCII alphanumerics, so the
	# domain validator must not be laxer than they are.
	assert validate_completed_game_id(" abcd1234 ") == "abcd1234"
	accented = "abcdefg" + chr(0xE9)
	for invalid in ("short", accented, "abcdefg!", "abcd" + chr(0xE9) + "123"):
		try:
			validate_completed_game_id(invalid)
		except ValueError:
			continue
		raise AssertionError(f"{invalid!r} must be rejected")


def test_parse_user_game_ndjson_summary_and_concise_formatting() -> None:
	raw = json.loads(_ndjson_line("abcd1234", ts=1_701_800_000_000, white="dala-1300", black="MeUser", winner="black"))
	summary = parse_user_game_ndjson_summary(raw, account_username="MeUser", account_id="meuser")
	assert summary.user_color == "black"
	assert summary.user_result == "win"
	assert summary.opponent_name == "dala-1300"
	label = format_completed_game_summary(summary)
	assert "Against dala-1300." in label
	assert "Black." in label
	assert "Won." in label
	assert "Classical." in label
	assert "Rated." in label
	details = describe_completed_game_details(summary)
	assert "Italian Game" in details
	assert "1800 seconds" in details or "30 minutes" in details


def test_incremental_sync_boundary_overlap_older_pagination_and_game_finish(tmp_path: Path) -> None:
	db = tmp_path / "my_games.redb"
	user_game_calls: list[dict[str, str]] = []
	pgn_calls: list[str] = []
	games_batch = [
		_ndjson_line("game0003", ts=3000, black="OpponentC"),
		_ndjson_line("game0002", ts=3000, black="OpponentB"),  # identical boundary timestamp!
	]
	older_batch = [
		_ndjson_line("game0002", ts=3000, black="OpponentB"),  # overlaps with boundary
		_ndjson_line("game0001", ts=1000, black="OpponentA"),
	]
	newer_batch = [
		_ndjson_line("game0004", ts=4000, black="OpponentD"),
		_ndjson_line("game0003", ts=3000, black="OpponentC"),
	]
	phase = ["initial"]

	def transport(url: str, timeout: float, headers: dict, method: str = "GET", body: bytes | None = None) -> HTTPResponse:
		if url.endswith("/api/token/test"):
			return HTTPResponse(200, {}, b'{"tok":{"userId":"meuser","scopes":"board:play,challenge:read,challenge:write,study:read"}}')
		if url.endswith("/api/account"):
			return HTTPResponse(200, {}, b'{"id":"meuser","username":"MeUser"}')
		if "/api/games/user/" in url:
			q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
			user_game_calls.append(q)
			if "until" in q:
				return HTTPResponse(200, {}, ("\n".join(older_batch) + "\n").encode("utf-8"))
			lines = games_batch if phase[0] == "initial" else newer_batch
			return HTTPResponse(200, {}, ("\n".join(lines) + "\n").encode("utf-8"))
		if url.startswith("https://lichess.org/game/export/game0005"):
			return HTTPResponse(200, {}, _ndjson_line("game0005", ts=5000, black="LiveOpp").encode("utf-8"))
		if url.startswith("https://lichess.org/game/export/game0003"):
			pgn_calls.append(url)
			return HTTPResponse(200, {}, b'[Event "G3"]\n[Site "https://lichess.org/game0003"]\n\n1. e4 e5 *\n')
		if url.startswith("https://lichess.org/api/account/playing"):
			return HTTPResponse(200, {}, b'{"nowPlaying":[]}')
		if url.endswith("/api/challenge"):
			return HTTPResponse(200, {}, b'{"in":[],"out":[]}')
		return HTTPResponse(404, {}, b"")

	now = [100.0]
	gateway = LichessApiGateway(transport=transport, clock=lambda: now[0])
	platform = LichessPlatform(
		db_path=db,
		oauth=LichessOAuth("chessbeacon-nvda", MemoryCredentials("tok"), transport=transport),
		active_game_guard=MemoryCredentials(None),
		gateway=gateway,
		clock=lambda: now[0],
		wall_clock=lambda: now[0],
	)
	platform.completed_games._initial_batch_size = 2
	try:
		assert platform.account_service.restore_saved_account().is_verified
		platform.completed_games.refresh_recent(force=True)
		deadline = threading.Event()
		for _ in range(100):
			if len(platform.completed_games.snapshot().items) >= 2 and not platform.completed_games.snapshot().refresh_in_progress:
				break
			deadline.wait(0.02)
		assert [g.game_id for g in platform.completed_games.query()] == ["game0002", "game0003"]

		# Load older games using until cursor; boundary duplicate game0002 is deduplicated cleanly.
		platform.completed_games.load_older(batch_size=2)
		for _ in range(100):
			if len(platform.completed_games.snapshot().items) >= 3 and not platform.completed_games.snapshot().refresh_in_progress:
				break
			deadline.wait(0.02)
		assert [g.game_id for g in platform.completed_games.query()] == ["game0002", "game0003", "game0001"]

		# Incremental refresh picks up game0004 using since overlap.
		phase[0] = "newer"
		now[0] += 300.0
		platform.completed_games.refresh_recent(force=True)
		for _ in range(100):
			if len(platform.completed_games.snapshot().items) >= 4 and not platform.completed_games.snapshot().refresh_in_progress:
				break
			deadline.wait(0.02)
		assert [g.game_id for g in platform.completed_games.query()] == ["game0004", "game0002", "game0003", "game0001"]
		assert "since" in user_game_calls[-1]

		# GAME_FINISH event inserts game0005 automatically.
		platform.completed_games._on_account_event(
			AccountEvent(AccountEventKind.GAME_FINISH, "game0005", {"type": "gameFinish", "game": {"id": "game0005"}}, "fp")
		)
		for _ in range(100):
			if len(platform.completed_games.snapshot().items) >= 5:
				break
			deadline.wait(0.02)
		assert platform.completed_games.query()[0].game_id == "game0005"

		# PGN caching avoids repeated downloads for the same game.
		pgn1 = platform.game_exports.fetch_pgn("game0003", account_id="meuser")
		pgn2 = platform.game_exports.fetch_pgn("game0003", account_id="meuser")
		assert pgn1 == pgn2
		assert len(pgn_calls) == 1

		# MyGamesController filters locally without HTTP and formats completeness clearly.
		class SyncExec:
			def submit(self, work, done):
				try:
					res = work()
				except (ValueError, RuntimeError, OSError) as err:
					done(None, err)
				else:
					done(res, None)

		ctrl = MyGamesController(
			platform.account_service,
			platform.completed_games,
			platform.game_exports,
			OperationCoordinator("test-my-games"),
			SyncExec(),
		)
		ctrl.set_filter(CompletedGameFilter(opponent_query="OpponentB"))
		assert [g.game_id for g in ctrl.state().visible_games] == ["game0002"]
		ctrl.set_filter(CompletedGameFilter(opponent_query="NoSuchOpponent"))
		msg = ctrl.search_completeness_message()
		assert "downloaded games" in msg
		ctrl.set_filter(CompletedGameFilter())
		ctrl.set_sort(CompletedGameSort.OLDEST)
		assert ctrl.state().visible_games[0].game_id == "game0001"
		ctrl.close()
	finally:
		platform.close()
