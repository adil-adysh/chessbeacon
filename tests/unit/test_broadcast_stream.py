from __future__ import annotations

import threading
import time
from dataclasses import replace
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
COMPLETED_PGN = PGN.replace('[Result "*"]', '[Result "1-0"]').replace("1. e4 e5 *", "1. e4 e5 1-0")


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

	def open_text_stream(self, path, *, accept, read_timeout=None):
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
		(COMPLETED_PGN + "\n" + COMPLETED_PGN + "\n" + COMPLETED_PGN.replace("1. e4 e5", "1. d4 d5") + "\n").splitlines()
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


def test_broadcast_stream_recovers_from_transient_errors_and_preserves_revisions() -> None:
	module = stream_module()
	client_mod = import_module("globalPlugins.accessibleLichess.accessible_lichess.lichess.client")

	class FailingReadStream(FakeTextStream):
		def iter_lines(self):
			yield from super().iter_lines()
			raise OSError("temporary drop")

	first_stream = FailingReadStream((PGN + "\n").splitlines())
	second_stream = FakeTextStream(
		(PGN + "\n" + COMPLETED_PGN.replace("1. e4 e5", "1. d4 d5") + "\n").splitlines()
	)
	outcomes = [
		client_mod.LichessHTTPError(503),
		first_stream,
		second_stream,
	]

	class SequenceClient:
		def __init__(self):
			self.calls = 0

		def open_text_stream(self, path, *, accept, read_timeout=None):
			outcome = outcomes[self.calls]
			self.calls += 1
			if isinstance(outcome, Exception):
				raise outcome
			return outcome

	service = module.BroadcastRoundStreamService(
		SequenceClient(),
		"round001",
		max_reconnect_attempts=3,
		retry_delay_seconds=0.0,
		max_retry_delay_seconds=0.0,
	)
	service.start()
	_wait(service)
	events = service.drain_events()
	service.close()

	assert [e.kind for e in events] == [
		"reconnecting",
		"reconnected",
		"game",
		"reconnecting",
		"reconnected",
		"game",
		"complete",
	]
	games = [e.game for e in events if e.game is not None]
	assert [g.revision for g in games] == [1, 2]
	assert games[1].uci_moves == ("d2d4", "d7d5")


def test_broadcast_stream_reconnects_after_clean_eof_and_applies_new_moves() -> None:
	module = stream_module()
	updated_live = PGN.replace("1. e4 e5 *", "1. e4 e5 2. Nf3 *")
	updated_final = updated_live.replace('[Result "*"]', '[Result "1-0"]').replace(
		"2. Nf3 *", "2. Nf3 1-0",
	)
	streams = [
		FakeTextStream(PGN.splitlines()),
		FakeTextStream(updated_live.splitlines()),
		FakeTextStream(updated_final.splitlines()),
	]

	class ReconnectingClient:
		def __init__(self):
			self.calls = 0

		def open_text_stream(self, path, *, accept, read_timeout=None):
			stream = streams[self.calls]
			self.calls += 1
			return stream

	client = ReconnectingClient()
	service = module.BroadcastRoundStreamService(
		client, "round001", retry_delay_seconds=0.0, max_retry_delay_seconds=0.0,
	)
	service.start()
	_wait(service)
	events = service.drain_events()
	service.close()

	games = [event.game for event in events if event.game is not None]
	assert client.calls == 3
	assert [event.kind for event in events] == [
		"game", "reconnecting", "reconnected", "game", "reconnecting", "reconnected", "game", "complete",
	]
	assert [game.revision for game in games] == [1, 2, 3]
	assert games[1].uci_moves == ("e2e4", "e7e5", "g1f3")
	assert games[2].uci_moves == games[1].uci_moves


def test_broadcast_stream_stops_cleanly_when_cancelled_during_retry_backoff() -> None:
	module = stream_module()
	client_mod = import_module("globalPlugins.accessibleLichess.accessible_lichess.lichess.client")

	class AlwaysTimeoutClient:
		def open_text_stream(self, path, *, accept, read_timeout=None):
			raise client_mod.LichessTimeoutError("timed out")

	service = module.BroadcastRoundStreamService(
		AlwaysTimeoutClient(),
		"round001",
		max_reconnect_attempts=2,
		retry_delay_seconds=5.0,
		max_retry_delay_seconds=5.0,
	)
	service.start()
	deadline = time.monotonic() + 1.0
	events = []
	while time.monotonic() < deadline:
		events.extend(service.drain_events())
		if any(e.kind == "reconnecting" for e in events):
			break
		time.sleep(0.005)
	assert any(e.kind == "reconnecting" for e in events)

	service.close()
	assert service.finished
	remaining = service.drain_events()
	assert all(e.kind != "error" for e in events + list(remaining))


