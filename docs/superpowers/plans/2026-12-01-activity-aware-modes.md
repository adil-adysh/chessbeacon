# ChessBeacon Activity-Aware Modes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make ChessBeacon resolve appropriate modes and actions from the active source, preserve navigation and per-position branches, and enforce policy uniformly across input paths.

**Architecture:** Keep `BoardWorkspaceSession`, `AnalysisModeCoordinator`, `PolicyService`, source adapters and owning game sessions authoritative for their current responsibilities. Add source-aware mode intent and a separate hypothetical-edit capability; keep readiness distinct from mode, and keep wx/NVDA adapters thin.

**Tech Stack:** Python 3.11+, pytest, Ruff, python-chess (vendored), wx/NVDA adapters, SCons packaging.

**Spec:** `docs/superpowers/specs/2026-12-01-activity-aware-modes-design.md`

## Global Constraints

- Preserve offline-first behavior and the existing `accessibleLichess` IDs and import paths.
- Use bundled python-chess as the sole chess-rules implementation.
- Never perform blocking network, engine, parsing or unbounded work on the NVDA UI thread.
- Lichess remains authoritative for online moves, clocks and results.
- Engine recommendations remain denied for active competitive games, correspondence, local human-versus-human games and unknown account activity.
- Hypothetical branches never mutate authoritative session, PGN, online or spectator state.
- Preserve keyboard-only operation, text-control typing, focus restoration and existing user data.

## Review Focus

- A history boundary failure must preserve Analyze mode, branch, focus and any still-valid work.
- Two sources with the same FEN must not share a branch, job or authorization by accident.
- Unknown account activity must block engine and spectator-branch assistance while ordinary navigation remains enabled.
- A delayed result after source, policy, position or workspace change must not be shown or applied.
- A paused/resumed session and an online session awaiting its first snapshot must report Play intent without accepting an unready real move.

---

### Task 1: Source-aware capabilities and mode resolution

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/policies/capabilities.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/policies/service.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/interaction_mode.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/analysis_modes.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/position_sources.py`
- Test: `tests/unit/test_policy_service.py`, `tests/unit/test_analysis_modes.py`, `tests/unit/test_position_sources.py`

**Interfaces:**
- Consumes: existing `PolicyRequest`, `PolicyDecision`, `PositionReader`, `GameContext` and `InteractionMode` contracts.
- Produces: `Capability.BOARD_INSPECTION`, `Capability.SOURCE_HISTORY_NAVIGATION`, `Capability.HYPOTHETICAL_BRANCH_EDITING`, `PolicyAction.HYPOTHETICAL_BRANCH_EDITING`, and a `PositionReader` policy-context/capability contract used by Tasks 2–3.

- [x] **Step 1: Write failing policy tests** for navigation without engine access, branch editing without an engine, active competitive source denial, spectator denial for active or unknown account activity, and unchanged account-wide engine restrictions.
- [x] **Step 2: Run** `python -m pytest tests/unit/test_policy_service.py tests/unit/test_analysis_modes.py tests/unit/test_position_sources.py -q`; confirm failures are missing/incorrect capability decisions.
- [x] **Step 3: Implement** `PolicyService.evaluate(PolicyRequest)` decisions for `HYPOTHETICAL_BRANCH_EDITING` separately from `ENGINE_ANALYSIS`; deny branch editing for `ACTIVE_COMPETITIVE_GAME` and `CORRESPONDENCE_GAME`, and deny `LIVE_SPECTATOR` branch editing when account activity is active or unknown. Add typed `policy_context: GameContext` and `capabilities: frozenset[Capability]` properties to source readers/adapters. Preserve engine request and owning-session move checks.
- [x] **Step 4: Verify** the targeted tests pass, including existing unknown-account, correspondence, local-human and paused-engine-practice cases. Added coverage also keeps engine recommendations unavailable for a completed local human-versus-human session while retaining freeform and engine-opponent practice access.

### Task 2: Activity/source lifecycle defaults and readiness

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/board_workspace.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/workspace_dialog.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/spectator_dialogs.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/controller.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/lichess/online_session.py` only if synchronization readiness is not already represented
- Test: `tests/unit/test_board_workspace.py`, controller/source tests, focused workspace/spectator tests

**Interfaces:**
- Consumes: Task 1 source policy/capabilities.
- Produces: `resolve_default_mode(intent: InteractionMode, *, can_play: bool, can_analyze: bool) -> InteractionMode` and `BoardWorkspaceSession.set_position_source(..., default_mode: InteractionMode)` as the validated source-transition path. `can_play` means the source has a Play owner, not that a move is immediately ready.

