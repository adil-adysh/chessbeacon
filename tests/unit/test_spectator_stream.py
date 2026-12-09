from __future__ import annotations

import threading

from globalPlugins.accessibleLichess.accessible_lichess.application.clock_models import (
	ClockFreshness,
	ClockSource,
	ClockState,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import (
	LichessHTTPError,
	LichessRateLimitError,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import (
	SpectatorConnectionState,
	SpectatorSession,
	SpectatorStreamService,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming.lifecycle import (
	StreamTerminalReason,
)

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
AFTER_E4_E5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"


def event(fen=START, **values):
	return {"id": "abcd1234", "fen": fen, "turns": 0, "status": "started", **values}


def test_spectator_session_rejects_duplicate_events_and_increments_revision() -> None:
	session = SpectatorSession("abcd1234")
	assert session.apply_event(event()) is True
	assert session.apply_event(event()) is False
	assert session.apply_event({"fen": AFTER_E4, "lm": "e2e4", "wc": 290, "bc": 300}) is True
	assert session.snapshot.revision == 2
	assert session.snapshot.fen == AFTER_E4
	assert session.snapshot.turns == 1
	assert session.snapshot.white_centiseconds == 29000
	assert session.snapshot.last_move_capture is False


def test_spectator_session_deduplicates_replayed_events_after_reconnect() -> None:
	session = SpectatorSession("abcd1234")
	assert session.apply_event(event()) is True
	assert session.apply_event({"fen": AFTER_E4, "lm": "e2e4"}) is True
	assert session.apply_event(event()) is False
	assert session.snapshot.fen == AFTER_E4
	assert session.snapshot.revision == 2


def test_spectator_snapshot_identifies_capture_from_server_confirmed_move() -> None:
	import chess

	board = chess.Board()
	board.push_uci("e2e4")
	e4 = board.fen()
	board.push_uci("d7d5")
	d5 = board.fen()
	board.push_uci("e4d5")
	_capture = board.fen()
	session = SpectatorSession("abcd1234")
	session.apply_event(event())
	session.apply_event({"fen": e4, "lm": "e2e4"})
	session.apply_event({"fen": d5, "lm": "d7d5"})
	session.apply_event({"fen": _capture, "lm": "e4d5"})
	assert session.snapshot.last_move_capture is True


def test_metadata_only_description_waits_for_position_event_without_fabricating_one() -> None:
	session = SpectatorSession("abcd1234")
	assert session.apply_event({"id": "abcd1234", "players": {"white": {"user": {"name": "Alice"}}}}) is True
	assert session.snapshot is None
	assert session.apply_event({"fen": START, "wc": 30000, "bc": 30000}) is True
	assert session.snapshot.fen == START
	assert session.snapshot.white.name == "Alice"


def test_terminal_description_without_fen_preserves_last_confirmed_position() -> None:
	session = SpectatorSession("abcd1234")
	session.apply_event(event(AFTER_E4, turns=1))
	assert session.apply_event({"id": "abcd1234", "status": "mate", "turns": 1}) is True
	assert session.snapshot.fen == AFTER_E4
	assert session.snapshot.status == "mate"
	assert session.snapshot.revision == 2


def test_description_turn_count_without_fen_does_not_advance_position_ply() -> None:
	session = SpectatorSession("abcd1234")
	assert session.apply_event(event(AFTER_E4, turns=1, lm="e2e4"))

	assert session.apply_event({
		"id": "abcd1234", "status": "started", "turns": 2,
		"players": {"white": {"user": {"name": "Alice"}}},
	})
	metadata = session.snapshot
	assert metadata.fen == AFTER_E4
	assert metadata.turns == 1
	assert metadata.white.name == "Alice"

	assert session.apply_event({"fen": AFTER_E4_E5, "lm": "e7e5"})
	assert session.snapshot.fen == AFTER_E4_E5
	assert session.snapshot.turns == 2


def test_clock_only_description_keeps_its_reported_ply_before_position_fen_arrives() -> None:
	session = SpectatorSession("abcd1234")
	assert session.apply_event(event(AFTER_E4, turns=1, wc=300, bc=300))

	assert session.apply_event({"id": "abcd1234", "turns": 2, "wc": 300, "bc": 295})
	assert session.snapshot.fen == AFTER_E4
	assert session.snapshot.turns == 1
	assert session.clock_reading is not None
	assert session.clock_reading.black_ms == 295_000
	assert session.clock_reading.history_ply == 2

	assert session.apply_event({"fen": AFTER_E4_E5, "lm": "e7e5"})
	assert session.snapshot.turns == 2
	assert session.clock_reading.black_ms == 295_000
	assert session.clock_reading.history_ply == 2


def test_later_position_event_does_not_replace_newer_clock_metadata() -> None:
	import chess

	e4 = event(AFTER_E4, turns=1, wc=300, bc=300)
	e5 = event(AFTER_E4_E5, turns=2, lm="e7e5", wc=300, bc=295)
	nf3_board = chess.Board(AFTER_E4_E5)
	nf3_board.push_uci("g1f3")

	session = SpectatorSession("abcd1234")
	assert session.apply_event(e4)
	assert session.apply_event({"id": "abcd1234", "status": "started", "turns": 3, "wc": 291, "bc": 295})
	assert session.clock_reading.history_ply == 3
	assert session.clock_reading.white_ms == 291_000

	assert session.apply_event(e5)
	assert session.snapshot.turns == 2
	assert session.clock_reading.history_ply == 3
	assert session.clock_reading.white_ms == 291_000

	assert session.apply_event({"fen": nf3_board.fen(), "lm": "g1f3"})
	assert session.snapshot.turns == 3
	assert session.clock_reading.history_ply == 3
	assert session.clock_reading.white_ms == 291_000


def test_synchronized_tracks_only_authoritative_positions_per_connection() -> None:
	session = SpectatorSession("abcd1234")
	session.mark_connecting()
	session.mark_connected()
	assert session.synchronized is False

	# A metadata-only description does not prove the board is synchronized.
	session.apply_event({"id": "abcd1234", "status": "started"})
	assert session.synchronized is False

	session.apply_event(event())
	assert session.synchronized is True


def test_public_spectator_clock_is_historical_and_does_not_use_delayed_fen_turn() -> None:
	monotonic = [50.0]
	session = SpectatorSession("abcd1234", monotonic=lambda: monotonic[0])
	session.apply_event(event(AFTER_E4, turns=1, wc=270, bc=299))
	monotonic[0] += 10

	reading = session.clock_reading
	assert reading is not None
	assert reading.source is ClockSource.PUBLIC_SPECTATOR
	assert reading.freshness is ClockFreshness.HISTORICAL
	assert reading.state is ClockState.PAUSED
	assert reading.history_ply == 1
	assert reading.active_color is None
	assert reading.white_ms == 270_000
	assert reading.black_ms == 299_000


def test_public_spectator_retained_clock_is_not_rebased_by_event_without_clock_fields() -> None:
	monotonic = [50.0]
	session = SpectatorSession("abcd1234", monotonic=lambda: monotonic[0])
	session.apply_event(event(START, wc=270, bc=299))
	first_id = session.clock_reading.measurement_id
	monotonic[0] += 5
	session.apply_event({"fen": AFTER_E4, "lm": "e2e4"})

	assert session.clock_reading.measurement_id == first_id
	assert session.clock_reading.white_ms == 270_000


def test_public_spectator_connection_loss_marks_reading_stale_and_end_freezes_it() -> None:
	monotonic = [50.0]
	session = SpectatorSession("abcd1234", monotonic=lambda: monotonic[0])
	session.apply_event(event(START, wc=270, bc=299))
	session.mark_reconnecting()
	assert session.clock_reading.freshness is ClockFreshness.STALE
	monotonic[0] += 5
	session.mark_ended()
	frozen = session.clock_reading.white_ms
	monotonic[0] += 30

	assert session.clock_reading.state is ClockState.COMPLETED
	assert session.clock_reading.white_ms == frozen

	session.mark_reconnecting()
	assert session.synchronized is False
	session.mark_connected()
	assert session.synchronized is False

	# Reconnect metadata without a position must not claim synchronization.
	session.apply_event({"id": "abcd1234", "status": "started", "turns": 1})
	assert session.synchronized is False

	session.apply_event({"fen": AFTER_E4, "lm": "e2e4"})
	assert session.synchronized is True


def test_stream_marks_completed_game_ended_without_reconnecting() -> None:
	class API:
		def __init__(self):
			self.calls = 0

		def stream(self, game_id, cancel):
			self.calls += 1
			return (item for item in [event(status="mate")])

	api = API()
	session = SpectatorSession("abcd1234")
	service = SpectatorStreamService(api, session, "abcd1234", reconnect_delay=0)
	service.start()
	assert service.wait(1)
	assert api.calls == 1
	assert session.connection_state is SpectatorConnectionState.ENDED
	service.close()


def test_spectator_stream_reconnects_and_preserves_monotonic_state() -> None:
	class Stream:
		def __init__(self, events, fails=False):
			self.events = events
			self.fails = fails
			self.closed = False

		def __iter__(self):
			yield from self.events
			if self.fails:
				raise OSError("connection dropped")

		def close(self):
			self.closed = True

	class API:
		def __init__(self):
			self.streams = [Stream([event()], True), Stream([event(AFTER_E4, turns=1, lastMove="e2e4")])]
			self.opened = []

		def stream(self, game_id, cancel):
			assert game_id == "abcd1234"
			stream = self.streams[len(self.opened)]
			self.opened.append(stream)
			return stream

	api = API()
	session = SpectatorSession("abcd1234")
	service = SpectatorStreamService(api, session, "abcd1234", reconnect_delay=0, max_reconnects=1)
	service.start()
	assert service.wait(1)
	service.close()
	assert session.snapshot.fen == AFTER_E4
	assert session.snapshot.revision == 2
	assert session.connection_state is SpectatorConnectionState.CLOSED
	assert all(stream.closed for stream in api.opened)


def test_spectator_stream_waits_for_retry_after_rate_limit() -> None:
	waits = []

	class API:
		def __init__(self):
			self.calls = 0

		def stream(self, game_id, cancel):
			self.calls += 1
			if self.calls == 1:
				raise LichessRateLimitError("60")
			cancel.set()
			yield event()

	class TestService(SpectatorStreamService):
		def _wait_for_retry(self, delay):
			waits.append(delay)
			self._cancel.set()
			return True

	service = TestService(API(), SpectatorSession("abcd1234"), "abcd1234", reconnect_delay=0)
	service.start()
	assert service.wait(1)
	service.close()
	assert waits == [60]


def test_spectator_stream_uses_at_least_one_minute_after_any_429() -> None:
	from globalPlugins.accessibleLichess.accessible_lichess.lichess.spectator_stream import _rate_limit_delay

	assert _rate_limit_delay(LichessRateLimitError("10"), 0) == 60


def test_spectator_stream_recovers_from_transient_http_error() -> None:
	class Stream:
		def __iter__(self):
			yield event()

		def close(self):
			pass

	class API:
		def __init__(self):
			self.calls = 0

		def stream(self, _game_id, _cancel):
			self.calls += 1
			if self.calls == 1:
				raise LichessHTTPError(504)
			return Stream()

	api = API()
	session = SpectatorSession("abcd1234")
	service = SpectatorStreamService(api, session, "abcd1234", reconnect_delay=0, max_reconnects=1)
	service.start()
	snapshot = service.get_snapshot(timeout=2)
	service.close()

	assert api.calls == 2
	assert snapshot is not None and snapshot.fen == START


def test_spectator_stream_reports_authentication_terminal_reason() -> None:
	class API:
		def stream(self, _game_id, _cancel):
			raise LichessHTTPError(401)

	session = SpectatorSession("abcd1234")
	service = SpectatorStreamService(API(), session, "abcd1234", max_reconnects=3)
	service.start()
	assert service.wait(2)
	assert service.terminal_reason is StreamTerminalReason.AUTHENTICATION
	service.close()


def test_spectator_stream_close_cancels_and_closes_blocked_response() -> None:
	entered = threading.Event()
	closed = threading.Event()
	cancelled = threading.Event()

	class BlockingStream:
		def __iter__(self):
			entered.set()
			cancelled.wait(1)
			yield event()

		def close(self):
			closed.set()
			cancelled.set()

	class API:
		def stream(self, game_id, cancel):
			return BlockingStream()

	service = SpectatorStreamService(API(), SpectatorSession("abcd1234"), "abcd1234")
	service.start()
	assert entered.wait(1)
	service.close()
	assert closed.wait(1)
	assert service.session.connection_state is SpectatorConnectionState.CLOSED