def test_broadcast_stream_emits_error_after_retry_exhaustion() -> None:
	module = stream_module()
	client_mod = import_module("globalPlugins.accessibleLichess.accessible_lichess.lichess.client")

	class AlwaysRateLimitClient:
		def __init__(self):
			self.calls = 0

		def open_text_stream(self, path, *, accept, read_timeout=None):
			self.calls += 1
			raise client_mod.LichessHTTPError(503)

	client = AlwaysRateLimitClient()
	service = module.BroadcastRoundStreamService(
		client,
		"round001",
		max_reconnect_attempts=2,
		retry_delay_seconds=0.0,
		max_retry_delay_seconds=0.0,
	)
	service.start()
	_wait(service)
	events = service.drain_events()
	service.close()

	assert client.calls == 3
	assert [e.kind for e in events] == ["reconnecting", "reconnecting", "error"]


@pytest.mark.parametrize("status_code", [401, 403])
def test_broadcast_stream_does_not_retry_terminal_auth_errors(status_code: int) -> None:
	module = stream_module()
	client_mod = import_module("globalPlugins.accessibleLichess.accessible_lichess.lichess.client")

	class AuthErrorClient:
		def __init__(self):
			self.calls = 0

		def open_text_stream(self, path, *, accept, read_timeout=None):
			self.calls += 1
			raise client_mod.LichessHTTPError(status_code)

	client = AuthErrorClient()
	service = module.BroadcastRoundStreamService(
		client,
		"round001",
		max_reconnect_attempts=3,
		retry_delay_seconds=0.0,
		max_retry_delay_seconds=0.0,
	)
	service.start()
	_wait(service)
	events = service.drain_events()
	service.close()

	assert client.calls == 1
	assert [e.kind for e in events] == ["error"]



def test_broadcast_stream_does_not_retry_parse_errors() -> None:
	module = stream_module()

	class BadPgnStream(FakeTextStream):
		def iter_lines(self):
			raise ValueError("invalid pgn")

	class CountingClient:
		def __init__(self):
			self.calls = 0

		def open_text_stream(self, path, *, accept, read_timeout=None):
			self.calls += 1
			return BadPgnStream(())

	client = CountingClient()
	service = module.BroadcastRoundStreamService(
		client,
		"round001",
		max_reconnect_attempts=3,
		retry_delay_seconds=0.0,
		max_retry_delay_seconds=0.0,
	)
	service.start()
	_wait(service)
	events = service.drain_events()
	service.close()

	assert client.calls == 1
	assert [e.kind for e in events] == ["error"]


def test_broadcast_stream_releases_old_stream_before_retry_backoff_and_cancels_on_close() -> None:
	module = stream_module()
	first_stream_closed = threading.Event()
	backoff_started = threading.Event()

	class FailingStream(FakeTextStream):
		def iter_lines(self):
			yield from ()
			raise ConnectionResetError("connection dropped")

		def close(self):
			super().close()
			first_stream_closed.set()

	class DeterministicClient:
		def __init__(self):
			self.calls = 0

		def open_text_stream(self, path, *, accept, read_timeout=None):
			self.calls += 1
			return FailingStream(())

	service = module.BroadcastRoundStreamService(
		DeterministicClient(),
		"round001",
		max_reconnect_attempts=1,
		retry_delay_seconds=5.0,
		max_retry_delay_seconds=5.0,
	)

	orig_wait = service._cancel.wait

	def checking_wait(timeout: float) -> bool:
		assert first_stream_closed.is_set()
		assert service._stream is None
		backoff_started.set()
		return orig_wait(timeout)

	service._cancel.wait = checking_wait  # type: ignore[method-assign]
	service.start()
	assert backoff_started.wait(1.0)
	service.close(join_timeout=1.0)
	assert service.finished


def test_broadcast_stream_does_not_retry_permission_error() -> None:
	module = stream_module()

	class PermissionErrorClient:
		def __init__(self):
			self.calls = 0

		def open_text_stream(self, path, *, accept, read_timeout=None):
			self.calls += 1
			raise PermissionError("access denied")

	client = PermissionErrorClient()
	service = module.BroadcastRoundStreamService(
		client,
		"round001",
		max_reconnect_attempts=3,
		retry_delay_seconds=0.0,
		max_retry_delay_seconds=0.0,
	)
	service.start()
	_wait(service)
	events = service.drain_events()
	service.close()

	assert client.calls == 1
	assert [e.kind for e in events] == ["error"]


@pytest.mark.parametrize("retry_after", [None, "abc", "nan", "inf", "-inf"])
def test_broadcast_stream_rate_limit_cooldown_handles_missing_malformed_and_non_finite_retry_after(
	retry_after: str | None,
) -> None:
	module = stream_module()
	client_mod = import_module("globalPlugins.accessibleLichess.accessible_lichess.lichess.client")
	delay = module._retry_delay_seconds(
		client_mod.LichessRateLimitError(retry_after),
		attempt=1,
		base_delay=1.0,
		max_delay=8.0,
	)
	assert delay == 60.0


