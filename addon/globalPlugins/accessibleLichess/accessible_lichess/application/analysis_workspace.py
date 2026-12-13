from __future__ import annotations

import uuid

import chess

from ..chess_core.board import resolve_uci_move
from ..engine.branch import AnalysisBranch, AnalysisNode
from ..engine.models import (
	AnalysisResult,
	AnalysisStatus,
	ExplorationLineResult,
	Variation,
)
from .engine_line_viewer import EngineLine, EngineLineViewer


class AnalysisWorkspace:
	"""Owns persistent hypothetical trees independently from temporary engine-line viewing."""

	def __init__(self, source_session_id: str):
		if not source_session_id:
			raise ValueError("Source session identity must not be empty")
		self.source_session_id = source_session_id
		self._branches: dict[tuple[str, str], AnalysisBranch] = {}

	def branch_for(self, source_position_id: str, root_fen: str) -> AnalysisBranch:
		if not source_position_id:
			raise ValueError("Source position identity must not be empty")
		return self.branch_for_source(self.source_session_id, source_position_id, root_fen)

	def branch_for_source(
		self,
		source_session_id: str,
		source_position_id: str,
		root_fen: str,
	) -> AnalysisBranch:
		if not source_session_id or not source_position_id:
			raise ValueError("Source identity and position identity must not be empty")
		key = (source_session_id, source_position_id)
		branch = self._branches.get(key)
		if branch is None:
			branch = AnalysisBranch(source_session_id, source_position_id, root_fen)
		elif branch.root_fen != root_fen:
			raise ValueError("Source position identity was reused with a different FEN")
		return self._branches.setdefault(key, branch)

	def owns_branch(self, branch: AnalysisBranch) -> bool:
		return (
			self._branches.get((branch.source_session_id, branch.source_position_id)) is branch
		)

	def apply_move(self, branch: AnalysisBranch, notation: str) -> AnalysisNode:
		self._require_owned(branch)
		return branch.push_notation(notation, source="user")

	def apply_engine_move(self, branch: AnalysisBranch, notation: str) -> AnalysisNode:
		self._require_owned(branch)
		return branch.push_notation(notation, source="engine")

	def continue_preview(
		self,
		branch: AnalysisBranch,
		viewer: EngineLineViewer,
		*,
		base_node_id: str | None = None,
	) -> AnalysisNode:
		"""Materialize only the inspected preview prefix into its owning branch."""
		self._require_owned(branch)
		base = branch.root_node if base_node_id is None else branch.node(base_node_id)
		if base.fen != viewer.root_fen:
			raise ValueError("The engine preview no longer matches its analysis branch position")
		prefix = viewer.selected_line.uci_moves[:viewer.current_ply]
		board = chess.Board(base.fen)
		for uci in prefix:
			try:
				board.push(resolve_uci_move(board, uci))
			except (ValueError, chess.InvalidMoveError, chess.IllegalMoveError) as error:
				raise ValueError(f"The inspected engine preview contains an illegal move: {uci}") from error
		if board.fen() != viewer.board.fen():
			raise ValueError("The inspected engine preview does not match its move history")

		branch.select_node(base.node_id)
		for uci in prefix:
			child = next((node for node in branch.current_children if node.uci == uci), None)
			if child is None:
				branch.push_notation(uci, source="engine")
			else:
				branch.select_node(child.node_id)
		return branch.current_node

	def undo(self, branch: AnalysisBranch) -> AnalysisNode | None:
		self._require_owned(branch)
		return branch.undo()

	def redo(self, branch: AnalysisBranch, child_id: str | None = None) -> AnalysisNode | None:
		self._require_owned(branch)
		return branch.redo(child_id)

	def parent(self, branch: AnalysisBranch) -> AnalysisNode | None:
		self._require_owned(branch)
		return branch.parent()

	def root(self, branch: AnalysisBranch) -> AnalysisNode:
		self._require_owned(branch)
		return branch.root()

	def select_node(self, branch: AnalysisBranch, node_id: str) -> AnalysisNode:
		self._require_owned(branch)
		return branch.select_node(node_id)

	def attach_evaluation(self, branch: AnalysisBranch, result: AnalysisResult) -> None:
		self._require_owned(branch)
		branch.associate_engine_result(result)

	def clear_engine_results(self) -> None:
		"""Invalidate stored recommendations in every branch without removing user moves."""
		for branch in self._branches.values():
			branch.clear_engine_results()

	def insert_engine_line(
		self,
		branch: AnalysisBranch,
		line: EngineLine | EngineLineViewer,
		*,
		base_node_id: str | None = None,
		root_fen: str | None = None,
	) -> AnalysisNode:
		"""Explicitly copy one inspected line into a branch, reusing equivalent children."""
		self._require_owned(branch)
		if isinstance(line, EngineLineViewer):
			root_fen = line.root_fen
			line = line.selected_line
		uci_moves = tuple(line.uci_moves)
		if not uci_moves:
			raise ValueError("The selected engine line has no moves to insert")
		base = branch.root_node if base_node_id is None else branch.node(base_node_id)
		if root_fen is not None and chess.Board(root_fen).fen() != base.fen:
			raise ValueError("Selected engine line no longer matches its analysis branch position")
		board = chess.Board(base.fen)
		for uci in uci_moves:
			try:
				board.push(resolve_uci_move(board, uci))
			except (ValueError, chess.InvalidMoveError, chess.IllegalMoveError) as error:
				raise ValueError(f"Engine line contains an illegal move: {uci}") from error
		final_fen = line.final_fen if isinstance(line, ExplorationLineResult) else None
		if final_fen is not None and board.fen() != final_fen:
			raise ValueError("Engine line final position does not match its moves")

		branch.select_node(base.node_id)
		for uci in uci_moves:
			existing = next((child for child in branch.current_children if child.uci == uci), None)
			if existing is None:
				branch.push_notation(uci, source="engine")
			else:
				branch.select_node(existing.node_id)
		if isinstance(line, ExplorationLineResult):
			self._attach_line_evaluation(branch, line)
		return branch.current_node

	def _attach_line_evaluation(self, branch: AnalysisBranch, line: ExplorationLineResult) -> None:
		evaluation = AnalysisResult(
			fen=branch.current_fen,
			search_id=f"exploration:{uuid.uuid4().hex}",
			position_id=branch.position_id,
			depth=line.depth,
			elapsed_ms=line.elapsed_ms,
			nodes=None,
			variations=(Variation(1, line.score_cp, line.mate, (), (), line.depth),),
			status=AnalysisStatus.COMPLETE,
		)
		branch.associate_engine_result(evaluation)

	def _require_owned(self, branch: AnalysisBranch) -> None:
		if not self.owns_branch(branch):
			raise ValueError("Analysis branch does not belong to this workspace")
