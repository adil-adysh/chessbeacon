"""Minimal read-only text document model shared across help and inspection views."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ReadOnlyTextDocument:
	"""Plain-text document displayed in the shared native read-only viewer."""

	title: str
	contents: str
	copy_text: str | None = None
