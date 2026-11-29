from __future__ import annotations

import threading
import time
from importlib import import_module, util

import pytest

MODULE = "globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcast_stream"
PGN = '''[Event "Championship"]
[Site "https://lichess.org/broadcast/championship/round-1/round001/game0001"]
[GameURL "https://lichess.org/broadcast/championship/round-1/round001/game0001"]
[White "Player One"]
[Black "Player Two"]
[Result "*"]
[Variant "Standard"]

1. e4 e5 *
'''


def stream_module():
	spec = util.find_spec(MODULE)
	assert spec is not None, "broadcast round stream service is not implemented yet"
	return import_module(MODULE)


class FakeTextStream:
	def __init__(self, lines):
		self.lines = list(lines)
		self.closed = False

	def iter_lines(self):
		for line in self.lines:
			if self.closed:
				return
			yield line

	def close(self):
		self.closed = True


class FakeClient:
	def __init__(self, stream):
		self.stream = stream
		self.paths = []

	def open_text_stream(self, path, *, accept):
		self.paths.append((path, accept))
		return self.stream


def _wait(service):
	deadline = time.monotonic() + 1
	while time.monotonic() < deadline:
		if service.finished:
			return
		time.sleep(0.005)
	raise AssertionError("broadcast worker did not finish")


def test_broadcast_stream_emits_initial_games_and_monotonic_deduplicated_updates() -> None:
	module = stream_module()
	stream = FakeTextStream(
		(PGN + "\n" + PGN + "\n" + PGN.replace("1. e4 e5", "1. d4 d5") + "\n").splitlines()
	)
	client = FakeClient(stream)
	service = module.BroadcastRoundStreamService(client, "round001")

	service.start()
	_wait(service)
	events = service.drain_events()
	service.close()

	assert client.paths == [("/api/stream/broadcast/round/round001.pgn", "application/x-chess-pgn")]
	assert [event.game.revision for event in events if event.game is not None] == [1, 2]
	assert events[0].game.uci_moves == ("e2e4", "e7e5")
	assert events[1].game.uci_moves == ("d2d4", "d7d5")
	assert stream.closed


def test_broadcast_stream_rejects_bad_round_ids_before_network_access() -> None:
	module = stream_module()
	client = FakeClient(FakeTextStream(()))
	with pytest.raises(ValueError, match="round id"):
		module.BroadcastRoundStreamService(client, "../bad")
	assert client.paths == []


def test_broadcast_stream_closes_response_and_stops_worker_on_cancel() -> None:
	module = stream_module()
	entered = threading.Event()
	released = threading.Event()

	class BlockingStream(FakeTextStream):
		def iter_lines(self):
			entered.set()
			released.wait(1)
			if not self.closed:
				yield from super().iter_lines()

		def close(self):
			super().close()
			released.set()

	stream = BlockingStream(())
	service = module.BroadcastRoundStreamService(FakeClient(stream), "round001")
	service.start()
	assert entered.wait(1)
	service.close()

	assert stream.closed
	assert service.finished

