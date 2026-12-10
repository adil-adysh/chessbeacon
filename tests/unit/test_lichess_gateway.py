from __future__ import annotations

import threading

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import RequestPriority
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessRateLimitError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.gateway import (
	LichessApiGateway,
	LichessRequestCancelledError,
	RequestIdentity,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.transport import HTTPResponse


def test_gateway_public_client_adapts_5arg_request_transport() -> None:
	seen: list[tuple[str, str]] = []

	def strict_request_transport(url: str, timeout: float, headers: dict, method: str, body: bytes | None) -> HTTPResponse:
		seen.append((method, url))
		return HTTPResponse(200, {}, b'{"id":"player1","username":"Player1"}')

	gateway = LichessApiGateway(transport=strict_request_transport)
	try:
		profile = gateway.public_client.get_user("player1")
		assert profile.username == "Player1"
		assert seen == [("GET", "https://lichess.org/api/user/player1")]
	finally:
		gateway.close()


def test_gateway_deduplicates_equivalent_reads_and_not_mutations() -> None:
	gateway = LichessApiGateway()
	try:
		started = threading.Event()
		release = threading.Event()
		calls = 0

		def read_work() -> str:
			nonlocal calls
			calls += 1
			started.set()
			assert release.wait(timeout=2.0)
			return "shared-result"

		identity = RequestIdentity("GET", "/api/broadcast", (("nb", "100"),))
		results: list[str] = []
		t1 = threading.Thread(target=lambda: results.append(gateway.execute(identity, read_work)))
		t1.start()
		assert started.wait(timeout=2.0)
		t2 = threading.Thread(target=lambda: results.append(gateway.execute(identity, read_work)))
		t2.start()
		release.set()
		t1.join(timeout=2.0)
		t2.join(timeout=2.0)

		assert calls == 1
		assert results == ["shared-result", "shared-result"]
		assert gateway.metrics()["deduplicated_requests"] == 1

		mut_calls = 0

		def mutation() -> int:
			nonlocal mut_calls
			mut_calls += 1
			return mut_calls

		mut_id = RequestIdentity("POST", "/api/challenge/abc/accept", semantics="mutation")
		assert gateway.execute(mut_id, mutation) == 1
		assert gateway.execute(mut_id, mutation) == 2
		assert mut_calls == 2
	finally:
		gateway.close()


def test_gateway_executes_foreground_and_game_actions_ahead_of_background_warmup() -> None:
	gateway = LichessApiGateway()
	try:
		gate = threading.Event()
		order: list[str] = []

		def blocker() -> str:
			assert gate.wait(timeout=2.0)
			order.append("blocker")
			return "ok"

		t_block = threading.Thread(
			target=lambda: gateway.execute(RequestIdentity("GET", "/block"), blocker, priority=RequestPriority.WARMUP)
		)
		t_block.start()
		# Wait briefly until blocker enters work by polling a quick probe? No: use a synchronized start event!
		gate.set()
		t_block.join(timeout=2.0)

		order.clear()
		hold = threading.Event()
		entered = threading.Event()

		def hold_slot() -> None:
			entered.set()
			assert hold.wait(timeout=2.0)

		t_hold = threading.Thread(
			target=lambda: gateway.execute(RequestIdentity("GET", "/hold"), hold_slot, priority=RequestPriority.WARMUP)
		)
		t_hold.start()
		assert entered.wait(timeout=2.0)

		t_bg = threading.Thread(
			target=lambda: gateway.execute(
				RequestIdentity("GET", "/bg"),
				lambda: order.append("warmup"),
				priority=RequestPriority.WARMUP,
			)
		)
		t_fg = threading.Thread(
			target=lambda: gateway.execute(
				RequestIdentity("GET", "/fg"),
				lambda: order.append("foreground"),
				priority=RequestPriority.FOREGROUND,
			)
		)
		t_game = threading.Thread(
			target=lambda: gateway.execute(
				RequestIdentity("POST", "/move", semantics="mutation"),
				lambda: order.append("game_action"),
				priority=RequestPriority.GAME_ACTION,
			)
		)
		t_bg.start()
		t_fg.start()
		t_game.start()
		# Wait until all three threads have queued before releasing the occupied slot.
		deadline_checks = 0
		while gateway.metrics()["background_queue_length"] < 1 and deadline_checks < 100:
			threading.Event().wait(0.01)
			deadline_checks += 1
		threading.Event().wait(0.05)
		hold.set()
		for t in (t_hold, t_bg, t_fg, t_game):
			t.join(timeout=2.0)

		assert order.index("game_action") < order.index("foreground") < order.index("warmup")
	finally:
		gateway.close()


def test_gateway_shares_429_cooldown_across_public_and_authenticated_requests() -> None:
	now = [100.0]
	gateway = LichessApiGateway(clock=lambda: now[0])
	try:
		def raise_429():
			raise LichessRateLimitError("30")

		with pytest.raises(LichessRateLimitError):
			gateway.execute(
				RequestIdentity("GET", "/api/broadcast", auth_partition="public"),
				raise_429,
			)
		# Official Lichess API rule: wait a full 60 seconds minimum on HTTP 429.
		assert gateway.cooldown_remaining_seconds() == pytest.approx(60.0)

		called = False

		def should_not_run() -> str:
			nonlocal called
			called = True
			return "ok"

		with pytest.raises(LichessRateLimitError):
			gateway.execute(
				RequestIdentity("GET", "/api/account/playing", account_partition="u1", auth_partition="authenticated"),
				should_not_run,
			)
		assert called is False

		now[0] += 61.0
		assert gateway.cooldown_remaining_seconds() == 0.0
		assert (
			gateway.execute(
				RequestIdentity("GET", "/api/account/playing", account_partition="u1", auth_partition="authenticated"),
				lambda: "recovered",
			)
			== "recovered"
		)
	finally:
		gateway.close()


def test_gateway_cancels_queued_request_when_all_waiters_cancel() -> None:
	gateway = LichessApiGateway()
	try:
		hold = threading.Event()
		entered = threading.Event()
		t_hold = threading.Thread(
			target=lambda: gateway.execute(
				RequestIdentity("GET", "/hold"),
				lambda: (entered.set(), hold.wait(2.0)),
			)
		)
		t_hold.start()
		assert entered.wait(timeout=2.0)

		cancel = threading.Event()
		ran = False

		def skipped() -> str:
			nonlocal ran
			ran = True
			return "x"

		err: list[Exception] = []

		def call_cancel() -> None:
			try:
				gateway.execute(RequestIdentity("GET", "/cancel-me"), skipped, cancel_event=cancel)
			except LichessRequestCancelledError as exc:
				err.append(exc)

		t_cancel = threading.Thread(target=call_cancel)
		t_cancel.start()
		threading.Event().wait(0.02)
		cancel.set()
		t_cancel.join(timeout=2.0)
		hold.set()
		t_hold.join(timeout=2.0)

		assert len(err) == 1
		assert isinstance(err[0], LichessRequestCancelledError)
		assert ran is False
	finally:
		gateway.close()
