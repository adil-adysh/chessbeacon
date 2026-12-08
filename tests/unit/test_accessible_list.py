from globalPlugins.accessibleLichess.accessible_lichess.ui.accessible_list import (
	AccessibleListAdapter,
	AccessibleListItem,
)


class FakeListControl:
	def __init__(self) -> None:
		self.labels: list[str] = []
		self.selection = -1
		self.calls: list[tuple[str, object]] = []

	def Append(self, label: str) -> None:
		self.calls.append(("append", label))
		self.labels.append(label)

	def Clear(self) -> None:
		self.calls.append(("clear", None))
		self.labels.clear()
		self.selection = -1

	def GetSelection(self) -> int:
		return self.selection

	def Set(self, labels: list[str]) -> None:
		self.calls.append(("set", tuple(labels)))
		self.labels = list(labels)
		self.selection = -1

	def SetSelection(self, index: int) -> None:
		self.selection = index

	def SetString(self, index: int, label: str) -> None:
		self.calls.append(("set_string", (index, label)))
		self.labels[index] = label


def test_accessible_list_preserves_identity_selection_and_updates_rows_incrementally() -> None:
	control = FakeListControl()
	adapter = AccessibleListAdapter(control)
	adapter.render((AccessibleListItem("e1", "Event one"), AccessibleListItem("e2", "Event two")))
	assert adapter.select("e2")

	adapter.render((
		AccessibleListItem("e1", "Event one updated"),
		AccessibleListItem("e2", "Event two"),
		AccessibleListItem("e3", "Event three"),
	))

	assert adapter.selected_id() == "e2"
	assert adapter.index_of("e3") == 2
	assert control.labels == ["Event one updated", "Event two", "Event three"]
	assert ("set_string", (0, "Event one updated")) in control.calls
	assert ("append", "Event three") in control.calls
	assert sum(call[0] == "set" for call in control.calls) == 0


def test_accessible_list_filter_removes_hidden_selection_and_maps_native_index() -> None:
	control = FakeListControl()
	adapter = AccessibleListAdapter(control)
	adapter.render((AccessibleListItem("r1", "Round 1"), AccessibleListItem("r2", "Round 2")))
	adapter.select("r2")
	assert adapter.selected_id() == "r2"

	adapter.render((AccessibleListItem("r1", "Round 1"),))

	assert adapter.selected_id() is None
	assert adapter.index_of("r2") == -1


def test_accessible_list_rejects_duplicate_identities() -> None:
	adapter = AccessibleListAdapter(FakeListControl())

	try:
		adapter.render((AccessibleListItem("same", "First"), AccessibleListItem("same", "Second")))
	except ValueError as error:
		assert "unique" in str(error)
	else:
		raise AssertionError("duplicate row identities should fail")
