# Post-Merge Architecture Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Integrate existing position sources into production workspaces, centralize shared engine analysis orchestration, and make navigation and spectator-preview behavior explicit and regression-tested.

**Architecture:** Keep authoritative chess, online, offline, PGN, spectator, engine, and policy state in their current owners. Give `BoardWorkspaceSession` explicit reader/navigation/move-submission interfaces backed by thin source adapters, and move shared async analysis request/result decisions into a wx-free application orchestrator that continues using `AnalysisJobManager`, existing engine services, and `PolicyService`.

**Tech Stack:** Python 3.11+, existing dataclass/protocol contracts, bundled python-chess, pytest, Ruff, Pyright, SCons, and the architecture checker.

**Spec:** User-provided ChessBeacon Post-Merge Architecture Hardening brief, read from the referenced attachment.

## Global Constraints

- Preserve offline behavior, installed add-on identity, existing public APIs where practical, and the current documented View/Analyze/Play behavior.
- Do not mutate or overwrite other worktrees; work only on `codex/post-merge-architecture-hardening` based on `370ecac`.
- Keep NVDA/wx imports and all engine/network I/O out of application modules and off the UI thread.
- Preserve session-owned move validation, account-wide fair-play policy, source identity, cursor identity, live authoritative state, and stale-result rejection.
- Do not edit vendored python-chess or claim native NVDA success from headless checks.

## Review Focus

- A move attempted at a historical or stale source position must be rejected by its session owner; add adapter-to-session integration coverage to the source integration task.
- A source replacement or cursor advance during analysis must invalidate callbacks even when the FEN is unchanged; add lifecycle tests to the orchestrator task.
- A result delivered after cancellation, policy revision, workspace close, or competing workspace start must not appear or mutate a branch; cover each in orchestrator tests.
- Navigation failure at the first/last position must still follow the documented transition to View; add source-boundary tests for PGN, spectator, offline, and online where history applies.
- Pinned spectator views and valid engine-preview origins must survive unrelated live updates without focus or speech changes; test update and explicit navigation transitions in the spectator task.

---

## File Map

- `application/board_workspace.py`: own explicit source port bindings and command routing decisions.
- `application/position_sources.py`: keep thin wrappers over authoritative sessions and expose consistent identity/history/move operations.
- `ui/workspace_dialog.py`, `ui/spectator_dialogs.py`: compose adapters, marshal their changes to wx, and render snapshots.
- `application/analysis_orchestrator.py` (or a focused extension of existing application analysis modules): own shared request lifecycle and result acceptance without wx/NVDA dependencies.
- `tests/unit/test_position_sources.py`, `tests/unit/test_board_workspace.py`, `tests/unit/test_analysis_orchestrator.py`, `tests/unit/test_spectator_session.py`: pin source integration, lifecycle, boundary, and retention behavior.
- `docs/analysis_modes.md`, `docs/architecture.md`, `docs/architecture_inventory.md`, `docs/nvda_accessibility_test_checklist.md`: document contracts, state owners, evidence, and remaining manual acceptance.

## Tasks

### Task 1: Integrate source adapters into workspace navigation

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/board_workspace.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/position_sources.py` only where a missing port method is demonstrated
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/workspace_dialog.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/spectator_dialogs.py`
- Test: `tests/unit/test_position_sources.py`, `tests/unit/test_board_workspace.py`, related session tests

**Interfaces:**
- Consume `PositionReader`, `HistoryNavigator`, `MoveSubmitter`, `PositionRef`, `HistoryState`, `SourceIdentity` from `application.position_sources` and `.workspace`.
- `BoardWorkspaceSession` receives a source reader and optional history/move ports; it exposes the current source reference and routes source-navigation/move commands only through the supplied owner.
- UI adapters subscribe/unsubscribe at workspace lifecycle boundaries and render the resulting immutable position reference on the wx thread.

- [x] Add regression tests for production composition, stable source/cursor identity, adapter-driven navigation, listener cleanup, and move delegation/rejection.
- [x] Integrate PGN review and spectator/broadcast navigation first while preserving independent cursor/live-follow ownership.
- [x] Integrate offline and online sources only through their session-owned move APIs and authoritative snapshots; keep controller compatibility behavior.
- [x] Run focused source, workspace, offline, online, and spectator tests.

### Task 2: Extract shared analysis request orchestration

**Files:**
- Create or modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/analysis_orchestrator.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/workspace_dialog.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/spectator_dialogs.py`
- Test: `tests/unit/test_analysis_orchestrator.py` and existing analysis-job/engine tests

**Interfaces:**
- Reuse `AnalysisJobManager`, existing engine controller/exploration service, typed source identity/position references, and `PolicyService`; do not add a scheduler or policy authority.
- Inject engine request operations, source-position/policy readers, and a UI result dispatcher. Return typed accepted/rejected/cancelled outcomes and immutable result envelopes.
- Both dialogs delegate request creation, cancellation, callback identity validation, and stale-result rejection to the same application implementation; each retains source-specific rendering and announcements.

- [x] Add fake-driven tests for acceptance, cancellation, late callbacks, and policy revision; rely on existing job-manager, engine-controller and exploration suites for workspace competition, source invalidation, failures and staged MultiPV continuation.
- [x] Extract common search start/cancel/result acceptance and exploration dispatch/identity checks while retaining wx marshaling in dialogs and engine-resource cleanup in existing services.
- [x] Verify policy and ticket checks are at least as strong as the duplicated dialog checks before removing old paths.
- [x] Run focused orchestrator, job-manager, engine-controller, exploration, and workspace tests.

### Task 3: Specify and test navigation mode semantics

**Files:**
- Modify: `tests/unit/test_board_workspace.py` and source-specific navigation tests
- Modify: `docs/analysis_modes.md`, `docs/architecture.md`, `docs/architecture_inventory.md`

- [x] Add first/last PGN-boundary tests showing navigation is attempted after Analyze transitions to View and failure leaves the user in View.
- [x] Cover spectator and online history boundaries in their adapter tests; offline uses the compatibility controller path because its adapter intentionally has no history port.
- [x] Preserve the established contract from `docs/analysis_modes.md`; document why navigation does not wait for source success before leaving Analyze.
- [x] Verify historical online positions still cannot submit real moves.

### Task 4: Verify spectator update and engine-preview retention

**Files:**
- Modify: `tests/unit/test_spectator_session.py`, `tests/unit/test_analysis_modes.py`, and any directly relevant source/view-state test
- Modify production code only if a demonstrated invariant fails
- Modify: `docs/nvda_accessibility_test_checklist.md` if the manual scenario set changes

- [x] Test live update while following live, while history is pinned, and while an engine continuation is displayed.
- [x] Test explicit history navigation and Return to Live; existing analysis-mode tests cover branch restoration.
- [ ] Native focus and speech assertions remain manual; headless tests verify viewed-position notifications and preview source identity only.
- [x] No headless model invariant failed, so no retention behavior change was needed.

### Task 5: Document findings, ownership, and verification

**Files:**
- Modify: `docs/architecture.md`, `docs/architecture_inventory.md`, `docs/analysis_modes.md`, `docs/nvda_accessibility_test_checklist.md`

- [x] Update before/after dependency flow and state ownership from observed production composition.
- [x] Record verified, disproven, and residual findings with test evidence and exact native NVDA scenarios still pending.
- [x] Run the full pytest, Ruff, Pyright, architecture check, SCons, package validator, and `git diff --check`.
- [x] Confirm final branch/worktree state and report exact results without claiming unrun native NVDA behavior.
