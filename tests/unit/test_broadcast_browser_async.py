"""The broadcast browser's discovery reads as runtime tasks.

The dialog used to hand every authenticated detail, PGN and search read to a
daemon thread. When the composition root supplies a runtime and a coroutine
discovery port, the browser now submits them as tasks instead: one read in
flight per kind, a newer request supersedes an older one, and closing the
browser cancels whatever is left.

The runtime is real because the subjects are task submission, cancellation and
completion marshalling; the discovery is a fake because the wire behaviour has
its own suite.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_browser import (
	BroadcastAccountState,
	BroadcastBrowserController,
	DiscoverySource,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_models import (
	BroadcastSearchPage,
	BroadcastTournament,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.operations import (
	OperationCoordinator,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import (
	ApplicationRuntime,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming import retirement

_EVENTS = (
	BroadcastTournament(
		id="tour0001",
		name="Benchmark Broadcast",
		slug="bench",
		url="https://lichess.org/broadcast/bench/tour0001",
		rounds=(),
	),
)


class FakeAsyncDiscovery:
	"""Coroutine discovery with a controllable gate per call."""

	def __init__(self) -> None:
		self.round_calls: list[str] = []
		self.tournament_calls: list[str] = []
		self.pgn_calls: list[str] = []
		self.index_calls: list[int] = []
		self.search_calls: list[tuple[str, int]] = []
		# A threading event, because the test gates it from its own thread while
		# the read is parked on the runtime loop.
		self.hold: threading.Event | None = None
		self.error: Exception | None = None
		self.round_result = SimpleNamespace(round=SimpleNamespace(id="round001"))
		self.tournament_result = SimpleNamespace(id="tour0001")
		self.pgn_result = ()
		self.index_result = _EVENTS

	async def _wait(self) -> None:
		if self.hold is not None:
			while not self.hold.is_set():
				await asyncio.sleep(0.002)
		if self.error is not None:
			raise self.error

	async def get_round(self, round_id: str, *, force_refresh: bool = False):
		self.round_calls.append(round_id)
		await self._wait()
		return self.round_result

	async def get_tournament(self, tournament_id: str, *, force_refresh: bool = False):
		self.tournament_calls.append(tournament_id)
		await self._wait()
		return self.tournament_result

	async def get_round_pgn(self, round_id: str, *, force_refresh: bool = False):
		self.pgn_calls.append(round_id)
		await self._wait()
		return self.pgn_result

	async def list_official(self, *, force_refresh: bool = False):
		self.index_calls.append(1 if force_refresh else 0)
		await self._wait()
		return self.index_result

	async def search(self, query: str, page: int = 1, *, force_refresh: bool = False):
		self.search_calls.append((query, page))
		await self._wait()
		return BroadcastSearchPage(
			query=query,
			current_page=page,
			max_per_page=15,
			previous_page=None,
			next_page=None,
			events=self.index_result,
		)


@pytest.fixture
def runtime():
	instance = ApplicationRuntime(name="ChessBeaconBroadcastBrowserRuntime")
	instance.start()
	try:
		yield instance
	finally:
		instance.shutdown(timeout=2.0)


class RecordingExecutor:
	"""Counts fallback submissions; the runtime path must never reach it."""

	def __init__(self) -> None:
		self.submissions = 0

	def submit(self, task, complete) -> None:
		self.submissions += 1


def _controller(runtime, discovery, completions, *, dispatch=None):
	"""Build a controller whose completions land in ``completions``."""
	controller = BroadcastBrowserController(
		FakeAsyncDiscovery(),  # public discovery: unused by these tests
		OperationCoordinator("broadcast-browser-async-test"),
		executor=None,
		account=BroadcastAccountState(account_id="me", client=SimpleNamespace(token="t")),
		runtime=runtime,
		dispatch=dispatch or (lambda callback: callback()),
		async_discovery_factory=lambda client, account_id: discovery,
	)
	return controller


def _wait_for(predicate, timeout: float = 5.0) -> bool:
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if predicate():
			return True
		time.sleep(0.005)
	return predicate()


def test_a_round_load_runs_as_a_task_and_reports_its_result(runtime):
	discovery = FakeAsyncDiscovery()
	completions: list[tuple[object, object]] = []
	controller = _controller(runtime, discovery, completions)

	submission = controller.submit_round_load(
		"round001", lambda result, error: completions.append((result, error))
	)

	assert submission is not None
	assert _wait_for(lambda: completions)
	result, error = completions[0]
	assert error is None
	assert result is discovery.round_result
	assert discovery.round_calls == ["round001"]
	controller.close()


def test_a_failure_reaches_the_completion_instead_of_raising(runtime):
	discovery = FakeAsyncDiscovery()
	discovery.error = OSError("network down")
	completions: list[tuple[object, object]] = []
	controller = _controller(runtime, discovery, completions)

	assert controller.submit_tournament_load(
		"tour0001", lambda result, error: completions.append((result, error))
	) is not None
	assert _wait_for(lambda: completions)
	result, error = completions[0]
	assert result is None
	assert isinstance(error, OSError)
	controller.close()


def test_one_read_per_kind_so_a_newer_request_supersedes_the_older(runtime):
	discovery = FakeAsyncDiscovery()
	discovery.hold = threading.Event()
	completions: list[tuple[str, object, object]] = []

	def complete(round_id):
		return lambda result, error: completions.append((round_id, result, error))

	controller = _controller(runtime, discovery, completions)
	first = controller.submit_round_load("round001", complete("round001"))
	assert _wait_for(lambda: discovery.round_calls == ["round001"])

	second = controller.submit_round_load("round002", complete("round002"))
	assert first is not None
	assert second is not None
	# The superseded read is cancelled, so it never reports a result...
	assert _wait_for(lambda: first.done)
	assert first.snapshot().state.value == "cancelled"

	# ...and the newest one completes when its read returns.
	discovery.hold.set()
	assert _wait_for(lambda: completions)
	assert [entry[0] for entry in completions] == ["round002"]
	assert completions[0][2] is None
	assert discovery.round_calls == ["round001", "round002"]
	controller.close()


def test_closing_the_browser_cancels_pending_reads(runtime):
	discovery = FakeAsyncDiscovery()
	discovery.hold = threading.Event()
	completions: list[object] = []
	controller = _controller(runtime, discovery, completions)

	first = controller.submit_round_load("round001", lambda r, e: completions.append(r))
	assert _wait_for(lambda: discovery.round_calls == ["round001"])
	controller.close()

	assert _wait_for(lambda: first.done)
	assert first.snapshot().state.value == "cancelled"
	assert completions == []


def test_a_completed_pgn_read_returns_the_games(runtime):
	discovery = FakeAsyncDiscovery()
	discovery.pgn_result = (SimpleNamespace(pgn="1. e4 *"),)
	completions: list[tuple[object, object]] = []
	controller = _controller(runtime, discovery, completions)

	assert controller.submit_round_pgn(
		"round001", lambda result, error: completions.append((result, error))
	) is not None
	assert _wait_for(lambda: completions)
	result, error = completions[0]
	assert error is None
	assert result == discovery.pgn_result
	controller.close()


def test_a_round_export_writes_the_pgn_file(runtime, tmp_path):
	discovery = FakeAsyncDiscovery()
	discovery.pgn_result = (
		SimpleNamespace(pgn='[Event "A"]\n\n1. e4 *'),
		SimpleNamespace(pgn='[Event "B"]\n\n1. d4 *'),
	)
	destination = tmp_path / "round.pgn"
	completions: list[tuple[object, object]] = []
	controller = _controller(runtime, discovery, completions)

	assert controller.submit_round_export(
		"round001", Path(destination), lambda result, error: completions.append((result, error))
	) is not None
	assert _wait_for(lambda: completions)
	_result, error = completions[0]
	assert error is None
	assert destination.read_text(encoding="utf-8") == (
		'[Event "A"]\n\n1. e4 *\n\n[Event "B"]\n\n1. d4 *\n'
	)
	controller.close()


def test_an_export_of_an_empty_round_is_an_error_and_writes_nothing(runtime, tmp_path):
	discovery = FakeAsyncDiscovery()
	discovery.pgn_result = ()
	destination = tmp_path / "round.pgn"
	completions: list[tuple[object, object]] = []
	controller = _controller(runtime, discovery, completions)

	assert controller.submit_round_export(
		"round001", Path(destination), lambda result, error: completions.append((result, error))
	) is not None
	assert _wait_for(lambda: completions)
	_result, error = completions[0]
	assert isinstance(error, ValueError)
	assert destination.exists() is False
	controller.close()


def test_without_a_runtime_the_browser_reports_that_it_cannot_submit():
	"""A runtime-less composition must fall back to its thread executor."""
	discovery = FakeAsyncDiscovery()
	controller = BroadcastBrowserController(
		FakeAsyncDiscovery(),
		OperationCoordinator("broadcast-browser-no-runtime"),
		executor=None,
		account=BroadcastAccountState(account_id="me", client=SimpleNamespace(token="t")),
		async_discovery_factory=lambda client, account_id: discovery,
	)

	assert controller.supports_async_discovery is False
	assert controller.submit_round_load("round001", lambda r, e: None) is None
	assert controller.submit_tournament_load("tour0001", lambda r, e: None) is None
	assert controller.submit_round_pgn("round001", lambda r, e: None) is None
	assert discovery.round_calls == []
	assert discovery.tournament_calls == []
	assert discovery.pgn_calls == []


def test_without_a_coroutine_discovery_the_browser_reports_that_it_cannot_submit(runtime):
	"""A signed-out browser has no credential, so the thread path stays in charge."""
	controller = BroadcastBrowserController(
		FakeAsyncDiscovery(),
		OperationCoordinator("broadcast-browser-no-discovery"),
		executor=None,
		account=BroadcastAccountState(account_id=None, client=None),
		runtime=runtime,
		dispatch=lambda callback: callback(),
		async_discovery_factory=lambda client, account_id: None,
	)

	assert controller.supports_async_discovery is True
	assert controller.submit_round_load("round001", lambda r, e: None) is None
	controller.close()


def test_the_public_index_loads_as_a_task_and_never_touches_the_executor(runtime):
	"""The index read was the last UI-reachable sync stream; it is a task now."""
	discovery = FakeAsyncDiscovery()
	executor = RecordingExecutor()
	retirement_threads_before = retirement._alive_count()
	controller = BroadcastBrowserController(
		FakeAsyncDiscovery(),  # public thread port: must stay unused
		OperationCoordinator("broadcast-browser-public-index"),
		executor=executor,
		account=BroadcastAccountState(account_id="me", client=SimpleNamespace(token="t")),
		runtime=runtime,
		dispatch=lambda callback: callback(),
		async_discovery_factory=lambda client, account_id: discovery,
	)

	try:
		controller.load_public_index(force_refresh=True)

		assert _wait_for(lambda: controller.state.all_events)
		assert [event.id for event in controller.state.all_events] == ["tour0001"]
		assert controller.state.discovery_source is DiscoverySource.PUBLIC_INDEX
		assert controller.state.loading is False
		assert discovery.index_calls == [1]
		# The thread fallback and the stream-retirement pool were never used.
		assert executor.submissions == 0
		assert retirement._alive_count() == retirement_threads_before
	finally:
		controller.close()


def test_a_search_runs_as_a_task_and_publishes_its_page(runtime):
	discovery = FakeAsyncDiscovery()
	executor = RecordingExecutor()
	controller = BroadcastBrowserController(
		FakeAsyncDiscovery(),
		OperationCoordinator("broadcast-browser-search"),
		executor=executor,
		account=BroadcastAccountState(account_id="me", client=SimpleNamespace(token="t")),
		runtime=runtime,
		dispatch=lambda callback: callback(),
		async_discovery_factory=lambda client, account_id: discovery,
	)

	try:
		controller.submit_search("World Chess Championship", page=2)

		assert _wait_for(lambda: controller.state.search_page is not None)
		assert controller.state.submitted_query == "World Chess Championship"
		assert controller.state.discovery_source is DiscoverySource.REMOTE_SEARCH
		assert controller.state.loading is False
		assert discovery.search_calls == [("World Chess Championship", 2)]
		assert executor.submissions == 0
	finally:
		controller.close()


def test_without_a_runtime_the_public_index_still_uses_the_executor():
	"""The runtime-less path keeps its thread executor, exactly as before."""
	submissions: list[object] = []

	class Executor:
		def submit(self, task, complete) -> None:
			submissions.append(task)
			complete(_EVENTS, None)

	controller = BroadcastBrowserController(
		SimpleNamespace(
			list_official=lambda cancel_event, force_refresh=False: _EVENTS,
		),
		OperationCoordinator("broadcast-browser-index-fallback"),
		executor=Executor(),
		account=BroadcastAccountState(account_id=None, client=None),
	)

	controller.load_public_index()

	assert len(submissions) == 1
	assert [event.id for event in controller.state.events] == ["tour0001"]
	controller.close()
