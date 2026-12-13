"""Shared native chessboard square grid used by both board dialogs."""

from __future__ import annotations

from collections.abc import Callable, Iterable

import wx

from .accessibility import NamedAccessible

__all__ = ["BoardGrid"]


class BoardGrid:
	"""Build the 64 labeled square buttons and own their visual/tab order."""

	def __init__(
		self,
		parent: wx.Window,
		coordinates: Iterable[str],
		*,
		name_for_square: Callable[[str], str],
		on_square: Callable[[str], None],
		on_key: Callable[[wx.KeyEvent], None] | None = None,
		min_size: tuple[int, int] = (64, 38),
	):
		self.panel = wx.Panel(parent)
		self.panel.SetName("Chessboard squares")
		self.grid = wx.GridSizer(rows=8, cols=8, vgap=1, hgap=1)
		self.buttons: dict[str, wx.Button] = {}
		self.accessibility: dict[str, NamedAccessible] = {}
		for coordinate in coordinates:
			button = wx.Button(self.panel, label=coordinate.upper(), style=wx.BU_EXACTFIT)
			name = name_for_square(coordinate)
			button.SetName(name)
			if hasattr(button, "SetAccessibleName"):
				button.SetAccessibleName(name)
			else:
				accessible = NamedAccessible(button, name)
				button.SetAccessible(accessible)
				self.accessibility[coordinate] = accessible
			button.SetMinSize(min_size)
			button.Bind(wx.EVT_BUTTON, lambda _event, square=coordinate: on_square(square))
			if on_key is not None:
				button.Bind(wx.EVT_CHAR_HOOK, on_key)
			self.buttons[coordinate] = button
			self.grid.Add(button, 1, wx.EXPAND)
		self.panel.SetSizer(self.grid)

	def reorder(self, coordinates: Iterable[str]) -> None:
		ordered = tuple(coordinates)
		self.grid.Clear(False)
		for coordinate in ordered:
			self.grid.Add(self.buttons[coordinate], 1, wx.EXPAND)
		for current, previous in zip(ordered[1:], ordered[:-1], strict=False):
			self.buttons[current].MoveAfterInTabOrder(self.buttons[previous])
		self.grid.Layout()
