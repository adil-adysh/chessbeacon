import re
from collections.abc import Sequence

from .models import Variation


def format_variation(variation: Variation, verbosity: str = "standard") -> str:
	move = speak_san_move(variation.san_moves[0]) if variation.san_moves else "No principal variation available"
	if variation.mate is not None:
		evaluation = f"mate in {abs(variation.mate)} for {'White' if variation.mate > 0 else 'Black'}"
	elif variation.score_cp is None:
		evaluation = "evaluation unavailable"
	elif variation.score_cp == 0:
		evaluation = "equal"
	else:
		side = "White" if variation.score_cp > 0 else "Black"
		pawns = abs(variation.score_cp) / 100
		evaluation = f"plus {pawns:.1f} for {side}"
	if verbosity == "minimal":
		return f"{move}, {evaluation}."
	if variation.score_cp is not None and variation.score_cp != 0:
		standard_evaluation = f"{('White' if variation.score_cp > 0 else 'Black')} advantage, {abs(variation.score_cp) / 100:.1f} pawns"
	else:
		standard_evaluation = evaluation
	text = f"{_rank_name(variation.rank)} choice: {move}. {standard_evaluation}."
	if verbosity == "detailed":
		line = ", ".join(speak_san_move(san) for san in variation.san_moves) or "unavailable"
		text += f" Depth {variation.depth or 'unavailable'}. Principal variation: {line}."
	return text


def format_evaluation(variation: Variation) -> str:
	if variation.mate is not None:
		return f"Mate in {abs(variation.mate)} for {'White' if variation.mate > 0 else 'Black'}."
	if variation.score_cp is None:
		return "Evaluation unavailable."
	if variation.score_cp == 0:
		return "Equal."
	return f"{'White' if variation.score_cp > 0 else 'Black'} advantage, {abs(variation.score_cp) / 100:.1f} pawns."


def variation_by_rank(variations: Sequence[Variation], rank: int) -> Variation | None:
	"""Find the candidate with its engine-reported rank without inventing missing lines."""
	return next((variation for variation in variations if variation.rank == rank), None)


def format_engine_error(code: str) -> str:
	"""Return a short, actionable announcement without exposing exception internals."""
	return {
		"invalid_position": "This chess position cannot be analyzed.",
		"invalid_configuration": "Check the engine path and analysis settings.",
		"search_timeout": "Engine analysis timed out. Check the engine and try again.",
		"engine_error": "The chess engine stopped unexpectedly. Check its configuration.",
		"shutdown": "Engine analysis is no longer available.",
		"cancelled": "Engine analysis cancelled.",
	}.get(code, "Engine analysis failed. Check the engine configuration and try again.")


def speak_san_move(san: str) -> str:
	"""Expand standard algebraic notation into concise spoken move names."""
	value = san.strip()
	suffix = ""
	if value.endswith(("+", "#")):
		suffix = " checkmate" if value.endswith("#") else " check"
		value = value[:-1]
	castle = value.replace("0", "O")
	if castle == "O-O":
		return f"king-side castle{suffix}"
	if castle == "O-O-O":
		return f"queen-side castle{suffix}"
	if value.endswith(" e.p."):
		value = value[:-5].rstrip()
	promotion = ""
	match = re.search(r"=([QRBN])$", value)
	if match:
		promotion = f", promotes to {_PIECE_NAMES[match.group(1)]}"
		value = value[: match.start()]
	if len(value) < 2 or not re.fullmatch(r"[a-h][1-8]", value[-2:]):
		return san
	destination = value[-2:]
	prefix = value[:-2]
	capture = "x" in prefix
	prefix = prefix.replace("x", "")
	if prefix and prefix[0] in _PIECE_NAMES:
		piece = _PIECE_NAMES[prefix[0]]
		disambiguation = prefix[1:]
		origin = ""
		if disambiguation:
			if re.fullmatch(r"[a-h][1-8]", disambiguation):
				origin = f" from {disambiguation}"
			elif len(disambiguation) == 1 and disambiguation in "abcdefgh":
				origin = f" from file {disambiguation}"
			elif len(disambiguation) == 1 and disambiguation in "12345678":
				origin = f" from rank {disambiguation}"
			else:
				return san
		move = f"{piece}{origin} {'captures' if capture else 'to'} {destination}"
	else:
		if prefix and (len(prefix) != 1 or prefix not in "abcdefgh"):
			return san
		origin = f" from file {prefix}" if prefix else ""
		move = f"pawn{origin} {'captures' if capture else 'to'} {destination}{promotion}"
	return f"{move}{suffix}"


def _rank_name(rank: int) -> str:
	return {1: "First", 2: "Second", 3: "Third"}.get(rank, f"Number {rank}")


_PIECE_NAMES = {"K": "king", "Q": "queen", "R": "rook", "B": "bishop", "N": "knight"}
