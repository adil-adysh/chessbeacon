from __future__ import annotations

import math
import os
import stat
import tempfile
from dataclasses import dataclass, replace
from io import StringIO
from pathlib import Path

import chess
import chess.pgn

from ..chess_core.pgn import InvalidPGNError, PGNReview
from ..engine.models import EngineDifficulty
from ..sessions.models import ClockSnapshot, PlayerKind, SessionStatus
from ..sessions.offline import OfflineGameSession
from .game_settings import GameSettings, OpponentKind, PlayerColor


class UnsupportedResumeError(ValueError):
	"""Raised when a saved game is not a resumable ChessBeacon offline game."""


@dataclass(frozen=True)
class LoadedGame:
	review: PGNReview | None
	headers: dict[str, str]
	result: str
	resumable: bool
	resume_error: str | None = None
	error: str | None = None
	clock_snapshot: ClockSnapshot | None = None
	clock_history: tuple[ClockSnapshot | None, ...] = ()


def serialize_session(session: OfflineGameSession, *, site: str = "ChessBeacon") -> str:
	return serialize_session_state(session.persistence_state(), site=site)


def serialize_session_state(
	state: tuple,
	*,
	site: str = "ChessBeacon",
) -> str:
	"""Serialize one immutable persistence snapshot taken on the UI thread."""
	snapshot, settings, clock_history = state
	game = chess.pgn.Game()
	initial_board = chess.Board(snapshot.initial_fen)
	if initial_board.fen() != chess.STARTING_FEN:
		game.setup(initial_board)
	game.headers["Event"] = "ChessBeacon Offline Game"
	game.headers["Site"] = site
	game.headers["White"] = snapshot.white.name
	game.headers["Black"] = snapshot.black.name
	game.headers["Result"] = snapshot.result.result if snapshot.result is not None else "*"
	game.headers["Termination"] = snapshot.result.termination if snapshot.result is not None else "unterminated"
	game.headers["ChessBeaconSessionType"] = "offline"
	game.headers["ChessBeaconOpponent"] = settings.opponent.value
	human_color = "white" if snapshot.white.kind is PlayerKind.HUMAN else "black"
	game.headers["ChessBeaconPlayerColor"] = human_color
	game.headers["ChessBeaconAnalysisOnly"] = str(settings.analysis_only).lower()
	game.headers["ChessBeaconEngineDifficulty"] = settings.engine_difficulty.value
	if settings.initial_seconds is not None:
		game.headers["TimeControl"] = f"{settings.initial_seconds:g}+{settings.increment_seconds:g}"
		game.headers["ChessBeaconInitialSeconds"] = f"{settings.initial_seconds:g}"
		game.headers["ChessBeaconIncrementSeconds"] = f"{settings.increment_seconds:g}"
	if snapshot.clock is not None:
		game.headers["ChessBeaconWhiteSeconds"] = f"{snapshot.clock.white_seconds:.6f}"
		game.headers["ChessBeaconBlackSeconds"] = f"{snapshot.clock.black_seconds:.6f}"
		game.headers["ChessBeaconClockActiveSide"] = snapshot.clock.active_side or ""

	board = initial_board.copy(stack=False)
	node = game
	for index, move in enumerate(snapshot.to_board_state().board.move_stack):
		node = node.add_variation(move)
		if index < len(clock_history) and clock_history[index] is not None:
			clock = clock_history[index]
			mover = "white" if board.turn else "black"
			seconds = clock.white_seconds if mover == "white" else clock.black_seconds
			node.comment = f"[%clk {_format_pgn_clock(seconds)}]"
		board.push(move)
	return game.accept(chess.pgn.StringExporter(headers=True, variations=False, comments=True))


