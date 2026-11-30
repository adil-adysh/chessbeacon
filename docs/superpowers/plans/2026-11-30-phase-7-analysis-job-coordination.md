# Phase 7 Analysis Job Coordination Implementation Plan

> **For agentic workers:** Use the native in-session execution method already requested by the user. Track tasks with checkbox syntax and use test-first changes.

**Goal:** Give every engine analysis request one application-level identity and lifecycle contract across ordinary searches, branch analysis and staged MultiPV exploration.

**Architecture:** Add a pure-Python `AnalysisJobManager` in the application layer to own job identity, generation, workspace/source metadata, authorization context, cancellation and completion state. Existing engine services remain responsible for UCI process ownership, serialization, timeouts and resource cleanup; callers invalidate tickets before asking those services to stop work.

**Tech Stack:** Python 3.11+, dataclasses, enums, threading locks, pytest, Ruff, existing `EngineService` and `EngineExplorationService`.

**Spec:** Phase 7 in the user-provided `ChessBeacon: Production Architecture Refactoring` master prompt.

## Global Constraints

- Keep Python 3.11+ compatibility and the existing NVDA add-on identity.
- Do not import wx, NVDA APIs or concrete HTTP transports into `application`.
- Keep all engine and network I/O off the NVDA UI thread.
- Keep one shared UCI process where already configured; do not add engine processes or external dependencies.
- Preserve offline-first behavior and existing service-level policy checks.
- Do not claim NVDA runtime validation from headless tests.
- Do not commit, push, merge or publish without authorization.

## Review Focus

- A canceled callback arriving after a newer request from the same FEN must be rejected by job identity and generation.
- A second workspace using the shared engine service must invalidate the first workspace's result immediately.
- Policy revision changes and source navigation must reject queued results before presentation.
- Workspace close and add-on shutdown must invalidate owned jobs before engine cleanup begins.
- Exploration timeout, engine failure and cancellation must reach terminal states without leaving a job active or leaking the shared engine slot.

## File Map

- `application/analysis_jobs.py`: immutable job tickets and thread-safe manager state transitions.
- `engine/controller.py`: register and validate ordinary search jobs while retaining execution-time policy checks.
- `engine/exploration.py`: register one parent job for each staged exploration and validate its final result.
- `nvda_integration.py`: compose one manager beside the shared engine service, pass it to the spectator workspace, and manage direct branch-analysis jobs.
- `application/analysis_result_fence.py`: remove or reduce the old search-ID-only fence after all consumers use the manager.
- `tests/unit/test_analysis_job_manager.py`, `tests/unit/test_engine_controller.py`, `tests/unit/test_engine_exploration.py`: lifecycle and integration regressions.
- `docs/engine_integration.md`, `docs/architecture.md`, `docs/architecture_inventory.md`, this plan: describe the implemented ownership and verification.

## Tasks

### Task 1: Define the application job contract

**Files:** Create `application/analysis_jobs.py`; create `tests/unit/test_analysis_job_manager.py`.

**Interface:** `AnalysisJobManager.begin(workspace_id, source_identity, source_position_id, authorization_context, *, policy_revision=None, job_id=None) -> AnalysisJobTicket`; `is_current(ticket) -> bool`; `accept_result(ticket, *, authorized, source_current, successful=True) -> bool`; `cancel(ticket) -> bool`; `cancel_workspace(workspace_id) -> AnalysisJobTicket | None`; `status(job_id) -> AnalysisJobSnapshot | None`; `close() -> None`.

- [x] Write tests for ticket metadata, monotonic generation, one active shared-engine job, supersession, stale completion, cancellation, workspace cancellation, completion state, close, and bounded terminal history.
- [x] Run `python -m pytest tests/unit/test_analysis_job_manager.py`; confirm the new API tests fail because the module does not exist.
- [x] Implement immutable ticket/snapshot models and lock-protected transitions. `cancel()` only invalidates; engine cleanup remains a caller operation.
- [x] Re-run the manager tests and confirm they pass.

