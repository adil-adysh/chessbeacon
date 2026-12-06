from collections.abc import Callable, Iterable, Mapping, Sequence

from ..application.workspace import DisplayPosition
from ..chess_core.board import BoardState
from .announcements import square_accessible_name


class BoardViewDriver:
	"""Keep board focus, square names, summary text, and order as separate UI updates."""

	def __init__(
		self,
		read_focused_square: Callable[[], str | None],
		focus_square: Callable[[str], None],
		update_square_name: Callable[[str, str], None] | None = None,
		update_summary_text: Callable[[str], None] | None = None,
		reorder_controls: Callable[[Sequence[str]], None] | None = None,
	):
		self._read_focused_square = read_focused_square
		self._focus_square = focus_square
		self._update_square_name = update_square_name or (lambda _square, _name: None)
		self._update_summary_text = update_summary_text or (lambda _text: None)
		self._reorder_controls = reorder_controls or (lambda _squares: None)
		self._names: dict[str, str] = {}
		self._summary: str | None = None

	def focus_square(self, coordinate: str) -> None:
		if self._read_focused_square() != coordinate:
			self._focus_square(coordinate)

	def update_squares(self, names: Mapping[str, str]) -> None:
		for coordinate, name in names.items():
			if self._names.get(coordinate) != name:
				self._update_square_name(coordinate, name)
				self._names[coordinate] = name

	def update_summary(self, text: str) -> None:
		if self._summary != text:
			self._update_summary_text(text)
			self._summary = text

	def reorder_squares(self, coordinates: Sequence[str]) -> None:
		self._reorder_controls(coordinates)


def apply_display_projection(
	view: BoardViewDriver,
	display: DisplayPosition,
	*,
	board: BoardState | None = None,
	squares: Iterable[str] | None = None,
	move_origin: str | None = None,
	focus_board: bool = False,
) -> BoardState:
	"""Project a DisplayPosition onto a BoardViewDriver without unsolicited focus."""
	resolved_board = board if board is not None else BoardState(display.position.fen)
	target_squares = (
		tuple(squares)
		if squares is not None
		else resolved_board.ordered_squares(display.white_at_bottom)
	)
	names = {
		square: square_accessible_name(
			resolved_board,
			square,
			is_move_origin=(square == move_origin),
		)
		for square in target_squares
	}
	view.update_squares(names)
	if focus_board:
		view.focus_square(display.focused_square)
	return resolved_board
