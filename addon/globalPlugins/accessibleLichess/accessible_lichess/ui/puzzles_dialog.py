from __future__ import annotations

import threading
from collections.abc import Callable

import chess
import wx

from ..puzzles.api import PuzzleApi
from ..puzzles.models import Puzzle, PuzzleSource, PuzzleTrainingMode
from ..puzzles.session import PuzzleSession, PuzzleState
from .accessibility import name_field
from .board_grid import BoardGrid

_THEME_OPTIONS = (
	"Mix (mix)", "Fork (fork)", "Pin (pin)", "Skewer (skewer)", "Attraction (attraction)",
	"Deflection (deflection)", "Discovered attack (discoveredAttack)", "Double check (doubleCheck)",
	"Interference (interference)", "Intermezzo (intermezzo)", "Sacrifice (sacrifice)",
	"Trapped piece (trappedPiece)", "Hanging piece (hangingPiece)", "Quiet move (quietMove)",
	"Mate in 1 (mateIn1)", "Mate in 2 (mateIn2)", "Mate in 3 (mateIn3)", "Mate in 4 (mateIn4)",
	"Mate in 5 (mateIn5)", "Opening (opening)", "Middlegame (middlegame)", "Endgame (endgame)",
	"Pawn endgame (pawnEndgame)", "Rook endgame (rookEndgame)", "Bishop endgame (bishopEndgame)",
	"Knight endgame (knightEndgame)", "Queen endgame (queenEndgame)", "Defensive move (defensiveMove)",
	"Winning advantage (advantage)", "Equality (equality)", "Crushing (crushing)",
)
_DIFFICULTIES = ("Easiest", "Easier", "Normal", "Harder", "Hardest")


