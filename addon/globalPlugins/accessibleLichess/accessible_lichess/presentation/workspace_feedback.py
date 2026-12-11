from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

from ..application.commands import BoardCommand, CommandResult, NavigationEffect
from ..application.sound_events import FeedbackOrigin, NavigationDirection
from ..chess_core.board import MoveRecord
from .move_speech import Verbosity, format_navigation_move
from .sound_feedback_service import SoundFeedbackService

_NAVIGATION_COMMANDS = frozenset({
	"previous_move",
	"next_move",
	"previous_board_move",
	"next_board_move",
	"analysis_parent",
	"analysis_undo",
	"analysis_redo",
	"analysis_branch",
	"analysis_prev_line",
	"analysis_next_line",
})

_BACKWARD_COMMANDS = frozenset({
	"previous_move",
	"previous_board_move",
	"analysis_parent",
	"analysis_undo",
	"analysis_prev_line",
})

_HYPOTHETICAL_MOVE_COMMANDS = frozenset({
	"move",
	"analysis_engine_move",
})


@dataclass(frozen=True)
class NavigationFeedbackRequest:
	"""Structured outcome for a single board, history, branch, or line step."""

	workspace_id: str
	origin: FeedbackOrigin
	direction: NavigationDirection | None = None
	move: MoveRecord | None = None
	fallback_speech: str | None = None
	supplementary_speech: str | None = None
	boundary: bool = False
	event_id: str | None = None
	always_speak: bool = False


@dataclass(frozen=True)
class NavigationFeedbackOutcome:
	"""Observed audio/speech result from presenting one navigation step."""

	played_sound: bool
	spoke_text: str | None = None


def present_navigation_feedback(
	request: NavigationFeedbackRequest,
	*,
	announce: Callable[[str], None],
	sound_feedback: SoundFeedbackService | None,
) -> NavigationFeedbackOutcome:
	"""Emit directional move/boundary audio, falling back to speech when audio is off or unavailable."""
	played = False
	event_id = request.event_id or f"navigation:{uuid4().hex}"
	if sound_feedback is not None:
		if request.boundary:
			played = sound_feedback.boundary(request.workspace_id, origin=request.origin, event_id=event_id)
		elif request.move is not None:
			played = bool(sound_feedback.moves(
				request.workspace_id,
				(request.move,),
				origin=request.origin,
				direction=request.direction,
				move_ids=(event_id,),
			))

	spoke: str | None = None
	if played and not request.always_speak:
		if request.supplementary_speech:
			spoke = request.supplementary_speech
			announce(spoke)
	else:
		parts = [part for part in (request.fallback_speech, request.supplementary_speech) if part]
		if parts:
			spoke = " ".join(parts)
			announce(spoke)
	return NavigationFeedbackOutcome(played_sound=played, spoke_text=spoke)


def present_history_step(
	move: MoveRecord,
	*,
	backward: bool,
	workspace_id: str,
	verbosity: Verbosity,
	announce: Callable[[str], None],
	sound_feedback: SoundFeedbackService | None,
) -> None:
	"""Always speak a crossed game move and independently request its directional cue."""
	present_navigation_feedback(
		NavigationFeedbackRequest(
			workspace_id=workspace_id,
			origin=FeedbackOrigin.HISTORY,
			direction=NavigationDirection.BACKWARD if backward else NavigationDirection.FORWARD,
			move=move,
			fallback_speech=format_navigation_move(move, backward=backward, verbosity=verbosity),
			always_speak=True,
		),
		announce=announce,
		sound_feedback=sound_feedback,
	)


def present_history_boundary(
	message: str,
	*,
	workspace_id: str,
	announce: Callable[[str], None],
	sound_feedback: SoundFeedbackService | None,
) -> None:
	present_navigation_feedback(
		NavigationFeedbackRequest(
			workspace_id=workspace_id,
			origin=FeedbackOrigin.HISTORY,
			boundary=True,
			fallback_speech=message,
		),
		announce=announce,
		sound_feedback=sound_feedback,
	)


def present_board_edge_feedback(
	*,
	workspace_id: str,
	square_name: str,
	announce: Callable[[str], None],
	sound_feedback: SoundFeedbackService | None,
) -> NavigationFeedbackOutcome:
	"""Present a board-edge arrow attempt using boundary audio with speech fallback."""
	return present_navigation_feedback(
		NavigationFeedbackRequest(
			workspace_id=workspace_id,
			origin=FeedbackOrigin.ALERT,
			boundary=True,
			fallback_speech=f"Board edge. {square_name}",
			event_id=f"board-edge:{uuid4().hex}",
		),
		announce=announce,
		sound_feedback=sound_feedback,
	)


def present_hypothetical_move_sound(
	command: BoardCommand,
	result: CommandResult,
	*,
	workspace_id: str,
	sound_feedback: SoundFeedbackService | None,
	event_id: str | None = None,
) -> bool:
	"""Emit a hypothetical move sound once for accepted Analyze-mode move commands."""
	if (
		sound_feedback is None
		or not result.accepted
		or result.move is None
		or command.name not in _HYPOTHETICAL_MOVE_COMMANDS
	):
		return False
	return bool(
		sound_feedback.moves(
			workspace_id,
			(result.move,),
			origin=FeedbackOrigin.HYPOTHETICAL,
			move_ids=(event_id or f"hypothetical-move:{uuid4().hex}",),
		)
	)


def present_navigation_result(
	command: BoardCommand,
	result: CommandResult,
	*,
	workspace_id: str,
	announce: Callable[[str], None],
	sound_feedback: SoundFeedbackService | None,
	verbosity: Verbosity = Verbosity.STANDARD,
) -> bool:
	"""Present one accepted or boundary-rejected navigation outcome with audio and speech fallback."""
	if command.name not in _NAVIGATION_COMMANDS:
		return False

	backward = command.name in _BACKWARD_COMMANDS
	direction = NavigationDirection.BACKWARD if backward else NavigationDirection.FORWARD
	if result.navigation_origin is not None:
		origin = result.navigation_origin
	elif command.name in {"analysis_prev_line", "analysis_next_line"}:
		origin = FeedbackOrigin.VARIATION
	elif command.name in {"previous_move", "next_move", "previous_board_move", "next_board_move"}:
		origin = FeedbackOrigin.HISTORY
	else:
		origin = FeedbackOrigin.HYPOTHETICAL

	if not result.accepted and result.navigation_effect is NavigationEffect.REJECTED:
		present_navigation_feedback(
			NavigationFeedbackRequest(
				workspace_id=workspace_id,
				origin=origin,
				direction=direction,
				boundary=True,
				fallback_speech=result.message,
				event_id=f"navigation-boundary:{uuid4().hex}",
			),
			announce=announce,
			sound_feedback=sound_feedback,
		)
		return True

	if result.accepted and result.move is None and origin is FeedbackOrigin.HISTORY:
		return True

	if not result.accepted or result.move is None:
		return False

	present_navigation_feedback(
		NavigationFeedbackRequest(
			workspace_id=workspace_id,
			origin=origin,
			direction=direction,
			move=result.move,
			fallback_speech=format_navigation_move(result.move, backward=backward, verbosity=verbosity),
			supplementary_speech=result.message,
			event_id=f"workspace-navigation:{uuid4().hex}",
			always_speak=True,
		),
		announce=announce,
		sound_feedback=sound_feedback,
	)
	return True
