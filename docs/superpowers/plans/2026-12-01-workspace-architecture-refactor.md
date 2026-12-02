# ChessBeacon Workspace Architecture Refactor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make source transitions, capability presentation, and protected command execution flow through explicit application contracts while keeping session, policy, engine, and UI ownership clear.

**Architecture:** Keep `BoardWorkspaceSession`, `AnalysisModeCoordinator`, `PolicyService`, source adapters, and owning sessions as the existing authorities. Add one immutable incoming-source binding contract and a presentation-only availability snapshot; make wx dialogs compose these contracts instead of deciding mode and capability semantics independently. Keep all fresh authorization checks at execution boundaries.

**Tech Stack:** Python 3.11+, dataclasses and protocols, bundled python-chess, pytest, Ruff, Pyright, SCons, and the architecture checker.

**Spec:** User-provided “ChessBeacon — Product Requirements and Invariants” and “Activity-Aware Modes, Navigation and Policy Enforcement Refactor”; repository contracts in `docs/architecture.md`, `docs/analysis_modes.md`, and `docs/engine_integration.md`.

## Global Constraints

- Preserve offline-first behavior, NVDA add-on ID/import paths, PGN formats, and current user data.
- Use bundled python-chess as the sole chess-rules implementation.
- Keep NVDA/wx imports in UI adapters and keep network, engine, and blocking work off the UI thread.
- Keep `PolicyService` the single authorization authority; UI availability is a projection and never grants access.
- Keep offline/online sessions authoritative for real moves; hypothetical branches never mutate sessions, PGN, or spectator streams.
- Deny engine assistance for active competitive games, correspondence, local human-versus-human games, and unknown account activity.
- Bind delayed engine results to workspace, source, position, policy revision, and job generation.
- Preserve keyboard-only operation, focus, square naming, text-control typing, and concise NVDA announcements.

## Review Focus

- Replacing a PGN or online source with a new offline engine game must select Play from the incoming session even when the prior source was View, PGN, or online.
- A failed or unauthorized source transition must preserve the old source, mode, branch, focus, command text, and unrelated work.
- A policy change without source replacement must clear prohibited results while leaving ordinary navigation and any still-authorized branch editing available.
- Active online history must remain non-writable; only a synchronized live source may return to Play.
- A callback arriving after source replacement, position change, policy change, cancellation, or workspace close must not display results or mutate branch state.

---

## File Map

- `application/workspace.py`: immutable workspace/source binding and availability snapshot contracts.
- `application/board_workspace.py`: source replacement transaction and shared semantic command path.
- `application/analysis_modes.py`: default-mode resolution, authorization reconciliation, and branch ownership.
- `application/position_sources.py`: source identity, intent, readiness, history, and move-owner adapters.
- `controller/controller.py`: retain chess-controller data-source behavior; do not let it become a second interaction-mode authority.
- `ui/workspace_dialog.py`, `ui/spectator_dialogs.py`: compose incoming bindings, apply wx control/speech projections, and marshal notifications.
- `ui/analysis_workspace_view.py` (new only if the shared presenter has independent behavior): shared analysis list/status projection; no policy decisions.
- `tests/unit/test_workspace_contracts.py`, `test_board_workspace.py`, `test_analysis_modes.py`, `test_position_sources.py`, `test_commands.py`, and `test_architecture_boundaries.py`: contract and regression coverage.
- `docs/architecture.md`, `docs/analysis_modes.md`, `docs/keyboard_commands.md`, and `docs/nvda_accessibility_test_checklist.md`: updated contracts and acceptance evidence.

## Delivery Shape

Complete this as one follow-up branch and draft PR, with the phases below as reviewable checkpoints and commits. Start from an updated `main` only after PR #11's remaining NVDA acceptance is recorded and its integration path is resolved. Do not merge or publish a release as part of this plan.

### Phase 0: Baseline the current behavior

**Files:** no product-code changes; record evidence in the follow-up PR description and acceptance checklist.

- [ ] Confirm PR #11's latest head and CI status; record its base/head SHAs before starting the follow-up branch.
- [ ] Under NVDA, verify the built PR #11 add-on starts a new engine-opponent game in Play without typing `play`; confirm turn ownership and retry behavior if the engine is unavailable.
- [ ] Record which remaining source/history/focus checks are unavailable; do not count this plan as a substitute for native NVDA evidence.
- [ ] Create the follow-up branch from the updated base after PR #11 is resolved; keep the existing draft PR unchanged.

**Exit check:** the current Play-default fix has a real NVDA observation or is explicitly recorded as pending, and the new branch has a clean, known base.