def parse_pgn_collection(text: str) -> tuple[LoadedGame, ...]:
	if not isinstance(text, str):
		raise TypeError("PGN content must be text")
	stream = StringIO(text)
	loaded: list[LoadedGame] = []
	while True:
		try:
			game = chess.pgn.read_game(stream)
		except (ValueError, UnicodeError) as error:
			loaded.append(LoadedGame(None, {}, "*", False, error=str(error), resume_error="PGN could not be parsed"))
			break
		if game is None:
			break
		headers = dict(game.headers)
		result = headers.get("Result", "*")
		if game.errors:
			loaded.append(LoadedGame(
				None,
				headers,
				result,
				False,
				resume_error="PGN contains invalid moves or notation",
				error="; ".join(str(error) for error in game.errors),
			))
			continue
		try:
			game_text = game.accept(chess.pgn.StringExporter(headers=True, variations=False, comments=True))
			review = PGNReview.from_text(game_text)
			clock_snapshot = _clock_snapshot(headers)
			clock_history = _pgn_clock_history(game, headers, review)
			resume_error = _resume_error(game, headers, review)
			loaded.append(LoadedGame(
				review,
				headers,
				result,
				resume_error is None,
				resume_error,
				None,
				clock_snapshot,
				clock_history,
			))
		except (InvalidPGNError, ValueError) as error:
			loaded.append(LoadedGame(None, headers, result, False, "PGN game is invalid", str(error)))
	if not loaded:
		raise InvalidPGNError("PGN does not contain a game")
	return tuple(loaded)


def resume_game(loaded_game: LoadedGame, settings: GameSettings) -> OfflineGameSession:
	if loaded_game.error is not None or loaded_game.review is None:
		raise UnsupportedResumeError(loaded_game.error or "Saved game cannot be resumed")
	if not loaded_game.resumable:
		raise UnsupportedResumeError(loaded_game.resume_error or "Saved game cannot be resumed")
	if settings.opponent is OpponentKind.ENGINE and (settings.engine_options is None or not settings.engine_options.path):
		raise ValueError("Choose an engine executable before resuming a computer game")

	opponent_name = loaded_game.headers.get("ChessBeaconOpponent")
	if opponent_name:
		try:
			opponent = OpponentKind(opponent_name)
		except ValueError as error:
			raise UnsupportedResumeError("Saved game uses an unsupported opponent type") from error
		if opponent is not settings.opponent:
			raise ValueError("Resume settings must match the saved opponent type")
	else:
		opponent = settings.opponent

	color_name = loaded_game.headers.get("ChessBeaconPlayerColor")
	if color_name in (PlayerColor.WHITE.value, PlayerColor.BLACK.value):
		player_color = PlayerColor(color_name)
	else:
		player_color = settings.player_color
	if opponent is OpponentKind.HUMAN and player_color is PlayerColor.RANDOM:
		player_color = PlayerColor.WHITE

	initial_seconds = _number_header(loaded_game.headers, "ChessBeaconInitialSeconds")
	increment_seconds = _number_header(loaded_game.headers, "ChessBeaconIncrementSeconds")
	if initial_seconds is not None:
		settings = replace(
			settings,
			player_color=player_color,
			initial_seconds=initial_seconds,
			increment_seconds=increment_seconds or 0.0,
			white_name=loaded_game.headers.get("White", settings.white_name),
			black_name=loaded_game.headers.get("Black", settings.black_name),
		)
	else:
		settings = replace(
			settings,
			player_color=player_color,
			white_name=loaded_game.headers.get("White", settings.white_name),
			black_name=loaded_game.headers.get("Black", settings.black_name),
		)
	if opponent is OpponentKind.ENGINE:
		difficulty = loaded_game.headers.get("ChessBeaconEngineDifficulty")
		if difficulty:
			settings = replace(settings, engine_difficulty=EngineDifficulty(difficulty))
	if loaded_game.headers.get("ChessBeaconAnalysisOnly", "false").lower() == "true":
		settings = replace(settings, analysis_only=True)

	session = OfflineGameSession(settings, initial_fen=loaded_game.review.initial_fen)
	for uci in loaded_game.review.move_history:
		snapshot = session.snapshot
		role = snapshot.white if snapshot.turn == "white" else snapshot.black
		request_id = session.request_move(uci.uci, snapshot.position_revision, actor=role.kind)
		if session.snapshot.status is SessionStatus.COMPLETED:
			raise UnsupportedResumeError("Saved game reached a terminal position")
		if request_id is None:
			raise UnsupportedResumeError("Saved move history could not be restored")
	if loaded_game.clock_history and session.snapshot.clock is not None:
		session.restore_clock_history(loaded_game.clock_history)

	if loaded_game.clock_snapshot is not None:
		if session.snapshot.clock is None:
			raise ValueError("Saved clock metadata requires clock settings")
		session.restore_clock_snapshot(loaded_game.clock_snapshot)
	elif session.snapshot.clock is not None:
		clock = session.snapshot.clock
		session.restore_clock_snapshot(ClockSnapshot(
			clock.white_seconds,
			clock.black_seconds,
			session.snapshot.turn,
			True,
			clock.increment_seconds,
		))
	else:
		session.perform_action("pause")
	return session


