from globalPlugins.accessibleLichess.accessible_lichess.ui.focus import focus_if_available, focus_is_within


class _Window:
	def __init__(self, *, parent=None, shown=True, enabled=True, deleted=False):
		self.parent = parent
		self.shown = shown
		self.enabled = enabled
		self.deleted = deleted
		self.focus_calls = 0

	def IsBeingDeleted(self) -> bool:
		return self.deleted

	def IsShown(self) -> bool:
		return self.shown

	def IsEnabled(self) -> bool:
		return self.enabled

	def SetFocus(self) -> None:
		self.focus_calls += 1

	def GetParent(self):
		return self.parent


def test_focus_within_walks_the_parent_chain() -> None:
	root = _Window()
	child = _Window(parent=root)
	grandchild = _Window(parent=child)

	assert focus_is_within(grandchild, root) is True
	assert focus_is_within(root, root) is True
	assert focus_is_within(root, grandchild) is False
	assert focus_is_within(None, root) is False


def test_only_live_shown_enabled_controls_receive_focus() -> None:
	live = _Window()
	assert focus_if_available(live) is True
	assert live.focus_calls == 1

	for invalid in (
		_Window(shown=False),
		_Window(enabled=False),
		_Window(deleted=True),
		None,
	):
		assert focus_if_available(invalid) is False


def test_focus_rejects_controls_inside_hidden_or_disabled_parents() -> None:
	hidden_parent = _Window(shown=False)
	disabled_parent = _Window(enabled=False)
	for child in (_Window(parent=hidden_parent), _Window(parent=disabled_parent)):
		assert focus_if_available(child) is False
		assert child.focus_calls == 0
