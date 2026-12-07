"""Render one move document for NVDA browse mode and plain speech.

The document carries structured entries; every spoken form is produced here, so
the accessible list names the moving color in words instead of relying on the
one-dot/three-dot punctuation a reader may have suppressed.
"""

from __future__ import annotations

from html import escape

from ..application.line_document import MoveDocument, MoveEntry
from .move_speech import Verbosity, describe_san


def _entry_text(entry: MoveEntry) -> str:
	"""`12. White knight to f3`: number, then a description that names the color."""
	description = describe_san(
		entry.san,
		color=entry.color,
		move_number=entry.fullmove,
		verbosity=Verbosity.MINIMAL,
	)
	return f"{entry.fullmove}. {description}"


def _entry_notation(entry: MoveEntry) -> str:
	separator = "." if entry.color == "white" else "..."
	return f"{entry.fullmove}{separator} {entry.san}"


def render_move_document_html(document: MoveDocument) -> str:
	"""Return headings plus one list item per half-move; NVDA sanitises and keeps these tags."""
	if not isinstance(document, MoveDocument):
		raise TypeError("A move document is required")
	blocks: list[str] = []
	for index, section in enumerate(document.sections):
		tag = "h1" if index == 0 else "h2"
		items = "".join(f"<li>{escape(_entry_text(entry))}</li>" for entry in section.entries)
		blocks.append(f"<{tag}>{escape(section.heading)}</{tag}><ul>{items}</ul>")
	return "".join(blocks)


def render_move_document_text(document: MoveDocument) -> str:
	"""Plain-text fallback that reads well when speech is the only output."""
	if not isinstance(document, MoveDocument):
		raise TypeError("A move document is required")
	blocks = [
		f"{section.heading}\n" + "\n".join(_entry_text(entry) for entry in section.entries)
		for section in document.sections
	]
	return "\n\n".join(blocks)


def render_move_document_notation(document: MoveDocument) -> str:
	"""Standard numbered SAN, for interoperability and for a later notation export."""
	if not isinstance(document, MoveDocument):
		raise TypeError("A move document is required")
	return " ".join(
		_entry_notation(entry)
		for section in document.sections
		for entry in section.entries
	)
