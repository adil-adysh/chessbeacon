# Session Reliability and Lichess Keyboard Compatibility Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make online play thread-safe and server-authoritative, enforce fair-play across all account games, and implement the verified Lichess Blind Mode board, analysis and command interactions.

**Architecture:** Network workers parse and reconcile immutable, revisioned snapshots only. The NVDA timer is the sole owner that applies snapshots to the controller and renders UI. The controller owns all game contexts and history cursors; engine information goes through its trusted capability gate. One semantic action mapping serves both gestures and typed commands.

**Tech Stack:** Python 3.11+, bundled python-chess, pytest, wx/NVDA adapter, injectable HTTP/NDJSON and UCI fakes.

**Spec:** User supplied request in `C:\Users\adilh\.codex\attachments\6714e10a-9ab8-4442-b292-6f04e72e7061\Pasted text.txt`.

## Global Constraints

- Keep `accessibleLichess` and `accessible_lichess` package IDs unchanged.
- Preserve offline board, PGN review, local engine and current online API behavior.
- Lichess server state is authoritative; never resend an ambiguous move automatically.
- Never expose engine information in any active human competitive game, including correspondence.
- Do not perform HTTP, stream reads, UCI I/O, or unbounded waits on the NVDA UI thread.
- Use the bundled python-chess implementation as the sole chess rules authority.
- Keep input handlers out of text fields and unrelated controls.
- Tests must be deterministic and avoid sleep-based race assertions.

## Review Focus

- Confirmation for an older request arriving after a newer request — correlate each result to its request ID and reject stale transitions.
- Two games active or reconnecting concurrently — account policy must deny analysis until every competitive game is authoritatively terminal.
- Out-of-order, duplicate, or gapped stream histories — retain monotonic revisions and trigger reconciliation without dropping authoritative events.
- Viewing a past online position while live state advances — historical cursor must remain separate and moves must be disabled from stale views.
- Focus in command, path, or other editable controls — pass keystrokes through without board actions.

---

### Task 1: Immutable online snapshots and UI-owned controller updates

**Files:** `lichess/models.py`, `lichess/online_session.py`, `lichess/streams.py`, `controller/controller.py`, `nvda_integration.py`; tests in `test_lichess_online_session.py`, `test_lichess_streams.py`, and `test_controller.py`.

**Interfaces:** snapshots carry game ID, monotonic revision, full UCI move history, clocks, turn, status and winner. Session event application never mutates the UI controller. The UI timer applies only the newest snapshot for its current session.

- [ ] Test direct worker session event application leaves controller untouched until a snapshot is applied.
- [ ] Test stale revisions and changed-prefix histories are rejected; deterministic barrier test interleaves timer apply with stream publish.
- [ ] Implement immutable revisioned snapshots and controller apply method that rebuilds a stack-preserving board from initial FEN plus authoritative moves.
- [ ] Marshal session start, snapshot application and completion onto the UI timer path; reject old game/session generations.
- [ ] Run focused session, stream and controller tests.

### Task 2: Request-specific monotonic move confirmation

**Files:** `lichess/models.py`, `lichess/online_session.py`; test `test_lichess_online_session.py`.

**Interfaces:** `PendingMove` includes a unique request ID and explicit SUBMITTING, PENDING_CONFIRMATION, CONFIRMED, REJECTED, or RECONCILING state. State transitions are monotonic for that ID.

- [ ] Add a barrier API fake that emits server confirmation before the HTTP result; assert confirmation never regresses.
- [ ] Test request timeout moves to reconciliation without retry, rejection, terminal state and a second attempted move.
- [ ] Implement request-correlated transitions; preserve a newer request when older HTTP work returns.
- [ ] Run focused move-submission tests.

### Task 3: Account-level fair-play and online history

**Files:** `policies/capabilities.py`, `controller/controller.py`, `lichess/online_session.py`, `lichess/streams.py`, `nvda_integration.py`; tests in controller/session/stream suites.

