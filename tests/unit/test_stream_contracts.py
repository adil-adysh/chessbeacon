from __future__ import annotations

import time

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcast_stream import (
	BroadcastRoundStreamService,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessRateLimitError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.online_session import OnlineGameSession
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import (
	SpectatorSession,
	SpectatorStreamService,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming import retry_policy
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streams import (
	AccountEventService,
	OnlineGameStreamService,
)

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
BROADCAST_PGN = '''[Event "Championship"]
[Site "https://lichess.org/broadcast/championship/round-1/round001/game0001"]
[GameURL "https://lichess.org/broadcast/championship/round-1/round001/game0001"]
[White "Player One"]
[Black "Player Two"]
[Result "*"]
[Variant "Standard"]

1. e4 e5 *
'''


@pytest.fixture
def no_rate_limit_wait(monkeypatch):
	monkeypatch.setattr(retry_policy, "rate_limit_cooldown", lambda *_args, **_kwargs: 0.0)


class _NdjsonResponse:
	def __init__(self, events):
		self._events = events
		self.closed = False

	def iter_events(self, _cancel=None):
		yield from self._events

	def close(self):
		self.closed = True


def test_account_stream_survives_non_finite_retry_after(no_rate_limit_wait) -> None:
	class Client:
		def __init__(self):
			self.calls = 0

		def open_stream(self, _path):
			self.calls += 1
			if self.calls == 1:
				raise LichessRateLimitError("Infinity")
			return _NdjsonResponse([{"type": "challengeCanceled", "challenge": {"id": "challenge-1"}}])

	client = Client()
	service = AccountEventService(client, reconnect_delay=0, max_reconnects=1)
	service.start()
	event = service.get_event(timeout=2)
	service.close()

	assert client.calls == 2
	assert event is not None and event.entity_id == "challenge-1"


def test_online_game_stream_survives_non_finite_retry_after(no_rate_limit_wait) -> None:
	game_full = {
		"type": "gameFull",
		"id": "game-1",
		"variant": {"key": "standard"},
		"rated": False,
		"clock": {"initial": 60, "increment": 0},
		"white": {"id": "me", "name": "Local"},
		"black": {"id": "opponent", "name": "Other"},
		"state": {"moves": "", "wtime": 60000, "btime": 60000, "status": "started"},
	}

	class Client:
		def __init__(self):
			self.calls = 0

		def open_stream(self, _path):
			self.calls += 1
			if self.calls == 1:
				raise LichessRateLimitError("inf")
			return _NdjsonResponse([game_full])

	client = Client()
	service = OnlineGameStreamService(
		client,
		OnlineGameSession(object(), "me"),
		"game-1",
		reconnect_delay=0,
		max_reconnects=1,
	)
	service.start()
	snapshot = service.get_snapshot(timeout=2)
	service.close()

	assert client.calls == 2
	assert snapshot is not None


def test_spectator_stream_survives_non_finite_retry_after(no_rate_limit_wait) -> None:
	class Stream:
		def __iter__(self):
			yield {"id": "abcd1234", "fen": START, "turns": 0, "status": "started"}

		def close(self):
			pass

	class API:
		def __init__(self):
			self.calls = 0

		def stream(self, _game_id, _cancel):
			self.calls += 1
			if self.calls == 1:
				raise LichessRateLimitError("nan")
			return Stream()

	api = API()
	service = SpectatorStreamService(
		api,
		SpectatorSession("abcd1234"),
		"abcd1234",
		reconnect_delay=0,
		max_reconnects=1,
	)
	service.start()
	snapshot = service.get_snapshot(timeout=2)
	service.close()

	assert api.calls == 2
	assert snapshot is not None and snapshot.fen == START


def test_broadcast_stream_survives_non_finite_retry_after(no_rate_limit_wait) -> None:
	class TextStream:
		def __init__(self, text):
			self._text = text
			self.closed = False

		def iter_lines(self):
			yield from self._text.splitlines()

		def close(self):
			self.closed = True

	class Client:
		def __init__(self):
			self.calls = 0

		def open_text_stream(self, _path, *, accept, read_timeout=None):
			self.calls += 1
			if self.calls == 1:
				raise LichessRateLimitError("Infinity")
			completed_pgn = BROADCAST_PGN.replace('[Result "*"]', '[Result "1-0"]').replace(
				"1. e4 e5 *", "1. e4 e5 1-0"
			)
			return TextStream(completed_pgn)

	client = Client()
	service = BroadcastRoundStreamService(
		client,
		"round001",
		max_reconnect_attempts=1,
		retry_delay_seconds=0.0,
		max_retry_delay_seconds=0.0,
	)
	service.start()
	deadline = time.monotonic() + 2
	while not service.finished and time.monotonic() < deadline:
		time.sleep(0.005)
	events = service.drain_events()
	service.close()

	assert service.finished
	assert client.calls == 2
	assert [event.kind for event in events] == ["reconnecting", "reconnected", "game", "complete"]
	assert all(event.kind != "error" for event in events)
