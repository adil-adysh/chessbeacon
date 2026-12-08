from __future__ import annotations

import threading

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator import (
	LichessSpectator,
	parse_game_id,
	parse_spectator_event,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse


def test_game_id_parser_accepts_ids_and_supported_lichess_urls() -> None:
	assert parse_game_id("abcd1234") == "abcd1234"
	assert parse_game_id("https://lichess.org/abcd1234/black#42") == "abcd1234"
	assert parse_game_id("https://lichess.org/analysis/abcd1234") == "abcd1234"


@pytest.mark.parametrize("value", ["", "bad", "abcdefghijk", "https://example.com/abcd1234", "https://lichess.org/@/user"])
def test_game_id_parser_rejects_invalid_ids_and_urls(value: str) -> None:
	with pytest.raises(ValueError):
		parse_game_id(value)


def test_spectator_event_parser_accepts_description_and_position_update() -> None:
	description = parse_spectator_event({
		"id": "abcd1234", "initialFen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		"fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
		"turns": 0, "status": "started", "players": {"white": {"user": {"name": "White"}, "rating": 1700}},
	})
	update = parse_spectator_event({
		"fen": "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
		"lm": "e2e4", "wc": 299, "bc": 300,
	})
	assert description.game_id == "abcd1234"
	assert description.turns == 0
	assert description.white_name == "White"
	assert description.white_rating == 1700
	assert update.last_move == "e2e4"
	assert update.white_centiseconds == 29900
	assert update.white_seconds == 299.0


def test_spectator_parser_keeps_optional_metadata_absent_and_rejects_bad_fen() -> None:
	description = parse_spectator_event({
		"id": "abcd1234", "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
	})
	assert description.white_name is None
	assert description.time_control is None
	with pytest.raises(ValueError, match="FEN"):
		parse_spectator_event({"fen": "not a fen", "wc": 1, "bc": 1})


def test_description_can_use_initial_fen_when_current_fen_is_omitted_at_game_start() -> None:
	description = parse_spectator_event({
		"id": "abcd1234", "initialFen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "turns": 0,
	})
	assert description.fen == description.initial_fen


def test_metadata_only_description_is_followed_by_the_authoritative_initial_position() -> None:
	description = parse_spectator_event({
		"id": "abcd1234", "players": {"white": {"user": {"name": "White"}}},
	})
	assert description.fen is None
	assert description.white_name == "White"


def test_public_spectator_client_uses_public_stream_and_pgn_export() -> None:
	calls = []
	responses = [
		HTTPResponse(200, {}, b'{"id":"abcd1234","fen":"rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"}\n'),
		HTTPResponse(200, {}, b'[Event "Test"]\n\n*\n'),
	]

	def transport(url, timeout, headers):
		calls.append((url, headers))
		return responses.pop(0)

	client = LichessSpectator(transport=transport)
	with client.stream("abcd1234", threading.Event()) as stream:
		events = stream.read_events()
	pgn = client.export_pgn("abcd1234")
	assert events[0]["id"] == "abcd1234"
	assert pgn.startswith('[Event "Test"]')
	assert calls[0][0] == "https://lichess.org/api/stream/game/abcd1234"
	assert calls[0][1]["Accept"] == "application/x-ndjson"
	assert calls[1][0] == "https://lichess.org/game/export/abcd1234"
	assert calls[1][1]["Accept"] == "application/x-chess-pgn"
	assert "Authorization" not in calls[0][1]
