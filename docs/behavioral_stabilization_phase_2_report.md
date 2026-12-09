# ChessBeacon Behavioral Stabilization Phase 2 Report

## Scope and evidence

This phase began from fetched `main` at `3ff5a81e19c54d75800d50a94b88e3cb74f39d84`. The checkout was clean before work started. The baseline suite was 1,477 passed and 3 skipped. Changes were made directly on the user-authorized current `main` checkout.

The report distinguishes reproduced defects, regression coverage and remaining limitations. Automated tests do not establish NVDA speech, focus, key interception, installed-package lifecycle, audio output, authenticated gameplay, or live broadcast behavior.

## A. Validated findings: CB-15 through CB-26

| ID | Severity and classification | Evidence, root cause, correction, tests and status |
|---|---|---|
| CB-15 | P1, confirmed defect; corrected | With validated history ending at ply 30 and live ply 35, the spectator source projected latest history as ply 35 while the cursor knew the actual boundary. A shared `HistoryState` now carries validated and live bounds, completeness, reconciliation and detached state; UI controls use the source projection. `test_spectator_history_projection_uses_validated_bound_when_live_is_ahead`, `test_partial_history_exposes_latest_validated_position_while_following_live`, and existing control/session tests cover the boundary. **Status: corrected for source projection and controls.** Exhaustive parity across typed commands, shortcuts and buttons is still open under CB-23. |
| CB-16 | P1, confirmed defect; corrected | Replacing history changed FENs/moves but retained a clock reading from the old line (the failing regression observed 598,000ms where the corrected history supplied 599,000ms). Cursor replacement now atomically replaces clocks and uses an explicit unavailable entry for every unobserved ply; stream extension no longer copies old clock values forward. Correction, missing-clock extension, serialization and reload are tested in `test_spectator_session.py`. **Status: corrected for stored history alignment.** Not every requested shortened-history/clock-only-correction combination has its own integration sequence. |
| CB-17 | P1, confirmed data-loss defect; corrected | `BroadcastGame` already contained parsed per-ply `%clk`/`%emt` observations, but the viewer built a history without them. `spectator_history_from_broadcast` reuses the validated model and checks alignment. A synthetic clocked PGN regression verifies conversion and round-trip serialization. **Status: corrected for parsed annotations; live endpoint behavior is based on specification, not an observed active round.** |
| CB-18 | P1, confirmed presentation gap; partially corrected | The dialog updated clock labels only on game updates, despite countdown estimates changing between moves. A one-second presentation refresh now rereads clock state without rendering the board; historical review uses paused recorded values, and branch/variation/saved-position views suppress the real-game clock. Public spectator clocks remain fixed delayed observations. A quiet-stream poll test now drives the actual game-info label projection with deterministic changing readings and verifies the displayed countdown changes only on its one-second refresh, while cursor identity/revision and focus remain unchanged and speech/board rendering are not invoked. Existing online timer remains one second. **Status: label refresh behavior corrected for a quiet broadcast clock.** All connection-loss/reconnection/finish/close combinations remain unverified. |
| CB-19 | P1, confirmed lifecycle defect; partially corrected | An export failure cleared only a dialog-local in-flight flag; a retry depended on later stream activity. A session-owned HistoryReconciliation now tracks required/fetching/waiting/completed/terminal/cancelled state, bounded exponential backoff, Retry-After, attempt generations and cancellation. A dialog timer starts retries even when no new stream event arrives. Export/parsing remain on a worker; callbacks are generation-fenced and validated against current authoritative FEN/history. Production-adapter tests verify a retry is scheduled with no intervening stream event, a stale export is rejected against the newest live position, an unspecified Lichess 429 cooldown uses 60 seconds, and a failed initial request is followed by a successful export that installs complete validated history without a stream event. **Status: retry and recovery corrected for these cases.** Close-during-fetch/retry remains untested. |
| CB-20 | P1, confirmed asynchronous-delivery defect; corrected for broadcast viewer path | `BroadcastRoundSession` removed correction markers after an ordinary update, so a consumer that missed the correction could not tell history lineage had changed. Snapshots now retain each game’s latest correction revision and corrected game; a lagging viewer applies the correction before the current game. Correction application suppresses normal move sounds and announcements; a subsequent genuine move remains a normal update. Tests cover durable session metadata, skipped-correction replay and correction feedback suppression. **Status: corrected for this delivery path.** The full requested engine-anchor and generation-change sequence remains unverified end to end. |
| CB-21 | P1, confirmed state-transition defect; corrected with limited regression coverage | Correction history replacement could retain an incompatible clock baseline. The broadcast session re-anchors its estimate using corrected PGN clock values and corrected side-to-move; when values are missing, the old measurement is marked stale, and completed games finish the clock. A deterministic fake-clock test verifies side and values. **Status: corrected for current-side/value transition.** Separate integration tests for shortened correction, changed result, stale-before-correction and missing clocks are still absent. |
| CB-22 | P0/P1, reproduced concurrency defect; corrected at snapshot projection boundary | A worker could publish source revision N+1 while the UI drained queued revision N and paired it with the mutable current source FEN. The controller then rejected the FEN as absent from N’s confirmed history. `OnlineGamePositionSource.displayed_fen_for(snapshot)` projects the cursor against that immutable snapshot; the UI waits if a pinned ply is not yet represented. `test_online_source_projects_a_queued_snapshot_with_its_own_history_revision` reproduces the mismatch and validates the projection. **Status: corrected at the source/UI projection boundary.** Full UI polling tests for source replacement, terminal backlog, reconnect and pending-move races remain open. |
| CB-23 | P2, behavioral equivalence not proven; targeted defects corrected | Inspection confirms typed aliases for `last`, `clock`, `clock live`, `status`, `sync`, `prev`, `next`, and `live`, with existing workspace dispatch and policy checks. Typed commands that previously dispatched directly now route through the shared command runner, so accepted engine-line navigation gets the same presenter and sound handling used by shortcuts and semantic native actions. A separate regression reproduced that spectator `last` parsed correctly but was rejected even though keyboard `L` worked; it now calls the same last-move announcer. Tests compare actual PGN source/session outcomes for typed/shortcut/native previous and next, typed/keyboard last-move query, and typed/shortcut/native engine-line feedback at both dialog adapters. **Status: these targeted parity defects corrected; full operation capability matrix remains open.** Tests do not compare every operation across all applicable source/mode combinations. |
| CB-24 | P2, confirmed wording inconsistency; partially corrected | PGN/online history callbacks used the same move description for both directions, so backward navigation did not identify the move being undone. A shared `format_navigation_move` now names the move applied on forward navigation and says “Back. … undone.” on backward navigation for PGN, online and spectator source history. The dialog adapters now use the move in the accepted navigation outcome to announce branch and engine-line changes and choose hypothetical/variation sound origins. Regression tests verify engine-line wording and sound parity across typed, keyboard and native semantic actions. **Status: partial.** These adapter tests use a deterministic command result; focus restoration and actual NVDA speech ordering remain unverified. |
| CB-25 | P2, confirmed lifecycle gap; partially corrected | Workspace IDs already existed on sound events, but there was no cancellation API. The coordinator now retires queued events for a closed workspace and rejects late events; the bounded sink removes that workspace’s queued events and prevents requeue. Both online workspace and spectator dialogs cancel on close. The sink now rereads current preferences when a queued cue begins playback, and a blocking fake-player regression proves a cue queued before mute is dropped. **Status: queued cancellation, late-event rejection and playback-time mute handling corrected.** Active audio is not interrupted; playback-time theme/volume changes, activity replacement and audio-device failures remain incompletely covered. The installed NVDA audio player’s cross-thread interrupt safety was not established. |
| CB-26 | P2, confirmed speech defect; corrected | Missing last-move data was treated as a starting position even when the current board was midgame. `describe_position_without_move` distinguishes actual ply zero, latest confirmed position with incomplete history, and an unavailable predecessor. `test_incomplete_live_position_description_does_not_claim_starting_position` covers the regression. **Status: corrected for spectator summary.** Other display contexts rely on their own branch/variation/saved-position descriptions. |

