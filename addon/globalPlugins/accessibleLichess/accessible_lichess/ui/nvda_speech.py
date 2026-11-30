from __future__ import annotations

import speech
import ui

from ..presentation.speech import AnnouncementPriority


def deliver_speech_message(text: str, priority: AnnouncementPriority) -> None:
	nvda_priority = {
		AnnouncementPriority.CRITICAL: speech.Spri.NOW,
		AnnouncementPriority.USER_REQUESTED: speech.Spri.NOW,
		AnnouncementPriority.NORMAL: None,
		AnnouncementPriority.BACKGROUND: speech.Spri.NEXT,
	}[priority]
	ui.message(text, speechPriority=nvda_priority)