### Task 2: Integrate ordinary searches and staged exploration

**Files:** Modify `engine/controller.py`, `engine/exploration.py`; test `test_engine_controller.py` and `test_engine_exploration.py`.

**Interface:** Constructors accept an optional shared manager and workspace/source identities. Each accepted request stores its ticket and policy revision. Result acceptance requires a current ticket, current source position and current authorization. Cancellation invalidates the ticket before calling `stop_analysis` or the exploration service's existing cleanup.

- [x] Add failing regressions for a canceled same-FEN callback, policy revocation during a search, a competing workspace, source navigation, exploration cancel/timeout/error, and stale MultiPV completion.
- [x] Run the focused tests and confirm each fails for missing manager integration.
- [x] Integrate manager tickets without moving engine I/O or changing the shared `EngineService` resource lifecycle.
- [x] Re-run the focused tests and the complete pytest suite.

### Task 3: Integrate direct branch searches and workspace lifecycle

**Files:** Modify `nvda_integration.py`, `application/analysis_result_fence.py`, relevant workspace tests.

**Interface:** `ChessDialog` creates the manager beside its shared `EngineService`; `WatchGameDialog` receives the same manager with a distinct workspace ID. Branch searches and exploration requests include workspace ID, source identity, source-position ID, context and policy revision. Closing a workspace invalidates its ticket before stopping its engine work. Global engine shutdown closes the manager before engine cleanup.

- [x] Add a failing callback regression showing a branch result queued before workspace close is rejected.
- [x] Replace both dialog search-ID-only result fences with manager ticket checks; preserve UI-thread marshaling through `wx.CallAfter`.
- [x] Add a two-workspace test using the same manager to prove the old result cannot overwrite a newer result.
- [x] Verify cancellation state and engine resource cleanup remain distinct operations.
- [x] Run focused workspace, engine and exploration tests.

### Task 4: Verify, document and close Phase 7

**Files:** Update `docs/engine_integration.md`, `docs/architecture.md`, `docs/architecture_inventory.md`, and this plan.

- [x] Run the full pytest suite, Ruff, source compilation, SCons, package validation and `git diff --check`.
- [x] Record exact evidence and keep NVDA runtime scenarios explicitly unverified.
- [x] Confirm no direct result path bypasses the manager and no unbounded job history or worker queue was introduced.

## Review follow-up

- Important: stale source identity during search registration or result delivery now cancels the ticket; the owner clears its active job and stops the corresponding search. Regressions assert both cancellation state and engine cleanup.
- Important: ordinary and both direct-branch callbacks use the shared `analysis_result_matches_ticket` predicate to match returned FEN and position IDs with the captured request and current source/context/policy identity.
- Resolved follow-up: a current engine-originated `AnalysisStatus.CANCELLED` result is recorded as a distinct cancelled completion and diagnostic instead of `FAILED`; owner cancellation still invalidates the ticket before engine cleanup. A controller regression covers the result-to-manager path. Targeted lifecycle tests passed (**46 passed**); final whole-repository verification after this correction is recorded in `docs/architecture_inventory.md`.
- Final verification: Python 3.13.17; `python -m pytest` 664 passed; `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` passed; 71 non-vendor production modules compiled in memory; `scons` and `python scripts/validate_addon_package.py` passed; `git diff --check` produced only configured LF-to-CRLF notices. NVDA/wx and live UCI execution were not verified.

## Exit Criteria

- Every ordinary, branch and staged exploration result carries job ID, request generation, workspace identity, source identity/position, authorization context, cancellation and completion state.
- A canceled or superseded ticket cannot present a result even when the FEN is unchanged.
- Policy revocation, source changes, workspace close and shutdown invalidate results before presentation.
- Engine resource stopping remains an explicit cleanup operation separate from result invalidation.
- Existing shared-process serialization and timeout behavior remain intact.
- Headless validation is complete and manual NVDA acceptance is clearly marked unverified.
