from dataclasses import dataclass

from ..application.commands import BoardCommand, CommandCategory, CommandKind
from ..chess_core.board import parse_square


@dataclass(frozen=True)
class KeyGesture:
	key: str
	shift: bool = False
	control: bool = False
	alt: bool = False


@dataclass(frozen=True)
class BoardKeyAction:
	name: str
	argument: str | None = None

	def rank_or_file_target(self, square: str) -> str:
		"""Resolve the numbered board shortcut against the current square."""
		parse_square(square)
		if self.argument not in tuple("12345678"):
			raise ValueError("Board rank or file shortcuts require a number from 1 to 8")
		if self.name == "navigate_rank":
			return square[0] + self.argument
		if self.name == "navigate_file":
			return "abcdefgh"[int(self.argument) - 1] + square[1]
		raise ValueError("Expected a board rank or file shortcut")

	@property
	def workspace_command(self) -> BoardCommand | None:
		"""Combine shared move navigation and analysis gestures with typed workspace dispatch."""
		command = BoardCommand(self.name, self.argument)
		if command.category in {
			CommandCategory.NAVIGATION,
			CommandCategory.ANALYSIS,
			CommandCategory.INSPECTION,
		}:
			return command
		if command.kind in {
			CommandKind.ANNOUNCE_CLOCK,
			CommandKind.ANNOUNCE_LIVE_CLOCK,
			CommandKind.ANNOUNCE_HISTORICAL_CLOCK,
			CommandKind.ANNOUNCE_CLOCK_STATUS,
		}:
			return command
		return None


def map_board_gesture(
	gesture: KeyGesture,
	*,
	board_focused: bool,
	command_focused: bool,
	spectator_mode: bool = False,
	engine_controls_focused: bool = False,
	line_preview_open: bool = False,
	analysis_branch_active: bool = False,
	selected_piece_active: bool = False,
) -> BoardKeyAction | None:
	if command_focused:
		return None
	key = gesture.key.upper()
	if gesture.shift and key in "!@#$%^&*":
		key = "12345678"["!@#$%^&*".index(key)]
	if (
		key == "Z"
		and not (gesture.shift or gesture.control or gesture.alt)
		and (board_focused or engine_controls_focused)
	):
		return BoardKeyAction("toggle_engine_analysis")
	if spectator_mode and engine_controls_focused and key == "HOME" and not (
		gesture.shift or gesture.control or gesture.alt
	):
		return BoardKeyAction("return_live")
	if not board_focused:
		if engine_controls_focused and not (gesture.shift or gesture.control or gesture.alt):
			if key == "L":
				return BoardKeyAction("toggle_engine_analysis")
			if key == "T":
				return BoardKeyAction("announce_clock")
		return None
	if spectator_mode and not gesture.shift and not gesture.control and not gesture.alt:
		if key == "HOME":
			return BoardKeyAction("return_live")
		if key == "END":
			return BoardKeyAction("latest_position")
	if gesture.control:
		if gesture.shift or gesture.alt:
			return None
		if key in ("PAGEUP", "PAGEDOWN"):
			return BoardKeyAction("analysis_prev_line" if key == "PAGEUP" else "analysis_next_line")
		if spectator_mode and key == "O":
			return None
		return {"O": BoardKeyAction("open_pgn"), "F": BoardKeyAction("announce_fen")}.get(key)
	if gesture.alt:
		if not gesture.shift and key in "12345678":
			return BoardKeyAction("analysis_select_line", key)
		if gesture.shift and key in ("A", "D"):
			return BoardKeyAction("analysis_prev_line" if key == "A" else "analysis_next_line")
		if key == "X":
			return BoardKeyAction("reverse_ray" if gesture.shift else "rank_file_ray")
		return None
	if key in ("SPACE", "ENTER") and not gesture.shift:
		return BoardKeyAction("activate")
	if key == "ESCAPE" and not gesture.shift:
		if selected_piece_active:
			return BoardKeyAction("cancel_selection")
		if line_preview_open:
			return BoardKeyAction("analysis_return_line")
		if analysis_branch_active:
			return BoardKeyAction("analysis_back")
		return BoardKeyAction("escape")
	if key in ("UP", "DOWN", "LEFT", "RIGHT") and not gesture.shift:
		return BoardKeyAction("move_focus", key.lower())
	if key == "F" and not gesture.shift:
		return BoardKeyAction("flip")
	if key == "O" and not gesture.shift:
		return BoardKeyAction("announce_square")
	if key == "O" and gesture.shift:
		return BoardKeyAction("inspect_square")
	if key in ("I", "C", "L", "T", "V", "G"):
		if gesture.shift and key == "G":
			return BoardKeyAction("analysis_play_best")
		if gesture.shift:
			return None
		return BoardKeyAction({
			"I": "command_input",
			"C": "announce_capture",
			"L": "announce_last_move",
			"T": "announce_clock",
			"V": "analysis_eval",
			"G": "analysis_best",
		}[key])
	if key == "M":
		return BoardKeyAction("announce_legal_captures" if gesture.shift else "announce_legal_moves")
	if key == "A" and gesture.shift:
		return BoardKeyAction("previous_move")
	if key == "D" and gesture.shift:
		return BoardKeyAction("next_move")
	if key in ("PAGEUP", "PAGEDOWN") and not gesture.shift:
		return BoardKeyAction("previous_board_move" if key == "PAGEUP" else "next_board_move")
	if len(key) == 1 and key in "12345678":
		return BoardKeyAction("navigate_file" if gesture.shift else "navigate_rank", key)
	if key == "X":
		return BoardKeyAction("reverse_diagonal_ray" if gesture.shift else "diagonal_ray")
	if len(key) == 1 and key in "KQRBNP":
		return BoardKeyAction("cycle_piece_reverse" if gesture.shift else "cycle_piece", key.lower())
	return None
