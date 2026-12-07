"""Shared command-result presentation for both board dialogs."""

from __future__ import annotations

from collections.abc import Callable

from ..application.commands import CommandResult
from ..application.line_document import MoveDocument
from ..presentation.command_feedback import format_command_result

__all__ = ["present_command_result"]


def present_command_result(
	result: CommandResult,
	announce: Callable[[str], None],
	present_document: Callable[[MoveDocument], None],
) -> None:
	"""Open a document when the command produced one, otherwise speak its wording."""
	if result.document is not None:
		present_document(result.document)
		return
	message = format_command_result(result)
	if message:
		announce(message)