def _clock_snapshot(headers: dict[str, str]) -> ClockSnapshot | None:
	white = _number_header(headers, "ChessBeaconWhiteSeconds")
	black = _number_header(headers, "ChessBeaconBlackSeconds")
	if white is None or black is None:
		return None
	active_side = headers.get("ChessBeaconClockActiveSide") or None
	if active_side not in (None, "white", "black"):
		return None
	return ClockSnapshot(
		white_seconds=white,
		black_seconds=black,
		active_side=active_side,
		paused=True,
		increment_seconds=_number_header(headers, "ChessBeaconIncrementSeconds") or 0.0,
	)


def _pgn_clock_history(
	game: chess.pgn.Game,
	headers: dict[str, str],
	review: PGNReview,
) -> tuple[ClockSnapshot | None, ...]:
	initial_seconds = _number_header(headers, "ChessBeaconInitialSeconds")
	if initial_seconds is None:
		return tuple(None for _ in range(review.move_count))
	increment = _number_header(headers, "ChessBeaconIncrementSeconds") or 0.0
	white_seconds = initial_seconds
	black_seconds = initial_seconds
	board = game.board()
	history: list[ClockSnapshot | None] = []
	for node in game.mainline():
		mover = "white" if board.turn else "black"
		seconds = node.clock()
		if seconds is None:
			history.append(None)
		else:
			if mover == "white":
				white_seconds = seconds
			else:
				black_seconds = seconds
			history.append(ClockSnapshot(
				white_seconds,
				black_seconds,
				"black" if mover == "white" else "white",
				True,
				increment,
			))
		board.push(node.move)
	return tuple(history)


def _resume_error(game: chess.pgn.Game, headers: dict[str, str], review: PGNReview) -> str | None:
	if headers.get("Result", "*") != "*":
		return "Completed games cannot be resumed"
	if game.end().board().outcome(claim_draw=False) is not None:
		return "Terminal positions cannot be resumed"
	if headers.get("ChessBeaconSessionType", "offline").lower() != "offline":
		return "Only offline ChessBeacon games can be resumed"
	if any(key.lower().startswith(("lichess", "online")) for key in headers):
		return "Online game metadata is not supported for resume"
	if not review.board.fen:
		return "Saved position is invalid"
	return None


def _number_header(headers: dict[str, str], key: str) -> float | None:
	value = headers.get(key)
	if value is None or value == "":
		return None
	try:
		number = float(value)
		if math.isfinite(number) and number >= 0:
			return number
	except ValueError:
		pass
	return None


def _format_pgn_clock(seconds: float) -> str:
	total_centiseconds = max(0, round(seconds * 100))
	hours, remainder = divmod(total_centiseconds, 360_000)
	minutes, remainder = divmod(remainder, 6_000)
	whole_seconds, centiseconds = divmod(remainder, 100)
	return f"{hours}:{minutes:02}:{whole_seconds:02}.{centiseconds:02}"


def write_pgn_atomically(
	path: str | Path,
	text: str,
	*,
	encoding: str = "utf-8",
	newline: str = "\n",
) -> Path:
	"""Replace the destination only after the complete PGN is safely stored."""
	destination = Path(path)
	directory = destination.parent if str(destination.parent) else Path(".")
	descriptor, temporary_name = tempfile.mkstemp(
		prefix=f".{destination.name}.",
		suffix=".tmp",
		dir=directory,
	)
	temporary = Path(temporary_name)
	try:
		with os.fdopen(descriptor, "w", encoding=encoding, newline=newline) as handle:
			handle.write(text)
			handle.flush()
			os.fsync(handle.fileno())
		try:
			mode = stat.S_IMODE(destination.stat().st_mode)
		except OSError:
			mode = None
		if mode is not None:
			try:
				os.chmod(temporary, mode)
			except OSError:
				pass
		os.replace(temporary, destination)
	except BaseException:
		try:
			temporary.unlink()
		except OSError:
			pass
		raise
	return destination
