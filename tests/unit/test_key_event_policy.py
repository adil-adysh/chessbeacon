from types import SimpleNamespace

from globalPlugins.accessibleLichess.accessible_lichess.ui.key_event_policy import (
	should_process_board_key_action,
)


class FakeKeyEvent:
	def __init__(self, auto_repeat: bool):
		self._auto_repeat = auto_repeat

	def IsAutoRepeat(self) -> bool:
		return self._auto_repeat


def test_square_inspection_ignores_os_key_repeat_but_allows_distinct_taps() -> None:
	action = SimpleNamespace(name="inspect_square")

	assert should_process_board_key_action(action, FakeKeyEvent(False))
	assert not should_process_board_key_action(action, FakeKeyEvent(True))


def test_other_board_actions_keep_their_existing_key_repeat_behavior() -> None:
	assert should_process_board_key_action(SimpleNamespace(name="move_focus"), FakeKeyEvent(True))


def test_platform_events_without_auto_repeat_metadata_remain_supported() -> None:
	assert should_process_board_key_action(SimpleNamespace(name="inspect_square"), object())
