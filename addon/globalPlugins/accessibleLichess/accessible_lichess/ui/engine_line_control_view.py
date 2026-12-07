"""Shared engine-line navigation control view for both board dialogs."""

from __future__ import annotations

import logging
from collections.abc import Callable

from ..presentation.engine_line_controls import EngineLineState, project_engine_line_controls
from .control_visibility import ControlLike, set_control_visibility

log = logging.getLogger(__name__)

__all__ = ["EngineLineControlView"]


class EngineLineControlView:
	def __init__(
		self,
		previous_button: ControlLike,
		next_button: ControlLike,
		return_button: ControlLike,
		fallback: ControlLike,
		layout: Callable[[], None],
	):
		self._previous = previous_button
		self._next = next_button
		self._return = return_button
		self._fallback = fallback
		self._layout = layout

	def update(self, viewer: EngineLineState | None) -> None:
		controls = project_engine_line_controls(viewer)
		log.debug(
			"engine-line controls: ply=%r visible=%r previous=%r next=%r return=%r",
			getattr(viewer, "current_ply", None),
			controls.visible,
			controls.previous_enabled,
			controls.next_enabled,
			controls.return_enabled,
		)
		changed = False
		for button, visible, enabled in (
			(self._previous, controls.visible and controls.previous_enabled, controls.previous_enabled),
			(self._next, controls.visible, controls.next_enabled),
			(self._return, controls.visible, controls.return_enabled),
		):
			changed = set_control_visibility(button, visible, self._fallback) or changed
			button.Enable(enabled)
		if changed:
			self._layout()
