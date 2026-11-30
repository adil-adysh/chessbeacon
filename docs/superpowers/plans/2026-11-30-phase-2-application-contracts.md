# Phase 2 Application Contracts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Establish a canonical pure-Python application boundary and immutable workspace snapshots without duplicating existing command or mode types.

**Architecture:** Move application-owned command outcomes and interaction modes under `accessible_lichess.application`; keep existing `controller` import paths as compatibility facades. Add small frozen boundary models that distinguish source position from the single displayed position and retain source identity, cursor, focus and orientation.

**Tech Stack:** Python 3.11+, dataclasses, enums, Protocol-ready pure Python, pytest and Ruff.

**Spec:** The user-provided ChessBeacon production architecture master prompt, Phase 2.

## Global Constraints

- Preserve Python 3.11 compatibility, tabs and Ruff's 110-character line limit.
- Do not import NVDA, wx, concrete network transports or engine services into application contracts.
- Preserve existing `controller.commands` and `controller.interaction_mode` import paths during migration.
- Keep authoritative source, analysis branch and temporary engine preview distinct.
- Do not add a reducer framework or mutate authoritative state from snapshot types.

## Review Focus

- Canonical application types must have one implementation; compatibility modules only re-export.
- `PositionRef` identity must include source and cursor IDs; FEN alone is never an identity.
- A workspace snapshot contains exactly one displayed position, separate from its source reference.
- Preview navigation leaves source and analysis branch state unchanged.
- Existing View/Analyze/Play authorization and restoration behavior remains intact.

---

### Task 1: Establish the application package and canonical interaction modes

**Files:**
- Create: `accessible_lichess/application/interaction_mode.py`
- Modify: `accessible_lichess/controller/interaction_mode.py` (compatibility re-export)
- Modify: `nvda_integration.py` (import canonical application mode)
- Test: `tests/unit/test_interaction_mode.py`

- [x] Move `InteractionMode`, `InteractionModeState`, and historical move predicate to the application package.
- [x] Re-export the same objects through the existing controller module.
- [x] Test both import paths resolve to the same types and preserve authorization behavior.

### Task 2: Put command contracts in the application package

**Files:**
- Create: `accessible_lichess/application/commands.py`
- Modify: `accessible_lichess/controller/commands.py` (compatibility re-export)
- Modify: `nvda_integration.py` (import canonical application commands)
- Test: `tests/unit/test_commands.py`

- [x] Move command parsing, `BoardCommand`, `CommandResult` and the `CommandExecution` alias without changing grammar.
- [x] Preserve the old controller import path and `succeeded`/`error` accessors.
- [x] Exercise command outcome and single-dispatch behavior through the application module.

### Task 3: Add immutable workspace and position boundary models

**Files:**
- Create: `accessible_lichess/application/workspace.py`
- Test: `tests/unit/test_workspace_contracts.py`

- [x] Define `SourceIdentity`, `PositionRef`, `DisplayPosition`, `WorkspaceSnapshot`, `WorkspaceEvent`, and event/display-kind enums.
- [x] Validate nonempty identities, nonnegative revisions and valid focused-square coordinates.
- [x] Test source/display separation, single display value, event/snapshot revision matching, and rejected invalid models.

### Task 4: Pin state-transition invariants and document the boundary

**Files:**
- Modify: `tests/unit/test_analysis_modes.py`
- Modify: `tests/unit/test_engine_variation.py`
- Modify: `docs/architecture.md`, `docs/analysis_modes.md`
- Create: `docs/adr/0001-modular-monolith-workspace-state.md`

- [x] Extend tests for repeated mode selection, source changes, and preview isolation where current tests leave gaps.
- [x] Document the new application contracts and compatibility import paths.
- [x] Record state ownership, source adapters, fair-play checks, job identity, migration and package compatibility in the ADR.
- [x] Run focused tests and Ruff before marking the phase complete.

### Task 5: Verify Phase 2 contracts

- [x] Run `python -m pytest` → 577 passed.
- [x] Run `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` → passed.
- [x] Run `scons` and `python scripts/validate_addon_package.py` → passed.
- [x] Update the architecture inventory and this plan with exact results.
