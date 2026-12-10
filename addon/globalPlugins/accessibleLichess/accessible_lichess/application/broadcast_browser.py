"""Application state and semantic actions for official broadcast browsing."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from threading import Event
from typing import TypeVar, cast

from ..offline.persistence import write_pgn_atomically
from .broadcast_filters import (
	EventFilter,
	GameFilter,
	RoundFilter,
	filter_events,
	filter_games,
	filter_rounds,
)
from .broadcast_models import (
	BroadcastGame,
	BroadcastLink,
	BroadcastRound,
	BroadcastRoundDetails,
	BroadcastSearchPage,
	BroadcastTournament,
	parse_broadcast_url,
)
from .broadcast_navigation import BroadcastNavigationState, ListSelectionState
from .broadcast_ports import (
	AsyncBroadcastDiscoveryPort,
	BroadcastAccountPort,
	BroadcastDiscoveryPort,
	BroadcastExecutor,
	BroadcastRoundSessionPort,
)
from .operations import OperationCoordinator, OperationKind, OperationTicket
from .runtime import ApplicationRuntime, Submission


class DiscoverySource(str, Enum):
	PUBLIC_INDEX = "public_index"
	REMOTE_SEARCH = "remote_search"


_Result = TypeVar("_Result")


@dataclass(frozen=True)
class BroadcastAccountState:
	account_id: str | None = None
	client: object | None = None
	connecting: bool = False


@dataclass(frozen=True)
class BroadcastBrowserState:
	account: BroadcastAccountState = field(default_factory=BroadcastAccountState)
	navigation: BroadcastNavigationState = field(default_factory=BroadcastNavigationState)
	event_filter: EventFilter = field(default_factory=EventFilter)
	round_filter: RoundFilter = field(default_factory=RoundFilter)
	game_filter: GameFilter = field(default_factory=GameFilter)
	all_events: tuple[BroadcastTournament, ...] = ()
	events: tuple[BroadcastTournament, ...] = ()
	all_rounds: tuple[BroadcastRound, ...] = ()
	rounds: tuple[BroadcastRound, ...] = ()
	all_games: tuple[BroadcastGame, ...] = ()
	games: tuple[BroadcastGame, ...] = ()
	selected_event_id: str | None = None
	selected_round_id: str | None = None
	selected_game_id: str | None = None
	event_selection: ListSelectionState = field(default_factory=ListSelectionState)
	round_selection: ListSelectionState = field(default_factory=ListSelectionState)
	game_selection: ListSelectionState = field(default_factory=ListSelectionState)
	discovery_source: DiscoverySource = DiscoverySource.PUBLIC_INDEX
	editable_query: str = ""
	submitted_query: str = ""
	search_page: BroadcastSearchPage | None = None
	loading: bool = False
	connection_state: str | None = None
	retry_available: bool = False
	error: str | None = None
	closed: bool = False


class BroadcastBrowserController:
	"""Own browser state; network services and result dispatch are injected."""

	def __init__(
		self,
		discovery: BroadcastDiscoveryPort,
		operations: OperationCoordinator,
		*,
		executor: BroadcastExecutor | None = None,
		account: BroadcastAccountState = BroadcastAccountState(),
		changed: Callable[[BroadcastBrowserState], None] | None = None,
		account_port: BroadcastAccountPort | None = None,
		authenticated_discovery_factory: Callable[[object, str | None], BroadcastDiscoveryPort] | None = None,
		round_session: BroadcastRoundSessionPort | None = None,
		runtime: ApplicationRuntime | None = None,
		dispatch: Callable[[Callable[[], None]], None] | None = None,
		async_discovery_factory: Callable[[object, str | None], AsyncBroadcastDiscoveryPort | None] | None = None,
	):
		self._discovery = discovery
		self._operations = operations
		self._executor = executor
		self._account_port = account_port
		self._authenticated_discovery_factory = authenticated_discovery_factory
		self._round_session = round_session
		self._account = account
		self._state = BroadcastBrowserState(account=account)
		self._listeners: list[Callable[[BroadcastBrowserState], None]] = []
		if changed is not None:
			self._listeners.append(changed)
		self._cancel = Event()
		# A detail, PGN or search read is a runtime task when the composition root
		# supplies a runtime *and* a coroutine discovery port; the thread executor
		# stays as the fallback so a runtime-less composition keeps working.
		self._runtime = runtime
		self._dispatch = dispatch
		self._async_discovery_factory = async_discovery_factory
		self._pending: dict[str, Submission] = {}
		subscribe_fn = getattr(account_port, "subscribe", None)
		if callable(subscribe_fn):
			self._unsub_account: Callable[[], None] | None = cast(
				"Callable[[Callable[[], None]], Callable[[], None]]", subscribe_fn
			)(self._on_account_port_changed)
		else:
			self._unsub_account = None

	@property
	def has_account_subscription(self) -> bool:
		"""True when account state updates arrive via push subscription rather than polling."""
		return self._unsub_account is not None

	def _on_account_port_changed(self) -> None:
		if self._state.closed:
			return
		if self._dispatch is not None:
			try:
				self._dispatch(self._refresh_account_no_return)
			except RuntimeError:
				pass
		else:
			self.refresh_account()

	def _refresh_account_no_return(self) -> None:
		self.refresh_account()

	@property
	def state(self) -> BroadcastBrowserState:
		return self._state

	@staticmethod
	def parse_broadcast_url(value: str) -> BroadcastLink:
		"""Validate an external URL as one of the supported Lichess broadcast routes."""
		return parse_broadcast_url(value)

	@property
	def account(self) -> BroadcastAccountState:
		return self._account

	@property
	def account_control_state(self) -> object | None:
		return self._account_port.account_control_state if self._account_port is not None else None

	@property
	def discovery(self) -> BroadcastDiscoveryPort:
		return self._discovery

	@property
	def executor(self) -> BroadcastExecutor | None:
		return self._executor

	@property
	def round_session(self) -> BroadcastRoundSessionPort | None:
		return self._round_session

	def subscribe(self, listener: Callable[[BroadcastBrowserState], None]) -> Callable[[], None]:
		if listener not in self._listeners:
			self._listeners.append(listener)

		def unsubscribe() -> None:
			if listener in self._listeners:
				self._listeners.remove(listener)

		return unsubscribe

	def set_discovery_factory(
		self,
		factory: Callable[[object, str | None], BroadcastDiscoveryPort],
	) -> None:
		self._authenticated_discovery_factory = factory

	def authenticated_discovery(self, client: object, account_id: str | None) -> BroadcastDiscoveryPort:
		if self._authenticated_discovery_factory is None:
			raise RuntimeError("Authenticated broadcast discovery is not configured")
		return self._authenticated_discovery_factory(client, account_id)

	# -- asynchronous discovery ------------------------------------------

	def set_async_discovery_factory(
		self,
		factory: Callable[[object, str | None], AsyncBroadcastDiscoveryPort | None] | None,
	) -> None:
		self._async_discovery_factory = factory

	@property
	def supports_async_discovery(self) -> bool:
		"""Whether a detail, PGN or search read can run as a runtime task."""
		return (
			self._runtime is not None
			and self._dispatch is not None
			and self._async_discovery_factory is not None
		)

	def async_discovery(self) -> AsyncBroadcastDiscoveryPort | None:
		factory = self._async_discovery_factory
		if factory is None:
			return None
		return factory(self._account.client, self._account.account_id)

	def submit_round_load(
		self,
		round_id: str,
		complete: Callable[[BroadcastRoundDetails | None, Exception | None], None],
	) -> Submission | None:
		"""Load one round's details as a runtime task; None means no runtime."""
		return self._submit_discovery(
			"round",
			lambda discovery: discovery.get_round(round_id),
			complete,
		)

	def submit_tournament_load(
		self,
		tournament_id: str,
		complete: Callable[[BroadcastTournament | None, Exception | None], None],
	) -> Submission | None:
		"""Load one broadcast tournament's details as a runtime task."""
		return self._submit_discovery(
			"tournament",
			lambda discovery: discovery.get_tournament(tournament_id),
			complete,
		)

	def submit_round_pgn(
		self,
		round_id: str,
		complete: Callable[[tuple[BroadcastGame, ...] | None, Exception | None], None],
	) -> Submission | None:
		"""Load a completed round's games as a runtime task."""
		return self._submit_discovery(
			"round-pgn",
			lambda discovery: discovery.get_round_pgn(round_id),
			complete,
		)

	def submit_round_export(
		self,
		round_id: str,
		destination: Path,
		complete: Callable[[tuple[BroadcastGame, ...] | None, Exception | None], None],
	) -> Submission | None:
		"""Load a round's PGN and write it to ``destination`` as a runtime task."""
		return self._submit_discovery(
			"round-export",
			lambda discovery: self._export_round(discovery, round_id, destination),
			complete,
		)

	async def _export_round(
		self,
		discovery: AsyncBroadcastDiscoveryPort,
		round_id: str,
		destination: Path,
	) -> tuple[BroadcastGame, ...]:
		"""Fetch the round PGN on the loop and write it off the caller's thread.

		The write is a bounded local file operation with no network, and it runs
		on the loop's default executor: awaiting it here keeps the export inside
		the coroutine that owns it, so cancelling the task abandons nothing that
		is already half-written (`write_pgn_atomically` replaces the destination
		only after the temporary file is complete).
		"""
		games = await discovery.get_round_pgn(round_id)
		if not games:
			raise ValueError("Lichess returned no PGN games for this round")
		text = "\n\n".join(game.pgn.rstrip() for game in games) + "\n"
		await asyncio.to_thread(write_pgn_atomically, Path(destination), text)
		return games

	def _submit_discovery(
		self,
		kind: str,
		work: Callable[[AsyncBroadcastDiscoveryPort], Awaitable[_Result]],
		complete: Callable[[_Result | None, Exception | None], None],
	) -> Submission | None:
		"""Submit one discovery read, or return None when the composition cannot."""
		runtime = self._runtime
		dispatch = self._dispatch
		if runtime is None or dispatch is None:
			return None
		discovery = self.async_discovery()
		if discovery is None:
			return None
		# One read in flight per kind: a newer request supersedes the older one,
		# which is what the dialog's generation fences already assume.
		self._cancel_pending(kind)

		async def run() -> None:
			try:
				result = await work(discovery)
			except asyncio.CancelledError:
				raise
			except Exception as error:  # noqa: BLE001 - the completion reports it
				dispatch(lambda error=error: complete(None, error))
				return
			dispatch(lambda result=result: complete(result, None))

		submission = runtime.submit_quietly(
			run,
			name=f"ChessBeaconBroadcastDiscovery:{kind}",
			owner="application.broadcast_browser",
		)
		if submission is not None:
			self._pending[kind] = submission
		return submission

	def _cancel_pending(self, kind: str | None = None) -> None:
		"""Cancel the in-flight discovery read of one kind, or every kind."""
		if kind is None:
			pending = list(self._pending.values())
			self._pending.clear()
		else:
			submission = self._pending.pop(kind, None)
			pending = [submission] if submission is not None else []
		for submission in pending:
			submission.cancel()

	def refresh_account(self) -> BroadcastAccountState:
		if self._account_port is None:
			return self._account
		control_state = self._account_port.account_control_state
		account = BroadcastAccountState(
			account_id=self._account_port.account_id,
			client=self._account_port.authenticated_client(),
			connecting=bool(getattr(control_state, "connecting", False)),
		)
		if account != self._account:
			self.set_account(account)
		return self._account

	def connect_account(self) -> None:
		if self._account_port is not None and not self._account.connecting:
			self._account_port.connect_account()

	def disconnect_account(self) -> None:
		if self._account_port is not None:
			self._account_port.disconnect_account()

	def set_account(self, account: BroadcastAccountState) -> None:
		self._cancel.set()
		self._operations.advance_generation()
		self._account = account
		self._publish(replace(self._state, account=account, loading=False, error=None))

	def set_event_filter(self, criteria: EventFilter) -> None:
		state = self._state
		events = filter_events(state.all_events, criteria)
		selection = state.event_selection.with_visible(tuple(item.id for item in events))
		self._publish(replace(state, event_filter=criteria, events=events, event_selection=selection))

	def set_events(
		self,
		events: tuple[BroadcastTournament, ...],
		*,
		source: DiscoverySource,
		search_page: BroadcastSearchPage | None = None,
	) -> None:
		state = self._state
		visible = filter_events(events, state.event_filter)
		selection = state.event_selection.with_visible(tuple(item.id for item in visible))
		self._publish(replace(
			state,
			all_events=events,
			events=visible,
			event_selection=selection,
			discovery_source=source,
			search_page=search_page,
			submitted_query=search_page.query if search_page is not None else "",
			loading=False,
			error=None,
		))

	def set_rounds(self, rounds: tuple[BroadcastRound, ...]) -> None:
		visible = filter_rounds(rounds, self._state.round_filter)
		selection = self._state.round_selection.with_visible(tuple(item.id for item in visible))
		self._publish(replace(self._state, all_rounds=rounds, rounds=visible, round_selection=selection))

	def set_round_filter(self, criteria: RoundFilter) -> None:
		state = self._state
		visible = filter_rounds(state.all_rounds, criteria)
		selection = state.round_selection.with_visible(tuple(item.id for item in visible))
		self._publish(replace(state, round_filter=criteria, rounds=visible, round_selection=selection))

	def set_games(self, games: tuple[BroadcastGame, ...]) -> None:
		visible = filter_games(games, self._state.game_filter)
		selection = self._state.game_selection.with_visible(tuple(item.game_id for item in visible))
		self._publish(replace(self._state, all_games=games, games=visible, game_selection=selection))

	def set_game_filter(self, criteria: GameFilter) -> None:
		state = self._state
		visible = filter_games(state.all_games, criteria)
		selection = state.game_selection.with_visible(tuple(item.game_id for item in visible))
		self._publish(replace(state, game_filter=criteria, games=visible, game_selection=selection))

	def highlight_event(self, event_id: str | None) -> None:
		state = self._state
		self._publish(replace(state, event_selection=state.event_selection.highlight(event_id)))

	def highlight_round(self, round_id: str | None) -> None:
		state = self._state
		self._publish(replace(state, round_selection=state.round_selection.highlight(round_id)))

	def highlight_game(self, game_id: str | None) -> None:
		state = self._state
		self._publish(replace(state, game_selection=state.game_selection.highlight(game_id)))

	def commit_event(self) -> BroadcastTournament | None:
		state = self._state
		selection = state.event_selection.commit()
		if selection is state.event_selection or selection.committed_id is None:
			return None
		event = next((item for item in state.events if item.id == selection.committed_id), None)
		if event is None:
			return None
		self._publish(replace(state, event_selection=selection, selected_event_id=event.id,
			navigation=state.navigation.open_event(event.id)))
		return event

	def set_editable_query(self, query: str) -> None:
		self._publish(replace(self._state, editable_query=query))

	def begin_discovery(self, identity: str) -> OperationTicket:
		return self._operations.begin(OperationKind.BROADCAST_DISCOVERY, identity=identity)

	def load_public_index(self, *, force_refresh: bool = False) -> OperationTicket:
		self._cancel.set()
		ticket = self._operations.begin(OperationKind.BROADCAST_DISCOVERY, identity="public-index")
		self._operations.start(ticket)
		cancel_event = Event()
		self._cancel = cancel_event
		self._publish(replace(self._state, loading=True, error=None))
		submission = self._submit_discovery(
			"public-index",
			lambda discovery: discovery.list_official(force_refresh=force_refresh),
			lambda result, error: self._public_index_complete(ticket, result, error),
		)
		if submission is not None:
			return ticket
		if self._executor is None:
			raise RuntimeError("A background broadcast executor is required")
		self._executor.submit(
			lambda: self._discovery.list_official(cancel_event, force_refresh=force_refresh),
			lambda result, error: self._public_index_complete(ticket, result, error),
		)
		return ticket

	def accept_events(self, ticket: OperationTicket, events: tuple[BroadcastTournament, ...]) -> bool:
		if not self._operations.complete(ticket):
			return False
		selection = self._state.event_selection.with_visible(tuple(item.id for item in events))
		visible = filter_events(events, self._state.event_filter)
		selection = selection.with_visible(tuple(item.id for item in visible))
		self._publish(replace(self._state, all_events=events, events=visible, event_selection=selection,
			loading=False, error=None, discovery_source=DiscoverySource.PUBLIC_INDEX, search_page=None))
		return True

	def accept_search(self, ticket: OperationTicket, page: BroadcastSearchPage) -> bool:
		if not self._operations.complete(ticket):
			return False
		selection = self._state.event_selection.with_visible(tuple(item.id for item in page.events))
		visible = filter_events(page.events, self._state.event_filter)
		selection = selection.with_visible(tuple(item.id for item in visible))
		self._publish(replace(self._state, all_events=page.events, events=visible, event_selection=selection,
			loading=False, error=None, discovery_source=DiscoverySource.REMOTE_SEARCH,
			submitted_query=page.query, search_page=page))
		return True

	def submit_search(self, query: str, page: int = 1) -> OperationTicket:
		client = self._account.client
		if client is None:
			raise PermissionError("Connect a Lichess account before searching all broadcasts")
		self._cancel.set()
		self._cancel = Event()
		ticket = self._operations.begin(OperationKind.BROADCAST_DISCOVERY, identity=f"{query.strip()}:{page}")
		self._operations.start(ticket)
		self._publish(replace(self._state, editable_query=query, submitted_query=query.strip(), loading=True, error=None))
		submission = self._submit_discovery(
			"search",
			lambda discovery: discovery.search(query.strip(), page=page),
			lambda result, error: self._search_complete(ticket, result, error),
		)
		if submission is not None:
			return ticket
		if self._executor is None:
			raise RuntimeError("A background broadcast executor is required")
		discovery = self.authenticated_discovery(client, self._account.account_id)
		self._executor.submit(
			lambda: discovery.search(query.strip(), page=page),
			lambda result, error: self._search_complete(ticket, result, error),
		)
		return ticket

	def _public_index_complete(
		self,
		ticket: OperationTicket,
		result: object | None,
		error: Exception | None,
	) -> None:
		if not self._operations.is_valid(ticket):
			return
		if error is not None:
			self._operations.fail(ticket)
			self._publish(replace(self._state, loading=False, error=str(error)))
		elif isinstance(result, tuple):
			self.accept_events(ticket, result)
		else:
			self._operations.fail(ticket)
			self._publish(replace(self._state, loading=False, error="Public broadcast discovery returned invalid data"))

	def _search_complete(
		self,
		ticket: OperationTicket,
		result: object | None,
		error: Exception | None,
	) -> None:
		if not self._operations.is_valid(ticket):
			return
		if error is not None:
			self._operations.fail(ticket)
			self._publish(replace(self._state, loading=False, error=str(error)))
		elif isinstance(result, BroadcastSearchPage):
			self.accept_search(ticket, result)
		else:
			self._operations.fail(ticket)
			self._publish(replace(self._state, loading=False, error="Broadcast search returned invalid data"))

	def open_round(self, round_id: str) -> None:
		state = self._state
		self._publish(replace(state, selected_round_id=round_id,
		navigation=state.navigation.open_round(round_id)))

	def open_game(self, game_id: str) -> None:
		state = self._state
		self._publish(replace(state, selected_game_id=game_id,
		navigation=state.navigation.open_game(game_id)))

	def back(self) -> None:
		self._publish(replace(self._state, navigation=self._state.navigation.back()))

	def close(self) -> None:
		if self._state.closed:
			return
		unsub = self._unsub_account
		self._unsub_account = None
		if unsub is not None:
			unsub()
		self._cancel.set()
		self._cancel_pending()
		self._operations.close()
		self._publish(replace(self._state, loading=False, closed=True))

	def _publish(self, state: BroadcastBrowserState) -> None:
		if self._state.closed and not state.closed:
			return
		self._state = state
		for listener in tuple(self._listeners):
			listener(state)
