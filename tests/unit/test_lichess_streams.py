from __future__ import annotations

import threading

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.lichess.online_session import (
	AccountRefreshFence,
	OnlineGameSession,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streams import (
	AccountEventKind,
	AccountEventService,
	OnlineGameStreamService,
	parse_account_event,
)


def test_account_event_parser_validates_challenge_and_game_ids() -> None:
	event = parse_account_event({"type": "challenge", "challenge": {"id": "challenge-1"}})
	assert event is not None
	assert (event.kind, event.entity_id) == (AccountEventKind.CHALLENGE, "challenge-1")
	with pytest.raises(ValueError, match="id"):
		parse_account_event({"type": "gameStart", "game": {"status": "started"}})


def test_account_event_service_deduplicates_after_reconnect_and_closes() -> None:
	started = threading.Event()
	first = {"type": "gameStart", "game": {"id": "game-1"}}
	updated = {"type": "gameStart", "game": {"id": "game-1", "opponent": {"username": "Other"}}}
	second = {"type": "challengeCanceled", "challenge": {"id": "challenge-1"}}

	class FakeResponse:
		def __init__(self, lines, fail_after=False):
			self.lines = lines
			self.fail_after = fail_after
			self.closed = False

		def iter_events(self, cancel_event=None):
			started.set()
			yield from self.lines
			if self.fail_after:
				raise OSError("connection closed")

		def close(self):
			self.closed = True

	class FakeClient:
		def __init__(self):
			self.responses = [FakeResponse([first], True), FakeResponse([first, updated, second])]
			self.opened = []

		def open_stream(self, path):
			assert path == "/api/stream/event"
			response = self.responses[len(self.opened)]
			self.opened.append(response)
			return response

	client = FakeClient()
	service = AccountEventService(client, reconnect_delay=0, max_reconnects=1)
	service.start()
	assert started.wait(1)
	events = [service.get_event(timeout=1), service.get_event(timeout=1), service.get_event(timeout=1)]
	service.close()
	assert [event.entity_id for event in events if event is not None] == ["game-1", "game-1", "challenge-1"]
	assert len(client.opened) == 2
	assert all(response.closed for response in client.opened)


def test_game_lifecycle_invalidates_refresh_when_stream_publishes_before_ui_dequeue() -> None:
	published = threading.Event()
	fence = AccountRefreshFence()
	old_refresh = fence.begin()
	event_data = {"type": "gameStart", "game": {"id": "game-1"}}

	class FakeResponse:
		def iter_events(self, cancel_event=None):
			yield event_data

		def close(self):
			pass

	class FakeClient:
		def open_stream(self, path):
			return FakeResponse()

	def on_event(event):
		if event.kind is AccountEventKind.GAME_START:
			fence.note_activity()
			published.set()

	service = AccountEventService(FakeClient(), on_publish=on_event, max_reconnects=0)
	service.start()
	assert published.wait(1)
	assert fence.accepts(old_refresh) is False
	assert service.get_event(timeout=1) is not None
	service.close()


def test_online_game_stream_runs_off_thread_and_publishes_server_snapshots() -> None:
	started = threading.Event()

	class FakeResponse:
		closed = False

		def iter_events(self, cancel_event=None):
			started.set()
			yield {
				"type": "gameFull",
				"id": "game-1",
				"variant": {"key": "standard"},
				"rated": False,
				"clock": {"initial": 60, "increment": 0},
				"white": {"id": "me", "name": "Local"},
				"black": {"id": "opponent", "name": "Other"},
				"state": {"moves": "", "wtime": 60000, "btime": 60000, "status": "started"},
			}
			yield {"type": "gameState", "moves": "e2e4", "wtime": 59000, "btime": 60000, "status": "started"}

		def close(self):
			self.closed = True

	class FakeClient:
		response = FakeResponse()

		def open_stream(self, path):
			assert path == "/api/board/game/stream/game-1"
			return self.response

	client = FakeClient()
	session = OnlineGameSession(object(), "me", ChessController())
	service = OnlineGameStreamService(client, session, "game-1", max_reconnects=0)
	service.start()
	assert started.wait(1)
	first, second = service.get_snapshot(timeout=1), service.get_snapshot(timeout=1)
	service.close()
	assert first is not None and first.moves == ()
	assert second is not None and second.moves == ("e2e4",)
	assert client.response.closed is True
