"""Small focus helpers shared by native workspace transitions."""

from __future__ import annotations

from typing import Protocol

__all__ = ["Focusable", "focus_if_available", "focus_is_within"]


class Focusable(Protocol):
	def IsBeingDeleted(self) -> bool: ...

	def IsShown(self) -> bool: ...

	def IsEnabled(self) -> bool: ...

	def SetFocus(self) -> None: ...

	def GetParent(self) -> Focusable | None: ...


def focus_is_within(window: Focusable | None, container: Focusable) -> bool:
	"""True when window is the container or one of its descendants."""
	current: Focusable | None = window
	while current is not None:
		if current is container:
			return True
		current = current.GetParent()
	return False


def focus_if_available(window: Focusable | None) -> bool:
	"""Focus a live control whose complete parent chain is shown and enabled."""
	if window is None:
		return False
	current: Focusable | None = window
	while current is not None:
		if (
			getattr(current, "IsBeingDeleted", lambda: False)()
			or not getattr(current, "IsShown", lambda: True)()
			or not getattr(current, "IsEnabled", lambda: True)()
		):
			return False
		current = getattr(current, "GetParent", lambda: None)()
	window.SetFocus()
	return True
