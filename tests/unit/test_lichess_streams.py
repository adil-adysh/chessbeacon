from __future__ import annotations

import queue
import threading
from dataclasses import replace

import pytest
from globalPlugins.accessibleLichess.accessible_lichess.controller.controller import ChessController
from globalPlugins.accessibleLichess.accessible_lichess.lichess.client import LichessHTTPError
from globalPlugins.accessibleLichess.accessible_lichess.lichess.online_session import (
	AccountRefreshFence,
	OnlineGameSession,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streaming.lifecycle import (
	StreamTerminalReason,
)
from globalPlugins.accessibleLichess.accessible_lichess.lichess.streams import (
	AccountConnectionState,
	AccountEventKind,
	AccountEventService,
	OnlineGameStreamService,
	apply_account_stream_state,
	parse_account_event,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.capabilities import (
	Capability,
	GameContext,
	PolicyAction,
	PolicyReasonCode,
)
from globalPlugins.accessibleLichess.accessible_lichess.policies.service import (
	PolicyRequest,
	PolicyService,
	decode_protected_account_marker,
	encode_protected_account_marker,
	protected_marker_revision_is_current,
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


def _signal_when_queue_put_is_full(target_queue):
	observed_full = threading.Event()
	put = target_queue.put

	def observed_put(item, block=True, timeout=None):
		try:
			return put(item, block=block, timeout=timeout)
		except queue.Full:
			observed_full.set()
			raise

	target_queue.put = observed_put
	return observed_full


def test_account_stream_backpressure_preserves_events_when_queue_drains() -> None:
	service = AccountEventService(object(), queue_limit=1)
	first = parse_account_event({"type": "challenge", "challenge": {"id": "challenge-1"}})
	second = parse_account_event({"type": "challenge", "challenge": {"id": "challenge-2"}})
	assert first is not None and second is not None
	service._publish(first)
	observed_full = _signal_when_queue_put_is_full(service._events)

	publisher = threading.Thread(target=service._publish, args=(second,))
	publisher.start()
	try:
		assert observed_full.wait(1)
		assert publisher.is_alive()
		assert service.get_event(timeout=1) == first
		publisher.join(1)
		assert not publisher.is_alive()
		assert service.get_event(timeout=1) == second
	finally:
		service.close()
		publisher.join(1)


def test_account_stream_close_cancels_publisher_blocked_by_full_queue() -> None:
	service = AccountEventService(object(), queue_limit=1)
	first = parse_account_event({"type": "challenge", "challenge": {"id": "challenge-1"}})
	second = parse_account_event({"type": "challenge", "challenge": {"id": "challenge-2"}})
	assert first is not None and second is not None
	service._publish(first)
	observed_full = _signal_when_queue_put_is_full(service._events)

	publisher = threading.Thread(target=service._publish, args=(second,), daemon=True)
	publisher.start()
	try:
		assert observed_full.wait(1)
		assert publisher.is_alive()
		service.close()
		publisher.join(1)
		assert not publisher.is_alive()
		assert service.get_event(timeout=0.01) == first
		assert service.get_event(timeout=0.01) is None
	finally:
		service.close()
		while service.get_event(timeout=0.01) is not None:
			pass
		publisher.join(1)


def _online_snapshots_for_stream_test():
	session = OnlineGameSession(object(), "me")
	session.apply_event({
		"type": "gameFull",
		"id": "game-1",
		"rated": False,
		"variant": {"key": "standard"},
		"clock": {"initial": 60, "increment": 0},
		"white": {"id": "me", "name": "Local"},
		"black": {"id": "opponent", "name": "Other"},
		"state": {"moves": "", "wtime": 60000, "btime": 60000, "status": "started"},
	})
	first = session.snapshot
	session.apply_event({
		"type": "gameState", "moves": "e2e4", "wtime": 59000, "btime": 60000, "status": "started",
	})
	second = session.snapshot
	assert first is not None and second is not None
	return session, first, second


def test_game_stream_backpressure_preserves_snapshots_when_queue_drains() -> None:
	session, first, second = _online_snapshots_for_stream_test()
	service = OnlineGameStreamService(object(), session, "game-1", queue_limit=1)
	service._publish(first)
	observed_full = _signal_when_queue_put_is_full(service._snapshots)
	publisher = threading.Thread(target=service._publish, args=(second,))
	publisher.start()
	try:
		assert observed_full.wait(1)
		assert publisher.is_alive()
		assert service.get_snapshot(timeout=1) == first
		publisher.join(1)
		assert not publisher.is_alive()
		assert service.get_snapshot(timeout=1) == second
	finally:
		service.close()
		publisher.join(1)


def test_game_stream_close_cancels_publisher_blocked_by_full_queue() -> None:
	session, first, second = _online_snapshots_for_stream_test()
	service = OnlineGameStreamService(object(), session, "game-1", queue_limit=1)
	service._publish(first)
	observed_full = _signal_when_queue_put_is_full(service._snapshots)
	publisher = threading.Thread(target=service._publish, args=(second,), daemon=True)
	publisher.start()
	try:
		assert observed_full.wait(1)
		assert publisher.is_alive()
		service.close()
		publisher.join(1)
		assert not publisher.is_alive()
		assert service.get_snapshot(timeout=0.01) == first
		assert service.get_snapshot(timeout=0.01) is None
	finally:
		service.close()
		while service.get_snapshot(timeout=0.01) is not None:
			pass
		publisher.join(1)


def test_game_stream_recovered_terminal_snapshot_supersedes_stale_queue() -> None:
	session, first, _second = _online_snapshots_for_stream_test()
	assert session.apply_event({
		"type": "gameState",
		"moves": "e2e4",
		"status": "resign",
		"winner": "black",
	})
	terminal = session.snapshot
	assert terminal is not None
	service = OnlineGameStreamService(object(), session, "game-1", queue_limit=1)
	service._publish(first)
	assert service.publish_recovered_snapshot(terminal)
	assert service.get_snapshot(timeout=0.01) == terminal
	with pytest.raises(ValueError, match="different game"):
		service.publish_recovered_snapshot(replace(terminal, game_id="other-game"))
	service.close()
	assert service.publish_recovered_snapshot(terminal) is False


def test_game_stream_retry_stop_preserves_session_for_reconnection() -> None:
	session, _first, _second = _online_snapshots_for_stream_test()
	service = OnlineGameStreamService(object(), session, "game-1")
	service.stop(preserve_session=True)
	assert session.state.value == "playing"
	retry_service = OnlineGameStreamService(object(), session, "game-1")
	assert retry_service.publish_recovered_snapshot(session.snapshot)
	service.close()
	retry_service.close()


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


def test_stream_reconnect_invalidates_older_account_refresh_and_preserves_unknown_policy() -> None:
	fence = AccountRefreshFence()
	policy = PolicyService()
	old_refresh = fence.begin()

	apply_account_stream_state(
		AccountConnectionState.RECONNECTING,
		refresh_fence=fence,
		policy_service=policy,
	)
	if fence.accepts(old_refresh):
		policy.reconcile_active_competitive_games(())

	decision = policy.evaluate(PolicyRequest(
		action=PolicyAction.ENGINE_ANALYSIS,
		context=GameContext.ACTIVE_COMPETITIVE_GAME,
		source_capabilities=frozenset({Capability.ENGINE_RECOMMENDATIONS}),
	))
	assert not fence.accepts(old_refresh)
	assert not decision.allowed
	assert decision.reason_code is PolicyReasonCode.ACCOUNT_ACTIVITY_UNKNOWN


def test_disconnect_after_empty_reconcile_saves_unknown_before_restart() -> None:
	policy = PolicyService()
	policy.reconcile_active_competitive_games(())
	saved_revision = policy.revision
	assert encode_protected_account_marker(policy.account_activity) is None
	assert protected_marker_revision_is_current(policy.account_activity, saved_revision)

	apply_account_stream_state(
		AccountConnectionState.CLOSED,
		refresh_fence=AccountRefreshFence(),
		policy_service=policy,
	)
	activity = policy.account_activity
	assert not protected_marker_revision_is_current(activity, saved_revision)
	marker = encode_protected_account_marker(activity)
	assert marker is not None

	restored_activity = decode_protected_account_marker(marker)
	restored_policy = PolicyService()
	restored_policy.restore_active_games(restored_activity.active_game_ids)
	decision = restored_policy.evaluate(PolicyRequest(
		action=PolicyAction.ENGINE_ANALYSIS,
		context=GameContext.ACTIVE_COMPETITIVE_GAME,
		source_capabilities=frozenset({Capability.ENGINE_RECOMMENDATIONS}),
	))
	assert not decision.allowed
	assert decision.reason_code is PolicyReasonCode.ACCOUNT_ACTIVITY_UNKNOWN


@pytest.mark.parametrize(
	"state",
	[
		AccountConnectionState.CONNECTING,
		AccountConnectionState.CONNECTED,
		AccountConnectionState.RECONNECTING,
		AccountConnectionState.FAILED,
		AccountConnectionState.CLOSED,
	],
)
def test_account_stream_lifecycle_transitions_invalidate_inflight_refreshes(state) -> None:
	fence = AccountRefreshFence()
	policy = PolicyService()
	token = fence.begin()

	apply_account_stream_state(state, refresh_fence=fence, policy_service=policy)

	assert not fence.accepts(token)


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


def test_account_stream_reports_connectivity_changes_off_thread() -> None:
	failed = threading.Event()
	states = []

	class FakeClient:
		def open_stream(self, _path):
			raise OSError("offline")

	def on_state(state):
		states.append(state)
		if state is AccountConnectionState.FAILED:
			failed.set()

	service = AccountEventService(FakeClient(), reconnect_delay=0, max_reconnects=1, on_state_change=on_state)
	service.start()
	assert failed.wait(1)
	service.close()

	assert states == [
		AccountConnectionState.CONNECTING,
		AccountConnectionState.RECONNECTING,
		AccountConnectionState.FAILED,
		AccountConnectionState.CLOSED,
	]


def test_account_stream_recovers_from_transient_http_error() -> None:
	class FlakyClient:
		def __init__(self) -> None:
			self.calls = 0

		def open_stream(self, _path):
			self.calls += 1
			if self.calls == 1:
				raise LichessHTTPError(503)

			class Response:
				def iter_events(self, _cancel=None):
					yield {"type": "challengeCanceled", "challenge": {"id": "challenge-1"}}

				def close(self):
					pass

			return Response()

	client = FlakyClient()
	service = AccountEventService(client, reconnect_delay=0, max_reconnects=1)
	service.start()
	event = service.get_event(timeout=2)
	service.close()

	assert client.calls == 2
	assert event is not None and event.entity_id == "challenge-1"


def test_account_stream_reports_authentication_terminal_reason() -> None:
	class UnauthorizedClient:
		def open_stream(self, _path):
			raise LichessHTTPError(401)

	service = AccountEventService(UnauthorizedClient(), max_reconnects=3)
	service.start()
	service._thread.join(2)
	service.close()

	assert service.terminal_reason is StreamTerminalReason.AUTHENTICATION
	assert service.state is AccountConnectionState.CLOSED


def test_online_game_stream_recovers_from_transient_http_error() -> None:
	class FakeResponse:
		closed = False

		def iter_events(self, _cancel=None):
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

		def close(self):
			self.closed = True

	class FlakyClient:
		def __init__(self) -> None:
			self.calls = 0

		def open_stream(self, _path):
			self.calls += 1
			if self.calls == 1:
				raise LichessHTTPError(503)
			return FakeResponse()

	client = FlakyClient()
	session = OnlineGameSession(object(), "me")
	service = OnlineGameStreamService(client, session, "game-1", reconnect_delay=0, max_reconnects=1)
	service.start()
	snapshot = service.get_snapshot(timeout=2)
	service.close()

	assert client.calls == 2
	assert snapshot is not None and snapshot.moves == ()

