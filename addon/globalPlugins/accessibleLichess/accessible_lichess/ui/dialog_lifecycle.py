from __future__ import annotations

from typing import Protocol


class DialogWindow(Protocol):
	def IsModal(self) -> bool: ...

	def EndModal(self, result: int) -> None: ...

	def Close(self) -> None: ...


def dismiss_dialog(dialog: DialogWindow, cancel_result: int) -> None:
	"""End an active modal loop, or request normal close for a modeless dialog."""
	if dialog.IsModal():
		dialog.EndModal(cancel_result)
	else:
		dialog.Close()