### Earlier findings CB-01 through CB-14

The previous comprehensive audit report remains the evidence source for CB-01 through CB-14 and X-01/X-02. Its residual findings still apply: CB-10 and CB-12 are partial; exhaustive command/control parity is not established; manual online race combinations and branch/variation feedback remain unverified. The full suite passed after this phase’s changes; no new failure in those areas was found. This does not independently re-prove every prior fix.

## B. State ownership and consistency

| State | Owner and contract |
|---|---|
| Authenticated online game, confirmed moves and clocks | `OnlineGameSession` owns server-authoritative immutable snapshots. `OnlineGamePositionSource` owns the history cursor. UI polling must bind displayed FEN to the exact consumed snapshot; it must not pair a queued snapshot with mutable newer source state. |
| Spectator game position and validated history | `SpectatorSession` publishes delayed stream snapshots; `SpectatorCursor` owns validated FEN/move/clock history, review ply, gap state and `HistoryReconciliation`. History installs are validated and replacement is atomic. Stream workers publish only; UI timer applies snapshots. |
| Broadcast round/game PGN and correction lineage | `BroadcastRoundSession` owns accepted round games, round generation, correction revision/game and per-game synchronized clock. Round callbacks are rejected when their connection generation is obsolete. Viewer cursor installs corrected board, history and per-ply clock observations together. |
| Offline board and clocks | Existing offline game/controller/session ownership remains separate; this phase did not migrate it to spectator/online history contracts. |
| PGN review | `PGNReview` remains the source of parsed mainline and seek state; controller/application adapters expose navigation. Full offline/PGN cursor parity was not changed. |
| Displayed position and analysis | Workspace/application source determines the selected source position; hypothetical branch and engine-line preview own separate display positions. Engine capability policy remains at service/controller boundaries as documented in the prior report. This phase did not weaken policy. |
| Sounds | `SoundCoordinator` deduplicates by workspace/event ID and rejects canceled workspaces. `NVDAWaveSoundSink` owns bounded queued playback and drops canceled queued events. Audio already underway is outside this cancellation boundary. |
| Lifecycle | UI timer applies stream data and refreshes presentation clocks; workspace close cancels engine jobs, reconciliation, speech and queued sounds, then closes source/stream/engine resources. Late online/broadcast/history results are generation or revision fenced where tested. |

