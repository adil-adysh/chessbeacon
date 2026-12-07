"""Render one move document as the HTML that NVDA presents in browse mode."""

from __future__ import annotations

from html import escape

from ..application.line_document import MoveDocument


def render_move_document_html(document: MoveDocument) -> str:
	"""Return headings plus one list item per half-move; NVDA sanitises and keeps these tags."""
	if not isinstance(document, MoveDocument):
		raise TypeError("A move document is required")
	blocks: list[str] = []
	for index, (heading, moves) in enumerate(document.sections):
		tag = "h1" if index == 0 else "h2"
		items = "".join(f"<li>{escape(move)}</li>" for move in moves)
		blocks.append(f"<{tag}>{escape(heading)}</{tag}><ul>{items}</ul>")
	return "".join(blocks)


def render_move_document_text(document: MoveDocument) -> str:
	"""Plain-text fallback that reads well when speech is the only output."""
	if not isinstance(document, MoveDocument):
		raise TypeError("A move document is required")
	return document.plain_text

