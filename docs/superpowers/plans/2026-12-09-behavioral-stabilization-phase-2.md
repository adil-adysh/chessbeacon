# ChessBeacon Behavioral Stabilization Phase 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make cross-component state, history, clocks, asynchronous updates, operations, and feedback coherent during real ChessBeacon use.

**Architecture:** Keep existing application/session owners authoritative and expose coherent immutable projections to UI and command adapters. Reproduce each suspected interaction failure before changing it; make presentation derive from semantic outcomes and preserve lifecycle fences.

**Tech Stack:** Python 3.11+, bundled python-chess, pytest, Ruff, Pyright, wx/NVDA adapters, SCons.

**Spec:** Phase 2 stabilization request in the user-provided pasted text; previous audit in `docs/comprehensive_behavioral_stabilization_report.md`.

## Global Constraints

- Preserve offline functionality and current package/add-on identifiers.
- The Lichess server remains authoritative for online moves, clocks, and results.
- Never bypass capability/fair-play checks or enable engine assistance in an active competitive game.
- Network, engine, parsing, and unbounded waits stay off the NVDA UI thread.
- Do not infer live countdowns from delayed spectator events.
- Do not claim manual NVDA acceptance from headless tests.
- Follow existing tabs, Python 3.11, Ruff line length 110, and architecture boundaries.

## Review Focus

- A live source advances beyond its validated history while the user is reviewing: bounds and displayed FEN must stay coherent (CB-15, 22).
- An authoritative correction changes only part of a game and may arrive coalesced with later moves: correction lineage, clock history, and analysis anchors must be reconciled (CB-16, 20, 21).
- Export or clock requests fail without a later stream event: bounded retry/cancellation must still work (CB-18, 19).
- A command, button, or shortcut is invoked in an unsupported mode or while another control owns focus: policy, outcome, and focus must remain consistent (CB-23, 24).
- A workspace closes or changes activity while sound, engine, or UI callbacks are pending: obsolete effects must be discarded (CB-25, additional lifecycle audit).

## Evidence-Based Starting Classifications

| Finding | Starting classification | Evidence to date |
|---|---|---|
| CB-15 | Confirmed implementation defect | `SpectatorAnalysisPositionSource.history_state` computes `last` as `view.ply + view.plies_behind_live`, which is the live ply even when `latest_history_ply` is lower; dialog separately uses `latest_history_ply`. |
| CB-16 | Confirmed implementation defect candidate | `SpectatorCursor.replace_snapshot_with_history` replaces FEN/moves but does not replace `_clock_history`; must reproduce at cursor level and distinguish replacement from stream extension. |
| CB-17 | Confirmed implementation defect | `SpectatorGameViewer.apply_broadcast_game` constructs `SpectatorHistory` with no `clock_history`, despite `BroadcastGame` carrying PGN text. |
| CB-18 | Missing regression coverage / further audit | Workspace clock has a 1s refresh timer; spectator viewer only refreshes its clock projection on game-info updates. Verify displayed broadcast countdown during quiet stream and historical/hypothetical modes. |
| CB-19 | Confirmed behavioral inconsistency | `_export_failed` clears in-flight state and sets a label; it schedules no retry. Retry is event-driven through `_reconcile_export_history`. |
| CB-20 | Confirmed implementation defect candidate | `BroadcastRoundSession` clears `_correction_revisions[game_id]` on the next ordinary game event; delayed viewer may miss the correction marker. Reproduce correction B then ordinary C with a consumer receiving only C. |
| CB-21 | Confirmed implementation defect | Broadcast correction replacement does not atomically replace spectator cursor clock history; clock session can keep a prior baseline when corrected moves/result have no clock values. |
| CB-22 | Concurrency risk requiring reproduction | Online source subscribes directly to worker-mutated `OnlineGameSession`, while UI later drains queued snapshots and passes the source's independently current FEN to controller snapshot application. |
| CB-23 | Missing regression coverage / behavioral inconsistency | Parser supports many game-information operations, but executable command/button/shortcut parity is not established; test production workspace dispatch and inspect unsupported operations. |
| CB-24 | Missing regression coverage / behavioral inconsistency | Navigation feedback paths are adapter-specific; test move entered/undone wording, color, resulting position, sound, and focus across source types. |
| CB-25 | Confirmed lifecycle gap | Sound events include workspace identity, but coordinator/sink offer no per-workspace invalidation and queued events read preferences captured at enqueue time. |
| CB-26 | Confirmed implementation defect candidate | Spectator render path uses absence of a last-move record as a starting-position signal; reproduce with a non-initial confirmed FEN and incomplete history. |
| CB-33 | Confirmed terminal clock defect | `BroadcastRoundSession._update_clock_locked` finished completed games before applying final clock values and history ply included with the authoritative result. Reproduced with a final broadcast move carrying `%clk` annotations. |
| CB-01â€“14 | Mostly already corrected; CB-10/12 partial | Revalidate previous report residuals and regression evidence; do not reopen fixed items absent a new failure. |