## C. File-level implementation report

| Files | Behavioral correction and verification |
|---|---|
| `application/position_sources.py`, `application/board_workspace.py`, `presentation/history_controls.py` | Shared validated/live history bounds, latest-history availability and snapshot-bound online cursor projection; source/control regressions pass. |
| `sessions/spectator.py`, `presentation/position_subject.py`, `presentation/move_speech.py`, `ui/spectator_dialogs.py`, `ui/workspace_dialog.py` | Atomic clock/history replacement, explicit missing clock entries, parsed broadcast history reuse, retry state, correct incomplete-position description, historical/variation clock presentation and directional history wording; spectator/session/UI and formatter tests pass. |
| `sessions/broadcast_round.py` | Durable correction revision/game snapshots and clock re-anchoring or stale marking; session regressions pass. |
| `ui/workspace_dialog.py` | Online queued snapshots render only a FEN derived from their own history; close cancels queued sound events; online regression passes. |
| `application/sound_coordinator.py`, `presentation/sound_feedback_service.py`, `ui/sound_player.py` | Workspace sound cancellation and late-event rejection; coordinator and fake-player regressions pass. |
| `tests/unit/test_position_sources.py`, `test_history_controls.py`, `test_spectator_session.py`, `test_broadcast_round_session.py`, `test_broadcast_retry.py`, `test_lichess_online_session.py`, `test_sound_coordinator.py`, `test_sound_player.py`, `test_ui_presentation_boundaries.py` | New deterministic regressions for CB-15–22 and CB-25–26; selected audio and viewer integration behavior is exercised using production components. |
| `docs/superpowers/plans/2026-12-09-behavioral-stabilization-phase-2.md` | Records the evidence-based plan, implementation evidence and explicit unfinished checks. |

## D. Operation parity matrix

This matrix records tested/supportable behavior, not proof of exhaustive parity. Typed commands are parsed centrally and several paths dispatch through `BoardWorkspaceSession`; specialized native and keyboard handlers still exist.

| Operation | Offline | Online | PGN | Public spectator | Broadcast | Hypothetical branch | Engine variation |
|---|---|---|---|---|---|---|---|
| Board/piece/rank/file inspection | Available | Available subject to source policy | Available | Read-only | Read-only | Branch board | Preview board |
| Previous/next history | Local game history | Source cursor; history review is read-only | `PGNReview` cursor | Validated history boundary only | Validated broadcast history | Branch undo/redo | PV previous/next |
| First/latest/live | Source-specific | Live source position | PGN endpoints | Latest validated history and confirmed live are distinct | Latest confirmed broadcast | Branch root/parent | Captured root/line endpoints |
| Move submission | Play mode and legal move validation | Server-authoritative live writable state only | Unavailable | Unavailable | Unavailable | Hypothetical branch only | Unavailable |
| Engine analysis | Policy/mode dependent | Denied for active competitive game | Policy dependent | Policy dependent and account guard required | Policy dependent and account guard required | Source-policy checked | Existing result inspection; new search checked |
| Clock/status/last move | Source data | Authoritative server data | Recorded PGN data | Delayed observation or recorded history | Estimated live broadcast or recorded history | No real-game clock | No real-game clock |
| Typed command aliases | Parser/catalog covers common actions | Same semantic command where capability permits | Same semantic command where available | Read-only command set | Read-only command set | Analysis/branch commands | Line preview commands |

