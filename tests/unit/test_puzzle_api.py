from __future__ import annotations

import json
from urllib.parse import urlsplit

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import (
	AuthenticatedLichessClient,
	LichessClient,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse
from globalPlugins.accessibleLichess.accessible_lichess.puzzles.api import PuzzleApi
from globalPlugins.accessibleLichess.accessible_lichess.puzzles.theme_catalog import THEMES

PUZZLE = {
	"game": {"id": "g", "pgn": "1. e4 e5"},
	"puzzle": {"id": "p", "initialPly": 1, "solution": ["g1f3"], "themes": []},
}


def test_daily_uses_public_documented_endpoint() -> None:
	seen: list[str] = []
	client = LichessClient(transport=lambda url, *_: (seen.append(url), HTTPResponse(200, {}, json.dumps(PUZZLE).encode()))[1])
	puzzle = PuzzleApi(client).daily()
	assert puzzle.id == "p"
	assert urlsplit(seen[0]).path == "/api/puzzle/daily"


def test_next_uses_validated_filters_and_requires_authenticated_client() -> None:
	with pytest.raises(PermissionError):
		PuzzleApi(LichessClient()).next()
	seen: list[str] = []
	transport = lambda url, *_args, **_kwargs: (seen.append(url), HTTPResponse(200, {}, json.dumps(PUZZLE).encode()))[1]
	client = AuthenticatedLichessClient("test-token", transport=transport)
	assert PuzzleApi(LichessClient(), client).next(angle="fork", difficulty="harder").id == "p"
	assert "angle=fork" in seen[0] and "difficulty=harder" in seen[0]
	with pytest.raises(ValueError):
		PuzzleApi(LichessClient(), client).next(difficulty="expert")


def test_batch_fetches_a_bounded_personalized_pool() -> None:
	seen: list[str] = []
	def transport(url: str, *_args, **_kwargs) -> HTTPResponse:
		seen.append(url)
		return HTTPResponse(200, {}, json.dumps({"puzzles": [PUZZLE]}).encode())

	client = AuthenticatedLichessClient("test-token", transport=transport)
	puzzles = PuzzleApi(LichessClient(), client).batch(angle="fork", count=3, difficulty="harder")
	assert len(puzzles) == 1
	assert puzzles[0].angle == "fork"
	assert urlsplit(seen[0]).path == "/api/puzzle/batch/fork"
	assert "nb=3" in seen[0] and "difficulty=harder" in seen[0]


def test_result_post_uses_official_batch_payload() -> None:
	seen: list[tuple[str, str, bytes | None]] = []
	def transport(url: str, _timeout: float, _headers: dict[str, str], method: str, body: bytes | None) -> HTTPResponse:
		seen.append((url, method, body))
		return HTTPResponse(200, {}, b'{"rounds":[{"id":"p","win":true,"ratingDiff":3}]}')

	client = AuthenticatedLichessClient("test-token", transport=transport)
	result = PuzzleApi(LichessClient(), client).submit(angle="mix", puzzle_id="p", won=True, rated=True)
	assert result["rounds"][0]["ratingDiff"] == 3
	url, method, body = seen[0]
	assert urlsplit(url).path == "/api/puzzle/batch/mix"
	assert method == "POST"
	assert json.loads(body or b"{}") == {"solutions": [{"id": "p", "win": True, "rated": True}]}


def test_replay_reads_official_remaining_ids_shape() -> None:
	def transport(url: str, *_args, **_kwargs) -> HTTPResponse:
		assert urlsplit(url).path == "/api/puzzle/replay/30/mix"
		return HTTPResponse(200, {}, b'{"replay":{"days":30,"theme":"mix","nb":2,"remaining":["p1","p2"]}}')

	client = AuthenticatedLichessClient("test-token", transport=transport)
	assert PuzzleApi(LichessClient(), client).replay_ids() == ("p1", "p2")
	for days in (True, 1.5, 0):
		with pytest.raises(ValueError):
			PuzzleApi(LichessClient(), client).replay_ids(days=days)
		with pytest.raises(ValueError):
			PuzzleApi(LichessClient(), client).dashboard(days=days)


def test_published_theme_catalogue_has_unique_valid_api_angles() -> None:
	slugs = [theme["slug"] for theme in THEMES]
	assert "mix" in slugs
	assert len(slugs) >= 70
	assert len(slugs) == len(set(slugs))
	assert all(slug.isalnum() for slug in slugs)


def test_storm_dashboard_uses_the_public_documented_endpoint() -> None:
	seen: list[str] = []
	def transport(url: str, *_args, **_kwargs) -> HTTPResponse:
		seen.append(url)
		return HTTPResponse(200, {}, b'{"high":{"day":1,"week":2,"month":3,"allTime":4},"days":[]}')

	dashboard = PuzzleApi(LichessClient(transport=transport)).storm_dashboard("Alice", days=365)
	assert dashboard["high"]["allTime"] == 4
	assert urlsplit(seen[0]).path == "/api/storm/dashboard/Alice"
	assert "days=365" in seen[0]
	with pytest.raises(ValueError):
		PuzzleApi(LichessClient(transport=transport)).storm_dashboard("Alice", days=366)
	for username, days in (("A", 30), ("alice bob", 30), ("Alice", True)):
		with pytest.raises(ValueError):
			PuzzleApi(LichessClient(transport=transport)).storm_dashboard(username, days=days)


def test_racer_create_uses_documented_endpoint_and_validates_official_url() -> None:
	seen: list[tuple[str, str]] = []
	def transport(url: str, _timeout: float, _headers: dict[str, str], method: str, _body: bytes | None) -> HTTPResponse:
		seen.append((url, method))
		return HTTPResponse(200, {}, b'{"id":"race123","url":"https://lichess.org/racer/race123"}')

	api = PuzzleApi(LichessClient(), AuthenticatedLichessClient("test-token", transport=transport))
	assert api.racer_create()["id"] == "race123"
	assert seen == [("https://lichess.org/api/racer", "POST")]

	bad = PuzzleApi(
		LichessClient(),
		AuthenticatedLichessClient(
			"test-token",
			transport=lambda *_args, **_kwargs: HTTPResponse(
				200, {}, b'{"id":"race123","url":"https://example.com/racer/race123"}'
			),
		),
	)
	with pytest.raises(ValueError, match="invalid puzzle race data"):
		bad.racer_create()


def test_activity_supports_timestamp_pagination() -> None:
	class ActivityClient(AuthenticatedLichessClient):
		def iter_ndjson(self, path, cancel_event, **_kwargs):
			seen.append(path)
			return iter(({"date": 1_700_000_000_000, "win": True, "puzzle": {"id": "p"}},))

	seen: list[str] = []
	client = ActivityClient("test-token", transport=lambda *_args: HTTPResponse(200, {}, b""))
	rows = PuzzleApi(LichessClient(), client).activity(maximum=30, before=1_700_000_000_000)
	assert rows[0]["puzzle"]["id"] == "p"
	assert seen == ["/api/puzzle/activity?max=30&before=1700000000000"]
	with pytest.raises(ValueError):
		PuzzleApi(LichessClient(), client).activity(before=True)


def test_activity_supports_a_since_cursor_for_selected_history_period() -> None:
	seen: list[str] = []
	class ActivityClient(AuthenticatedLichessClient):
		def iter_ndjson(self, path, cancel_event, **_kwargs):
			seen.append(path)
			return iter(())

	client = ActivityClient("test-token", transport=lambda *_args: HTTPResponse(200, {}, b""))
	assert PuzzleApi(LichessClient(), client).activity(since=1_700_000_000_000) == ()
	assert seen == ["/api/puzzle/activity?max=100&since=1700000000000"]
	with pytest.raises(ValueError):
		PuzzleApi(LichessClient(), client).activity(since=True)
	for maximum in (True, 1.5, 0):
		with pytest.raises(ValueError):
			PuzzleApi(LichessClient(), client).activity(maximum=maximum)
