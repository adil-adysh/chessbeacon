# Live Board Synchronization, Sounds and Analysis Stability Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep live board synchronization independent from pinned review/analysis, preserve engine work across semantically unchanged snapshots, and provide one reusable licensed sound path across chess activities.

**Architecture:** Add semantic position/update contracts at application boundaries, preserve monotonic transport revisions, and route accepted source events through workspace/session owners. One sound planner/coordinator handles classification, deduplication and preferences; a Windows adapter owns playback and bundled/user assets.

**Tech Stack:** Python 3.11+, python-chess (vendored), pytest, Ruff, SCons, NVDA/wx adapters, Windows asynchronous audio API.

**Spec:** `docs/superpowers/specs/2026-12-08-live-board-sound-analysis-design.md`

## Global Constraints

- Chess core is authoritative for chess rules; do not add a second rules engine.
- Keep wx/NVDA imports out of application and presentation modules.
- Preserve source revisions, stale-event rejection, worker ownership, cancellation and bounded queues.
- Preserve account-wide fair-play and authorization checks at every engine boundary.
- Do not ship restricted Lichess assets or change the installed add-on identity.
- Do not claim NVDA runtime success from automated tests or package builds.

## Review Focus

- Metadata/clock revision while analysis is pending or completed must not invalidate the unchanged target; covered by semantic source and stability tests.
- Same FEN in another game or at another repeated history ply must remain a distinct target; covered by position-identity tests.
- A pinned historical/variation position must survive a live move and correction unless its history prefix is actually invalidated; covered by cursor/workspace tests.
- Reconnect replay, multiple missed moves and another broadcast game must not duplicate audio or board movement; covered by session and sound coordinator tests.
- Invalid/missing custom sound, muted settings and close during playback must not crash, block or leak resources; covered by adapter/coordinator tests and package validation.

---

### Task 1: Semantic source and position identity

**Files:** `application/workspace.py`, `application/position_sources.py`, `controller/controller.py`, `sessions/spectator.py`, `tests/unit/test_position_sources.py`, `test_workspace_contracts.py`, `test_lichess_online_session.py`, `test_spectator_session.py`.

**Interfaces:** `PositionRef.same_analysis_target(other) -> bool` compares source, cursor/history identity and normalized position, ignoring transport-only revision. Snapshot revisions remain available for synchronization. Position sources publish only when the displayed semantic target changes.

- [ ] Add tests for clock/metadata revision, another game, repeated same-FEN ply, actual move and history correction.
- [ ] Run the targeted tests and confirm they fail on current listener behavior.
- [ ] Implement the comparator and change online controller/source notifications to use semantic target comparison while retaining accepted snapshot state.
- [ ] Run position-source/controller/session tests.

### Task 2: Structured game update classification

**Files:** create `application/game_updates.py` and `tests/unit/test_game_updates.py`; update online, spectator and broadcast session tests.

**Interfaces:** immutable `GameUpdate` carries kind, source ID, old/new revisions, validated move records, old/new source positions and reconnection/correction context. Classification is pure Python and accepts already validated domain snapshots.

- [ ] Add deterministic tests for initial, move, multi-move, metadata, clock, history availability, correction, reconnect, result, duplicate, stale and source replacement updates.
- [ ] Verify the new tests fail before implementing classification.
- [ ] Implement classification without speech strings, transport callbacks or UI imports.
- [ ] Test each source adapter's projected events.

### Task 3: Live cursor, broadcast and public spectator propagation

**Files:** `lichess/spectator_stream.py`, `lichess/spectator.py`, `lichess/broadcast_stream.py`, `sessions/spectator.py`, `sessions/broadcast_round.py`, `application/broadcast_*`, related stream/session tests.

**Interfaces:** source/session updates preserve semantic move/correction data; displayed-position subscriptions fire only when the selected position changes, and source subscriptions fire for authoritative history/metadata changes.

