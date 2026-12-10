from __future__ import annotations

import json
import threading
from importlib import import_module, util
from urllib.parse import quote_plus

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.cache import LichessDataCache
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import (
	AuthenticatedLichessClient,
	LichessClient,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse

MODULE = "globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts"


def broadcasts_module():
	spec = util.find_spec(MODULE)
	assert spec is not None, "official broadcast API module is not implemented yet"
	return import_module(MODULE)


def test_parse_official_broadcast_and_embedded_rounds() -> None:
	module = broadcasts_module()
	tournament = module.parse_official_broadcast(
		{
			"tour": {
				"id": "tour0001",
				"name": "World Chess Championship",
				"slug": "world-championship",
				"url": "https://lichess.org/broadcast/world-championship/tournament1",
				"dates": [1795900000000, 1796000000000],
			},
			"rounds": [
				{
					"id": "round001",
					"name": "Game 1",
					"slug": "game-1",
					"url": "https://lichess.org/broadcast/world-championship/game-1/round001",
					"ongoing": True,
				}
			],
		}
	)

	assert tournament.name == "World Chess Championship"
	assert tournament.rounds[0].name == "Game 1"
	assert tournament.rounds[0].ongoing is True


def test_optional_broadcast_metadata_does_not_discard_valid_event_and_round() -> None:
	module = broadcasts_module()
	tournament = module.parse_official_broadcast(
		{
			"tour": {
				"id": "tour0001",
				"name": "Event",
				"url": "https://lichess.org/broadcast/event/tour0001",
				"dates": ["invalid", 1_767_225_600_000],
				"description": 42,
			},
			"rounds": [
				{
					"id": "round001",
					"name": "Round 1",
					"url": "https://lichess.org/broadcast/event/round-1/round001",
					"ongoing": "unknown",
					"startsAt": "invalid",
					"startsAfterPrevious": True,
				}
			],
		}
	)

	assert tournament.dates == (1_767_225_600_000,)
	assert tournament.description is None
	assert tournament.rounds[0].status.value == "awaiting_previous_round"


def test_official_broadcast_parser_rejects_invalid_ids_and_tolerates_bad_optional_round_fields() -> None:
	module = broadcasts_module()
	with pytest.raises(ValueError, match="broadcast"):
		module.parse_official_broadcast({"tour": {"id": "bad", "name": "Event", "url": "https://lichess.org"}, "rounds": []})
	round_item = module.parse_broadcast_round(
		{"id": "round001", "name": "Game", "slug": "game", "url": "https://lichess.org", "ongoing": "yes"}
	)
	assert round_item.ongoing is False


def test_parse_broadcast_pgn_extracts_game_identity_position_and_move_history() -> None:
	module = broadcasts_module()
	pgn = '''[Event "World Chess Championship"]
[Site "https://lichess.org/broadcast/world-championship/game-1/round001/game0001"]
[GameURL "https://lichess.org/broadcast/world-championship/game-1/round001/game0001"]
[White "Player One"]
[Black "Player Two"]
[Result "*"]
[Variant "Standard"]

1. e4 e5 2. Nf3 *
'''

	game = module.parse_broadcast_pgn(pgn)

	assert game.game_id == "game0001"
	assert game.white == "Player One"
	assert game.black == "Player Two"
	assert game.uci_moves == ("e2e4", "e7e5", "g1f3")
	assert game.fen == "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"
	assert hasattr(game, "fens"), "broadcast game should retain each validated position for move review"
	assert len(game.fens) == 4
	snapshot = module.broadcast_game_snapshot(game)
	assert snapshot.turns == 3
	assert snapshot.fen == game.fen
	assert snapshot.history_fens == game.fens
	assert snapshot.history_moves == game.uci_moves
	assert snapshot.white.name == "Player One"
	assert snapshot.last_move == "g1f3"


def test_broadcast_history_keeps_custom_start_turn_player_metadata_and_clocks() -> None:
	module = broadcasts_module()
	pgn = (
		'[Event "Round 1"]\n'
		'[GameURL "https://lichess.org/broadcast/event/round001/game0001"]\n'
		'[White "Player A"]\n[Black "Player B"]\n[WhiteTitle "GM"]\n[WhiteElo "2700"]\n'
		'[BlackFideId "12345"]\n[BlackFederation "USA"]\n[Board "12"]\n'
		'[SetUp "1"]\n[FEN "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1"]\n'
		'[Result "*"]\n\n1... e5 {[%clk 0:04:58.25]} *\n'
	)

	game = module.parse_broadcast_pgn(pgn)

	assert game.initial_fen == "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
	assert game.starting_turn == "black"
	assert game.white_title == "GM"
	assert game.white_rating == 2700
	assert game.black_fide_id == 12345
	assert game.black_federation == "USA"
	assert game.board_number == 12
	assert game.black_clock_centiseconds == 29825
	assert game.clock_history[-1].ply == 1
	assert game.clock_history[-1].black_ms == 298250


def test_parse_broadcast_pgn_rejects_missing_game_id_and_illegal_moves() -> None:
	module = broadcasts_module()
	with pytest.raises(ValueError, match="game id"):
		module.parse_broadcast_pgn('[Event "No ID"]\n[White "A"]\n[Black "B"]\n\n1. e4 *\n')
	with pytest.raises(ValueError, match="legal"):
		module.parse_broadcast_pgn(
			'[Event "Bad"]\n[GameURL "https://lichess.org/broadcast/a/b/round001/game0001"]\n'
			'[White "A"]\n[Black "B"]\n\n1. e5 *\n'
		)


def test_public_official_index_uses_documented_ndjson_endpoint() -> None:
	module = broadcasts_module()
	calls = []
	payload = {
		"tour": {
			"id": "tour0001",
			"name": "World Chess Championship",
			"url": "https://lichess.org/broadcast/world-championship/tour0001",
		},
		"rounds": [],
	}

	def transport(url, timeout, headers):
		calls.append((url, headers))
		return HTTPResponse(200, {}, (json.dumps(payload) + "\n").encode())

	client = module.LichessBroadcastClient(LichessClient(transport=transport))
	items = client.list_official(threading.Event())

	assert items[0].name == "World Chess Championship"
	assert calls[0][0] == "https://lichess.org/api/broadcast?nb=100"
	assert calls[0][1]["Accept"] == "application/x-ndjson"


def test_remote_broadcast_search_uses_authenticated_study_read_client() -> None:
	module = broadcasts_module()
	calls = []
	payload = {
		"currentPage": 2,
		"maxPerPage": 15,
		"previousPage": 1,
		"nextPage": None,
			"currentPageResults": [
			{
				"tour": {
					"id": "tour0001",
					"name": "World Chess Championship",
					"url": "https://lichess.org/broadcast/world-championship/tour0001",
					"dates": [1700000000000],
				},
				"round": None,
			}
		],
	}

	def transport(url, timeout, headers, method, body):
		calls.append((url, headers, method, body))
		return HTTPResponse(200, {}, json.dumps(payload).encode())

	client = module.LichessBroadcastClient(
		LichessClient(), AuthenticatedLichessClient("secret-token", transport=transport)
	)
	items = client.search("World Chess Championship", page=2)

	assert items.events[0].name == "World Chess Championship"
	assert items.query == "World Chess Championship"
	assert items.current_page == 2
	assert items.previous_page == 1
	assert items.next_page is None
	assert items.events[0].dates == (1700000000000,)
	assert calls[0][0] == f"https://lichess.org/api/broadcast/search?q={quote_plus('World Chess Championship')}&page=2"
	assert calls[0][1]["Authorization"] == "Bearer secret-token"
	assert calls[0][2] == "GET"


def test_broadcast_index_and_search_cache_are_scoped_and_force_refreshable() -> None:
	module = broadcasts_module()
	cache = LichessDataCache()
	public_calls = []
	payload = {
		"tour": {
			"id": "tour0001",
			"name": "World Chess Championship",
			"url": "https://lichess.org/broadcast/world-championship/tour0001",
		},
		"rounds": [],
	}

	def public_transport(url, timeout, headers):
		public_calls.append(url)
		return HTTPResponse(200, {}, (json.dumps(payload) + "\n").encode())

	public = LichessClient(transport=public_transport)
	client = module.LichessBroadcastClient(public, cache=cache)
	assert client.list_official(threading.Event()) == client.list_official(threading.Event())
	assert len(public_calls) == 1
	client.list_official(threading.Event(), force_refresh=True)
	assert len(public_calls) == 2

	search_calls = []
	search_response = {
		"currentPage": 1,
		"maxPerPage": 15,
		"previousPage": None,
		"nextPage": None,
		"currentPageResults": [],
	}

	def auth_transport(url, timeout, headers, method, body):
		search_calls.append(url)
		return HTTPResponse(200, {}, json.dumps(search_response).encode())

	for account_id in ("user-1", "user-1", "user-2"):
		search = module.LichessBroadcastClient(
			public,
			AuthenticatedLichessClient("secret-token", transport=auth_transport),
			cache=cache,
			account_id=account_id,
		)
		search.search("World Chess Championship", page=1)
	assert len(search_calls) == 2


def test_search_results_group_multiple_rounds_under_one_tournament() -> None:
	module = broadcasts_module()
	tournament = {
		"id": "tour0001",
		"name": "World Chess Championship",
		"url": "https://lichess.org/broadcast/world-championship/tour0001",
	}
	items = module.parse_broadcast_search_page(
		{
			"currentPage": 1,
			"maxPerPage": 15,
			"previousPage": None,
			"nextPage": None,
		"currentPageResults": [
				{"tour": tournament, "round": {"id": "round001", "name": "Round 1", "url": "https://lichess.org/broadcast/round/round001"}},
				{"tour": tournament, "round": {"id": "round002", "name": "Round 2", "url": "https://lichess.org/broadcast/round/round002"}},
			]
		}
	)

	assert len(items.events) == 1
	assert [round_item.name for round_item in items.events[0].rounds] == ["Round 1", "Round 2"]
	assert items.events[0].rounds_complete is False


def test_search_rejects_malformed_pagination_metadata() -> None:
	module = broadcasts_module()
	with pytest.raises(ValueError, match="pagination"):
		module.parse_broadcast_search_page(
			{"currentPage": 2, "maxPerPage": 15, "previousPage": 3, "nextPage": None, "currentPageResults": []}
		)


def test_authenticated_tournament_and_round_detail_endpoints_parse_summaries() -> None:
	module = broadcasts_module()
	calls = []
	responses = {
		"/api/broadcast/tour0001": {
			"tour": {
				"id": "tour0001",
				"name": "Event",
				"slug": "event",
				"url": "https://lichess.org/broadcast/event/tour0001",
				"dates": [1767225600000],
			},
			"rounds": [{
				"id": "round001",
				"name": "Round 1",
				"slug": "round-1",
				"url": "https://lichess.org/broadcast/event/round-1/round001",
				"ongoing": True,
			}],
			"defaultRoundId": "round001",
		},
		"/api/broadcast/-/-/round001": {
			"round": {
				"id": "round001",
				"name": "Round 1",
				"slug": "round-1",
				"url": "https://lichess.org/broadcast/event/round-1/round001",
				"ongoing": True,
			},
			"games": [{
				"id": "game0001",
				"name": "Player A - Player B",
				"fen": "invalid but summary-only",
				"thinkTime": 2112,
				"players": [
					{"name": "Player A", "title": "GM", "rating": 2700, "fideId": 123, "fed": "USA", "clock": 12000},
					{"name": "Player B", "rating": 2600, "clock": 11000},
				],
				"status": "*",
			}],
		},
	}

	def transport(url, timeout, headers, method, body):
		path = url.removeprefix("https://lichess.org")
		calls.append((path, headers["Authorization"]))
		return HTTPResponse(200, {}, json.dumps(responses[path]).encode())

	client = module.LichessBroadcastClient(
		LichessClient(), AuthenticatedLichessClient("secret", transport=transport), account_id="user-1"
	)
	tournament = client.get_tournament("tour0001")
	round_details = client.get_round("round001")

	assert tournament.default_round_id == "round001"
	assert tournament.rounds_complete is True
	assert round_details.games[0].white.name == "Player A"
	assert round_details.games[0].white.fide_id == 123
	assert round_details.games[0].white_clock_centiseconds == 12000
	assert round_details.games[0].think_time_raw == 2112
	assert round_details.games[0].fen == "invalid but summary-only"
	assert calls == [
		("/api/broadcast/tour0001", "Bearer secret"),
		("/api/broadcast/-/-/round001", "Bearer secret"),
	]


def test_round_pgn_export_returns_only_validated_histories() -> None:
	module = broadcasts_module()
	calls = []
	pgn = '[Event "Round"]\n[GameURL "https://lichess.org/broadcast/a/b/round001/game0001"]\n[White "A"]\n[Black "B"]\n\n1. e4 *\n'

	def transport(url, timeout, headers, method, body):
		calls.append((url, headers["Authorization"]))
		return HTTPResponse(200, {}, pgn.encode())

	client = module.LichessBroadcastClient(
		LichessClient(), AuthenticatedLichessClient("secret", transport=transport)
	)

	games = client.get_round_pgn("round001")

	assert games[0].game_id == "game0001"
	assert calls[0][0] == "https://lichess.org/api/broadcast/round/round001.pgn?clocks=1"


def test_remote_search_requires_auth_and_validates_page_and_query() -> None:
	module = broadcasts_module()
	client = module.LichessBroadcastClient(LichessClient())
	with pytest.raises(PermissionError, match="study:read"):
		client.search("World Chess Championship")

	client = module.LichessBroadcastClient(LichessClient(), AuthenticatedLichessClient("secret-token"))
	with pytest.raises(ValueError, match="1 to 100"):
		client.search(" ")
	with pytest.raises(ValueError, match="page"):
		client.search("World Chess Championship", page=21)


def test_classify_broadcast_update_distinguishes_continuation_metadata_and_ambiguous() -> None:
	module = broadcasts_module()
	initial = module.parse_broadcast_pgn(
		'[Event "Round 1"]\n[Site "https://lichess.org/broadcast/r1/game0001"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. e4 e5 *\n'
	)
	continuation = module.parse_broadcast_pgn(
		'[Event "Round 1"]\n[Site "https://lichess.org/broadcast/r1/game0001"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. e4 e5 2. Nf3 *\n'
	)
	metadata = module.parse_broadcast_pgn(
		'[Event "Round 1"]\n[Site "https://lichess.org/broadcast/r1/game0001"]\n[White "A"]\n[Black "B"]\n[Result "1-0"]\n\n1. e4 e5 1-0\n'
	)
	shorter = module.parse_broadcast_pgn(
		'[Event "Round 1"]\n[Site "https://lichess.org/broadcast/r1/game0001"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. e4 *\n'
	)
	divergent = module.parse_broadcast_pgn(
		'[Event "Round 1"]\n[Site "https://lichess.org/broadcast/r1/game0001"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. d4 d5 *\n'
	)

	assert module.classify_broadcast_update(None, initial) == "initial"
	assert module.classify_broadcast_update(initial, continuation) == "continuation"
	assert module.classify_broadcast_update(initial, metadata) == "metadata"
	assert module.classify_broadcast_update(initial, shorter) == "ambiguous"
	assert module.classify_broadcast_update(initial, divergent) == "ambiguous"


def test_confirm_broadcast_correction_requires_exact_game_id_and_moves() -> None:
	module = broadcasts_module()
	candidate = module.parse_broadcast_pgn(
		'[Event "Round 1"]\n[Site "https://lichess.org/broadcast/r1/game0001"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. d4 d5 *\n'
	)
	round_pgn_match = (
		'[Event "Round 1"]\n[Site "https://lichess.org/broadcast/r1/game0002"]\n[White "C"]\n[Black "D"]\n[Result "*"]\n\n1. c4 *\n\n'
		'[Event "Round 1"]\n[Site "https://lichess.org/broadcast/r1/game0001"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. d4 d5 *\n'
	)
	round_pgn_mismatch = (
		'[Event "Round 1"]\n[Site "https://lichess.org/broadcast/r1/game0001"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. e4 e5 *\n'
	)

	confirmed = module.confirm_broadcast_correction(round_pgn_match, candidate)
	assert confirmed is not None
	assert confirmed.game_id == "game0001"
	assert confirmed.uci_moves == candidate.uci_moves
	assert module.confirm_broadcast_correction(round_pgn_mismatch, candidate) is None


def test_broadcast_pgn_framer_emits_a_finished_game_without_a_following_block() -> None:
	module = broadcasts_module()
	# The async reader drops blank lines, and a quiet round sends no further
	# update for minutes. A complete game must be emitted by the line that ends
	# it, not by the next block that happens to arrive.
	block = (
		'[Event "Round 1"]\n'
		'[Site "https://lichess.org/broadcast/r1/game0001"]\n'
		'[White "A"]\n[Black "B"]\n[Result "*"]\n\n'
		"1. e4 e5 2. Nf3 *\n"
	)
	framer = module.BroadcastPgnFramer(strict=False)
	games = [
		game
		for line in block.splitlines()
		for game in framer.feed(line)
	]
	assert [game.game_id for game in games] == ["game0001"]
	assert len(games[0].uci_moves) == 3
	assert framer.close() == (), "the finished game was already returned by feed()"


def test_broadcast_pgn_framer_does_not_emit_a_game_mid_movetext() -> None:
	module = broadcasts_module()
	block = (
		'[Event "Round 1"]\n'
		'[Site "https://lichess.org/broadcast/r1/game0001"]\n'
		'[White "A"]\n[Black "B"]\n[Result "*"]\n\n'
		"1. e4 e5 { a comment mentions 1-0 } 2. Nf3\n"
	)
	framer = module.BroadcastPgnFramer(strict=False)
	games = [game for line in block.splitlines() for game in framer.feed(line)]
	assert games == []
	assert len(framer.close()) == 1


def test_broadcast_pgn_framing_strictness_decides_whether_one_bad_update_ends_the_stream() -> None:
	module = broadcasts_module()
	standard = """[Event "Championship"]
[Site "https://lichess.org/broadcast/championship/round-1/round001/game0001"]
[GameURL "https://lichess.org/broadcast/championship/round-1/round001/game0001"]
[White "Player One"]
[Black "Player Two"]
[Result "1-0"]
[Variant "Standard"]

1. e4 e5 1-0
"""
	# Live broadcast rounds can carry a board this parser does not support.
	variant = standard.replace("game0001", "game0002").replace('[Variant "Standard"]', '[Variant "Chess960"]')
	lines = (variant + "\n" + standard).splitlines()

	# One-shot exports stay strict: an unparseable block is an error.
	with pytest.raises(ValueError):
		list(module.iter_broadcast_pgn_games(lines))

	# The live stream skips it, keeps the parseable update and resynchronises.
	framer = module.BroadcastPgnFramer(strict=False)
	games = [game for line in lines for game in framer.feed(line)]
	games.extend(framer.close())

	assert [game.game_id for game in games] == ["game0001"]


def test_broadcast_pgn_framer_splits_a_repeated_snapshot_with_an_indented_header() -> None:
	module = broadcasts_module()
	headers = (
		'[Event "FIDE World Chess Championship Match"]\n'
		'[Site "https://lichess.org/broadcast/fide/game-13/round001/game0001"]\n'
		'[GameURL "https://lichess.org/broadcast/fide/game-13/round001/game0001"]\n'
		'[White "Sindarov, Javokhir"]\n'
		'[Black "Gukesh D"]\n'
		'[Result "*"]\n'
		'[Variant "Standard"]\n'
	)
	# Observed live: after the opening snapshot Lichess repeats the whole game,
	# and the repeated snapshot's first tag line starts with a space. The live
	# readers drop the blank lines between games, so ``[Event`` was the only
	# boundary and the two snapshots merged into one game whose move list
	# restarted mid-game ("illegal san: 'e4'" at move 6).
	earlier = headers + "\n1. e4 c5 2. c3 Nf6 3. e5 Nd5 4. Nf3 Nc6 5. d4 d6 *\n"
	later = " " + headers + "\n1. e4 c5 2. c3 Nf6 3. e5 Nd5 4. Nf3 Nc6 5. d4 d6 6. Bc4 *\n"
	lines = [line for line in (earlier + later).splitlines() if line.strip()]

	framer = module.BroadcastPgnFramer(strict=False)
	games = [game for line in lines for game in framer.feed(line)]
	games.extend(framer.close())

	assert framer.skipped == 0, "an indented header must still start a new game block"
	assert [game.game_id for game in games] == ["game0001", "game0001"]
	assert [len(game.uci_moves) for game in games] == [10, 11]
	assert games[-1].last_move_san == "Bc4"


def test_broadcast_pgn_framer_splits_blocks_that_start_with_another_tag() -> None:
	module = broadcasts_module()
	block = (
		'[Site "https://lichess.org/broadcast/r1/game0001"]\n'
		'[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. e4 e5 *\n'
	)
	framer = module.BroadcastPgnFramer(strict=False)
	games = [game for line in (block + block).splitlines() if line for game in framer.feed(line)]
	games.extend(framer.close())

	assert framer.skipped == 0
	assert [game.game_id for game in games] == ["game0001", "game0001"]