- [x] **Step 1: Write failing tests** for pure activity default resolution, source replacement, offline source ownership, paused practice, and online View-only history with return-to-live Play restoration.
- [x] **Step 2: Run** focused tests and confirm the resolver/replacement/history regressions fail before implementation.
- [x] **Step 3: Implement** source activation as resolve → authorize → invalidate incompatible work → install source/mode → publish snapshot. Use `resolve_default_mode` before cleanup. Keep offline paused/error sessions in Play; pass View as the online default until the first authoritative snapshot is accepted, then resolve Play; reject real moves until the source owner reports readiness.
- [x] **Step 4: Verify** mode/default logic and session-owned move checks with pure-Python fakes. Actual NVDA focus and announcements remain in the manual checklist, which could not run because NVDA exposed no targetable window.

### Task 3: History navigation, persistent branches and input parity

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/board_workspace.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/workspace_dialog.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/spectator_dialogs.py`
- Test: `tests/unit/test_board_workspace.py`, `tests/unit/test_analysis_modes.py`, `tests/unit/test_position_sources.py`, relevant UI adapter tests

**Interfaces:**
- Consumes: source identity and branch capability from Tasks 1–2.
- Produces: `AnalysisModeCoordinator.activate_source_position() -> AnalysisBranch`, which selects the registered branch for the current source position without changing mode or announcing it; `BoardWorkspaceSession._navigate_source` preflights `HistoryState` and uses that operation after a successful cursor move.

- [x] **Step 1: Write failing tests** for Analyze history movement, branch restoration after moving away and back, boundary failure state preservation, return-to-live restoration, live-update branch isolation, and invalid branch-move cleanup.
- [x] **Step 2: Run** focused tests; assert source cursor, branch cursor, displayed position, mode and pending-work state separately.
- [x] **Step 3: Implement** boundary preflight using `HistoryState.can_previous`, `can_next`, `can_return_to_live`, and cursor indices. On a valid move, call `_before_branch_change`, move source history, then call `AnalysisModeCoordinator.activate_source_position()` when Analyze remains authorized; on a boundary or policy denial, retain displayed state and work.
- [x] **Step 4: Verify** source moves remain owner-routed; square and typed offline moves share the same workspace submit path. NVDA interaction parity remains unverified because the app window was unavailable.

### Task 4: Documentation, full validation and delivery evidence

**Files:**
- Modify: `README.md`, `docs/architecture.md`, `docs/analysis_modes.md`, `docs/keyboard_commands.md`, `docs/ui_navigation.md`, `docs/engine_integration.md`, accessibility checklist as needed
- Test/build: repository-supported validation commands

**Interfaces:**
- Consumes: the completed behavior and policy contracts from Tasks 1–3.
- Produces: synchronized user guidance and evidence for the final work report.

- [x] **Step 1: Update docs** to describe source-aware defaults, readiness, separate hypothetical/engine permissions, Analyze history navigation and live return semantics.
- [x] **Step 2: Run** repository validation: 732 pytest tests, Ruff, architecture check, SCons build and package validator all pass.
- [x] **Step 3: Review the diff** for product scope, policy boundaries, generated artifacts, stale docs and preserved user changes.
- [ ] **Step 4: Complete manual NVDA acceptance** for focus, labels, announcements, key/text separation, offline Play, PGN history, spectator analysis and live return. Attempted after user approval, but Windows app inventory reported no NVDA window and the installed launcher failed to expose one. Report the entire manual checklist as unverified.

## Self-review

- **Spec coverage:** Tasks 1–4 cover PR-01 through PR-10 and INV-01 through INV-15 from the supplied requirements; Task 3 owns cursor/branch identity and Task 2 owns synchronization readiness.
- **Step scan:** Each task has failing tests first, a targeted red run, a bounded implementation step and a green verification step; full repository validation is Task 4.
- **Type consistency:** Existing `PositionRef`, `WorkspaceSnapshot`, `PolicyRequest`, `PolicyService`, `BoardWorkspaceSession` and `AnalysisModeCoordinator` remain the integration points; exact new names should follow adjacent contracts after tests identify the narrow interface.
- **Review focus:** All five listed failure classes have explicit tests in Tasks 1–3.
- **Proportion:** The plan stays shorter than the supplied requirements and leaves function bodies to implementation.
