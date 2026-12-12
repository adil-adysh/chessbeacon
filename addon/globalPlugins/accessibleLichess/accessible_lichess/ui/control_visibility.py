"""Shared focus-safe visibility updates for optional native controls."""

from __future__ import annotations

from typing import Protocol

from .focus import focus_if_available

__all__ = ["ControlLike", "set_control_visibility"]


class ControlLike(Protocol):
	def IsShown(self) -> bool: ...

	def HasFocus(self) -> bool: ...

	def Show(self, show: bool = True) -> bool: ...

	def SetFocus(self) -> None: ...

	def Enable(self, enable: bool = True) -> bool: ...


def set_control_visibility(control: ControlLike, visible: bool, fallback: ControlLike) -> bool:
	"""Show or hide one control, moving focus away only when it would be stranded."""
	if control.IsShown() == visible:
		return False
	if not visible and control.HasFocus():
		focus_if_available(fallback)
	control.Show(visible)
	return True