### Phase 1: Make source replacement an application transaction

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/workspace.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/board_workspace.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/analysis_modes.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/position_sources.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/workspace_dialog.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/spectator_dialogs.py`
- Test: `tests/unit/test_workspace_contracts.py`, `test_board_workspace.py`, `test_analysis_modes.py`, `test_position_sources.py`

**Interfaces:**
- Add `WorkspaceSourceBinding`, a frozen dataclass carrying `reader`, optional `history_navigator`, optional `move_submitter`, `default_mode_intent: InteractionMode`, and `play_ready: bool`.
- Replace positional source arguments with `BoardWorkspaceSession.set_position_source(binding: WorkspaceSourceBinding, *, on_position_changed: Callable[[BoardCommand, PositionRef, bool], None] | None) -> None`.
- Add `AnalysisModeCoordinator.resolve_source_mode(intent: InteractionMode, *, play_ready: bool, can_analyze: bool) -> InteractionMode`. This is a pure default resolver; `set_mode` and `replace_source` still recheck live permissions.
- Source adapters expose `default_mode_intent` and `play_ready`; offline readiness comes from session status/writability, and online readiness requires synchronized live ownership.

- [ ] **Step 1: Write failing source-binding tests** for offline human/engine Play, freeform Analyze, PGN Analyze/View fallback, spectator Analyze/View fallback, online unsynchronized View, synchronized live Play, and paused offline Play.
- [ ] **Step 2: Verify red** with `python -m pytest tests/unit/test_workspace_contracts.py tests/unit/test_board_workspace.py tests/unit/test_analysis_modes.py tests/unit/test_position_sources.py -q`.
- [ ] **Step 3: Implement binding and preflight** so source identity, readiness, requested intent, and mode are validated before existing work is cancelled or source state is replaced. A rejected binding leaves the prior workspace snapshot and branch intact.
- [ ] **Step 4: Adapt both dialogs** to construct the binding from their incoming source and keep only wx focus/render/speech responsibilities.
- [ ] **Step 5: Verify green** with the focused command above and `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`.
- [ ] **Step 6: Commit** `refactor: make source replacement transactional`.

### Phase 2: Derive one workspace availability projection

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/workspace.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/analysis_modes.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/policies/service.py` only if a missing reason-bearing decision is demonstrated
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/workspace_dialog.py`, `ui/spectator_dialogs.py`
- Test: `tests/unit/test_workspace_contracts.py`, `test_analysis_modes.py`, `test_policy_service.py`

**Interfaces:**
- Add frozen `WorkspaceAvailability` with source identity, source position identity/revision, policy revision, current mode, enabled operation set, and stable denial reasons.
- Add `BoardWorkspaceSession.availability() -> WorkspaceAvailability`; it is for rendering and help text only.
- Keep execution entry points calling `PolicyService` and the owning session again. Do not authorize a command from an availability snapshot.

- [ ] **Step 1: Write failing tests** for navigation available without engine access, history available on read-only sources, hypothetical editing separate from engine access, real moves requiring Play and source writability, and active/unknown account policy changes.
- [ ] **Step 2: Verify red** with `python -m pytest tests/unit/test_workspace_contracts.py tests/unit/test_analysis_modes.py tests/unit/test_policy_service.py -q`.
- [ ] **Step 3: Implement the projection** from the active source, current mode/readiness, and fresh policy decisions. Return reason codes alongside denied actions; keep the object immutable.
- [ ] **Step 4: Update UI control state and help** in both dialogs from this projection; retain action-boundary checks and actionable announcements.
- [ ] **Step 5: Verify green** with the focused command, Ruff, and `python -m pyright addon/globalPlugins/accessibleLichess/accessible_lichess/application`.
- [ ] **Step 6: Commit** `refactor: derive workspace availability from source and policy`.

### Phase 3: Finish routing protected actions through semantic commands

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/board_workspace.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/commands.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/application/position_sources.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/game_controller.py` only for session-boundary checks
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/workspace_dialog.py`, `ui/spectator_dialogs.py`
- Test: `tests/unit/test_board_workspace.py`, `test_commands.py`, `test_game_controller.py`, `test_position_sources.py`

**Interfaces:**
- Extend the existing `BoardCommand`/`BoardWorkspaceSession.dispatch()` path for protected real-move and hypothetical-move requests; do not add a second dispatcher.
- Keep source-specific execution behind `MoveSubmitter`; offline and online sessions remain the only real-move owners.
- Keep engine-opponent `play()` distinct from engine-recommendation `analysis()`.

- [ ] **Step 1: Add parity tests** showing square activation and typed SAN/UCI resolve to the same command outcome, policy reason, and source-owner request.
- [ ] **Step 2: Add bypass tests** for historical online position, spectator/PGN real move, offline View mode, stale source revision, pending online confirmation, and unauthorized branch edit.
- [ ] **Step 3: Verify red** with `python -m pytest tests/unit/test_board_workspace.py tests/unit/test_commands.py tests/unit/test_game_controller.py tests/unit/test_position_sources.py -q`.
- [ ] **Step 4: Route UI events through the shared command path**; preserve command text, focus, and source state after rejection.
- [ ] **Step 5: Verify green** with the focused command and the architecture checker.
- [ ] **Step 6: Commit** `refactor: unify protected workspace command routing`.

### Phase 4: Reduce duplicated dialog policy and presentation code

**Files:**
- Create only if the tests identify shared behavior: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/analysis_workspace_view.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/workspace_dialog.py`, `ui/spectator_dialogs.py`
- Test: `tests/unit/test_ui_presentation_boundaries.py`, plus focused controller/presentation tests