## Prioritized Tasks

### Task 1: Canonical history bounds and descriptions (P0)

**Files:** `application/position_sources.py`, `sessions/spectator.py`, `ui/spectator_dialogs.py`, relevant `tests/unit/test_position_sources.py` and spectator/workspace tests.

- [x] Add failing tests for validated history through ply 30 with live ply 35; assert source state and controls cannot navigate to 31, Latest History is 30, and Return Live selects 35.
- [x] Run those tests and record the incorrect `last_index` result (`35` was exposed although validated history ended at `30`).
- [x] Extend the shared history projection with validated/live bounds, completeness, reconciliation, and detached-position state; previous remains disabled across unknown gaps.
- [x] Remove dialog-local duplicate bounds construction when the shared source exists; controls use the shared projection.
- [x] Add incomplete-history position-description tests distinguishing live, actual initial, and unavailable preceding move.
- [x] Run affected source/session/workspace tests (95 passed in focused source/broadcast subset; later all workspace tests 125 passed, 1 engine-dependent skip).

### Task 2: Atomic history and clock records, including broadcast PGN (P0/P1)

**Files:** `sessions/spectator.py`, broadcast PGN model/parser and `ui/spectator_dialogs.py`, clock/pgn tests.

- [x] Add failing cursor tests proving history correction currently retains clock entries from the prior move sequence (old 598,000ms survived where corrected PGN said 599,000ms).
- [x] Add broadcast PGN fixtures with `%clk`, `%emt`, metadata, and missing annotations; parser already retains those values in `BroadcastGame.clock_history`.
- [x] Reuse the validated broadcast model through `spectator_history_from_broadcast` and pass its clock entries into `SpectatorHistory` without reparsing the PGN.
- [x] Replace historical clock entries atomically with history corrections; missing corrected clock entries no longer retain incompatible prior entries.
- [x] Assert historical queries use the recorded paused clock and hypothetical variations suppress real-game clocks.
- [x] Run session, broadcast, clock, and PGN tests (95 passed across focused files; 59 passed across spectator/source/control tests).

### Task 3: Correction lineage and broadcast clock transition (P0/P1)

**Files:** `sessions/broadcast_round.py`, `application/game_updates.py`, `sessions/spectator.py`, `ui/spectator_dialogs.py`, integration tests.

- [x] Reproduce A â†’ correction B â†’ normal move C while a viewer skips B; test the viewer receives C plus durable correction lineage and applies B before C.
- [x] Carry a durable per-game correction revision and corrected game snapshot through later ordinary updates.
- [x] Atomically replace corrected positions, moves, and historical clock observations; re-anchor current broadcast clocks from corrected values or mark stale when unavailable.
- [x] Suppress ordinary announcement and sound for a correction; a later ordinary update remains eligible for normal feedback.
- [x] Exercise an unrelated game's cached analysis branch and retired stream generation in one viewer sequence containing a correction and later ordinary moves; retain multi-correction and clock-gap coverage as follow-up risks.
- [x] Run broadcast session and viewer correction regressions.

### Task 4: Online snapshot-consumption contract (P0)

**Files:** `lichess/online_session.py`, online stream queue, `application/position_sources.py`, `ui/workspace_dialog.py`, headless production integration tests.

- [x] Reproduce a queued older online snapshot after the source has advanced; verify the previous source-FEN lookup raises because it does not belong to the queued history.
- [x] Exercise pinned history while queued revisions arrive, source replacement, terminal backlog, pending move confirmation and reconnect through the UI polling adapter.
- [x] Add a snapshot-bound cursor projection for queued revisions and skip snapshots that do not yet contain a pinned ply.
- [x] Assert a queued snapshot projects its own confirmed FEN/history and that a pinned cursor waits for a revision containing its selected ply.
- [x] Exercise terminal backlog, pending confirmation, source replacement and reconnect through the UI polling adapter.
- [x] Run online session/source/controller/workspace integration tests (focused UI polling regressions passed; full suite passed).

### Task 5: Durable spectator history reconciliation (P1)

**Files:** `sessions/spectator.py` or a session-owned reconciliation component, spectator transport retry metadata, `ui/spectator_dialogs.py`, tests.

