from __future__ import annotations

from typing import Any, Protocol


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


def is_window_alive(window: Any) -> bool:
	"""Return False when a wx window has been deleted or is tearing down."""
	if not window:
		return False
	try:
		is_deleted = getattr(window, "IsBeingDeleted", None)
		if callable(is_deleted) and is_deleted():
			return False
	except RuntimeError:
		return False
	return True


def safe_end_modal(dialog: DialogWindow, result: int) -> bool:
	"""End a modal loop only while its native event loop is still active."""
	try:
		if dialog.IsModal():
			dialog.EndModal(result)
			return True
	except RuntimeError:
		return False
	return False