**Interfaces:**
- `AnalysisWorkspaceView` consumes immutable `WorkspaceAvailability`, active branch result, and temporary line state; it produces labels/list entries/selection state for a dialog to apply.
- The view helper owns no `PolicyService`, source, engine, worker, or chess-state mutation.
- Leave genuinely source-specific announcements and wx layouts in their dialogs; do not split files only to reduce line count.

- [ ] **Step 1: Add tests** that switching branches refreshes candidate entries, engine denial clears candidate/preview presentation, hypothetical denial restores source presentation, and ordinary source navigation retains focus.
- [ ] **Step 2: Verify red** with the selected presentation tests.
- [ ] **Step 3: Extract only behavior duplicated by both dialogs** into the view helper; keep cleanup ownership of engine services explicit.
- [ ] **Step 4: Verify green** with `python -m pytest tests/unit/test_ui_presentation_boundaries.py tests/unit/test_analysis_modes.py -q` and Ruff.
- [ ] **Step 5: Commit** `refactor: share analysis workspace presentation projection`.

### Phase 5: Clarify remaining controller mode ownership and document the final boundary

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/controller.py` only if the audit proves a source-mode decision remains duplicated
- Modify: `scripts/check_architecture.py`, `tests/unit/test_architecture_boundaries.py`
- Modify: `docs/architecture.md`, `docs/analysis_modes.md`, `docs/keyboard_commands.md`, `docs/nvda_accessibility_test_checklist.md`

**Interfaces:**
- Keep `InteractionMode` as the sole user interaction mode.
- Keep `AppMode` only for controller data-source behavior that remains necessary; document it as distinct from interaction mode and do not collapse it into a wider enum.
- Add architecture checks against UI-owned source/mode decisions, stale permission caches, direct real-move calls, and worker-to-wx mutation.

- [ ] **Step 1: Add architecture assertions** for transactional source binding, no direct UI authorization grant, owner-routed real moves, and application/UI import direction.
- [ ] **Step 2: Audit all `AppMode` references**; remove only references proven redundant after source binding is canonical, retaining compatibility exports where public callers depend on them.
- [ ] **Step 3: Update docs** to state state-owner boundaries, source binding lifecycle, the availability projection's presentation-only role, and the exact meaning of `AppMode` if retained.
- [ ] **Step 4: Run complete verification:** `python -m pytest`, `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`, `python scripts/check_architecture.py --base-ref origin/main`, `python -m pyright addon/globalPlugins/accessibleLichess/accessible_lichess/application`, `scons`, and `python scripts/validate_addon_package.py`.
- [ ] **Step 5: Complete manual NVDA acceptance** for first engine-game startup, pause/retry, PGN branch navigation, spectator analysis/live return, focus/speech, text-control key scoping, and unload/reload. Record unavailable live/account scenarios as unverified.
- [ ] **Step 6: Commit** `docs: record workspace architecture contracts`; confirm clean worktree, PR diff, CI status, and base/head SHAs. Keep the PR draft until review and acceptance are complete.

## Self-review

- **Coverage:** Source identity/readiness and mode defaults map to PR-01/07 and INV-02/06/10. Availability and denial reasons map to PR-02/08/10 and INV-03/04/11/15. Command parity/owner routing map to PR-06/09 and INV-01/02/10/11/12. Presentation and architecture checks map to PR-10 and INV-08/09/13/14.
- **Review focus:** Each of the five failure classes above has explicit tests in Phases 1–3 or a manual NVDA case in Phase 5.
- **Ownership:** `PolicyService` remains authoritative; `WorkspaceAvailability` is display-only; sessions own authoritative moves; application owns command meaning; UI owns wx and speech effects.
- **Scope:** No new runtime dependency, database, engine, alternate policy authority, or broad file split is planned. Source-specific behavior remains in source adapters and owning sessions.
- **Delivery:** The phases are sequential checkpoints inside one follow-up branch/PR, consistent with the established preference for one reviewable cross-cutting change. Each checkpoint has its own focused regression and commit.
