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
	"""Focus a live, shown and enabled control; report whether focus moved."""
	if (
		window is None
		or window.IsBeingDeleted()
		or not window.IsShown()
		or not window.IsEnabled()
	):
		return False
	window.SetFocus()
	return True
