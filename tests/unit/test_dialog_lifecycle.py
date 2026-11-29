from __future__ import annotations

from importlib import import_module


class FakeDialog:
	def __init__(self, modal: bool):
		self.modal = modal
		self.calls: list[tuple[str, int | None]] = []

	def IsModal(self) -> bool:
		return self.modal

	def EndModal(self, result: int) -> None:
		self.calls.append(("end_modal", result))

	def Close(self) -> None:
		self.calls.append(("close", None))


def test_dismiss_dialog_ends_modal_loop_instead_of_reentering_close() -> None:
	module = import_module("addon.globalPlugins.accessibleLichess.accessible_lichess.ui.dialog_lifecycle")
	dialog = FakeDialog(modal=True)

	module.dismiss_dialog(dialog, cancel_result=5101)

	assert dialog.calls == [("end_modal", 5101)]


def test_dismiss_dialog_closes_modeless_window() -> None:
	module = import_module("addon.globalPlugins.accessibleLichess.accessible_lichess.ui.dialog_lifecycle")
	dialog = FakeDialog(modal=False)

	module.dismiss_dialog(dialog, cancel_result=5101)

	assert dialog.calls == [("close", None)]