- [x] Add a session-owned reconciliation state machine with bounded backoff, `Retry-After`, generation fencing, one in-flight fetch and close cancellation.
- [x] Drive retries from the dialog timer so an initial failure or reconciliation failure can retry without another stream event; keep export and PGN parsing on a worker.
- [x] Verify a returned PGN against the current authoritative snapshot before applying and reject stale callbacks.
- [x] Add production-adapter regressions for retry scheduling without another stream event, stale export rejection against the latest live FEN, and default Lichess 429 cooldown.
- [x] Verify a failed initial export is retried and successful history is installed without an intervening stream event.
- [x] Verify dialog close cancels reconciliation while fetching or waiting to retry; fake-thread tests confirm close fences future generations (a blocked real network request was not exercised).

### Task 6: Remote clock display lifecycle (P1)

**Files:** `application/clock_models.py`, `sessions/broadcast_round.py`, `ui/spectator_dialogs.py`, `ui/workspace_dialog.py`, deterministic clock tests.

- [x] Refresh spectator and broadcast clock labels on a presentation-only interval without rendering the board; use existing one-second online clock timer.
- [x] Keep historical values paused and prevent real-game clock labels on branches and engine variations.
- [x] Re-anchor broadcast estimates after authoritative correction, mark old observations stale when corrected clock data is missing, and stop at game completion/close.
- [x] Add a fake-clock `_poll_stream` test for quiet-stream refresh interval, actual changing game-info labels, focus, speech suppression and unchanged spectator cursor position/revision.
- [x] Run synchronized and presentation clock tests with fake monotonic time, including shortened correction, missing clock and terminal correction cases.

### Task 7: Semantic operation parity, navigation feedback, and sound lifecycle (P2)

**Files:** `application/board_workspace.py`, command/reference and UI adapters, navigation/sound presentation, `application/sound_coordinator.py`, `ui/sound_player.py`, tests.

- [ ] Build a complete executable operation capability/adapter matrix; current tests and code inspection do not prove every typed, keyboard, native and programmatic path equivalent.
- [x] Route typed workspace commands through the shared command runner; restore spectator typed last-move access; compare typed/shortcut/native PGN previous/next outcomes, typed/keyboard last-move query and engine-line wording/sound origins across workspace and spectator dialog adapters.
- [x] Standardize forward/backward source-history wording in PGN, online and spectator callbacks; a formatter test verifies direction and moving color.
- [x] Verify typed/shortcut/native engine-line wording and variation sound origin at the workspace and spectator dialog presenter boundaries using deterministic command outcomes.
- [x] Route branch undo and engine-line step feedback through one presenter shared by workspace and spectator adapters; verify speech and preference-selected sound from real `BoardWorkspaceSession` results.
- [ ] Verify focus restoration and installed NVDA speech behavior against the updated archive; automated checks do not prove wx focus or speech ordering.
- [x] Add workspace cancellation to queued sound events and reject late callbacks after workspace close.
- [x] Re-read sound preferences when queued playback begins; an integration regression verifies queued cues are dropped after mute.
- [x] Verify queued theme/volume changes at playback start; fake-player coverage confirms the newest custom pack and volume are applied.
- [x] Stop active playback on workspace cancellation and sink shutdown through NVDA's `WavePlayer.stop()` API; fake-player tests cover cancellation and worker termination.
- [x] Test queued sound removal, late-event rejection, queue saturation, result priority, active-playback shutdown and feed-failure isolation with fake players; real device-disconnection behavior remains unverified.
- [x] Run the full pytest suite, which includes command, workspace, feedback, and audio regressions.

### Task 8: Remaining audit, report, and package verification

**Files:** validated behavior files only; `docs/behavioral_stabilization_phase_2_report.md`, relevant clock/architecture docs, this plan.

- [x] Revisit prior CB-01â€“14 residuals and document the previous report's remaining engine, offline/PGN ownership, accessibility, and failure-isolation limits without claiming a full re-audit.
- [x] Verify official current game-stream delay and broadcast-stream PGN semantics from the Lichess API spec; no authenticated or mutating API request was made.
- [x] Build a test-only production-components headless harness for source/session/workspace/analysis/feedback event sequences; retain wx polling and NVDA focus/speech validation as separate adapter/runtime checks.
- [x] Run full pytest, Ruff, architecture, Pyright, `git diff --check`, SCons and package validation with the final integration regressions (1,534 passed, 3 skipped; package validation passed).
- [x] Link the prior NVDA acceptance checklist and record the limited installed runtime smoke check (main-menu gesture only; no game board or updated archive).
- [x] Review `git diff --check`, commit the verified work to the authorized current `main` checkout, and report branch/commit; push only if separately requested.
