from __future__ import annotations

import wx


class NamedAccessible(wx.Accessible):
	"""Expose an authored control name through the native MSAA accessibility API."""

	def __init__(self, window: wx.Window, name: str):
		super().__init__(window)
		self.name = name

	def GetName(self, child_id: int) -> tuple[int, str]:
		if child_id == 0:
			return wx.ACC_OK, self.name
		return wx.ACC_NOT_IMPLEMENTED, ""


def name_field(control: wx.Window, label: str, *, store: list[wx.Accessible] | None = None) -> NamedAccessible:
	"""Attach a :class:`NamedAccessible` adapter and set the control name."""
	control.SetName(label)
	accessible = NamedAccessible(control, label)
	control.SetAccessible(accessible)
	if store is not None:
		store.append(accessible)
	return accessible
