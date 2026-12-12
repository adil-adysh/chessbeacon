"""Validation helpers for recovering a finished online game from its PGN export."""

from __future__ import annotations

from urllib.parse import urlparse

import chess

from ..chess_core.pgn import PGNReview
from ..lichess.models import OnlineGameSnapshot, OnlineSessionState


def terminal_event_from_pgn(
	game_id: str,
	current: OnlineGameSnapshot,
	pgn_text: str,
) -> dict[str, str | None]:
	"""Build a terminal gameState event only from a matching, complete PGN history.

	The export is a recovery source, not a competing source of truth: it must match
	the selected game and initial position and extend the move history already
	confirmed by the live Board API stream.
	"""
	if not game_id or current.game_id != game_id:
		raise ValueError("Completed game export does not match the current game")
	review = PGNReview.from_text(pgn_text)
	headers = review.headers
	if headers.get("Result") not in {"1-0", "0-1", "1/2-1/2"}:
		raise ValueError("Completed game export does not contain a final result")
	if headers.get("Variant", "Standard").casefold() != "standard":
		raise ValueError("Completed game export is not standard chess")
	if not _site_matches_game(headers.get("Site", ""), game_id):
		raise ValueError("Completed game export identifies a different game")
	initial_fen = review.initial_fen
	current_initial_fen = current.initial_fen or chess.STARTING_FEN
	if chess.Board(initial_fen).fen() != chess.Board(current_initial_fen).fen():
		raise ValueError("Completed game export has a different initial position")
	moves = tuple(record.uci for record in review.move_history)
	if current.status != "started" or moves[: len(current.moves)] != current.moves:
		raise ValueError("Completed game export diverges from the confirmed game history")
	result = headers["Result"]
	winner = "white" if result == "1-0" else "black" if result == "0-1" else None
	termination = headers.get("Termination", "").casefold()
	review.seek(review.move_count)
	final_board = review.board.board
	if "time" in termination:
		status = "outoftime"
	elif "resign" in termination:
		status = "resign"
	elif "abandon" in termination:
		status = "aborted"
	elif final_board.is_checkmate():
		status = "mate"
	elif final_board.is_stalemate():
		status = "stalemate"
	elif winner is None:
		status = "draw"
	else:
		status = "unknownFinish"
	return {
		"type": "gameState",
		"moves": " ".join(moves),
		"status": status,
		"winner": winner,
	}


def apply_recovered_terminal_event(
	session,
	game_id: str,
	event: dict[str, str | None],
) -> OnlineGameSnapshot:
	"""Apply one validated terminal export while the matching session is finalizing."""
	current = session.snapshot
	if current is None or current.game_id != game_id:
		raise ValueError("Completed game recovery no longer matches the open session")
	if session.state not in {
		OnlineSessionState.FINALIZING,
		OnlineSessionState.ERROR,
		OnlineSessionState.RECONNECTING,
	}:
		raise ValueError("The online game is no longer waiting for final recovery")
	if event.get("type") != "gameState" or event.get("status") in {None, "started"}:
		raise ValueError("Recovered game event is not terminal")
	if not session.apply_event(event):
		raise ValueError("Recovered game history was superseded by the live stream")
	recovered = session.snapshot
	if recovered is None or recovered.game_id != game_id or recovered.status == "started":
		raise ValueError("Recovered game session did not publish a terminal result")
	return recovered


def _site_matches_game(site: str, game_id: str) -> bool:
	try:
		parts = tuple(part for part in urlparse(site).path.split("/") if part)
	except ValueError:
		return False
	return game_id in parts
