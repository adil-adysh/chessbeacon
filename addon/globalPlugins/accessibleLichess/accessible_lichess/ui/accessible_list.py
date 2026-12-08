"""Identity-aware adapter for native list controls."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class NativeListControl(Protocol):
	def Append(self, label: str) -> None: ...

	def Clear(self) -> None: ...

	def GetSelection(self) -> int: ...

	def Set(self, labels: list[str]) -> None: ...

	def SetSelection(self, index: int) -> None: ...

	def SetString(self, index: int, label: str) -> None: ...


@dataclass(frozen=True)
class AccessibleListItem:
	identity: str
	label: str


class AccessibleListAdapter:
	"""Map native row indexes to stable application identities."""

	def __init__(self, control: NativeListControl):
		self._control = control
		self._items: tuple[AccessibleListItem, ...] = ()
		self._indexes: dict[str, int] = {}

	@property
	def items(self) -> tuple[AccessibleListItem, ...]:
		return self._items

	def selected_id(self) -> str | None:
		index = self._control.GetSelection()
		return self._items[index].identity if 0 <= index < len(self._items) else None

	def index_of(self, identity: str | None) -> int:
		return self._indexes.get(identity, -1) if identity is not None else -1

	def select(self, identity: str | None) -> bool:
		index = self.index_of(identity)
		if index < 0:
			return False
		self._control.SetSelection(index)
		return True

	def render(self, items: tuple[AccessibleListItem, ...]) -> str | None:
		if len({item.identity for item in items}) != len(items):
			raise ValueError("accessible list item identities must be unique")
		selected_id = self.selected_id()
		previous_ids = tuple(item.identity for item in self._items)
		new_ids = tuple(item.identity for item in items)
		if new_ids == previous_ids:
			for index, (old, new) in enumerate(zip(self._items, items)):
				if old.label != new.label:
					self._control.SetString(index, new.label)
		elif len(new_ids) >= len(previous_ids) and new_ids[:len(previous_ids)] == previous_ids:
			for item in items[len(previous_ids):]:
				self._control.Append(item.label)
			for index, (old, new) in enumerate(zip(self._items, items)):
				if old.label != new.label:
					self._control.SetString(index, new.label)
		else:
			self._control.Set([item.label for item in items])
		self._items = items
		self._indexes = {item.identity: index for index, item in enumerate(items)}
		if not self.select(selected_id):
			self._control.SetSelection(-1)
		return selected_id

	def clear(self) -> None:
		self._control.Clear()
		self._items = ()
		self._indexes = {}
