"""Render one move document for NVDA browse mode and plain speech.

The document carries structured entries; every spoken form is produced here, so
the accessible list names the moving color in words instead of relying on the
one-dot/three-dot punctuation a reader may have suppressed.
"""

from __future__ import annotations

from html import escape

import chess

from ..application.line_document import MoveDocument, MoveEntry
from ..chess_core.board import record_move
from .move_speech import Verbosity, describe_move, describe_san, verbosity_from_setting


def _entry_text(entry: MoveEntry, verbosity: Verbosity, board: chess.Board | None = None) -> str:
	"""Number a move and describe it from legal facts when its root is known."""
	description = describe_san(
		entry.san,
		color=entry.color,
		move_number=entry.fullmove,
		verbosity=verbosity,
	)
	if board is not None:
		try:
			move = board.parse_san(entry.san)
			if move in board.legal_moves and board.turn == (entry.color == "white"):
				record = record_move(board, move)
				description = describe_move(record, verbosity)
				board.push(move)
		except ValueError:
			pass
	return f"{entry.fullmove}. {description}"


def _entry_notation(entry: MoveEntry) -> str:
	separator = "." if entry.color == "white" else "..."
	return f"{entry.fullmove}{separator} {entry.san}"


def render_move_document_html(
	document: MoveDocument, verbosity: Verbosity = Verbosity.INTERMEDIATE,
) -> str:
	"""Return headings plus one list item per half-move; NVDA sanitises and keeps these tags."""
	if not isinstance(document, MoveDocument):
		raise TypeError("A move document is required")
	blocks: list[str] = []
	board = chess.Board(document.initial_fen) if document.initial_fen is not None else None
	for index, section in enumerate(document.sections):
		tag = "h1" if index == 0 else "h2"
		items = "".join(
			f"<li>{escape(_entry_text(entry, verbosity_from_setting(verbosity), board))}</li>"
			for entry in section.entries
		)
		blocks.append(f"<{tag}>{escape(section.heading)}</{tag}><ul>{items}</ul>")
	return "".join(blocks)


def render_move_document_text(
	document: MoveDocument, verbosity: Verbosity = Verbosity.INTERMEDIATE,
) -> str:
	"""Plain-text fallback that reads well when speech is the only output."""
	if not isinstance(document, MoveDocument):
		raise TypeError("A move document is required")
	board = chess.Board(document.initial_fen) if document.initial_fen is not None else None
	blocks = []
	for section in document.sections:
		lines = [_entry_text(entry, verbosity_from_setting(verbosity), board) for entry in section.entries]
		blocks.append(f"{section.heading}\n" + "\n".join(lines))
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
