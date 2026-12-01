from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, replace

import chess

from ..chess_core.board import BoardState
from .models import AnalysisResult

_UCI = re.compile(r"^[a-h][1-8][a-h][1-8][qrbn]?$", re.IGNORECASE)


@dataclass(frozen=True)
class AnalysisNode:
	node_id: str
	parent_node_id: str | None
	san: str | None
	uci: str | None
	fen: str
	ply_depth: int
	source: str
	position_id: str
	evaluation: AnalysisResult | None = None
	child_ids: tuple[str, ...] = ()

	@property
	def destination_square(self) -> str | None:
		return self.uci[2:4] if self.uci is not None else None


class AnalysisBranch:
	"""An isolated chess tree rooted at one immutable source position."""

	def __init__(self, source_session_id: str, source_position_id: str, root_fen: str):
		if not source_session_id or not source_position_id:
			raise ValueError("Source session and position identities must not be empty")
		root_board = BoardState(root_fen).board
		self.source_session_id = source_session_id
		self.source_position_id = source_position_id
		self.root_fen = root_board.fen()
		self._branch_id = uuid.uuid4().hex
		root_id = uuid.uuid4().hex
		root = AnalysisNode(
			node_id=root_id,
			parent_node_id=None,
			san=None,
			uci=None,
			fen=self.root_fen,
			ply_depth=0,
			source="root",
			position_id=self._make_position_id(root_id),
		)
		self._root_node_id = root_id
		self._nodes = {root_id: root}
		self._boards = {root_id: root_board}
		self._current_node_id = root_id
		self._preferred_children: dict[str, str] = {}
		self._revision = 0

	@property
	def board(self) -> chess.Board:
		return self._boards[self._current_node_id].copy(stack=True)

	@property
	def root_board(self) -> chess.Board:
		return self._boards[self._root_node_id].copy(stack=True)

	@property
	def current_node(self) -> AnalysisNode:
		return self._nodes[self._current_node_id]

	@property
	def root_node(self) -> AnalysisNode:
		return self._nodes[self._root_node_id]

	def node(self, node_id: str) -> AnalysisNode:
		try:
			return self._nodes[node_id]
		except KeyError as error:
			raise ValueError("Unknown analysis branch node") from error

	@property
	def current_children(self) -> tuple[AnalysisNode, ...]:
		return tuple(self._nodes[node_id] for node_id in self.current_node.child_ids)

	@property
	def current_fen(self) -> str:
		return self.current_node.fen

	@property
	def current_node_id(self) -> str:
		return self._current_node_id

	@property
	def position_id(self) -> str:
		return self.current_node.position_id

	@property
	def revision(self) -> int:
		return self._revision

	@property
	def history(self) -> tuple[AnalysisNode, ...]:
		path = []
		node = self.current_node
		while True:
			path.append(node)
			if node.parent_node_id is None:
				break
			node = self._nodes[node.parent_node_id]
		return tuple(reversed(path))

	def push_notation(self, notation: str, source: str = "user") -> AnalysisNode:
		if source not in {"user", "engine"}:
			raise ValueError("Analysis move source must be user or engine")
		if not isinstance(notation, str) or not notation:
			raise ValueError("Analysis move must be SAN or UCI text")
		board = self.board
		try:
			move = board.parse_uci(notation.lower()) if _UCI.fullmatch(notation) else board.parse_san(notation)
			san = board.san(move)
			board.push(move)
		except (ValueError, chess.InvalidMoveError, chess.IllegalMoveError) as error:
			raise ValueError(f"Illegal analysis move: {notation}") from error
		parent = self.current_node
		node_id = uuid.uuid4().hex
		node = AnalysisNode(
			node_id=node_id,
			parent_node_id=parent.node_id,
			san=san,
			uci=move.uci(),
			fen=board.fen(),
			ply_depth=parent.ply_depth + 1,
			source=source,
			position_id=self._make_position_id(node_id),
		)
		self._nodes[node_id] = node
		self._boards[node_id] = board
		self._nodes[parent.node_id] = replace(parent, child_ids=parent.child_ids + (node_id,))
		self._preferred_children[parent.node_id] = node_id
		self._current_node_id = node_id
		self._revision += 1
		return node

	def undo(self) -> AnalysisNode | None:
		return self.parent()

	def redo(self, child_id: str | None = None) -> AnalysisNode | None:
		children = self.current_node.child_ids
		if not children:
			return None
		if child_id is None:
			child_id = self._preferred_children.get(self._current_node_id)
			if child_id is None:
				if len(children) != 1:
					raise ValueError("Choose a branch to redo because this position has multiple continuations")
				child_id = children[0]
		if child_id not in children:
			raise ValueError("Selected redo node is not a child of the current position")
		self._current_node_id = child_id
		self._revision += 1
		return self.current_node

	def parent(self) -> AnalysisNode | None:
		parent_id = self.current_node.parent_node_id
		if parent_id is None:
			return None
		self._preferred_children[parent_id] = self._current_node_id
		self._current_node_id = parent_id
		self._revision += 1
		return self.current_node

	def root(self) -> AnalysisNode:
		if self._current_node_id != self._root_node_id:
			self._current_node_id = self._root_node_id
			self._revision += 1
		return self.current_node

	def select_node(self, node_id: str) -> AnalysisNode:
		if node_id not in self._nodes:
			raise ValueError("Unknown analysis branch node")
		if node_id != self._current_node_id:
			self._current_node_id = node_id
			self._revision += 1
		return self.current_node

	def associate_engine_result(self, result: AnalysisResult) -> None:
		if result.position_id != self.position_id or result.fen != self.current_fen:
			raise ValueError("Engine result does not match the current analysis branch position")
		self._nodes[self._current_node_id] = replace(self.current_node, evaluation=result)

	def clear_engine_results(self) -> None:
		"""Remove cached recommendations while preserving the user's analysis tree."""
		for node_id, node in tuple(self._nodes.items()):
			if node.evaluation is not None:
				self._nodes[node_id] = replace(node, evaluation=None)

	def _make_position_id(self, node_id: str) -> str:
		return f"{self._branch_id}:{node_id}"
