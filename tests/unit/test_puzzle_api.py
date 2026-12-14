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

PUZZLE = {
	"game": {"id": "g", "pgn": "1. e4 e5"},
	"puzzle": {"id": "p", "initialPly": 2, "solution": ["g1f3"], "themes": []},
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
