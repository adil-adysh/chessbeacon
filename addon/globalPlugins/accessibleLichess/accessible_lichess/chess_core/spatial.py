"""Read-only spatial calculations over the shared position facts."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import chess

from .position_facts import ControllerInfo, PositionFacts, SquareControl


class ControlClass(StrEnum):
	WHITE_EXCLUSIVE = "white-exclusive"
	BLACK_EXCLUSIVE = "black-exclusive"
	CONTESTED = "contested"
	UNCONTROLLED = "uncontrolled"


def classify_control(fact: SquareControl) -> ControlClass:
	if fact.white_controllers and fact.black_controllers:
		return ControlClass.CONTESTED
	if fact.white_controllers:
		return ControlClass.WHITE_EXCLUSIVE
	if fact.black_controllers:
		return ControlClass.BLACK_EXCLUSIVE
	return ControlClass.UNCONTROLLED


def controllers_for(fact: SquareControl, color: chess.Color) -> tuple[ControllerInfo, ...]:
	return fact.white_controllers if color == chess.WHITE else fact.black_controllers


@dataclass(frozen=True)
class LegalDestination:
	move: chess.Move
	san: str
	piece: chess.Piece
	capture: bool


@dataclass(frozen=True)
class SpatialMetrics:
	controlled: int
	exclusive: int
	empty_controlled: int
	extended_center: int
	opposing_territory: int
	pawns_in_opposing_territory: int


class SpatialFacts:
	"""Compute geometric influence and legal reach from the same immutable position."""

	def __init__(self, board: chess.Board):
		self.position = PositionFacts(board)
		self.turn = board.turn
		self.controls = tuple(self.position.square_control(square) for square in chess.SQUARES)
		self.moves = tuple(
			LegalDestination(move, board.san(move), piece, board.is_capture(move))
			for move in self.position.legal_moves
			if (piece := board.piece_at(move.from_square)) is not None
		)

	def partition(self, squares: frozenset[chess.Square]) -> dict[ControlClass, int]:
		counts = dict.fromkeys(ControlClass, 0)
		for square in squares:
			counts[classify_control(self.controls[square])] += 1
		return counts

	def control_squares(
		self,
		squares: frozenset[chess.Square],
		*,
		color: chess.Color | None = None,
		classification: str | None = None,
		occupancy: str | None = None,
		piece_type: chess.PieceType | None = None,
	) -> tuple[SquareControl, ...]:
		"""Filter using all controllers for classification and piece types for contributions."""
		return tuple(
			fact for fact in self.controls
			if fact.square in squares
			and _occupancy_matches(fact, occupancy)
			and matches_control(fact, color, classification)
			and (
				piece_type is None
				or any(
					controller.piece.piece_type == piece_type
					for side in (chess.WHITE, chess.BLACK)
					if color is None or side == color
					for controller in controllers_for(fact, side)
				)
			)
		)

	def legal_destinations(
		self,
		squares: frozenset[chess.Square],
		*,
		piece_type: chess.PieceType | None = None,
		occupancy: str | None = None,
		movement: str | None = None,
		classification: str | None = None,
	) -> tuple[LegalDestination, ...]:
		"""Find actual legal moves by destination and its pre-move properties."""
		return tuple(sorted((
			entry for entry in self.moves
			if entry.move.to_square in squares
			and (piece_type is None or entry.piece.piece_type == piece_type)
			and (movement is None or entry.capture == (movement == "captures"))
			and _occupancy_matches(self.controls[entry.move.to_square], occupancy)
			and _access_control_matches(self.controls[entry.move.to_square], self.turn, classification)
		), key=lambda entry: (entry.move.to_square, entry.move.from_square, entry.move.promotion or 0)))


	def metrics(self, squares: frozenset[chess.Square], color: chess.Color) -> SpatialMetrics:
		territory = [fact for fact in self.controls if fact.square in squares]
		controlled = [fact for fact in territory if controllers_for(fact, color)]
		opponent_ranks = range(4, 8) if color == chess.WHITE else range(4)
		return SpatialMetrics(
			controlled=len(controlled),
			exclusive=sum(not controllers_for(fact, not color) for fact in controlled),
			empty_controlled=sum(fact.occupant is None for fact in controlled),
			extended_center=sum(
				2 <= chess.square_file(fact.square) <= 5 and 2 <= chess.square_rank(fact.square) <= 5
				for fact in controlled
			),
			opposing_territory=sum(chess.square_rank(fact.square) in opponent_ranks for fact in controlled),
			pawns_in_opposing_territory=sum(
				fact.occupant == chess.Piece(chess.PAWN, color) and chess.square_rank(fact.square) in opponent_ranks
				for fact in territory
			),
		)

def _occupancy_matches(fact: SquareControl, occupancy: str | None) -> bool:
	return occupancy is None or (fact.occupant is None) == (occupancy == "empty")


def matches_control(fact: SquareControl, color: chess.Color | None, classification: str | None) -> bool:
	white_count, black_count = len(fact.white_controllers), len(fact.black_controllers)
	match classification:
		case "exclusive":
			return bool(white_count) != bool(black_count) and (color is None or bool(white_count) == color)
		case "contested":
			return bool(white_count and black_count)
		case "uncontrolled":
			return not (white_count or black_count)
		case "balanced":
			return bool(white_count and white_count == black_count)
		case "superior":
			if color is None:
				return white_count != black_count
			return white_count > black_count if color else black_count > white_count
		case None:
			return color is None or bool(controllers_for(fact, color))
		case _:
			raise ValueError(f"Unsupported control filter: {classification}")


def _access_control_matches(fact: SquareControl, turn: chess.Color, classification: str | None) -> bool:
	if classification is None:
		return True
	if classification == "uncontested":
		return not controllers_for(fact, not turn)
	return matches_control(fact, turn, classification)
