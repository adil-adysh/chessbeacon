"""Deterministic regression tests covering Phase 3 findings CB-34 through CB-53."""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import date
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application import lifecycle
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_browser import (
	BroadcastAccountState,
	BroadcastBrowserController,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_filters import (
	DateRange,
	EventFilter,
	filter_events,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_models import (
	BroadcastGame,
	BroadcastTournament,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.lichess_platform import (
	AccountAuthStatus,
	AccountStateSnapshot,
	CompletedGameFilter,
	CompletedGameSort,
	CompletedGameSummary,
	DataSnapshot,
	RequestPriority,
	SynchronizationState,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.my_games import MyGamesController
from globalPlugins.accessibleLichess.accessible_lichess.application.operations import OperationCoordinator
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import (
	ApplicationRuntime,
	CleanupStatus,
	RuntimePhase,
	TaskScopeKind,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.account_service import LichessAccountService
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_gateway import AsyncLichessApiGateway
from globalPlugins.accessibleLichess.accessible_lichess.lichess.auth import LichessOAuth
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import (
	HTTPResponse,
	LichessRateLimitError,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.credentials import (
	WindowsCredentialStore,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.gateway import RequestIdentity
from globalPlugins.accessibleLichess.accessible_lichess.lichess.persistent_store import (
	PersistentLichessStore,
	StorageReadiness,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming.rate_limit import (
	RateLimitAuthority,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.sync_service import LichessPlatform

_VALID_PGN = '[Event "Test"]\n[Site "https://lichess.org/game0001"]\n\n1. e4 e5 *\n'


class _MemoryBackend:
	def __init__(self, initial: str | None = None, *, hold_load: threading.Event | None = None) -> None:
		self._value = initial
		self._hold_load = hold_load
		self.load_entered = threading.Event()

	def read(self, _target: str) -> str | None:
		self.load_entered.set()
		if self._hold_load is not None:
			self._hold_load.wait(timeout=2.0)
		return self._value

	def write(self, _target: str, secret: str) -> None:
		self._value = secret

	def delete(self, _target: str) -> None:
		self._value = None


def _run_on_runtime(runtime: ApplicationRuntime, fn, *, timeout: float = 5.0):
	"""Execute one coroutine callable on ``runtime`` and return its value or re-raise."""
	done = threading.Event()
	box: list[object] = []
	err: list[BaseException] = []

	async def _wrapper() -> None:
		try:
			box.append(await fn())
		except BaseException as exc:  # noqa: BLE001 - test helper forwards error
			err.append(exc)
		finally:
			done.set()

	runtime.submit(_wrapper, name="test-run", owner="test")
	assert done.wait(timeout=timeout), "runtime submission did not finish before timeout"
	if err:
		raise err[0]
	return box[0] if box else None


def _sample_game(idx: int, *, ts_ms: int | None = None, opp: str | None = None) -> CompletedGameSummary:
	gid = f"g{idx:07d}"
	opp_name = opp if opp is not None else f"Opponent{idx % 25}"
	ts = 1_700_000_000_000 + (idx * 1000) if ts_ms is None else ts_ms
	is_white = idx % 2 == 0
	return CompletedGameSummary(
		game_id=gid,
		rated=is_white,
		variant="standard",
		speed="blitz",
		perf="blitz",
		created_at_ms=ts,
		last_move_at_ms=ts,
		status="mate",
		winner="white" if idx % 3 == 0 else "black" if idx % 3 == 1 else None,
		user_color="white" if is_white else "black",
		user_result="win" if idx % 3 == 0 else "loss" if idx % 3 == 1 else "draw",
		white_name="Me" if is_white else opp_name,
		black_name=opp_name if is_white else "Me",
		opponent_name=opp_name,
		opponent_rating=1800,
	)


# --- CB-34 & CB-51: Shutdown semantics and coroutine cleanup ---


def test_cb34_failed_and_timed_out_hooks_and_false_worker_close_prevent_clean_shutdown() -> None:
	runtime = ApplicationRuntime(name="CB34Runtime")
	runtime.start(wait=True)

	async def broken_hook() -> None:
		raise RuntimeError("cleanup boom")

	async def slow_hook() -> None:
		await asyncio.sleep(1.5)

	runtime.add_shutdown_hook("broken", broken_hook)
	report = runtime.shutdown(timeout=1.5)
	assert report.clean is False
	assert any(h.name == "broken" and h.status is CleanupStatus.FAILED for h in report.hook_results)

	runtime2 = ApplicationRuntime(name="CB34SlowHookRuntime")
	runtime2.start(wait=True)
	runtime2.add_shutdown_hook("slow", slow_hook)
	report2 = runtime2.shutdown(timeout=0.3)
	assert report2.clean is False
	assert report2.deadline_exceeded is True
	assert any(h.name == "slow" and h.status is CleanupStatus.TIMED_OUT for h in report2.hook_results)

	runtime3 = ApplicationRuntime(name="CB34WorkerFalseRuntime")
	runtime3.start(wait=True)
	worker = runtime3.blocking_worker("DB", capacity=1)
	release = threading.Event()
	entered = threading.Event()
	worker.set_on_close(lambda: (_ for _ in ()).throw(RuntimeError("worker close failed")))

	async def hold() -> None:
		await worker.run(lambda: (entered.set(), release.wait(2.0)))

	runtime3.submit(hold, name="hold", owner="test")
	assert entered.wait(2.0)
	report3 = runtime3.shutdown(timeout=0.1)
	release.set()
	assert report3.clean is False
	assert report3.surviving_workers or not all(w.closed for w in report3.active_workers)


def test_cb34_with_external_outcomes_and_recovery_preserves_original_failure() -> None:
	runtime = ApplicationRuntime(name="CB34ExtRuntime")
	runtime.start(wait=True)
	worker = runtime.blocking_worker("RecoveryWorker", capacity=1)
	entered = threading.Event()
	release = threading.Event()
	runtime.submit(lambda: worker.run(lambda: (entered.set(), release.wait(2.0))), name="hold", owner="test")
	assert entered.wait(2.0)

	report = runtime.shutdown(timeout=0.05)
	assert report.clean is False
	degraded = report.with_external_outcomes(database_closed=False, deadline_exceeded=True)
	assert degraded.clean is False
	assert degraded.database_closed is False

	release.set()
	deadline = time.monotonic() + 2.0
	recovered = runtime.check_recovery()
	while recovered is not None and recovered.still_surviving_workers and time.monotonic() < deadline:
		time.sleep(0.01)
		recovered = runtime.check_recovery()
	assert recovered is not None
	assert recovered.initial_report.clean is False
	assert "RecoveryWorker" in recovered.recovered_workers


def test_cb51_coroutine_async_finally_runs_and_cancellation_suppressor_fails_clean_shutdown() -> None:
	cleaned = threading.Event()
	runtime = ApplicationRuntime(name="CB51CleanRuntime")
	runtime.start(wait=True)

	async def task_with_finally() -> None:
		try:
			await asyncio.sleep(30.0)
		finally:
			cleaned.set()

	runtime.submit(task_with_finally, name="finally-task", owner="test")
	time.sleep(0.05)
	report = runtime.shutdown(timeout=2.0)
	assert report.clean is True
	assert cleaned.is_set()

	# Suppressing cancellation makes task un-cancellable within deadline -> not clean
	runtime2 = ApplicationRuntime(name="CB51SuppressRuntime")
	runtime2.start(wait=True)
	release = threading.Event()
	started = threading.Event()

	async def suppress_cancel() -> None:
		started.set()
		while not release.is_set():
			try:
				await asyncio.sleep(0.05)
			except asyncio.CancelledError:
				pass

	runtime2.submit(suppress_cancel, name="suppress", owner="test")
	assert started.wait(2.0)
	report2 = runtime2.shutdown(timeout=0.1)
	release.set()
	assert report2.clean is False


# --- CB-35: Database owner & closure ordering ---


def test_cb35_blocked_db_worker_prevents_premature_store_closure(tmp_path) -> None:
	db_path = tmp_path / "cb35.redb"
	runtime = ApplicationRuntime(name="CB35Runtime")
	runtime.start(wait=True)
	platform = LichessPlatform(db_path=db_path, runtime=runtime, defer_store_open=False)
	entered = threading.Event()
	release = threading.Event()

	def blocked_db_call() -> None:
		entered.set()
		release.wait(2.0)

	async def run_blocked() -> None:
		assert platform.blocking.database is not None
		await platform.blocking.run_database(blocked_db_call)

	runtime.submit(run_blocked, name="blocked-db", owner="test")
	assert entered.wait(2.0)
	platform.close()
	report = runtime.shutdown(timeout=0.05)
	assert report.clean is False
	# Must refuse to destroy store underneath surviving worker
	assert platform.close_store() is False
	assert not platform.store.is_closed
	release.set()
	# Once released and worker exited via on_close, store is closed and close_store is idempotent True
	deadline = time.monotonic() + 2.0
	while platform.blocking.database is not None and not platform.blocking.database.closed and time.monotonic() < deadline:
		time.sleep(0.01)
	assert platform.close_store() is True
	assert platform.store.is_closed is True


# --- CB-36 & CB-37: BlockingWorker physical capacity and persistent exit signal ---


def test_cb36_cancellation_cannot_bypass_physical_queue_capacity() -> None:
	runtime = ApplicationRuntime(name="CB36Runtime")
	runtime.start(wait=True)
	worker = runtime.blocking_worker("BoundedWorker", capacity=3)
	started = threading.Event()
	release = threading.Event()
	durable_ran: list[str] = []

	async def scenario() -> dict[str, int]:
		t1 = asyncio.create_task(worker.run(lambda: (started.set(), release.wait(2.0))))
		while not started.is_set():
			await asyncio.sleep(0.005)
		t2 = asyncio.create_task(worker.run(lambda: durable_ran.append("non-durable"), skip_if_cancelled=True))
		t3 = asyncio.create_task(worker.run(lambda: durable_ran.append("durable"), skip_if_cancelled=False))
		await asyncio.sleep(0.02)
		# Cancel awaiting coroutines for both queued non-durable and durable items.
		# Durable item keeps its physical slot until worker executes it; capacity bound stays <= 3.
		t2.cancel()
		t3.cancel()
		t4 = asyncio.create_task(worker.run(lambda: durable_ran.append("extra-blocked"), skip_if_cancelled=True))
		with pytest.raises(asyncio.CancelledError):
			await t2
		with pytest.raises(asyncio.CancelledError):
			await t3
		stats_mid = worker.stats()
		assert stats_mid.inflight <= 3
		assert stats_mid.queued + stats_mid.active <= 3
		release.set()
		await t1
		await t4
		for _ in range(100):
			if worker.stats().inflight == 0:
				break
			await asyncio.sleep(0.01)
		return {"inflight": worker.stats().inflight}

	try:
		res = _run_on_runtime(runtime, scenario, timeout=3.0)
		assert res["inflight"] == 0
		assert "durable" in durable_ran
		assert "non-durable" not in durable_ran
	finally:
		release.set()
		runtime.shutdown(timeout=2.0)


def test_cb37_immediate_worker_exit_never_loses_completion_signal() -> None:
	runtime = ApplicationRuntime(name="CB37Runtime")
	runtime.start(wait=True)
	worker = runtime.blocking_worker("FastExitWorker", capacity=1)

	async def close_twice() -> tuple[bool, bool]:
		r1, r2 = await asyncio.gather(worker.aclose(timeout=1.0), worker.aclose(timeout=1.0))
		return r1, r2

	try:
		r1, r2 = _run_on_runtime(runtime, close_twice, timeout=2.0)
		assert r1 is True
		assert r2 is True
	finally:
		runtime.shutdown(timeout=2.0)


# --- CB-38: Task creation cancellation race ---


def test_cb38_cancellation_during_factory_prevents_execution_without_warnings() -> None:
	runtime = ApplicationRuntime(name="CB38Runtime")
	runtime.start(wait=True)
	factory_entered = threading.Event()
	release_factory = threading.Event()
	body_executed: list[str] = []

	def slow_factory():
		factory_entered.set()
		release_factory.wait(2.0)

		async def work() -> None:
			body_executed.append("ran")

		return work()

	sub = runtime.submit(slow_factory, name="cb38-race", owner="test")
	assert factory_entered.wait(2.0)
	sub.cancel()
	release_factory.set()
	report = runtime.shutdown(timeout=2.0)
	assert report.clean is True
	assert body_executed == []


# --- CB-39, CB-48, CB-49: Dispatch-time cooldown, accounting & shared rate-limit authority ---


def test_cb39_queued_requests_recheck_cooldown_before_network_dispatch() -> None:
	now = [100.0]
	authority = RateLimitAuthority(clock=lambda: now[0])
	runtime = ApplicationRuntime(name="CB39Runtime")
	runtime.start(wait=True)
	gw = AsyncLichessApiGateway(runtime, clock=lambda: now[0], rate_limit_authority=authority)
	gw.start()
	dispatched: list[str] = []
	release_a = asyncio.Event()

	async def call_a() -> str:
		dispatched.append("A")
		await release_a.wait()
		raise LichessRateLimitError("10")

	async def call_b() -> str:
		dispatched.append("B")
		return "B-ok"

	async def scenario() -> None:
		id_a = RequestIdentity(method="GET", endpoint="/a")
		id_b = RequestIdentity(method="GET", endpoint="/b")
		ta = asyncio.create_task(gw.execute(id_a, call_a, priority=RequestPriority.FOREGROUND, deduplicable=False))
		tb = asyncio.create_task(gw.execute(id_b, call_b, priority=RequestPriority.WARMUP, deduplicable=False))
		await asyncio.sleep(0.02)
		release_a.set()
		with pytest.raises(LichessRateLimitError):
			await ta
		# Queued B must see active cooldown BEFORE dispatch
		with pytest.raises(LichessRateLimitError):
			await tb
		assert dispatched == ["A"]
		# Advance past 60s Lichess floor
		now[0] += 61.0
		res = await gw.execute(id_b, call_b, priority=RequestPriority.WARMUP, deduplicable=False)
		assert res == "B-ok"
		assert dispatched == ["A", "B"]

	try:
		_run_on_runtime(runtime, scenario, timeout=3.0)
	finally:
		runtime.shutdown(timeout=2.0)


def test_cb48_abandoned_and_cancelled_requests_return_accounting_to_zero() -> None:
	runtime = ApplicationRuntime(name="CB48Runtime")
	runtime.start(wait=True)
	gw = AsyncLichessApiGateway(runtime)
	gw.start()
	gate = asyncio.Event()

	async def blocker() -> str:
		await gate.wait()
		return "ok"

	async def scenario() -> None:
		id1 = RequestIdentity(method="GET", endpoint="/bg1")
		id2 = RequestIdentity(method="GET", endpoint="/bg2")
		t1 = asyncio.create_task(gw.execute(id1, blocker, priority=RequestPriority.FOREGROUND))
		await asyncio.sleep(0.01)
		t2 = asyncio.create_task(gw.execute(id2, blocker, priority=RequestPriority.WARMUP))
		await asyncio.sleep(0.01)
		t2.cancel()
		with pytest.raises(asyncio.CancelledError):
			await t2
		gate.set()
		assert await t1 == "ok"
		m = gw.metrics()
		assert m["background_queue_length"] == 0
		assert m["active_network_operations"] == 0
		assert m["queued_calls"] == 0
		assert m["pending_calls"] == 0

	try:
		_run_on_runtime(runtime, scenario, timeout=3.0)
	finally:
		runtime.shutdown(timeout=2.0)


def test_cb49_sync_and_async_gateways_share_rate_limit_authority_on_platform() -> None:
	now = [500.0]
	runtime = ApplicationRuntime(name="CB49Runtime")
	runtime.start(wait=True)
	platform = LichessPlatform(db_path=None, runtime=runtime, clock=lambda: now[0])
	try:
		assert platform.async_gateway is not None
		assert platform.async_gateway.rate_limit_authority is platform.rate_limit_authority
		assert platform.gateway.rate_limit_authority is platform.rate_limit_authority
		platform.async_gateway.record_rate_limit("5")
		assert platform.gateway.cooldown_remaining_seconds() == pytest.approx(60.0)
		with pytest.raises(LichessRateLimitError):
			platform.gateway.execute(RequestIdentity(method="GET", endpoint="/x"), lambda: "nope")
	finally:
		platform.close()
		runtime.shutdown(timeout=2.0)


# --- CB-40, CB-41, CB-42, CB-52: Async DB init, bounded My Games pagination & PGN ---


def test_cb40_and_cb52_large_history_bounded_projection_pagination_and_filter_supersession(tmp_path) -> None:
	db_path = tmp_path / "large_history.redb"
	runtime = ApplicationRuntime(name="CB40Runtime")
	runtime.start(wait=True)
	store = PersistentLichessStore(db_path)
	try:
		games = [_sample_game(i, ts_ms=1_700_000_000_000 + (i // 5) * 1000) for i in range(1000)]
		store.upsert_completed_games("acc1", games)
		page1 = store.query_completed_games_page("acc1", CompletedGameFilter(), CompletedGameSort.RECENT, limit=50)
		assert len(page1.items) == 50
		assert page1.total_downloaded == 1000
		assert page1.has_more_local is True
		assert page1.next_cursor is not None
		page2 = store.query_completed_games_page(
			"acc1", CompletedGameFilter(), CompletedGameSort.RECENT, limit=50, cursor=page1.next_cursor
		)
		assert len(page2.items) == 50
		assert {g.game_id for g in page1.items}.isdisjoint({g.game_id for g in page2.items})

		gate_a = threading.Event()
		a_entered = threading.Event()

		class _FakeRepo:
			def __init__(self) -> None:
				self._snap = DataSnapshot(
					items=page1.items,
					has_value=True,
					dataset_identity="completed_games",
					account_identity="acc1",
					synchronization_state=SynchronizationState.PARTIAL,
				)

			def snapshot(self):
				return self._snap

			def total_downloaded(self) -> int:
				return 1000

			def subscribe(self, listener):
				return lambda: None

			def sync_cursor(self):
				return SimpleNamespace(exhausted_older=False)

			def query(self, criteria=None, sort=CompletedGameSort.RECENT, *, limit=None, offset=0):
				return ()

			async def query_page_async(self, criteria, sort, *, limit=50, offset=0, cursor=None, account_id=None):
				if criteria.opponent_query == "filterA":
					a_entered.set()
					await asyncio.to_thread(gate_a.wait, 2.0)
				return store.query_completed_games_page(
					account_id or "acc1", criteria, sort, limit=limit, offset=offset, cursor=cursor
				)

		account = SimpleNamespace(
			state=lambda: AccountStateSnapshot(status=AccountAuthStatus.VERIFIED, account_id="acc1", username="Me"),
			subscribe=lambda _cb: (lambda: None),
		)
		exports = SimpleNamespace(supports_async=True, get_cached_pgn=lambda *_a, **_k: None)
		ctrl = MyGamesController(
			account,  # type: ignore[arg-type]
			_FakeRepo(),  # type: ignore[arg-type]
			exports,  # type: ignore[arg-type]
			OperationCoordinator("cb40"),
			SimpleNamespace(submit=lambda w, c: None),  # type: ignore[arg-type]
			runtime=runtime,
			dispatch=lambda cb: cb(),
		)
		try:
			assert len(ctrl.state().visible_games) == 50
			assert ctrl.state().total_downloaded == 1000
			ctrl.set_filter(CompletedGameFilter(opponent_query="filterA"))
			assert a_entered.wait(2.0)
			ctrl.set_filter(CompletedGameFilter(opponent_query="Opponent0"))
			deadline = time.monotonic() + 2.0
			while ctrl.state().query_in_progress and time.monotonic() < deadline:
				time.sleep(0.01)
			gate_a.set()
			time.sleep(0.05)
			assert ctrl.state().filter.opponent_query == "Opponent0"
			assert all("Opponent0" in g.opponent_name for g in ctrl.state().visible_games)
		finally:
			ctrl.close()
	finally:
		store.close()
		runtime.shutdown(timeout=2.0)


def test_cb41_deferred_store_initialization_keeps_menu_startup_nonblocking(tmp_path) -> None:
	runtime = ApplicationRuntime(name="CB41Runtime")
	runtime.start(wait=False)
	platform = LichessPlatform(db_path=tmp_path / "cb41.redb", runtime=runtime, defer_store_open=True)
	try:
		assert platform.store.readiness.value == StorageReadiness.NOT_INITIALIZED.value
		states: list[object] = []
		platform.subscribe_storage_readiness(states.append)
		readiness = _run_on_runtime(runtime, platform.initialize_async, timeout=3.0)
		assert readiness.value in {StorageReadiness.READY.value, StorageReadiness.DEGRADED_TO_MEMORY.value}
		assert platform.store.is_ready
		assert states[-1] is readiness
	finally:
		platform.close()
		runtime.shutdown(timeout=2.0)


def test_cb42_persistent_pgn_retrieval_and_review_build_run_outside_ui_thread(tmp_path) -> None:
	runtime = ApplicationRuntime(name="CB42Runtime")
	runtime.start(wait=True)
	platform = LichessPlatform(db_path=tmp_path / "cb42.redb", runtime=runtime, defer_store_open=False)
	try:
		platform.store.save_game_pgn("game0001", _VALID_PGN, account_id="acc1")
		assert platform.game_exports.get_memory_cached_pgn("game0001", account_id="acc1") is None
		pgn, review = _run_on_runtime(
			runtime,
			lambda: platform.game_exports.fetch_review_async("game0001", account_id="acc1"),
			timeout=3.0,
		)
		assert "1. e4 e5" in pgn
		assert review.move_count == 2
		assert platform.game_exports.get_memory_cached_pgn("game0001", account_id="acc1") is not None
	finally:
		platform.close()
		runtime.shutdown(timeout=2.0)


# --- CB-43: Blocked native credential ops cannot block AccountService.state() ---


def test_cb43_blocked_credential_load_does_not_block_state_queries() -> None:
	hold = threading.Event()
	backend = _MemoryBackend("tok", hold_load=hold)
	creds = WindowsCredentialStore("TestService", backend=backend)
	guard = WindowsCredentialStore("TestGuard", backend=_MemoryBackend(None))
	oauth = LichessOAuth("cid", creds, transport=lambda *a, **k: HTTPResponse(200, {}, b"{}"))
	svc = LichessAccountService(
		oauth=oauth,
		active_game_guard=guard,
		defer_init=True,
	)
	try:
		worker = threading.Thread(target=lambda: creds.load(), daemon=True)
		worker.start()
		assert backend.load_entered.wait(2.0)
		t0 = time.monotonic()
		snap = svc.state()
		elapsed = time.monotonic() - t0
		assert elapsed < 0.2
		assert snap is not None
		# Also ensure restore_saved_account_async runs credential checks outside _lock
		worker2 = threading.Thread(target=svc.restore_saved_account_async, daemon=True)
		worker2.start()
		t1 = time.monotonic()
		snap2 = svc.state()
		assert (time.monotonic() - t1) < 0.2
		assert snap2 is not None
	finally:
		hold.set()
		svc.close()


# --- CB-44: Per-timestamp DST conversion for LOCAL and named zones ---


def test_cb44_dst_timestamps_use_per_date_offset_across_seasons() -> None:
	winter_ms = 1_705_320_000_000  # 2024-01-15T12:00:00Z
	summer_ms = 1_721_044_800_000  # 2024-07-15T12:00:00Z
	e_winter = BroadcastTournament(id="w1", name="Winter", slug="winter", url="https://lichess.org/broadcast/w/w1", rounds=(), dates=(winter_ms,))
	e_summer = BroadcastTournament(id="s1", name="Summer", slug="summer", url="https://lichess.org/broadcast/s/s1", rounds=(), dates=(summer_ms,))
	london_late_winter = BroadcastTournament(id="lw", name="LW", slug="lw", url="https://lichess.org/broadcast/lw/lw", rounds=(), dates=(1_705_361_400_000,))
	london_late_summer = BroadcastTournament(id="ls", name="LS", slug="ls", url="https://lichess.org/broadcast/ls/ls", rounds=(), dates=(1_721_086_200_000,))
	assert [
		e.id
		for e in filter_events(
			(london_late_winter, london_late_summer),
			EventFilter(date_range=DateRange(start=date(2024, 1, 15), end=date(2024, 1, 15))),
			local_timezone="Europe/London",
		)
	] == ["lw"]
	assert [
		e.id
		for e in filter_events(
			(london_late_winter, london_late_summer),
			EventFilter(date_range=DateRange(start=date(2024, 7, 16), end=date(2024, 7, 16))),
			local_timezone="Europe/London",
		)
	] == ["ls"]
	assert len(
		filter_events(
			(e_winter, e_summer),
			EventFilter(date_range=DateRange(start=date(2024, 1, 1), end=date(2024, 12, 31))),
			local_timezone="LOCAL",
		)
	) == 2


# --- CB-45 & CB-46: Generation-aware navigation, event-driven account & single shutdown deadline ---


def test_cb45_superseded_deferred_navigation_intent_does_not_open_wrong_game() -> None:
	import sys

	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	before_ui = set(sys.modules)
	_ensure_fake_wx_and_nvda()
	from globalPlugins.accessibleLichess.accessible_lichess.ui import broadcast_dialog
	try:
		dlg = broadcast_dialog.OfficialBroadcastsDialog.__new__(broadcast_dialog.OfficialBroadcastsDialog)
		dlg._closing = False
		dlg._nav_generation = 3
		dlg._browser_page = "games"
		dlg._active_round_id = "round-1"
		dlg._watcher = None
		dlg._games = {
			"g1": BroadcastGame(game_id="g1", white="A", black="B", result="*", fen="", fens=(), uci_moves=(), last_move_san="", pgn="", revision=1),
			"g2": BroadcastGame(game_id="g2", white="C", black="D", result="*", fen="", fens=(), uci_moves=(), last_move_san="", pgn="", revision=1),
		}
		opened: list[str | None] = []
		dlg._game_rows = SimpleNamespace(select=lambda _gid: True)
		dlg._watch_selected_game = lambda *, game_id=None: opened.append(game_id)
		dlg._controller = SimpleNamespace(
			state=SimpleNamespace(closed=False),
			account=BroadcastAccountState(account_id="acc1"),
		)

		intent = broadcast_dialog.DirectNavigationIntent(
			navigation_generation=3,
			account_id="acc1",
			round_id="round-1",
			game_id="g1",
			request_id=1,
		)
		dlg._nav_generation += 1
		dlg._open_direct_game_intent(intent)
		assert opened == []

		intent2 = broadcast_dialog.DirectNavigationIntent(
			navigation_generation=dlg._nav_generation,
			account_id="acc1",
			round_id="round-1",
			game_id="g1",
			request_id=2,
		)
		dlg._open_direct_game_intent(intent2)
		assert opened == ["g1"]
	finally:
		for mod_name in list(sys.modules):
			if mod_name not in before_ui and mod_name.startswith("globalPlugins.accessibleLichess.accessible_lichess.ui."):
				sys.modules.pop(mod_name, None)


def test_cb46_shared_shutdown_deadline_across_slow_phases(monkeypatch) -> None:
	import sys
	import types

	from tests.unit.test_broadcast_retry import _ensure_fake_wx_and_nvda

	before_mods = set(sys.modules)
	_ensure_fake_wx_and_nvda()
	if "globalPluginHandler" not in sys.modules:
		gp = types.ModuleType("globalPluginHandler")
		gp.GlobalPlugin = object
		monkeypatch.setitem(sys.modules, "globalPluginHandler", gp)
	if "gui" not in sys.modules:
		gui_mod = types.ModuleType("gui")
		gui_mod.mainFrame = None
		monkeypatch.setitem(sys.modules, "gui", gui_mod)
	if "scriptHandler" not in sys.modules:
		sh_mod = types.ModuleType("scriptHandler")
		sh_mod.script = lambda **_k: (lambda fn: fn)
		monkeypatch.setitem(sys.modules, "scriptHandler", sh_mod)
	if "addonHandler" not in sys.modules:
		ah_mod = types.ModuleType("addonHandler")
		ah_mod.initTranslation = lambda: None
		monkeypatch.setitem(sys.modules, "addonHandler", ah_mod)
	if "nvwave" not in sys.modules:
		nw_mod = types.ModuleType("nvwave")
		nw_mod.playWaveFile = lambda *_a, **_k: None
		monkeypatch.setitem(sys.modules, "nvwave", nw_mod)
	if "config" not in sys.modules:
		cfg_mod = types.ModuleType("config")
		cfg_mod.conf = {"spec": {}}
		monkeypatch.setitem(sys.modules, "config", cfg_mod)
	if "api" not in sys.modules:
		api_mod = types.ModuleType("api")
		api_mod.getFocusObject = lambda: None
		monkeypatch.setitem(sys.modules, "api", api_mod)
	if "tones" not in sys.modules:
		tones_mod = types.ModuleType("tones")
		tones_mod.beep = lambda *_a, **_k: None
		monkeypatch.setitem(sys.modules, "tones", tones_mod)

	from globalPlugins.accessibleLichess import nvda_integration

	old_budget = nvda_integration._TOTAL_SHUTDOWN_BUDGET_SECONDS
	nvda_integration._TOTAL_SHUTDOWN_BUDGET_SECONDS = 0.25
	try:
		lifecycle.begin_application_generation()
		release = threading.Event()
		plugin = nvda_integration.GlobalPlugin.__new__(nvda_integration.GlobalPlugin)
		plugin._terminated = False
		plugin._diagnostics = None
		plugin._ui_heartbeat = None
		plugin._ui_watchdog = SimpleNamespace(stop=lambda: None)
		plugin._menu_account_unsubscribe = None
		plugin._storage_readiness_unsub = None
		plugin._runtime_readiness_unsub = None
		plugin._sound_sink = SimpleNamespace(close=lambda: release.wait(2.0))
		plugin._navigation = SimpleNamespace(close_chessbeacon=lambda: None)
		plugin._menu = None
		plugin._dialog = None
		plugin._review_dialog = None
		plugin._offline_dialog = None
		plugin._platform = SimpleNamespace(
			close=lambda: release.wait(2.0),
			close_store=lambda: True,
			blocking=SimpleNamespace(database=None),
			store=SimpleNamespace(is_closed=True),
		)
		plugin._runtime = ApplicationRuntime(name="CB46Runtime")
		plugin._runtime.start(wait=True)

		t0 = time.monotonic()
		plugin._terminate_unchecked()
		elapsed = time.monotonic() - t0
		release.set()
		assert elapsed < 1.0, f"shutdown accumulated independent full timeouts: {elapsed:.2f}s"
	finally:
		nvda_integration._TOTAL_SHUTDOWN_BUDGET_SECONDS = old_budget
		for mod_name in list(sys.modules):
			if mod_name not in before_mods and (
				mod_name == "globalPlugins.accessibleLichess.nvda_integration"
				or mod_name.startswith("globalPlugins.accessibleLichess.accessible_lichess.ui.")
			):
				sys.modules.pop(mod_name, None)


def test_broadcast_controller_subscribes_to_account_port_without_polling() -> None:
	listeners: list[object] = []

	class SubAccountPort:
		account_id = "a1"
		account_control_state = "ok"

		def authenticated_client(self):
			return object()

		def connect_account(self) -> None:
			pass

		def disconnect_account(self) -> None:
			pass

		def subscribe(self, listener):
			listeners.append(listener)
			return lambda: listeners.remove(listener)

	port = SubAccountPort()
	ctrl = BroadcastBrowserController(
		SimpleNamespace(),
		OperationCoordinator("sub-test"),
		account_port=port,  # type: ignore[arg-type]
	)
	try:
		assert ctrl.has_account_subscription is True
		assert len(listeners) == 1
	finally:
		ctrl.close()
	assert len(listeners) == 0


# --- CB-47 & CB-53: Non-blocking runtime readiness & scoped task retirement ---


def test_cb47_runtime_phases_and_nonblocking_start_defer_until_running() -> None:
	runtime = ApplicationRuntime(name="CB47Runtime")
	assert runtime.readiness_snapshot().phase is RuntimePhase.CREATED
	events: list[RuntimePhase] = []
	runtime.subscribe_readiness(lambda snap: events.append(snap.phase))
	runtime.start(wait=False)

	async def ping() -> str:
		return "pong"

	assert _run_on_runtime(runtime, ping, timeout=3.0) == "pong"
	assert runtime.readiness_snapshot().phase is RuntimePhase.RUNNING
	report = runtime.shutdown(timeout=2.0)
	assert report.clean is True
	assert runtime.readiness_snapshot().phase is RuntimePhase.TERMINATED
	assert RuntimePhase.RUNNING in events
	assert RuntimePhase.TERMINATED in events


def test_cb53_scope_retirement_cancels_only_owned_tasks() -> None:
	runtime = ApplicationRuntime(name="CB53Runtime")
	runtime.start(wait=True)
	act_scope = runtime.create_scope("activity-1", kind=TaskScopeKind.ACTIVITY)
	pub_scope = runtime.create_scope("public-1", kind=TaskScopeKind.PUBLIC_DATA)
	act_cancelled = threading.Event()
	pub_running = threading.Event()
	pub_done = threading.Event()

	async def activity_work() -> None:
		try:
			await asyncio.sleep(30.0)
		except asyncio.CancelledError:
			act_cancelled.set()
			raise

	async def public_work() -> None:
		pub_running.set()
		await asyncio.sleep(0.1)
		pub_done.set()

	try:
		act_scope.submit(activity_work, name="act", owner="test")
		pub_scope.submit(public_work, name="pub", owner="test")
		assert pub_running.wait(2.0)
		retired = runtime.retire_scope(act_scope.scope_id)
		assert retired == 1
		assert act_cancelled.wait(2.0)
		assert pub_done.wait(2.0) is True
	finally:
		runtime.shutdown(timeout=2.0)


# --- CB-50: Listeners invoked outside internal locks & failure-isolated ---


def test_cb50_my_games_reentrant_listener_runs_outside_lock_and_isolates_failures() -> None:
	account = SimpleNamespace(
		state=lambda: AccountStateSnapshot(status=AccountAuthStatus.SIGNED_OUT),
		subscribe=lambda _cb: (lambda: None),
	)
	repo = SimpleNamespace(
		snapshot=lambda: DataSnapshot(items=(), has_value=False, dataset_identity="completed_games"),
		subscribe=lambda _cb: (lambda: None),
		sync_cursor=lambda: None,
		query=lambda *_a, **_k: (),
	)
	ctrl = MyGamesController(
		account,  # type: ignore[arg-type]
		repo,  # type: ignore[arg-type]
		SimpleNamespace(supports_async=False, get_cached_pgn=lambda *_a, **_k: None),  # type: ignore[arg-type]
		OperationCoordinator("cb50"),
		SimpleNamespace(submit=lambda *_a, **_k: None),  # type: ignore[arg-type]
	)
	seen: list[str | None] = []

	def bad_listener(_s) -> None:
		raise RuntimeError("subscriber boom")

	def reentrant_listener(s) -> None:
		assert ctrl.state().selected_game_id == s.selected_game_id
		seen.append(s.selected_game_id)

	ctrl.subscribe(bad_listener)
	ctrl.subscribe(reentrant_listener)
	ctrl.select_game("game1234")
	assert seen == ["game1234"]
	ctrl.close()
