"""Present a move document from either board workspace without duplicating the workflow."""

from __future__ import annotations

from collections.abc import Callable

from ..application.line_document import MoveDocument
from ..presentation.line_document import render_move_document_html, render_move_document_text

MOVE_DOCUMENT_TITLE = "Move list"
MOVE_DOCUMENT_ANNOUNCEMENT = "Move list opened."


def present_move_document(
	document: MoveDocument,
	announce: Callable[[str], None],
	*,
	title: str = MOVE_DOCUMENT_TITLE,
	deliver: Callable[[str, str], bool] | None = None,
) -> bool:
	"""Open the browseable move list, falling back to speech when NVDA cannot show it."""
	if not isinstance(document, MoveDocument):
		raise TypeError("A move document is required")
	if deliver is None:
		# Imported lazily so the workflow stays testable without an NVDA runtime.
		from .nvda_speech import deliver_browseable_document

		deliver = deliver_browseable_document
	html = render_move_document_html(document)
	if deliver(html, title):
		announce(MOVE_DOCUMENT_ANNOUNCEMENT)
		return True
	announce(render_move_document_text(document))
	return False
