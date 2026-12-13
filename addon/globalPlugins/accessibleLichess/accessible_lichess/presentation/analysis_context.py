"""Read-only spoken summaries of the current chess investigation context."""

from __future__ import annotations

import chess

from ..application.interaction_mode import InteractionMode

_ORDINALS = {1: "First", 2: "Second", 3: "Third", 4: "Fourth", 5: "Fifth", 6: "Sixth", 7: "Seventh", 8: "Eighth"}


def format_analysis_context(
	*,
	activity: str,
	mode: InteractionMode | str,
	board: chess.Board,
	automatic_analysis: bool,
	candidate_rank: int | None = None,
	preview_ply: int | None = None,
	preview_length: int | None = None,
	candidate_origin_move: int | None = None,
	branch_ply: int | None = None,
	branch_origin_move: int | None = None,
	spectator_plies_behind: int | None = None,
	following_live: bool | None = None,
	live_move_number: int | None = None,
) -> str:
	"""Format context from already-resolved values; never queries or changes application state."""
	if not activity.strip():
		raise ValueError("Activity name must not be empty")
	if not isinstance(board, chess.Board):
		raise TypeError("board must be a python-chess Board")
	if not isinstance(automatic_analysis, bool):
		raise TypeError("automatic_analysis must be true or false")
	mode = InteractionMode(mode)
	position = f"Move {board.fullmove_number}. {'White' if board.turn else 'Black'} to move."
	if candidate_rank is not None:
		if candidate_rank < 1 or preview_ply is None or preview_length is None or candidate_origin_move is None:
			raise ValueError("Candidate context requires a rank, cursor, line length, and origin move")
		line_name = f"{_ORDINALS.get(candidate_rank, f'Line {candidate_rank}')} engine line"
		text = (
			f"{activity}. {mode.value.capitalize()} mode. {line_name}. Ply {preview_ply} of {preview_length}. "
			f"{position} Started from move {candidate_origin_move}."
		)
	elif branch_ply is not None:
		if branch_ply < 0 or branch_origin_move is None:
			raise ValueError("Branch context requires a nonnegative ply and an origin move")
		text = (
			f"{activity}. Analyze mode. Variation from move {branch_origin_move}. "
			f"{branch_ply} {'ply' if branch_ply == 1 else 'plies'} explored. {position}"
		)
	elif spectator_plies_behind is not None:
		if spectator_plies_behind < 0:
			raise ValueError("Spectator distance must be nonnegative")
		mode_text = f"{mode.value.capitalize()} mode. "
		if following_live:
			latest_move = live_move_number if live_move_number is not None else board.fullmove_number
			text = f"{activity}. {mode_text}Latest received position. Move {latest_move}. {'White' if board.turn else 'Black'} to move."
		elif spectator_plies_behind:
			text = (
				f"{activity}. {mode_text}Reviewing move {board.fullmove_number}. {spectator_plies_behind} "
				f"{'ply' if spectator_plies_behind == 1 else 'plies'} behind live. "
				f"{'White' if board.turn else 'Black'} to move."
			)
		else:
			text = f"{activity}. {mode_text}Spectator game position. {position}"
	else:
		text = f"{activity}. {mode.value.capitalize()} mode. Original game. {position}"
	if automatic_analysis:
		text += " Automatic analysis on."
	else:
		text += " Automatic analysis off."
	return text