def test_broadcast_stream_emits_reconnected_when_reconnect_returns_final_game() -> None:
	module = stream_module()

	class DropAfterFirstGameStream(FakeTextStream):
		def iter_lines(self):
			yield from (PGN + "\n").splitlines()
			raise ConnectionResetError("transient drop")

	class ReconnectDuplicateClient:
		def __init__(self):
			self.calls = 0

		def open_text_stream(self, path, *, accept, read_timeout=None):
			self.calls += 1
			if self.calls == 1:
				return DropAfterFirstGameStream(())
			return FakeTextStream(COMPLETED_PGN.splitlines())

	client = ReconnectDuplicateClient()
	service = module.BroadcastRoundStreamService(
		client,
		"round001",
		max_reconnect_attempts=2,
		retry_delay_seconds=0.0,
		max_retry_delay_seconds=0.0,
	)
	service.start()
	_wait(service)
	events = service.drain_events()
	service.close()

	assert client.calls == 2
	assert [e.kind for e in events] == ["game", "reconnecting", "reconnected", "game", "complete"]
	assert events[0].game is not None
	assert events[0].game.revision == 1


def test_broadcast_stream_passes_longer_read_timeout():
	module = stream_module()
	seen_timeouts = []

	class RecordingClient:
		def open_text_stream(self, path, *, accept, read_timeout=None):
			seen_timeouts.append((path, accept, read_timeout))
			return FakeTextStream([COMPLETED_PGN])

	service = module.BroadcastRoundStreamService(RecordingClient(), "round001")
	service.start()
	_wait(service)
	events = service.drain_events()
	service.close()

	assert seen_timeouts == [
		(
			"/api/stream/broadcast/round/round001.pgn",
			"application/x-chess-pgn",
			module.BROADCAST_STREAM_READ_TIMEOUT_SECONDS,
		)
	]
	assert [e.kind for e in events] == ["game", "complete"]


def test_broadcast_stream_handles_quiet_heartbeat_then_valid_move():
	module = stream_module()
	lines = [
		*PGN.splitlines(),
		"",
		"   ",
		"",
		*COMPLETED_PGN.replace("1. e4 e5", "1. e4 e5 2. Nf3").replace("1. e4 e5 2. Nf3 *", "1. e4 e5 2. Nf3 1-0").splitlines(),
	]

	class HeartbeatClient:
		def __init__(self):
			self.calls = 0

		def open_text_stream(self, path, *, accept, read_timeout=None):
			self.calls += 1
			return FakeTextStream(lines)

	client = HeartbeatClient()
	service = module.BroadcastRoundStreamService(client, "round001")
	service.start()
	_wait(service)
	events = service.drain_events()
	service.close()

	assert client.calls == 1
	assert [e.kind for e in events] == ["game", "game", "complete"]
	assert events[0].game is not None and events[0].game.revision == 1
	assert events[1].game is not None and events[1].game.revision == 2
	assert "2. Nf3" in events[1].game.pgn


def test_broadcast_stream_accepts_one_thousand_initial_games_without_queue_overflow():
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.broadcasts import parse_broadcast_pgn

	module = stream_module()
	service = module.BroadcastRoundStreamService(object(), "round001")
	base_game = parse_broadcast_pgn(PGN)
	for index in range(1000):
		game = replace(base_game, game_id=f"{index:08d}", pgn=f"{PGN}\n{{index {index}}}")
		assert service._publish_game(game)
	events = service.drain_events(limit=1100)
	service.close()

	assert len(events) == 1000
	assert all(event.kind == "game" and event.game is not None for event in events)

VARIANT_PGN = PGN.replace('[Site "https://lichess.org/broadcast/championship/round-1/round001/game0001"]', '[Site "https://lichess.org/broadcast/championship/round-1/round001/game0002"]').replace('[GameURL "https://lichess.org/broadcast/championship/round-1/round001/game0001"]', '[GameURL "https://lichess.org/broadcast/championship/round-1/round001/game0002"]').replace('[Variant "Standard"]', '[Variant "Chess960"]')


class BlockingTextStream(FakeTextStream):
	"""Yields the scripted lines, then stays open like a quiet live round."""

	def __init__(self, lines, closed_event):
		super().__init__(lines)
		self.closed_event = closed_event

	def iter_lines(self):
		yield from super().iter_lines()
		self.closed_event.wait(1.0)

	def close(self):
		super().close()
		self.closed_event.set()


def test_broadcast_stream_survives_one_unparseable_update() -> None:
	"""One bad game update must not end a round that is still being played."""
	module = stream_module()
	closed = threading.Event()
	lines = (VARIANT_PGN + "\n" + COMPLETED_PGN + "\n").splitlines()

	class Client:
		def __init__(self):
			self.paths = []

		def open_text_stream(self, path, *, accept, read_timeout=None):
			self.paths.append((path, accept))
			return BlockingTextStream(lines, closed)

	service = module.BroadcastRoundStreamService(
		Client(),
		"round001",
		retry_delay_seconds=0.0,
		max_retry_delay_seconds=0.0,
	)
	service.start()
	events = []
	try:
		deadline = time.monotonic() + 2
		while time.monotonic() < deadline:
			drained = service.drain_events()
			if drained:
				events.extend(drained)
			if any(event.kind == "game" for event in events):
				break
			time.sleep(0.01)
		# The single unparseable update was skipped and the stream is still live.
		assert "error" not in [event.kind for event in events]
		assert not service.finished, "the stream must stay open, not terminate"
	finally:
		service.close()

	assert closed.wait(1.0)