Full command × source × interaction-mode × adapter equivalence is **not established**. CB-23 remains open beyond the specific history and engine-line routes tested here; CB-24 still lacks focus and installed NVDA speech verification.

## E. Tests and external evidence

Commands run after implementation, including the correction-announcement and stale-callback regressions:

```text
python -m pytest -q
1505 passed, 3 skipped
python -m ruff check addon/globalPlugins/accessibleLichess tests scripts
All checks passed
python scripts/check_architecture.py
Architecture boundaries passed
python -m pyright addon/globalPlugins/accessibleLichess/accessible_lichess/application
0 errors, 0 warnings, 0 informations
scons
`accessibleLichess-0.1.0.nvda-addon` is up to date
python scripts/validate_addon_package.py
Validated accessibleLichess-0.1.0.nvda-addon
```

The 1,505-test result, lint, architecture, Pyright, package build and archive validation were rerun after adding typed-command presenter routing, the source-history adapter parity regression, typed spectator last-move access, engine-line feedback parity regressions, quiet-stream clock label refresh coverage, no-event history retry and eventual recovery, stale-export rejection, the default rate-limit cooldown case, and playback-time queued sound mute handling.

Three tests were skipped: two opt-in live API tests and one test requiring `CHESSBEACON_UCI_ENGINE`. No authenticated move, account mutation or other remote write was performed. Current official Lichess specifications say public ongoing game streams are delayed by three moves and cap simultaneous streams per IP; the broadcast round PGN stream sends initial games and full updated game PGNs, with clock comments included by default when available. See [game stream specification](https://raw.githubusercontent.com/lichess-org/api/master/doc/specs/tags/games/api-stream-game-id.yaml) and [broadcast round PGN stream specification](https://raw.githubusercontent.com/lichess-org/api/master/doc/specs/tags/broadcasts/api-stream-broadcast-round-broadcastRoundId-pgn.yaml). This phase did not capture a live active game sequence.

Manual NVDA interaction was not performed. Automated tests and package validation cannot verify actual speech, focus restoration, braille, keyboard interception or audio output. Use the manual acceptance checklist in the [previous comprehensive report](comprehensive_behavioral_stabilization_report.md) when a targetable installed NVDA runtime is available.

## F. Remaining risks and required follow-up

- CB-18 still needs lifecycle tests for connection loss/reconnect, finish and close; the quiet-stream test uses a deterministic clock-reading fixture.
- CB-19 still needs cancellation tests for close during fetch or while retry is scheduled; fake-thread coverage proves timer scheduling, eventual successful export installation, rate-limit delay and stale-export rejection without another stream event.
- CB-20/21 need a broader event-sequence test covering multiple corrections, shortened history, result changes, clock gaps, unaffected analysis anchors and old generations.
- CB-22 needs UI polling integration tests for terminal backlog, source replacement, reconnect and pending move confirmation.
- CB-23 remains open for the complete operation/source/mode/adapter matrix. The newly fixed typed engine-line route and selected PGN/engine-line comparisons do not establish all-operation parity.
- CB-24 still needs real workspace outcomes for branch/engine-line presentation, focus assertions, and manual NVDA speech ordering; current adapter parity tests inject deterministic outcomes.
- CB-25 cancels queued cues, rejects late events and honors mute changes before playback begins. Active audio interruption, queued theme/volume updates, activity replacement and failure handling remain partly unverified; the installed NVDA audio player’s cross-thread interrupt safety was not established.
- CB-16/17 tests use synthetic PGN fixtures; no current live broadcast with clocks was observed. The public spectator delay remains intentional.
- Offline/PGN cursor ownership, complete engine input/settings/routing audits, full fair-play transition coverage and broad failure-isolation checks remain areas for a dedicated pass; this phase made no fair-play policy changes.
- Do not infer NVDA runtime success or rated-game readiness from the passing Python suite or package build.