class PuzzlesDialog(wx.Dialog):
	"""Small keyboard-first puzzle workspace backed by local chess validation."""

	def __init__(
		self,
		parent: wx.Window,
		api: PuzzleApi,
		announce: Callable[[str], None],
		*,
		account_context: Callable[[], tuple[str | None, int]] | None = None,
	):
		super().__init__(parent, title="ChessBeacon — Puzzles", size=(650, 720))
		self._api = api
		self._announce = announce
		self._account_context = account_context or (lambda: (None, 0))
		self._session_account_context: tuple[str | None, int] | None = None
		self._session: PuzzleSession | None = None
		self._selection: int | None = None
		self._generation = 0
		self._submission_sent = False
		self._hint_step = 0
		self._closed = False
		self._loading = False
		panel = wx.Panel(self)
		layout = wx.BoxSizer(wx.VERTICAL)
		self._status = wx.StaticText(panel, label="Choose a puzzle source. Daily puzzles are public.")
		layout.Add(self._status, 0, wx.ALL | wx.EXPAND, 8)
		actions = wx.BoxSizer(wx.HORIZONTAL)
		self._daily_button: wx.Button | None = None
		for label, action in (("Daily puzzle", self._daily), ("Next training puzzle", self._next)):
			button = wx.Button(panel, label=label)
			button.Bind(wx.EVT_BUTTON, lambda _event, callback=action: callback())
			actions.Add(button, 0, wx.RIGHT, 8)
			if label == "Daily puzzle":
				self._daily_button = button
		self._id = wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER)
		self._id.SetHint("Lichess puzzle ID or training URL")
		self._id.Bind(wx.EVT_TEXT_ENTER, lambda _event: self._open_id())
		name_field(self._id, "Lichess puzzle ID or training URL")
		actions.Add(self._id, 1, wx.RIGHT, 6)
		open_button = wx.Button(panel, label="Open ID")
		open_button.Bind(wx.EVT_BUTTON, lambda _event: self._open_id())
		actions.Add(open_button)
		layout.Add(actions, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
		training = wx.BoxSizer(wx.HORIZONTAL)
		training.Add(wx.StaticText(panel, label="Theme"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		self._theme = wx.ComboBox(panel, choices=_THEME_OPTIONS, style=wx.CB_DROPDOWN | wx.TE_PROCESS_ENTER)
		self._theme.SetValue(_THEME_OPTIONS[0])
		self._theme.SetName("Lichess puzzle theme or angle")
		training.Add(self._theme, 1, wx.RIGHT, 10)
		training.Add(wx.StaticText(panel, label="Difficulty"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
		self._difficulty = wx.Choice(panel, choices=_DIFFICULTIES)
		self._difficulty.SetSelection(2)
		self._difficulty.SetName("Lichess relative puzzle difficulty")
		training.Add(self._difficulty, 0)
		layout.Add(training, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
		self._board_panel = wx.Panel(panel)
		self._board = BoardGrid(
			self._board_panel,
			(chess.square_name(chess.square(file_index, rank)) for rank in reversed(range(8)) for file_index in range(8)),
			name_for_square=self._square_name,
			on_square=self._on_square,
			min_size=(62, 42),
		)
		self._board_panel.SetSizer(wx.BoxSizer(wx.VERTICAL))
		self._board_panel.GetSizer().Add(self._board.panel, 1, wx.EXPAND)
		self._board_panel.Hide()
		layout.Add(self._board_panel, 1, wx.LEFT | wx.RIGHT | wx.EXPAND, 8)
		move_row = wx.BoxSizer(wx.HORIZONTAL)
		self._move = wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER)
		self._move.SetHint("Move in UCI, for example e2e4")
		self._move.SetName("Puzzle move in UCI notation")
		self._move.Bind(wx.EVT_TEXT_ENTER, lambda _event: self._submit_typed_move())
		move_row.Add(self._move, 1, wx.RIGHT, 8)
		move_button = wx.Button(panel, label="Enter move")
		self._move_button = move_button
		move_button.Bind(wx.EVT_BUTTON, lambda _event: self._submit_typed_move())
		move_row.Add(move_button)
		layout.Add(move_row, 0, wx.ALL | wx.EXPAND, 8)
		self._move.Hide()
		move_button.Hide()
		controls = wx.BoxSizer(wx.HORIZONTAL)
		self._solve_actions: list[wx.Window] = []
		for label, action in (("Hint", self._hint), ("Show solution", self._reveal), ("Next", self._next)):
			button = wx.Button(panel, label=label)
			button.Bind(wx.EVT_BUTTON, lambda _event, callback=action: callback())
			controls.Add(button, 0, wx.RIGHT, 8)
			self._solve_actions.append(button)
			button.Hide()
		authorize = wx.Button(panel, label="Authorize puzzle permissions")
		authorize.SetName("Authorize the optional Lichess puzzle permissions")
		authorize.Bind(wx.EVT_BUTTON, lambda _event: self._authorize())
		controls.Add(authorize, 0, wx.RIGHT, 8)
		back = wx.Button(panel, wx.ID_CANCEL, label="Main menu")
		back.SetName("Return to the main menu or puzzle selection")
		self._back_button = back
		back.Bind(wx.EVT_BUTTON, lambda _event: self._exit_or_return())
		controls.Add(back)
		layout.Add(controls, 0, wx.ALL | wx.ALIGN_RIGHT, 8)
		panel.SetSizer(layout)
		self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
		self.Bind(wx.EVT_CLOSE, self._on_close)
		self.CentreOnParent()

	def start(self) -> None:
		self.ShowModal()
		self.Destroy()

	def _daily(self) -> None:
		self._load(self._api.daily, PuzzleSource.DAILY)

	def _next(self) -> None:
		theme = self._theme.GetValue().strip()
		if "(" in theme and theme.endswith(")"):
			theme = theme.rsplit("(", 1)[1][:-1].strip()
		difficulty = _DIFFICULTIES[self._difficulty.GetSelection()].casefold()
		self._load(lambda: self._api.next(angle=theme, difficulty=difficulty), PuzzleSource.TRAINING)

	def _open_id(self) -> None:
		puzzle_id = self._id.GetValue().strip()
		if not puzzle_id:
			self._say("Enter a Lichess puzzle ID.")
			return
		self._load(lambda: self._api.by_id(puzzle_id), PuzzleSource.ID)

	def _load(self, load: Callable[[], Puzzle], source: PuzzleSource) -> None:
		if self._loading:
			self._say("A puzzle is already loading.")
			return
		self._generation += 1
		generation = self._generation
		self._loading = True
		account_context = self._account_context()
		self._status.SetLabel("Loading puzzle…")
		self._announce("Loading puzzle.")

		def worker() -> None:
			try:
				puzzle = load()
				error = None
			except (OSError, TimeoutError, PermissionError, ValueError, RuntimeError) as caught:
				puzzle, error = None, caught
			wx.CallAfter(self._loaded, generation, account_context, source, puzzle, error)

		threading.Thread(target=worker, name="ChessBeaconPuzzleLoad", daemon=True).start()

	def _loaded(
		self,
		generation: int,
		account_context: tuple[str | None, int],
		source: PuzzleSource,
		puzzle: Puzzle | None,
		error: Exception | None,
	) -> None:
		if self._closed or generation != self._generation:
			return
		if account_context != self._account_context():
			self._loading = False
			if self._session is not None:
				self._session.close()
			self._session = None
			self._session_account_context = None
			self._return_to_picker()
			self._status.SetLabel("Lichess account changed. Load a puzzle again.")
			self._say("Lichess account changed. Load a puzzle again.")
			return
		if error is not None or puzzle is None:
			self._loading = False
			self._status.SetLabel("Puzzle could not be loaded. Choose another source or try again.")
			if isinstance(error, PermissionError):
				self._say(str(error))
			elif getattr(error, "status_code", None) == 403:
				self._say("Lichess denied puzzle access. Authorize puzzle permissions, then try again.")
			else:
				self._say("Unable to load that puzzle. Try again.")
			return
		if self._session is not None:
			self._session.close()
		self._session = PuzzleSession(puzzle, PuzzleTrainingMode.INDEPENDENT)
		self._session_account_context = account_context
		self._loading = False
		self._submission_sent = False
		self._hint_step = 0
		self._selection = None
		self._board_panel.Show()
		self._back_button.SetLabel("Puzzle selection")
		self._back_button.SetName("Return to puzzle selection")
		self._move.Show()
		self._move_button.Show()
		for action in self._solve_actions:
			action.Show()
		self.Layout()
		self._render_board()
		color = "White" if self._session.solving_color else "Black"
		self._status.SetLabel(f"Puzzle {puzzle.id}. {color} to move.")
		previous = f"{('Black' if self._session.solving_color else 'White')} played {self._uci_words(puzzle.last_move)}. " if puzzle.last_move else ""
		self._say(f"{color} to move. {previous}Find the best move.")
		first = next((sq for sq in range(64) if self._session.board.piece_at(sq)), chess.E4)
		self._board.buttons[chess.square_name(first)].SetFocus()

	def _on_square(self, name: str) -> None:
		if self._loading or self._session is None or self._session.state is not PuzzleState.SOLVING:
			return
		square = chess.parse_square(name)
		if self._selection is None:
			piece = self._session.board.piece_at(square)
			if piece is None or piece.color != self._session.board.turn:
				self._say("Choose a piece belonging to the side to move.")
				return
			self._selection = square
			self._say(f"Selected {name}.")
			return
		move = chess.Move(self._selection, square)
		self._selection = None
		if move.promotion is None and self._session.board.piece_at(move.from_square).piece_type == chess.PAWN and chess.square_rank(square) in (0, 7):
			move.promotion = chess.QUEEN
		self._play(move.uci())

	def _submit_typed_move(self) -> None:
		move = self._move.GetValue().strip()
		self._move.SetValue("")
		if move:
			self._play(move)

	def _play(self, uci: str) -> None:
		if self._loading or self._session is None:
			self._say("Load a puzzle first.")
			return
		try:
			replies = self._session.play(uci)
		except ValueError:
			self._say("Illegal move. The position has not changed.")
			return
		if self._session.last_move_correct is False:
			self._submit_result(won=False)
			self._say("Incorrect. Try again.")
			return
		self._render_board()
		if self._session.state is PuzzleState.SOLVED:
			self._status.SetLabel("Puzzle solved.")
			self._say("Correct. Puzzle solved.")
			self._submit_result(won=True)
		elif replies:
			self._say("Correct. Opponent plays " + ", ".join(self._uci_words(move) for move in replies) + ". Your move.")
		else:
			self._say("Correct. Your move.")

	def _submit_result(self, *, won: bool) -> None:
		session = self._session
		if (
			session is None
			or self._submission_sent
			or session.puzzle.mode is not PuzzleSource.TRAINING
			or session.puzzle.angle is None
			or session.mode is not PuzzleTrainingMode.INDEPENDENT
			or session.attempt.assisted
		):
			return
		if self._session_account_context != self._account_context():
			session.submission_state = "accountChanged"
			self._say("Account changed. This puzzle result was not submitted.")
			return
		self._submission_sent = True
		session.submission_state = "pending"
		puzzle_id = session.puzzle.id
		angle = session.puzzle.angle
		session_generation = self._generation
		account_context = self._session_account_context
		self._status.SetLabel("Puzzle outcome sent. Waiting for Lichess confirmation…")

		def worker() -> None:
			try:
				response = self._api.submit(angle=angle, puzzle_id=puzzle_id, won=won, rated=True)
				error = None
			except (OSError, TimeoutError, PermissionError, ValueError, RuntimeError) as caught:
				response, error = None, caught
			wx.CallAfter(self._submission_complete, session_generation, account_context, puzzle_id, response, error)

		threading.Thread(target=worker, name="ChessBeaconPuzzleResult", daemon=True).start()

	def _submission_complete(
		self,
		generation: int,
		account_context: tuple[str | None, int] | None,
		puzzle_id: str,
		response: dict | None,
		error: Exception | None,
	) -> None:
		if self._closed or generation != self._generation or self._session is None or self._session.puzzle.id != puzzle_id:
			return
		if account_context != self._account_context() or account_context != self._session_account_context:
			return
		if error is not None or response is None:
			self._session.submission_state = "outcomeUnknown"
			if self._session.attempt.completed:
				self._status.SetLabel("Puzzle solved locally. Lichess could not confirm the rating update.")
				self._say("Puzzle solved locally. The rating update could not be confirmed.")
			else:
				self._status.SetLabel("Lichess could not confirm the recorded puzzle attempt.")
				self._say("Lichess could not confirm the recorded puzzle attempt.")
			return
		self._session.submission_state = "confirmed"
		rounds = response.get("rounds")
		if isinstance(rounds, list):
			confirmed = next((row for row in rounds if isinstance(row, dict) and row.get("id") == puzzle_id), None)
			if confirmed is not None and isinstance(confirmed.get("ratingDiff"), int):
				diff = confirmed["ratingDiff"]
				self._say(f"Lichess confirmed the puzzle result. Rating {('up ' + str(diff)) if diff >= 0 else ('down ' + str(-diff))}.")
			else:
				self._say("Lichess confirmed the puzzle result.")
		else:
			self._say("Lichess confirmed the puzzle result.")

	def _hint(self) -> None:
		if self._loading or self._session is None or self._session.state is not PuzzleState.SOLVING:
			return
		if not self._session.attempt.assisted:
			confirmation = wx.MessageDialog(
				self,
				"Using a hint ends independent solving. This puzzle will continue as practice and will not be submitted as an independent solve. Continue?",
				"Use a puzzle hint?",
				wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
			)
			try:
				if confirmation.ShowModal() != wx.ID_YES:
					return
			finally:
				confirmation.Destroy()
		self._session.mark_assisted()
		move = chess.Move.from_uci(self._session.puzzle.solution[self._session.solution_progress])
		self._hint_step += 1
		if self._hint_step == 1 and self._session.puzzle.themes:
			message = "Practice hint. Theme: " + ", ".join(self._session.puzzle.themes) + "."
		elif self._hint_step <= 2:
			piece = self._session.board.piece_at(move.from_square)
			message = f"Practice hint. Move the {chess.COLOR_NAMES[self._session.board.turn]} {chess.piece_name(piece.piece_type)}."
		elif self._hint_step == 3:
			message = "Practice hint. The move starts from " + chess.square_name(move.from_square) + "."
		elif self._hint_step == 4:
			message = "Practice hint. The move goes to " + chess.square_name(move.to_square) + "."
		elif self._hint_step == 5:
			message = "Practice hint. The next move is " + self._uci_words(move.uci()) + "."
		else:
			message = "Practice solution: " + ", ".join(self._session.puzzle.solution) + "."
		self._say(message)

	def _reveal(self) -> None:
		if self._loading or self._session is None:
			return
		if self._session.state is PuzzleState.SOLVING and not self._session.attempt.assisted:
			confirmation = wx.MessageDialog(
				self,
				"Revealing the solution ends independent solving and changes this puzzle to practice. Continue?",
				"Reveal the puzzle solution?",
				wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
			)
			try:
				if confirmation.ShowModal() != wx.ID_YES:
					return
			finally:
				confirmation.Destroy()
		moves = self._session.reveal_solution()
		self._status.SetLabel("Solution revealed. This attempt is practice.")
		self._say("Solution: " + ", ".join(self._uci_words(move) for move in moves))

	def _render_board(self) -> None:
		if self._session is None:
			return
		for square in range(64):
			name = chess.square_name(square)
			piece = self._session.board.piece_at(square)
			self._board.buttons[name].SetLabel(piece.symbol() if piece else name.upper())
			self._board.buttons[name].SetName(self._square_name(name, piece))
		self._board.panel.Layout()

	@staticmethod
	def _square_name(name: str, piece: chess.Piece | None = None) -> str:
		if piece is None:
			return f"{name}, empty"
		color = "White" if piece.color else "Black"
		return f"{color} {chess.piece_name(piece.piece_type)}, {name}"

	@staticmethod
	def _uci_words(uci: str) -> str:
		move = chess.Move.from_uci(uci)
		return f"{chess.square_name(move.from_square)} to {chess.square_name(move.to_square)}"

	def _say(self, text: str) -> None:
		self._announce(text)

	def _on_key(self, event: wx.KeyEvent) -> None:
		key = event.GetKeyCode()
		if key == wx.WXK_F1:
			self._say("Puzzles help. Arrow keys explore squares. Space or Enter selects squares. Type a UCI move to enter it. Choose a Lichess theme and relative difficulty for the next personalized puzzle. Lichess compares difficulty with your puzzle rating, or rating 1500 when signed out. Hints and solution reveal switch to practice.")
		elif key == wx.WXK_ESCAPE:
			self._exit_or_return()
		elif key in (wx.WXK_LEFT, wx.WXK_RIGHT, wx.WXK_UP, wx.WXK_DOWN):
			focused = self.FindFocus()
			current = next((sq for sq, button in self._board.buttons.items() if button is focused), None)
			if current is None:
				event.Skip()
				return
			square = chess.parse_square(current)
			file_index, rank_index = chess.square_file(square), chess.square_rank(square)
			file_index += -1 if key == wx.WXK_LEFT else 1 if key == wx.WXK_RIGHT else 0
			rank_index += 1 if key == wx.WXK_UP else -1 if key == wx.WXK_DOWN else 0
			if 0 <= file_index < 8 and 0 <= rank_index < 8:
				self._board.buttons[chess.square_name(chess.square(file_index, rank_index))].SetFocus()
		else:
			event.Skip()

	def _on_close(self, event: wx.CloseEvent) -> None:
		self._closed = True
		self._generation += 1
		if self._session is not None:
			self._session.close()
		if event.CanVeto():
			event.Veto()
			self.EndModal(wx.ID_CANCEL)
		else:
			event.Skip()

	def Destroy(self) -> bool:
		self._closed = True
		self._generation += 1
		if self._session is not None:
			self._session.close()
		return super().Destroy()

	def _authorize(self) -> None:
		# The composition root owns OAuth and replaces the account-bound API after consent.
		callback = getattr(self, "_authorize_callback", None)
		if callback is None:
			self._say("Puzzle permissions are managed through the Lichess account connection.")
		else:
			callback()

	def set_authorize_callback(self, callback: Callable[[], None]) -> None:
		self._authorize_callback = callback

	def set_api(self, api: PuzzleApi, missing_scopes: tuple[str, ...] = ()) -> None:
		self._api = api
		if self._session is not None and self._session_account_context != self._account_context():
			self._session.close()
			self._session = None
			self._session_account_context = None
			self._selection = None
			self._return_to_picker()
		if missing_scopes:
			self._say("Lichess did not grant " + ", ".join(missing_scopes) + ". Some puzzle actions will remain unavailable.")
		else:
			self._say("Lichess puzzle permissions are ready. Try the next training puzzle.")

	def _return_to_picker(self, *, confirm_abandon: bool = False) -> bool:
		if (
			confirm_abandon
			and self._session is not None
			and self._session.state is PuzzleState.SOLVING
			and not self._session.attempt.assisted
		):
			confirmation = wx.MessageDialog(
				self,
				"Leaving this puzzle ends the current independent attempt. Return to puzzle selection?",
				"Leave puzzle?",
				wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION,
			)
			try:
				if confirmation.ShowModal() != wx.ID_YES:
					return False
			finally:
				confirmation.Destroy()
		if self._session is not None:
			self._session.close()
			self._session = None
		self._session_account_context = None
		self._selection = None
		self._board_panel.Hide()
		self._move.Hide()
		self._move_button.Hide()
		for action in self._solve_actions:
			action.Hide()
		self._status.SetLabel("Choose a puzzle source. Daily puzzles are public.")
		self._back_button.SetLabel("Main menu")
		self._back_button.SetName("Return to the ChessBeacon main menu")
		self.Layout()
		if self._daily_button is not None and self._daily_button.IsShown():
			self._daily_button.SetFocus()
		return True

	def _exit_or_return(self) -> None:
		if self._session is not None and self._board_panel.IsShown():
			if self._return_to_picker(confirm_abandon=True):
				self._say("Returned to puzzle selection.")
			return
		self.EndModal(wx.ID_CANCEL)
