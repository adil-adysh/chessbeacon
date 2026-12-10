"""Stable selection and hierarchical navigation for official broadcasts."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum


class BroadcastPage(str, Enum):
	EVENTS = "events"
	ROUNDS = "rounds"
	GAMES = "games"
	SPECTATOR = "spectator"


@dataclass(frozen=True)
class ListSelectionState:
	visible_ids: tuple[str, ...] = ()
	highlighted_id: str | None = None
	committed_id: str | None = None
	remembered_id: str | None = None

	def with_visible(self, ids: tuple[str, ...]) -> ListSelectionState:
		visible = tuple(dict.fromkeys(item for item in ids if isinstance(item, str) and item))
		highlighted = self.highlighted_id if self.highlighted_id in visible else None
		if highlighted is None and self.remembered_id in visible:
			highlighted = self.remembered_id
		return replace(self, visible_ids=visible, highlighted_id=highlighted)

	def highlight(self, item_id: str | None) -> ListSelectionState:
		if item_id is not None and item_id not in self.visible_ids:
			return self
		return replace(self, highlighted_id=item_id, remembered_id=item_id or self.remembered_id)

	def commit(self) -> ListSelectionState:
		if self.highlighted_id is None:
			return self
		return replace(self, committed_id=self.highlighted_id)


def adjacent_visible_identity(visible_ids: tuple[str, ...], current_id: str | None, delta: int) -> str | None:
	"""Return a neighboring visible row identity without escaping the active filter."""
	if delta not in {-1, 1}:
		raise ValueError("delta must be -1 or 1")
	if current_id is None:
		return None
	try:
		index = visible_ids.index(current_id)
	except ValueError:
		return None
	index += delta
	return visible_ids[index] if 0 <= index < len(visible_ids) else None


@dataclass(frozen=True)
class BroadcastNavigationState:
	page: BroadcastPage = BroadcastPage.EVENTS
	stack: tuple[BroadcastPage, ...] = ()
	event_id: str | None = None
	round_id: str | None = None
	game_id: str | None = None

	@property
	def can_go_back(self) -> bool:
		return bool(self.stack)

	def open_event(self, event_id: str) -> BroadcastNavigationState:
		stack = self.stack if self.page is BroadcastPage.ROUNDS else self.stack + (self.page,)
		return replace(self, page=BroadcastPage.ROUNDS, stack=stack, event_id=event_id, round_id=None, game_id=None)

	def open_round(self, round_id: str) -> BroadcastNavigationState:
		stack = self.stack if self.page is BroadcastPage.GAMES else self.stack + (self.page,)
		return replace(self, page=BroadcastPage.GAMES, stack=stack, round_id=round_id, game_id=None)

	def open_game(self, game_id: str) -> BroadcastNavigationState:
		stack = self.stack if self.page is BroadcastPage.SPECTATOR else self.stack + (self.page,)
		return replace(self, page=BroadcastPage.SPECTATOR, stack=stack, game_id=game_id)

	def back(self) -> BroadcastNavigationState:
		if not self.stack:
			return self
		return replace(self, page=self.stack[-1], stack=self.stack[:-1])
