"""Accessible control and row projections for the broadcast browser."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ..application.broadcast_browser import BroadcastBrowserState
from ..application.broadcast_filters import EventFilter, GameFilter, RoundFilter
from ..application.broadcast_navigation import BroadcastPage
from .broadcast_labels import format_broadcast_game, format_broadcast_round, format_broadcast_tournament


class BroadcastAction(str, Enum):
	OPEN_EVENT = "open_event"
	OPEN_ROUND = "open_round"
	OPEN_GAME = "open_game"
	SEARCH = "search"
	PREVIOUS_PAGE = "previous_page"
	NEXT_PAGE = "next_page"
	RETURN_PUBLIC = "return_public"
	REFRESH = "refresh"
	RETRY = "retry"
	SIGN_IN = "sign_in"
	CLEAR_FILTERS = "clear_filters"
	BACK = "back"


@dataclass(frozen=True)
class AccessibleListItem:
	identity: str
	label: str
	description: str | None = None


@dataclass(frozen=True)
class ActionPresentation:
	visible: bool
	enabled: bool
	label: str
	action: BroadcastAction


@dataclass(frozen=True)
class BroadcastControlPresentation:
	event_filter: bool
	round_filter: bool
	player_filter: bool
	remote_search: bool
	previous_page: ActionPresentation
	next_page: ActionPresentation
	return_public: ActionPresentation
	retry: ActionPresentation
	sign_in: ActionPresentation
	clear_filters: ActionPresentation
	primary: ActionPresentation
	back: ActionPresentation


@dataclass(frozen=True)
class BroadcastBrowserPresentation:
	title: str
	breadcrumb: str
	rows: tuple[AccessibleListItem, ...]
	result_summary: str
	connection_summary: str | None
	controls: BroadcastControlPresentation


def project_broadcast_browser(state: BroadcastBrowserState) -> BroadcastBrowserPresentation:
	page = state.navigation.page
	if page is BroadcastPage.ROUNDS:
		rows = tuple(AccessibleListItem(item.id, format_broadcast_round(item)) for item in state.rounds)
		title = "Broadcast rounds"
	elif page is BroadcastPage.GAMES:
		rows = tuple(AccessibleListItem(item.game_id, format_broadcast_game(item)) for item in state.games)
		title = "Broadcast games"
	else:
		rows = tuple(AccessibleListItem(item.id, format_broadcast_tournament(item)) for item in state.events)
		title = "Official broadcasts"
	count = len(rows)
	result_summary = f"{count} {('event' if count == 1 else 'events') if page is BroadcastPage.EVENTS else ('round' if count == 1 else 'rounds') if page is BroadcastPage.ROUNDS else ('game' if count == 1 else 'games')}"
	if state.loading:
		result_summary = f"Loading. {result_summary} currently available."
	elif state.error:
		result_summary = f"{result_summary}. Error: {state.error}"
	search_page = state.search_page
	remote = page is BroadcastPage.EVENTS
	filtered = (
		state.event_filter != EventFilter()
		or state.round_filter != RoundFilter()
		or state.game_filter != GameFilter()
	)
	connected = state.account.client is not None
	primary = {
		BroadcastPage.EVENTS: ActionPresentation(True, state.event_selection.highlighted_id is not None and not state.loading,
			"Open selected event", BroadcastAction.OPEN_EVENT),
		BroadcastPage.ROUNDS: ActionPresentation(True, state.round_selection.highlighted_id is not None and not state.loading,
			"Open selected round", BroadcastAction.OPEN_ROUND),
		BroadcastPage.GAMES: ActionPresentation(True, state.game_selection.highlighted_id is not None and not state.loading,
			"Watch or review selected game", BroadcastAction.OPEN_GAME),
		BroadcastPage.SPECTATOR: ActionPresentation(False, False, "", BroadcastAction.OPEN_GAME),
	}[page]
	controls = BroadcastControlPresentation(
		event_filter=page is BroadcastPage.EVENTS,
		round_filter=page is BroadcastPage.ROUNDS,
		player_filter=page is BroadcastPage.GAMES,
		remote_search=remote,
		previous_page=ActionPresentation(remote and search_page is not None and search_page.previous_page is not None,
			search_page is not None and search_page.previous_page is not None and not state.loading,
			"Previous search results", BroadcastAction.PREVIOUS_PAGE),
		next_page=ActionPresentation(remote and search_page is not None and search_page.next_page is not None,
			search_page is not None and search_page.next_page is not None and not state.loading,
			"Next search results", BroadcastAction.NEXT_PAGE),
		return_public=ActionPresentation(remote and state.discovery_source.value == "remote_search", True,
			"Return to official broadcasts", BroadcastAction.RETURN_PUBLIC),
		retry=ActionPresentation(state.connection_state in {"disconnected", "failed"},
			state.retry_available and not state.loading, "Retry broadcast", BroadcastAction.RETRY),
		sign_in=ActionPresentation(remote and not connected, not state.account.connecting,
			"Connect Lichess account", BroadcastAction.SIGN_IN),
		clear_filters=ActionPresentation(filtered, filtered,
			"Clear filters", BroadcastAction.CLEAR_FILTERS),
		primary=primary,
		back=ActionPresentation(state.navigation.can_go_back, state.navigation.can_go_back,
			"Back", BroadcastAction.BACK),
	)
	return BroadcastBrowserPresentation(
		title=title,
		breadcrumb=" / ".join(item.value.title() for item in (*state.navigation.stack, page)),
		rows=rows,
		result_summary=result_summary,
		connection_summary=state.connection_state,
		controls=controls,
	)
