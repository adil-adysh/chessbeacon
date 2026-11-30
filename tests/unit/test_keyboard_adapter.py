import pytest
from globalPlugins.accessibleLichess.accessible_lichess.ui.keyboard_adapter import (
	key_gesture_from_event,
	wx_special_key_map,
)


class FakeKeyEvent:
	def __init__(self, key_code: int, *, shift: bool = False, control: bool = False, alt: bool = False):
		self.key_code = key_code
		self.shift = shift
		self.control = control
		self.alt = alt

	def GetKeyCode(self) -> int:
		return self.key_code

	def ShiftDown(self) -> bool:
		return self.shift

	def ControlDown(self) -> bool:
		return self.control

	def AltDown(self) -> bool:
		return self.alt


@pytest.mark.parametrize(
	("key_code", "expected"),
	[
		(ord("a"), "A"),
		(ord("Z"), "Z"),
		(1001, "UP"),
		(1002, "ENTER"),
		(1003, ""),
	],
)
def test_key_event_converts_ascii_and_named_special_keys(key_code: int, expected: str) -> None:
	assert key_gesture_from_event(FakeKeyEvent(key_code), {1001: "UP", 1002: "ENTER"}).key == expected


def test_key_event_preserves_all_modifiers() -> None:
	gesture = key_gesture_from_event(
		FakeKeyEvent(ord("g"), shift=True, control=True, alt=True), {}
	)

	assert gesture.key == "G"
	assert gesture.shift is True
	assert gesture.control is True
	assert gesture.alt is True


def test_wx_special_key_map_preserves_dialog_key_names() -> None:
	class FakeWx:
		WXK_UP = 2001
		WXK_DOWN = 2002
		WXK_LEFT = 2003
		WXK_RIGHT = 2004
		WXK_SPACE = 2005
		WXK_RETURN = 2006
		WXK_NUMPAD_ENTER = 2007
		WXK_ESCAPE = 2008
		WXK_PAGEUP = 2009
		WXK_PAGEDOWN = 2010
		WXK_HOME = 2011
		WXK_END = 2012

	key_map = wx_special_key_map(FakeWx)

	assert key_gesture_from_event(FakeKeyEvent(2001), key_map).key == "UP"
	assert key_gesture_from_event(FakeKeyEvent(2007), key_map).key == "ENTER"
	assert key_gesture_from_event(FakeKeyEvent(2012), key_map).key == "END"
