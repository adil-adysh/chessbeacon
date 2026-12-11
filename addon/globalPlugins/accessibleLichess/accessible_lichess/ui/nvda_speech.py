from __future__ import annotations

import inspect

import speech
import ui

from ..presentation.speech import AnnouncementPriority
from ..speech_levels import Verbosity


def current_speech_verbosity(surface: object) -> Verbosity:
	"""Resolve a surface's current speech level, including standalone adapters."""
	coordinator = getattr(surface, "_speech", None)
	return getattr(coordinator, "verbosity", Verbosity.INTERMEDIATE)


def deliver_speech_message(text: str, priority: AnnouncementPriority) -> None:
	nvda_priority = {
		AnnouncementPriority.CRITICAL: speech.Spri.NOW,
		AnnouncementPriority.USER_REQUESTED: speech.Spri.NOW,
		AnnouncementPriority.NORMAL: None,
		AnnouncementPriority.BACKGROUND: speech.Spri.NEXT,
	}[priority]
	ui.message(text, speechPriority=nvda_priority)


def supports_browseable_message_buttons() -> bool:
	"""Report whether this NVDA build offers the extra browseable-message buttons."""
	parameters = inspect.signature(ui.browseableMessage).parameters
	return "copyButton" in parameters and "closeButton" in parameters


def deliver_browseable_document(html: str, title: str) -> bool:
	"""Show an HTML document in NVDA's browseable window; report whether it was shown."""
	options: dict[str, object] = {"isHtml": True}
	if supports_browseable_message_buttons():
		options["copyButton"] = True
		options["closeButton"] = True
	try:
		ui.browseableMessage(html, title, **options)
	except (LookupError, OSError):
		return False
	return True
