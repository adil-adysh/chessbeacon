"""Opt-in live tests for the *asynchronous* Lichess stack.

These exercise the production code path against the real server, which is the
only way to validate TLS, HTTP/2-less HTTP/1.1 framing, gzip, chunked streaming
and cancellation against Lichess rather than a loopback fixture.

Run explicitly with::

	$env:CHESSBEACON_LIVE_LICHESS_TESTS="1"
	python -m pytest tests/integration/test_async_lichess_live.py
"""

from __future__ import annotations

import asyncio
import json
import os
import time

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.application.runtime import (
	ApplicationRuntime,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_client import (
	AsyncLichessClient,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.async_transport import (
	AsyncLichessTransport,
)

pytestmark = pytest.mark.skipif(
	os.environ.get("CHESSBEACON_LIVE_LICHESS_TESTS") != "1",
	reason="Live Lichess API tests require CHESSBEACON_LIVE_LICHESS_TESTS=1",
)


def _run_on_runtime(coroutine_factory, timeout: float = 30.0):
	runtime = ApplicationRuntime(name="ChessBeaconLiveTestRuntime")
	runtime.start()
	box: dict[str, object] = {}
	done = __import__("threading").Event()

	async def runner() -> None:
		try:
			box["result"] = await coroutine_factory()
		except BaseException as error:  # noqa: BLE001 - reported to the test
			box["error"] = error
		finally:
			done.set()

	runtime.submit(runner, name="live-test", owner="tests")
	if not done.wait(timeout):
		runtime.shutdown(2.0)
		raise AssertionError("live async call did not finish in time")
	report = runtime.shutdown(2.0)
	assert report.clean is True, report.summary()
	if "error" in box:
		raise box["error"]  # type: ignore[misc]
	return box.get("result")


def test_live_public_user_lookup() -> None:
	async def scenario() -> str:
		transport = AsyncLichessTransport()
		try:
			client = AsyncLichessClient(transport)
			user = await client.get_user("lichess")
			return user.username
		finally:
			await transport.aclose()

	assert _run_on_runtime(scenario).casefold() == "lichess"


def test_live_broadcast_index_json() -> None:
	async def scenario() -> int:
		transport = AsyncLichessTransport()
		try:
			client = AsyncLichessClient(transport)
			data = await client.get_text("/api/broadcast", accept="application/json")
			return len(data)
		finally:
			await transport.aclose()

	assert _run_on_runtime(scenario) > 0


def test_live_silent_stream_cancellation_is_immediate() -> None:
	"""Open a real game stream that may stay quiet, then cancel it and time the exit."""

	async def pick_game() -> str:
		transport = AsyncLichessTransport()
		try:
			client = AsyncLichessClient(transport)
			raw = await client.get_text("/api/tv/channels", accept="application/json")
			data = json.loads(raw)
			for channel in data.values() if isinstance(data, dict) else ():
				game_id = channel.get("gameId") if isinstance(channel, dict) else None
				if isinstance(game_id, str) and game_id:
					return game_id
			raise AssertionError("no live TV game available to stream")
		finally:
			await transport.aclose()

	async def scenario() -> float:
		game_id = await pick_game()
		transport = AsyncLichessTransport(read_timeout=300.0)
		try:
			client = AsyncLichessClient(transport)

			async def consume() -> None:
				async for _event in client.iter_ndjson(f"/api/stream/game/{game_id}"):
					pass

			task = asyncio.create_task(consume(), name="live-silent-stream")
			await asyncio.sleep(0.5)
			began = time.monotonic()
			task.cancel()
			try:
				await task
			except asyncio.CancelledError:
				pass
			return time.monotonic() - began
		finally:
			await transport.aclose()

	elapsed = _run_on_runtime(scenario, timeout=60.0)
	assert elapsed < 2.0, f"cancelling a live stream took {elapsed:.2f}s"