**Interfaces:** controller tracks all nonterminal competitive game IDs plus selected game view. A server-terminal event removes exactly that game. Online history navigation selects a separate cursor; live authoritative board remains unchanged and stale-view move submission is denied.

- [ ] Test multiple ongoing games, correspondence context, reconnection, PGN import, context switching and direct engine service authorization.
- [ ] Test move stack, captured piece and last-move metadata across online updates, including historical navigation as a separate view.
- [ ] Implement account activity policy and keep persistent guard state until all active games are authoritatively terminal.
- [ ] Run focused capability/controller/session tests.

### Task 4: Stream reconciliation and lifecycle ownership

**Files:** `lichess/streams.py`, `lichess/client.py`, `nvda_integration.py`; tests in `test_lichess_streams.py`, `test_lichess_client.py`.

**Interfaces:** events are reconciled by lifecycle identity and state, not only `(kind, entity_id)`; workers close streams on cancellation and bounded queue overflow causes explicit resync/error rather than silently losing events. Session generation invalidates callbacks on close/restart.

- [ ] Test repeated lifecycle events, queue saturation, reconnect gaps, cooldown, close during blocked read, and stale callbacks after dialog close.
- [ ] Implement idempotent lifecycle transitions, bounded reconciliation, cancellation and tracked worker ownership; no detached unbounded per-action threads.
- [ ] Run focused stream/client tests.

### Task 5: Lichess board keyboard parity and semantic actions

**Files:** `controller/keyboard.py`, `controller/controller.py`, `nvda_integration.py`, `presentation/announcements.py`; tests in `test_keyboard.py`, `test_controller.py`, and `test_announcements.py`.

**Interfaces:** one semantic action enum/registry maps gestures and typed commands. Actions include clocks, history, board queries, rays and context-gated analysis commands. Editable controls pass keys through.

- [ ] Add parameterized tests for every requested gesture, oriented spatial rays, edge behavior and non-board focus.
- [ ] Implement T clocks, orientation-correct ray ordering, retain selection-only speech, and map Shift+A/D to offline/online history cursor.
- [ ] Add test proving editable controls do not intercept input and selection is announced only on explicit select.
- [ ] Run focused keyboard/controller/presentation tests.

### Task 6: Analysis actions and typed command compatibility

**Files:** `controller/commands.py`, `controller/keyboard.py`, `engine/controller.py`, `engine/presentation.py`, `nvda_integration.py`; tests in `test_commands.py`, `test_keyboard.py`, `test_engine_controller.py`, and presentation tests.

**Interfaces:** typed `eval`, `best`, `prev`, `next`, `prev line`, `next line` become the same semantic actions as gestures. Engine actions use only current `AnalysisResult` data after capability and position checks. Playing best move is allowed only in offline analysis/variation exploration, never active games or archived PGN mainline.

- [ ] Test parser case/whitespace handling and rejection of unsupported commands.
- [ ] Test V/G/Shift+G and variation keys in allowed/disallowed contexts, stale/no-result cases and mate presentation.
- [ ] Implement command action variants and central dispatch; preserve real PV data and original position.
- [ ] Run focused command/engine tests.

### Task 7: Compatibility matrix, docs and validation

**Files:** create `docs/lichess_keyboard_compatibility.md`; update `AGENTS.md`, `docs/architecture.md`, `docs/keyboard_commands.md`, `docs/engine_integration.md`, `docs/roadmap.md`; tests as above.

- [ ] Document verified Lichess contexts and all commands, including unsupported puzzle/learning/server-analysis commands and conflicts.
- [ ] Update architecture and manual NVDA checks for ownership, account policy, history cursor and lifecycle.
- [ ] Run `python -m pytest`, `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`, `scons`, and `python scripts/validate_addon_package.py`.
- [ ] Review diff and branch status; record NVDA/real Stockfish checks that cannot be run here.
