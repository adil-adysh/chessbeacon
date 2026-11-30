# Phase 3 Shared Board Workspace Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give PGN and spectator workspaces one application implementation for mode changes, analysis-tree commands, and selected-line navigation.

**Architecture:** Move `AnalysisModeCoordinator` into the pure-Python application package and retain the UI import as a compatibility facade. Add `BoardWorkspaceSession` as the common command orchestrator; inject source, engine, presentation, and snapshot callbacks through ordinary constructors. Leave source-specific history, network and board-control behavior in adapters during this phase.

**Tech Stack:** Python 3.11+, frozen workspace contracts, existing `AnalysisBranch`, `AnalysisModeCoordinator`, pytest and Ruff.

**Spec:** The user-provided ChessBeacon production architecture master prompt, Phase 3.

## Global Constraints

- No wx/NVDA imports in the application package.
- Keep `BoardWorkspaceSession` an orchestrator; branch storage, engine service, source sessions and rendering retain their current owners.
- PGN and spectator share one dispatch implementation for mode, branch, staged-line and branch-analysis commands.
- Keep engine preview separate from analysis branches and preserve source state.
- Keep account-wide policy checks at the existing coordinator/service/source boundaries.
- Preserve controller/UI compatibility exports while callers migrate.

## Review Focus

- Both dialogs construct the same application session and dispatch the same command names through it.
- Source-specific history/clock/network behavior remains behind presentation callbacks.
- Workspace revisions are monotonic for command events; every event carries the snapshot it describes.
- Closing a workspace stops its owned branch work and detaches event listeners.
- Failed or denied actions preserve command text and do not partially mutate a branch.

---

### Task 1: Move analysis-mode workflow out of `ui`

**Files:**
- Create: `accessible_lichess/application/analysis_modes.py`
- Modify: `accessible_lichess/ui/analysis_modes.py` (compatibility re-export)
- Modify: `nvda_integration.py` (application import and mode announcement adapter)
- Test: `tests/unit/test_analysis_modes.py`

- [x] Move `ViewSnapshot` and `AnalysisModeCoordinator` to the application package.
- [x] Replace the presentation speech formatter dependency with an injected mode-change callback.
- [x] Keep the legacy UI import path pointing at the exact same classes.
- [x] Run analysis-mode tests (`59 passed` across modes, controller and preview) and Ruff.

### Task 2: Implement `BoardWorkspaceSession`

**Files:**
- Create: `accessible_lichess/application/board_workspace.py`
- Test: `tests/unit/test_board_workspace.py`

- [x] Implement `dispatch`, `snapshot`, `subscribe` and `close` using the Phase 2 contracts.
- [x] Centralize View/Analyze/Play transitions, branch navigation, line selection/read/step, branch evaluation requests and exploration starts.
- [x] Delegate rendering, speech formatting, engine requests and source-specific commands through narrow callbacks.
- [x] Publish immutable command events and reject dispatch after close.
- [x] Test accepted, denied, rejected, async, stale-source, subscription and shutdown behavior with fakes.

### Task 3: Adapt PGN/offline and spectator dialog dispatch

**Files:**
- Modify: `nvda_integration.py`
- Modify: `tests/unit/test_commands.py`, `tests/unit/test_analysis_modes.py`

- [x] Construct `BoardWorkspaceSession` in both dialogs and expose its mode coordinator only for temporary legacy internal callers.
- [x] Route common mode/branch/line/branch-analysis commands through the shared session.
- [x] Keep history, clock, opponent, online and ordinary board-control commands in source-specific adapter callbacks.
- [x] Remove duplicated mode/branch/selected-line decisions from both command semantic handlers.
- [x] Preserve keyboard handlers by translating their semantic actions into the same session commands.

### Task 4: Document the implemented boundary

**Files:**
- Modify: `docs/architecture.md`, `docs/analysis_modes.md`, `docs/architecture_inventory.md`
- Modify: `docs/adr/0001-modular-monolith-workspace-state.md`

- [x] Describe the shared workspace's actual responsibilities and callback ports.
- [x] Record remaining source-specific command duplication and migration scope honestly.

### Task 5: Verify Phase 3

- [x] Run focused workspace, command, mode, preview, session and Lichess tests (**233 passed**).
- [x] Run `python -m pytest` (**604 passed**) and Ruff (**passed**).
- [x] Run `scons` and archive validation (**passed**).
- [x] Record that NVDA runtime behavior still requires manual acceptance.