- [ ] Add tests for one/multiple missed moves, mid-game history, corrections, reconnect replay, stale revisions and unrelated games.
- [ ] Run tests to establish failure points in current propagation.
- [ ] Implement reconciliation from validated history only; never infer missing moves from a final FEN.
- [ ] Keep round stream processing independent of modal viewer focus and marshal UI work through existing timer/callback ownership.
- [ ] Run targeted stream, spectator, broadcast session and browser tests.

### Task 4: Explicit following and pinned display/analysis behavior

**Files:** existing `application/board_workspace.py`, `analysis_workspace.py`, `analysis_modes.py`, `presentation/history_controls.py`, relevant UI adapters and tests; introduce `live_board_state.py` only if existing state cannot express transitions.

**Interfaces:** live display transitions distinguish following, history review, engine preview, hypothetical branch and disconnected-last-confirmed state; connection is orthogonal. Return-to-live is explicit.

- [ ] Add tests for following, review pin, variation pin, branch pin, Return to live, correction invalidation and policy revocation.
- [ ] Run tests to confirm current transition behavior.
- [ ] Implement state transitions and status projection without duplicating existing workspace state.
- [ ] Ensure only a genuine changed target reaches `EngineAnalysisController._on_position_change`; defend result validation and fair-play policy.
- [ ] Keep latest authoritative history advancing while the displayed cursor remains fixed.
- [ ] Run workspace, history, engine controller/orchestrator and spectator dialog contract tests.

### Task 5: Shared semantic sound planning and coordination

**Files:** create `application/sound_events.py`, `application/sound_coordinator.py`, `presentation/sound_feedback.py`; add unit tests.

**Interfaces:** typed sound events use validated move facts, stable source/workspace/move identities, preferences and foreground/pinned state. One planner maps events to cues; coordinator deduplicates with bounded state and handles reconnect catch-up.

- [ ] Add tests for move/capture/en-passant/castling/promotion/check precedence, user confirmation, history/variation preference, duplicate/reconnect/unrelated source suppression and result/low-time events.
- [ ] Verify these tests fail before implementation.
- [ ] Implement pure event classification and feedback planning, independent of native audio and speech text.
- [ ] Implement bounded deduplication and foreground/pinned playback rules.
- [ ] Run sound and move presentation tests.

### Task 6: Audio backend, packs and shared preferences

**Files:** create a UI adapter under `ui/` for native Windows playback; sound pack assets and license inventory under add-on docs/assets; update shared settings model/adapter and package validator.

**Interfaces:** async `play(cue, volume)` and `close()`; invalid/missing assets yield a safe no-op. Preferences include enabled, volume, theme/pack and history/hypothetical/variation/result/low-time toggles.

- [ ] Investigate current Lichess mappings and per-asset licenses from upstream primary sources; record exact sources, revisions and conclusions.
- [ ] Add tests for generated/bundled pack manifest, missing/corrupt asset, mute/volume, preview and close.
- [ ] Generate independent short WAV cues if compatible upstream assets are unavailable; include creation and license notes.
- [ ] Implement non-blocking Windows playback with bounded ownership and cleanup.
- [ ] Implement shared persisted preferences and accessible native settings/preview controls.
- [ ] Run backend/preferences tests and archive validation checks.

### Task 7: Integrate board, speech, sounds and efficient rendering

**Files:** `ui/workspace_dialog.py`, `ui/spectator_dialogs.py`, `ui/broadcast_dialog.py`, `application/board_workspace.py`, `presentation/board_view.py`, `presentation/move_confirmation.py`, `presentation/spectator_live.py`, `ui/board_grid.py`, related tests/docs.

**Interfaces:** semantic accepted update is the sole board/speech/sound source. Render board only for displayed-position changes; clocks, connection, result and metadata update separately. Sound and speech preferences remain independent.

