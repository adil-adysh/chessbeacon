# Headless Workspace Integration Harness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build reusable headless integration coverage that composes production sources, `BoardWorkspaceSession`, analysis and feedback components through realistic event sequences.

**Architecture:** Add a test-only wrapper that wires real production owners and records their actual snapshots, availability, engine requests and feedback events. Use explicit synchronization and an injectable monotonic clock; keep transport, engine and audio boundaries deterministic. The harness observes production behavior and does not implement chess, history, policy, analysis or feedback rules.

**Tech Stack:** Python 3.11+, pytest, existing ChessBeacon application/session/presentation modules, deterministic fakes for external effects.

**Spec:** `docs/superpowers/specs/2026-12-09-headless-workspace-harness-design.md`

## Global Constraints

- Keep NVDA and wx imports in the existing UI integration boundary; test support remains headless.
- Use actual source/session/workspace/analysis/feedback production components in integration assertions.
- Do not add runtime dependencies, mutate Lichess state, or require credentials or Stockfish.
- Do not copy chess rules, source cursor logic, capability policy or result validity into test helpers.
- Use event barriers and manually advanced monotonic time rather than timing sleeps.
- Keep existing offline and PGN workflows covered while online tests are added.

## Review Focus

- A live event arrives after a consumer has queued an older snapshot; the displayed FEN and move history must come from the same revision.
- A broadcast correction is followed by an ordinary move while one viewer is delayed; correction lineage and clock history must remain aligned.
- Closing a workspace races with a queued engine or sound callback; no late effect may mutate or speak for the closed workspace.
- A source is historical or policy-restricted when an operation is invoked; current capability checks, not stale UI affordances, must decide the result.
- Two adapters execute the same supported semantic operation; their outcomes and source/display state must agree even when focus handling differs.

---

### Task 1: Reusable production-components harness

**Files:**
- Create: `docs/superpowers/specs/2026-12-09-headless-workspace-harness-design.md`
- Create: `docs/superpowers/plans/2026-12-09-headless-workspace-harness.md`
- Create: `tests/support/__init__.py`
- Create: `tests/support/headless_workspace.py`
- Create: `tests/integration/test_headless_workspace.py`

**Interfaces:**
- `ManualMonotonic(initial: float = 0.0)` exposes `__call__() -> float` and `advance(seconds: float) -> float`.
- `HeadlessWorkspaceHarness(source: PositionReader, *, history_navigator: HistoryNavigator | None = None, workspace_id: str = "headless-workspace", can_analyze: Callable[[], bool] | None = None, can_use_engine: Callable[[], bool] | None = None, can_play: Callable[[], bool] | None = None, initial_square: str = "e4", white_at_bottom: bool = True)` owns a real `BoardWorkspaceSession` and its real `AnalysisModeCoordinator`. Missing policy callbacks deny Analyze, engine use and Play. The source session identity defaults to `source.source_identity.source_id`.
- `dispatch_text(text: str) -> CommandResult` uses `parse_board_command` and production dispatch.
- `dispatch_gesture(gesture: KeyGesture, *, board_focused: bool = True, command_focused: bool = False, spectator_mode: bool = False, engine_controls_focused: bool = False, line_preview_open: bool = False) -> CommandResult | None` uses `map_board_gesture`; it dispatches only actions that expose a workspace command.
- Read-only recorders expose published `WorkspaceEvent`s, exploration/branch-analysis callback requests, speech text passed through injected presentation callbacks, and sound events emitted through a real `SoundFeedbackService` backed by a recording `SoundCoordinator` sink.
- `close() -> None` closes the workspace and cancels its sound-feedback workspace; source lifetimes remain explicit.

- [x] **Step 1: Write failing tests** for a real `SpectatorCursor`/`SpectatorPositionSource` wired through the harness. Assert source and display FEN/revision, history availability, identical typed `previous` and PageUp results, event publication, and rejection after close. A second test verifies engine request, speech-plan text and sound feedback service recorders.
- [x] **Step 2: Run** `python -m pytest -q tests/integration/test_headless_workspace.py`; confirmed collection failed because the harness did not yet exist.
- [x] **Step 3: Implement** only construction, dispatch forwarding, manual time and effect/event recorders in `tests/support/headless_workspace.py`; no production decision logic was added.
- [x] **Step 4: Run** the focused test and existing workspace/source tests; 126 passed, 1 skipped. Ruff passes on the support module and focused integration test.
- [x] **Step 5: Commit** the approved design/plan, harness and focused test.

