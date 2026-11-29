import re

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


def speak_san_move(san: str) -> str:
	"""Expand standard algebraic notation into concise spoken move names."""
	value = san.strip()
	if value in {"O-O", "0-0"}:
		return "king-side castle"
	if value in {"O-O-O", "0-0-0"}:
		return "queen-side castle"
	suffix = ""
	if value.endswith(("+", "#")):
		suffix = " checkmate" if value.endswith("#") else " check"
		value = value[:-1]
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
			origin = f" from {'file' if disambiguation[0] in 'abcdefgh' else 'rank'} {disambiguation[0]}"
		move = f"{piece}{origin} {'captures' if capture else 'to'} {destination}"
	else:
		origin = f" from file {prefix[0]}" if prefix else ""
		move = f"pawn{origin} {'captures' if capture else 'to'} {destination}{promotion}"
	return f"{move}{suffix}"


def _rank_name(rank: int) -> str:
	return {1: "First", 2: "Second", 3: "Third"}.get(rank, f"Number {rank}")


_PIECE_NAMES = {"K": "king", "Q": "queen", "R": "rook", "B": "bishop", "N": "knight"}
