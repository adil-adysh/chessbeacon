from __future__ import annotations

from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_browser import (
	BroadcastAccountState,
	BroadcastBrowserController,
	DiscoverySource,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_filters import EventFilter
from globalPlugins.accessibleLichess.accessible_lichess.application.broadcast_models import (
	BroadcastSearchPage,
	BroadcastTournament,
)
from globalPlugins.accessibleLichess.accessible_lichess.application.operations import OperationCoordinator


def _event(event_id: str) -> BroadcastTournament:
	return BroadcastTournament(event_id, event_id, event_id, f"https://lichess.org/broadcast/{event_id}", ())


def test_browser_validates_direct_broadcast_url_without_network_access():
	controller = BroadcastBrowserController(_UnusedDiscovery(), OperationCoordinator("broadcast-test"))
	link = controller.parse_broadcast_url(
		"https://lichess.org/broadcast/fide-world-championship/round-1/02SIFgEq/DPdTyRPt"
	)
	assert link.round_id == "02SIFgEq"
	assert link.game_id == "DPdTyRPt"
	assert controller.state.all_events == ()


class _UnusedDiscovery:
	def list_official(self, *_args, **_kwargs):
		raise AssertionError("controller must not perform network work implicitly")

	def search(self, *_args, **_kwargs):
		raise AssertionError("controller must not perform network work implicitly")

	def get_tournament(self, *_args, **_kwargs):
		raise AssertionError

	def get_round(self, *_args, **_kwargs):
		raise AssertionError

	def get_round_pgn(self, *_args, **_kwargs):
		raise AssertionError


class _QueuedExecutor:
	def __init__(self):
		self.jobs = []

	def submit(self, task, complete):
		self.jobs.append((task, complete))

	def finish(self, index=0):
		task, complete = self.jobs[index]
		try:
			complete(task(), None)
		except Exception as error:  # noqa: BLE001 - deterministic task harness forwards failures
			complete(None, error)


def test_browser_filter_keeps_committed_event_and_active_discovery_context():
	controller = BroadcastBrowserController(_UnusedDiscovery(), OperationCoordinator("broadcast-test"))
	first, second = _event("event1"), _event("event2")
	ticket = controller.begin_discovery("public:1")
	assert controller.accept_events(ticket, (first, second))
	controller.highlight_event("event1")
	assert controller.commit_event() == first
	controller.set_event_filter(EventFilter(text="event2"))
	assert tuple(item.id for item in controller.state.events) == ("event2",)
	assert controller.state.selected_event_id == "event1"
	assert controller.state.event_selection.committed_id == "event1"


def test_browser_rejects_stale_search_after_account_change_and_keeps_query_snapshot():
	executor = _QueuedExecutor()
	controller = BroadcastBrowserController(
		_UnusedDiscovery(), OperationCoordinator("broadcast-test"),
		executor=executor,
		account=BroadcastAccountState(account_id="alice", client=object()),
		authenticated_discovery_factory=lambda *_args: _UnusedDiscovery(),
	)
	controller.set_editable_query("world championship")
	ticket = controller.submit_search("world championship", page=2)
	assert ticket.identity == "world championship:2"
	controller.set_editable_query("new text")
	controller.set_account(BroadcastAccountState(account_id="bob", client=object()))
	executor.finish()
	assert controller.state.loading is False
	assert controller.state.submitted_query == "world championship"
	assert controller.state.editable_query == "new text"
	assert controller.state.discovery_source is DiscoverySource.PUBLIC_INDEX


def test_browser_close_is_terminal_and_cancels_operations():
	operations = OperationCoordinator("broadcast-test")
	controller = BroadcastBrowserController(_UnusedDiscovery(), operations)
	ticket = controller.begin_discovery("public:1")
	controller.close()
	assert controller.state.closed
	assert operations.is_valid(ticket) is False


def test_public_index_and_remote_search_complete_through_background_executor():
	class Discovery(_UnusedDiscovery):
		def list_official(self, _cancel, *, force_refresh=False):
			return (_event("event1"),)

		def search(self, query, page=1):
			return BroadcastSearchPage(query, page, 12, page - 1 if page > 1 else None, None, (_event("event2"),))

	executor = _QueuedExecutor()
	discovery = Discovery()
	controller = BroadcastBrowserController(
		discovery,
		OperationCoordinator("broadcast-test"),
		executor=executor,
		account=BroadcastAccountState(account_id="alice", client=object()),
		authenticated_discovery_factory=lambda *_args: discovery,
	)
	controller.load_public_index()
	assert controller.state.loading
	executor.finish()
	assert tuple(item.id for item in controller.state.events) == ("event1",)
	controller.set_editable_query("championship")
	controller.submit_search("world championship", page=2)
	executor.finish(index=1)
	assert controller.state.search_page is not None
	assert controller.state.search_page.current_page == 2
	assert controller.state.submitted_query == "world championship"


def test_remote_search_uses_authenticated_discovery_for_current_account():
	class AuthenticatedDiscovery(_UnusedDiscovery):
		def __init__(self):
			self.calls = []

		def search(self, query, page=1):
			self.calls.append((query, page))
			return BroadcastSearchPage(query, page, 12, None, page + 1, (_event("event2"),))

	client = object()
	executor = _QueuedExecutor()
	authenticated = AuthenticatedDiscovery()
	factory_calls = []
	controller = BroadcastBrowserController(
		_UnusedDiscovery(),
		OperationCoordinator("broadcast-test"),
		executor=executor,
		account=BroadcastAccountState(account_id="alice", client=client),
		authenticated_discovery_factory=lambda provided_client, account_id: (
			factory_calls.append((provided_client, account_id)) or authenticated
		),
	)
	controller.submit_search("world championship", page=2)
	executor.finish()
	assert factory_calls == [(client, "alice")]
	assert authenticated.calls == [("world championship", 2)]
	assert controller.state.search_page is not None
	assert controller.state.search_page.current_page == 2