- [ ] Add tests for focus/orientation retention, square-name changes, no full board render on clock/metadata, one confirmed move feedback and no unconfirmed online feedback.
- [ ] Verify tests fail where current UI couples rendering or feedback to all snapshots.
- [ ] Integrate public, Arena, broadcast and authenticated online updates using existing session/UI ownership.
- [ ] Integrate offline, engine-opponent, PGN, hypothetical and variation feedback through the shared planner.
- [ ] Add concise live/review/analyzing status and Return to live control where missing.
- [ ] Run relevant UI projection, speech, sound and presentation-boundary tests.

### Task 8: Empirical fixtures, performance evidence and architecture checks

**Files:** read-only `scripts/lichess_probes/`, `tests/fixtures/lichess/{real,synthetic}`, benchmarks, `scripts/check_architecture.py`, architecture tests.

- [ ] Extend synthetic fixtures for duplicate, clock, metadata, correction, reconnect and multi-move cases; label captured and synthetic data distinctly.
- [ ] Extend opt-in probes to discover public active games/rounds dynamically, with no account mutations or excess traffic.
- [ ] Add deterministic benchmarks/counters for source update latency, render/square-name counts, engine cancellation, sound count, queue growth and worker cleanup.
- [ ] Enforce no application wx/NVDA imports, no UI sound classification, no transport-to-engine callbacks, centralized policy and valid engine target identity.
- [ ] Run architecture checks, fixtures and benchmarks; report unavailable live targets and host-specific measurements precisely.

### Task 9: Documentation, package and final validation

**Files:** requested README, architecture/inventory, engine, keyboard, UI navigation, API/accessibility docs, add-on help, changelog, sound/synchronization docs, package validation and CI config if required.

- [ ] Document semantic identity, update kinds, pin/follow rules, sound licensing/assets/preferences, and limitations.
- [ ] Run `python -m pytest`, `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`, `python scripts/check_architecture.py`, `scons`, and `python scripts/validate_addon_package.py`.
- [ ] Record package contents and sound licenses; remove only stale repository-root add-on artifacts if required by the validator.
- [ ] Report manual NVDA acceptance scenarios as unverified unless actually completed on installed NVDA.

## Execution record (2026-12-08)

Implementation and automated validation completed on `refactor/live-board-sync-sound-analysis-stability` in the isolated worktree. Evidence:

- `python -m pytest -q`: 1423 passed, 3 skipped.
- `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`: passed.
- `python scripts/check_architecture.py`: passed.
- `python -m pyright addon/globalPlugins/accessibleLichess/accessible_lichess/application`: 0 errors, warnings, or informations.
- `scons`: built `accessibleLichess-0.1.0.nvda-addon`.
- `python scripts/validate_addon_package.py`: passed, including required sound-pack entries and attribution.
- NVDA 2026.3.1 loaded the installed build. The offline board opened; a legal e2-e4 move updated accessible square naming and move status; sound settings and Preview sound were present and the preview action completed; NVDA reported zero errors and the add-on was running after restart.
- Read-only Lichess probing found active Arena tournament metadata, but the installed Watch Live viewer scanned 50 tournament games and found zero games in progress during this acceptance session. No live official broadcast round stream was available in the probe window. Therefore installed live-move, correction, reconnect and analysis-stability scenarios could not be exercised end-to-end.
- NVDA automation confirms the Preview action was invoked, not that a person heard the sound. Sound quality, volume persistence across activities, focus retention during a real live update, and audio cleanup during forced shutdown still require human/audio-enabled acceptance.
- Synthetic benchmark: queue capacity 2048, 1,000 events in 4 batches, peak memory about 0.64 MB, about 26.6 ms enqueue+drain on this Windows development host. This is synthetic queue evidence, not NVDA render latency.

Automated tests cover deterministic move/update classification, semantic target stability, stale/replayed snapshots, batching, pinned review, sound event precedence/deduplication, preferences and audio adapter failures, policy boundaries, and packaging. These results do not replace the unavailable live and audible NVDA scenarios above.
