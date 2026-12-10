from __future__ import annotations

from collections.abc import Callable
from uuid import uuid4

from ..application.commands import BoardCommand, CommandResult
from ..application.sound_events import FeedbackOrigin
from .move_speech import format_navigation_move
from .sound_feedback_service import SoundFeedbackService

_NAVIGATION_COMMANDS = frozenset({
	"analysis_parent",
	"analysis_undo",
	"analysis_redo",
	"analysis_branch",
	"analysis_prev_line",
	"analysis_next_line",
})


def present_navigation_result(
	command: BoardCommand,
	result: CommandResult,
	*,
	workspace_id: str,
	announce: Callable[[str], None],
	sound_feedback: SoundFeedbackService | None,
) -> bool:
	"""Present one accepted branch/engine-line navigation outcome and its configured move cue."""
	if not result.accepted or result.move is None or command.name not in _NAVIGATION_COMMANDS:
		return False

	backward = command.name in {"analysis_parent", "analysis_undo", "analysis_prev_line"}
	text = format_navigation_move(result.move, backward=backward)
	if result.message:
		text += f" {result.message}"
	announce(text)
	if sound_feedback is not None:
		origin = (
			FeedbackOrigin.VARIATION
			if command.name in {"analysis_prev_line", "analysis_next_line"}
			else FeedbackOrigin.HYPOTHETICAL
		)
		sound_feedback.moves(
			workspace_id,
			(result.move,),
			origin=origin,
			move_ids=(f"workspace-navigation:{uuid4().hex}",),
		)
	return True