### Task 2: Broadcast correction and delayed-consumer event sequence

**Files:**
- Create: `tests/integration/test_workspace_event_sequences.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/sessions/broadcast_round.py` only for a clock defect reproduced by the sequence.
- Modify: `docs/clock_synchronization.md` to record terminal clock reconciliation behavior.

**Interfaces:**
- Uses Task 1's harness with the actual `BroadcastRoundSession`, `SpectatorCursor`, broadcast position source, `AnalysisModeCoordinator`, and sound/speech presenters.
- Injects validated broadcast snapshots through `BroadcastRoundSession`; delayed consumption is controlled with explicit barriers or snapshots, not sleeps.

- [x] **Step 1: Write a failing sequence test**: install initial history and clock, enter Analyze, retain a branch/engine result, navigate history, apply a correction, apply a later ordinary move, consume both updates from a delayed viewer, reconcile history/clocks, return Live, complete and close.
- [x] **Step 2: Assert** after each event that displayed FEN belongs to the selected source/branch, history bounds are valid, clocks correspond to their ply, correction feedback is suppressed, the later move is announced once, the unrelated branch/result remains valid, and late callbacks do not affect the closed workspace.
- [x] **Step 3: Run** the new test and confirm any failure is a production behavior failure, not a harness-only assertion.
- [x] **Step 4: Correct** the reproduced terminal-clock defect: accept final clock values and history ply before freezing the completed broadcast clock.
- [x] **Step 5: Run** focused broadcast/session/viewer tests (118 passed) and commit this sequence.

### Task 3: Online queued-snapshot and reconnect sequence

**Files:**
- Create: `tests/integration/test_online_workspace_sequence.py`
- Reuse: existing online fake transport and session fixtures; do not copy transport logic.

**Interfaces:**
- Compose the actual `OnlineGameSession`, `OnlineGamePositionSource`, `BoardWorkspaceSession`, and current workspace polling adapter.
- Feed deterministic server snapshots and reconnect events through their existing public APIs.

- [x] **Step 1: Write a failing sequence** covering queued revisions, pinned history, reconnect, pending move confirmation/rejection, source replacement and terminal backlog.
- [x] **Step 2: Assert** each displayed board/history pair comes from one snapshot; pinned cursors wait for a revision containing their ply; rejected moves preserve authoritative state; closed workspaces reject late events.
- [x] **Step 3: Run** the new test and existing online-session/source/controller tests to identify the exact failing boundary.
- [x] **Step 4: Fix** no production defect was reproduced.
- [x] **Step 5: Commit** the online integration sequence.

### Task 4: Offline and PGN operation-sequence parity

**Files:**
- Create: `tests/integration/test_local_workspace_sequences.py`
- Reuse: actual `OfflineGameSession`, `OfflineGamePositionSource`, `PGNReview`, `PGNReviewPositionSource`, command parser and keyboard mapping.

**Interfaces:**
- Uses the same Task 1 command and event recorders, with source-specific production sessions and navigation ports.

- [x] **Step 1: Write failing parameterized tests** for source and branch previous/next, PGN first/latest, board inspection, last-move presentation and close across offline and PGN sources.
- [x] **Step 2: Exercise** typed parser commands, semantic workspace commands and matching board keyboard gestures; compare source/display state and feedback. PGN stays read-only, while offline analysis preserves its live source position.
- [x] **Step 3: Run** the sequence tests and existing offline/PGN/session/controller tests (159 passed, 1 skipped).
- [x] **Step 4: Fix** no production discrepancy was reproduced.
- [x] **Step 5: Commit** the local-source sequence and parity tests.

### Task 5: Evidence, report and final validation

**Files:**
- Modify: `docs/superpowers/plans/2026-12-09-behavioral-stabilization-phase-2.md`
- Modify: `docs/behavioral_stabilization_phase_2_report.md`

- [x] Run `python -m pytest -q` and record exact passes/skips (1,534 passed, 3 skipped).
- [x] Run `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` (all checks passed).
- [x] Run `python scripts/check_architecture.py` and application Pyright (boundaries passed; 0 errors/warnings/informations).
- [x] Run `scons` and `python scripts/validate_addon_package.py` after the production clock correction (both passed).
- [x] Record event-sequence scope, remaining source/adapter gaps, package evidence and manual NVDA limitations in the Phase 2 report; no runtime acceptance is inferred from headless tests.
- [x] Review `git diff --check` and commit verified work to the authorized current `main` checkout; do not push unless separately requested.
