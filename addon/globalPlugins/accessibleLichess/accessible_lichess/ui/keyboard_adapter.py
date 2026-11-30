from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from ..controller.keyboard import KeyGesture


class KeyEvent(Protocol):
	def GetKeyCode(self) -> int: ...

	def ShiftDown(self) -> bool: ...

	def ControlDown(self) -> bool: ...

	def AltDown(self) -> bool: ...


def key_gesture_from_event(event: KeyEvent, named_keys: Mapping[int, str]) -> KeyGesture:
	"""Convert a wx-like event to the application's canonical key gesture."""
	key_code = event.GetKeyCode()
	key = named_keys.get(key_code, chr(key_code).upper() if 0 <= key_code < 128 else "")
	return KeyGesture(key, event.ShiftDown(), event.ControlDown(), event.AltDown())


def wx_special_key_map(wx_module: object) -> dict[int, str]:
	"""Return the special-key mapping used by the legacy dialog handlers."""
	return {
		getattr(wx_module, constant): name
		for constant, name in (
			("WXK_UP", "UP"),
			("WXK_DOWN", "DOWN"),
			("WXK_LEFT", "LEFT"),
			("WXK_RIGHT", "RIGHT"),
			("WXK_SPACE", "SPACE"),
			("WXK_RETURN", "ENTER"),
			("WXK_NUMPAD_ENTER", "ENTER"),
			("WXK_ESCAPE", "ESCAPE"),
			("WXK_PAGEUP", "PAGEUP"),
			("WXK_PAGEDOWN", "PAGEDOWN"),
			("WXK_HOME", "HOME"),
			("WXK_END", "END"),
		)
	}
