"""Small adapters for platform key-event details used by dialog handlers."""

from __future__ import annotations

from typing import Protocol


class _KeyAction(Protocol):
	name: str


def should_process_board_key_action(action: _KeyAction, event: object) -> bool:
	"""Drop OS key-repeat events for tactical inspection while preserving quick taps."""
	if action.name != "inspect_square":
		return True
	check = getattr(event, "IsAutoRepeat", None)
	return not (callable(check) and check())
