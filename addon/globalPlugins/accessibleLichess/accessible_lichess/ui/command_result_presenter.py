"""Shared command-result presentation for both board dialogs."""

from __future__ import annotations

import inspect
from collections.abc import Callable

from ..application.commands import CommandResult
from ..application.line_document import MoveDocument
from ..application.text_document import ReadOnlyTextDocument
from ..presentation.command_feedback import format_command_result
from ..presentation.move_speech import Verbosity
from ..presentation.speech import FeedbackKind

__all__ = ["announce_user_query", "present_command_result"]


def announce_user_query(announce: Callable[..., None], message: str) -> None:
	"""Speak explicit command responses immediately when the announce sink supports kind."""
	try:
		params = inspect.signature(announce).parameters
	except (TypeError, ValueError):
		params = {}
	if "kind" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
		announce(message, kind=FeedbackKind.USER_QUERY)
	else:
		announce(message)


def present_command_result(
	result: CommandResult,
	announce: Callable[..., None],
	present_document: Callable[[MoveDocument], None],
	present_report: Callable[[ReadOnlyTextDocument], None] | None = None,
	*,
	verbosity: Verbosity = Verbosity.STANDARD,
) -> None:
	"""Open a document or report when produced, otherwise speak the command wording."""
	if result.document is not None:
		present_document(result.document)
		return
	if result.report is not None:
		if present_report is not None:
			present_report(result.report)
		else:
			announce_user_query(announce, result.report.contents)
		return
	message = format_command_result(result, verbosity)
	if message:
		announce_user_query(announce, message)
