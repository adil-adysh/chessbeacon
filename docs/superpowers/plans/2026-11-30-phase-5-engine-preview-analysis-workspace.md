# Phase 5 Engine Preview and Analysis Workspace Plan

**Goal:** Give temporary engine-line inspection and persistent hypothetical analysis separate owners, permit policy-approved line inspection in View, and make insertion into a branch an explicit operation.

**Spec:** The user-provided ChessBeacon production architecture master prompt, Phase 5.

## Design decisions

- `EngineLineViewer` owns selected engine candidates/lines and a temporary move cursor. It only replays a validated line on a copied board; it never creates `AnalysisBranch` nodes.
- `AnalysisWorkspace` owns branches keyed by source session and source position, mutation/navigation/evaluation operations, and explicit engine-line insertion.
- `AnalysisModeCoordinator` coordinates mode/view restoration and composes the two owners. It does not use its line-preview cursor as branch navigation state.
- `BoardWorkspaceSession` routes line selection/stepping in View or Analyze. Persistent user moves still require Analyze. `insertline` is the explicit operation that copies the selected line into an Analyze branch.
- Existing `VariationNavigator` remains a compatibility export of the new viewer during migration.
- Insertion starts from the branch node captured when the line was explored; a View-origin line can be inserted at the source branch root only when its source identity and FEN match.
- Insertion validates the full UCI line before changing the branch. Equivalent child moves under the same parent are reused; sibling variations remain intact. A final-position engine score is attached when the line contains one.

## Tasks

### Task 1: Extract `EngineLineViewer`

**Files:**
- Create: `accessible_lichess/application/engine_line_viewer.py`
- Modify: `accessible_lichess/engine/variation.py`
- Test: `tests/unit/test_engine_variation.py`, `tests/unit/test_analysis_line_viewer.py`

- [x] Move candidate selection and temporary board replay into an application model.
- [x] Support ranked `Variation` and `ExplorationLineResult` lines, root-safe forward/back navigation, root restoration and stale-source checks.
- [x] Preserve a selection/cursor when refreshed lines retain the same source position and rank.
- [x] Keep `VariationNavigator` compatibility while proving viewer actions never mutate a branch or source board.

### Task 2: Extract `AnalysisWorkspace`

**Files:**
- Create: `accessible_lichess/application/analysis_workspace.py`
- Modify: `accessible_lichess/engine/branch.py` only for minimal safe node lookup if needed
- Test: `tests/unit/test_analysis_workspace.py`

- [x] Move branch creation/resumption and branch ownership into `AnalysisWorkspace`.
- [x] Add validated operations for branch move, undo/redo/parent/root and engine evaluation attachment.
- [x] Implement explicit line insertion from a captured branch node, with whole-line validation before mutation.
- [x] Reuse equivalent child UCI moves under the same parent and preserve unrelated siblings.
- [x] Attach final-position evaluation metadata for exploration lines when available.

### Task 3: Separate and route the workflows

**Files:**
- Modify: `accessible_lichess/application/analysis_modes.py`, `application/board_workspace.py`, `application/commands.py`
- Modify: `nvda_integration.py`
- Test: `tests/unit/test_analysis_modes.py`, `tests/unit/test_board_workspace.py`, command tests

- [x] Make the mode coordinator compose the workspace and viewer without storing a second mutable line cursor.
- [x] Allow policy-authorized exploration, selection, reading and stepping in View; do not auto-enter Analyze.
- [x] Keep user hypothetical moves, branch navigation and line insertion restricted to Analyze.
- [x] Add the explicit `insertline` command and connect it to `AnalysisWorkspace`.
- [x] Reuse `EngineLineViewer` for direct MultiPV candidate previews in both PGN/offline and spectator dialogs.
- [x] Recheck source identity and policy before applying delayed engine results or inserting a selected line.

### Task 4: Document and verify Phase 5

**Files:**
- Modify: `docs/analysis_modes.md`, `docs/branch_exploration_syntax.md`, `docs/keyboard_commands.md`, `docs/architecture.md`, `docs/architecture_inventory.md`
- Modify: this plan

- [x] Explain that line browsing is temporary in View/Analyze and `insertline` is the explicit persistent operation.
- [x] Test preview isolation, line navigation, insertion/deduplication/sibling preservation, and policy revocation.
- [x] Run focused tests, full pytest, Ruff, SCons, archive validation, source compilation and `git diff --check`.
- [x] Record NVDA runtime behavior as unverified until manual acceptance.

## Exit criteria

- View and Analyze have distinct behavior: viewing an engine continuation does not alter a branch or real game.
- Persistent hypothetical moves are available only in Analyze.
- Inserting an inspected line is explicit, validates atomically and reuses equivalent children.
- Engine preview and analysis branch navigation have separate state owners.

## Verification evidence

- Focused Phase 5 suite: **157 passed**.
- Full `python -m pytest`: **619 passed**.
- `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`: passed.
- In-memory source compilation: **78 Python files** compiled.
- `scons`: passed; `python scripts/validate_addon_package.py`: passed for `accessibleLichess-0.1.0.nvda-addon`.
- `git diff --check`: passed; Git printed only configured LF-to-CRLF working-copy notices.
- No NVDA runtime checks were performed; focus, speech and native control behavior remain unverified.
