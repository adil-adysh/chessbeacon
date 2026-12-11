"""Single declarative registry and typed results for deterministic board inspection."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

import chess

from ..chess_core.board import parse_square
from .inspection_results import SpatialInspectionResult
from .text_document import ReadOnlyTextDocument

InspectionReport = ReadOnlyTextDocument


@dataclass(frozen=True)
class InspectionResult:
	"""Typed output of an inspection query: concise spoken summary and optional detailed report."""

	summary: str
	details: str | None = None
	title: str = "Board inspection"
	open_viewer: bool = False
	semantic: SpatialInspectionResult | None = None

	def to_report(self) -> ReadOnlyTextDocument:
		contents = self.details if self.details else self.summary
		return ReadOnlyTextDocument(title=self.title, contents=contents, copy_text=contents)


@dataclass(frozen=True)
class InspectionQuery:
	"""Typed, pre-validated inspection request without repeated string marshaling."""

	action: str
	squares: tuple[int, ...] = ()
	file_index: int | None = None
	rank_index: int | None = None
	color: bool | None = None
	move: str | None = None
	details: bool = False


class InspectionArgKind(StrEnum):
	NONE = "none"
	ONE_SQUARE = "one_square"
	TWO_SQUARES = "two_squares"
	FILE = "file"
	RANK = "rank"
	OPTIONAL_COLOR = "optional_color"
	MOVE = "move"


@dataclass(frozen=True)
class InspectionSpec:
	name: str
	arg_kind: InspectionArgKind
	examples: tuple[str, ...]
	usage: str
	command_name: str = "inspect"
	help_alias: bool = True
	aliases: tuple[str, ...] = ()


_BUILTIN_SPECS: tuple[InspectionSpec, ...] = (
	InspectionSpec("value", InspectionArgKind.ONE_SQUARE, ("value e4",), "Use value d5.", command_name="inspect_value"),
	InspectionSpec("threats", InspectionArgKind.ONE_SQUARE, ("threats d5",), "Use threats d5.", command_name="inspect_threats"),
	InspectionSpec("mobility", InspectionArgKind.ONE_SQUARE, ("mobility f3",), "Use mobility f3.", command_name="inspect_mobility"),
	InspectionSpec("compare", InspectionArgKind.TWO_SQUARES, ("compare e4 d5",), "Use compare d5 f3.", command_name="inspect_compare"),
	InspectionSpec("pieces", InspectionArgKind.NONE, ("pieces",), "Use pieces.", command_name="inspect_pieces", help_alias=False),
	InspectionSpec("weakpieces", InspectionArgKind.NONE, ("weakpieces",), "Use weakpieces.", command_name="inspect_weakpieces"),
	InspectionSpec("control", InspectionArgKind.ONE_SQUARE, ("control e4",), "Use control d5."),
	InspectionSpec("access", InspectionArgKind.ONE_SQUARE, ("access e4",), "Use access d5."),
	InspectionSpec(
		"uncontrolled",
		InspectionArgKind.OPTIONAL_COLOR,
		("uncontrolled", "uncontrolled white", "uncontrolled black", "uncontrol"),
		"Use uncontrolled, uncontrolled white, or uncontrolled black.",
		aliases=("uncontrol",),
	),
	InspectionSpec("files", InspectionArgKind.NONE, ("files",), "Use files."),
	InspectionSpec("file", InspectionArgKind.FILE, ("file e",), "Use file e."),
	InspectionSpec("diagonal", InspectionArgKind.ONE_SQUARE, ("diagonal d4",), "Use diagonal d4."),
	InspectionSpec("rank", InspectionArgKind.RANK, ("rank 4",), "Use rank 4."),
	InspectionSpec("whatif", InspectionArgKind.MOVE, ("whatif Nf3",), "Use whatif Nf3."),
)

INSPECTION_SPECS: dict[str, InspectionSpec] = {}
INSPECTION_SPEC_BY_NAME = INSPECTION_SPECS
INSPECTION_SPEC_BY_COMMAND: dict[str, InspectionSpec] = {}

SQUARE_ARITY_BY_ACTION: dict[str, int] = {
	spec.name: (
		1 if spec.arg_kind is InspectionArgKind.ONE_SQUARE
		else 2 if spec.arg_kind is InspectionArgKind.TWO_SQUARES
		else 0
	)
	for spec in _BUILTIN_SPECS
	if spec.arg_kind in {InspectionArgKind.NONE, InspectionArgKind.ONE_SQUARE, InspectionArgKind.TWO_SQUARES}
}


def _index_inspection_spec(spec: InspectionSpec) -> None:
	INSPECTION_SPECS[spec.name] = spec
	for alias in spec.aliases:
		normalized = alias.lower()
		if normalized:
			INSPECTION_SPECS[normalized] = spec
	if spec.command_name != "inspect":
		INSPECTION_SPEC_BY_COMMAND[spec.command_name] = spec


for _spec in _BUILTIN_SPECS:
	_index_inspection_spec(_spec)


def register_inspection_spec(spec: InspectionSpec) -> None:
	"""Register an inspection command spec for parsing and command help."""
	_index_inspection_spec(spec)


def _unique_specs() -> tuple[InspectionSpec, ...]:
	seen: set[str] = set()
	specs: list[InspectionSpec] = []
	for spec in INSPECTION_SPECS.values():
		if spec.name in seen:
			continue
		seen.add(spec.name)
		specs.append(spec)
	return tuple(specs)


def inspection_help_examples() -> tuple[str, ...]:
	examples: list[str] = []
	for spec in _unique_specs():
		examples.extend(spec.examples)
	examples.append("files details")
	return tuple(examples)


def inspection_help_aliases() -> tuple[str, ...]:
	aliases: list[str] = []
	for spec in _unique_specs():
		if not spec.help_alias:
			continue
		aliases.append(spec.name)
		for alias in spec.aliases:
			normalized = alias.lower()
			if normalized and normalized not in aliases:
				aliases.append(normalized)
	return tuple(aliases)


def parse_inspection_query(
	spec: InspectionSpec,
	args: Sequence[str],
	*,
	details: bool = False,
	is_valid_move: Callable[[str], bool] | None = None,
) -> InspectionQuery:
	"""Validate raw arguments for one inspection spec and build a typed query."""
	kind = spec.arg_kind
	if kind is InspectionArgKind.NONE:
		if args:
			raise ValueError(spec.usage)
		return InspectionQuery(action=spec.name, details=details)
	if kind is InspectionArgKind.ONE_SQUARE:
		if len(args) != 1:
			raise ValueError(spec.usage)
		square = parse_square(args[0].lower())
		return InspectionQuery(action=spec.name, squares=(square,), details=details)
	if kind is InspectionArgKind.TWO_SQUARES:
		if len(args) != 2:
			raise ValueError(spec.usage)
		squares = (parse_square(args[0].lower()), parse_square(args[1].lower()))
		return InspectionQuery(action=spec.name, squares=squares, details=details)
	if kind is InspectionArgKind.FILE:
		if len(args) != 1:
			raise ValueError(spec.usage)
		file_letter = args[0].lower()
		if len(file_letter) != 1 or file_letter not in chess.FILE_NAMES:
			raise ValueError(spec.usage)
		return InspectionQuery(action=spec.name, file_index=chess.FILE_NAMES.index(file_letter), details=details)
	if kind is InspectionArgKind.RANK:
		if len(args) != 1:
			raise ValueError(spec.usage)
		rank = args[0]
		if len(rank) != 1 or rank not in "12345678":
			raise ValueError(spec.usage)
		return InspectionQuery(action=spec.name, rank_index=int(rank) - 1, details=details)
	if kind is InspectionArgKind.OPTIONAL_COLOR:
		if not args:
			return InspectionQuery(action=spec.name, details=details)
		if len(args) == 1:
			normalized = args[0].lower()
			if normalized == "white":
				return InspectionQuery(action=spec.name, color=chess.WHITE, details=details)
			if normalized == "black":
				return InspectionQuery(action=spec.name, color=chess.BLACK, details=details)
		raise ValueError(spec.usage)
	if kind is InspectionArgKind.MOVE:
		if len(args) != 1:
			raise ValueError(spec.usage)
		move = args[0].strip()
		if not move or (is_valid_move is not None and not is_valid_move(move)):
			raise ValueError(spec.usage)
		return InspectionQuery(action=spec.name, move=move, details=details)
	raise ValueError(spec.usage)


def build_inspection_query(action: str, args: Sequence[str] = (), *, details: bool = False) -> InspectionQuery:
	"""Convert a command name and string arguments into a typed InspectionQuery."""
	spec = INSPECTION_SPECS.get(action)
	if spec is None:
		raise ValueError(f"Unknown inspection action: {action}")
	return parse_inspection_query(spec, args, details=details)
