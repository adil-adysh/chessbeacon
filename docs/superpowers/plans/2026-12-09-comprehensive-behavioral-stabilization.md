# ChessBeacon Behavioral Stabilization Plan

## Objective and baseline

Validate and stabilize existing behavior from the refreshed local `main` commit `5c8526760733d0a52432f099a295872732c4abe2` (local `main` was one commit ahead of fetched `origin/main` at `0d43b9e7f2ccb7e6c68cbf144380e192c2b7291d`). Work is on `codex/comprehensive-behavioral-stabilization`; the user chose to keep the current checkout instead of creating a linked worktree.

Baseline: `python -m pytest` — 1,458 passed, 3 skipped; `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` — passed; `python scripts/check_architecture.py` — passed; `python -m pyright addon/globalPlugins/accessibleLichess/accessible_lichess/application` — 0 errors, warnings, or informations.

The user supplied the behavioral contract and explicitly requested implementation, tests, validation, API investigation, documentation, and final reports. The existing codebase already contains substantial synchronization and accessibility work; do not replace it wholesale.

## Validated findings to date

| ID | Priority | Current status | Evidence and scope |
|---|---|---|---|
| CB-01 | P2 | Source semantics corrected; runtime recheck required | Shared monotonic clock service remains in place for competitive/broadcast sources. The official public game stream is explicitly delayed by three moves, so its readings are now labeled historical/delayed and frozen instead of being presented as a ticking estimate based on delayed FEN turn. API evidence is linked in the final audit. NVDA rendering remains unverified. |
| CB-02 | P1 | Corrected; full reconnect matrix remains | `SpectatorView` exposes the latest validated history ply, completeness and reconciliation-needed state. A gap preserves confirmed positions, disables stepping across the unknown tail, and complete stream or export history is atomically installed; stale cached export can trigger a 15-second-throttled refresh. Added gap/recovery and metadata-only tests. |
| CB-03 | P1 | Corrected for FEN-based engine inputs | Spectator and online position identities now ignore history-prefix hashes when source/game, ply and FEN are unchanged. Regression verifies new history does not publish a same-FEN engine target change. The production online workspace now consumes `application.game_updates` for snapshot semantics. |
| CB-04 | P1 | Corrected | Typed `HistoryCorrection` records last unchanged and first changed ply separately; pure extensions are not corrections; anchors at the unchanged boundary survive, while an anchor at the changed ply is invalidated. Regressions cover both boundaries and extension behavior. |
| CB-05 | P1 | Corrected for semantic state; race matrix remains | Source checks the expected semantic target without transport revision. The session revalidates expected FEN and complete move history under its lock before accepting a move, while retaining the revision guard for legacy callers. Clock-revision submission regression passes; opponent/game/source race cases remain. |
| CB-06 | P1 | Corrected | Shared planner validates appended history, emits opponent moves only, uses shared move facts and game/ply/UCI IDs, and returns nothing for a correction. Own confirmations remain on pending-move path. Multi-move opponent catch-up is summarized once. Tests cover own/opponent, capture, repeated UCI, corrections and summary wording. |
| CB-07 | P1 | Corrected at controller/source boundary; UI runtime remains unverified | `OnlineGamePositionSource` now owns the only navigation cursor. The controller stores the server move history needed to render a selected FEN, but does not navigate its own cursor; the workspace applies the selected source FEN and derives history move details from `move_at(ply)`. Online keyboard navigation dispatches through the workspace source. Integration regressions cover pinning while moves arrive and explicit Return to Live. |
| CB-08 | P1 | Semantics now reach viewer; event matrix remains | Broadcast round snapshots carry authoritative correction game IDs through resync; watcher forwards the flag into atomic `replace_snapshot_with_history`, suppressing ordinary move sound for corrections. Tests verify resync carries correction IDs; corrected-viewer cases remain. |
| CB-09 | P2 | Button corrected; end-to-end paths remain | Return to Live is enabled when the actual displayed workspace position is detached even if source cursor follows live. Command/shortcut behavior still needs mode/focus and workspace tests. |
| CB-10 | P2 | Partially corrected | Workspace source-change callbacks now emit history sound for successful PGN/online/spectator navigation; existing planner test exposed and fixed catch-up sound when pinned. Full three-input semantic parity and duplicate prevention still need coverage. |
| CB-11 | P1 | Partially corrected | `SpectatorCursor.validated_history()` feeds current line-history and PGN serialization, preserving template headers and comments on the unchanged move prefix; saves remain worker-threaded. Gaps can only export known history. UI partial-export disclosure and save/reconnect/correction integration tests remain. |
| CB-12 | P2 | Partially audited | Source capability policy is tested across all contexts and capabilities, and contextual help is catalog-backed. The compatibility matrix is documented, but exhaustive command × workspace × input parity still requires manual NVDA checks. |
| CB-13 | P2 | Corrected for online catch-up | Online move speech checks whether the source was following live; pinned updates are silent. Multi-opponent-move catch-up is summarized once, and catch-up sounds use one latest-move cue. Tests cover the sound and announcement policies. |
| CB-14 | P1 | Corrected for online/offline cues; spectator remains neutral | Online results map by player role and terminal status; offline results map human-versus-engine outcomes, draws and neutral unknown-role endings. Spectator results use a generic completion cue. Tests cover classifiers. |
| Cross-cutting | P1 | Corrected for online workspace | `application.game_updates.classify_game_update` now interprets accepted online snapshots in production, so clock/metadata updates do not rebuild the board. Broadcast and spectator transitions remain source-specific. |
| Cross-cutting sound queue | P2 | Corrected | Bounded audio queue now preserves queued results, game-start and low-time cues by evicting an ordinary cue when full. Saturation regression added. Workspace-specific cancellation of already queued/playing sounds remains unresolved. |

## Implementation plan

### Stage 1 — Semantic state, history and correction integrity

Files: `sessions/spectator.py`, `application/game_updates.py`, `application/workspace.py`, `application/position_sources.py`, `sessions/broadcast_round.py`, `application/broadcast_models.py`, `ui/spectator_dialogs.py`, `ui/broadcast_dialog.py`.

- Add deterministic tests for partial history state, a one/multi-ply gap, retries, atomic reconciliation, stale generation rejection, and preservation of the latest confirmed position.
- Define explicit validated history boundaries and correction boundary fields. Preserve unchanged positions at the correction boundary and invalidate only later anchors.
- Carry correction/append/metadata/clock/result/reconnect semantics from source acceptance through the viewer update path; integrate the existing classifier where it removes concrete duplicate interpretation, or remove it if a smaller existing contract is better.
- Keep history completeness separate from displayed position and analysis input identity. History becoming available at the same FEN must not cancel a FEN-only engine job.

### Stage 2 — Online move acceptance and single navigation owner

Files: `lichess/online_session.py`, `application/position_sources.py`, `application/board_workspace.py`, `controller/controller.py`, `ui/workspace_dialog.py`.

- Add tests for clock/metadata revision before submission, intervening opponent move, terminal state, duplicate request, source replacement, reconnect, and confirmation/rejection races.
- Validate a move atomically against game identity, expected semantic position/history, player color, turn, status, mode, pending state, readiness, legality and policy. Transport-only revisions must not reject it; semantic changes still must.
- Make the online position source own history navigation. Remove controller cursor replay and have the controller render the selected source position; preserve square focus and last-move semantics.

### Stage 3 — Navigation, speech, sound and result parity

Files: `application/board_workspace.py`, `application/sound_events.py`, `application/sound_coordinator.py`, `presentation/sound_feedback.py`, `presentation/sound_feedback_service.py`, `presentation/announcements.py`, `ui/workspace_dialog.py`, `ui/spectator_dialogs.py`, `ui/sound_player.py`.

- Test button, shortcut and typed navigation through the same semantic outcome, including repeated intentional navigation and failed-boundary behavior.
- Fix own-move announcement handling; use stable game/ply/move identities and the shared move presenter. Keep own confirmation distinct from opponent move feedback.
- Derive Return to Live from the displayed workspace state, not only the source cursor; restore a meaningful mode and focus and retain reusable analysis branches.
- Suppress unrelated live move announcements/sounds while pinned, summarize reconnect catch-up, and classify terminal sounds by status and player role. A spectator never gets a personal victory/defeat cue.
- Audit asynchronous audio queue saturation, closed-workspace events, shutdown and failure isolation; keep licensed sound assets unchanged unless new evidence justifies a change.

### Stage 4 — Authoritative history, export and command capabilities

Files: `sessions/spectator.py`, `application/position_sources.py`, `application/line_document.py`, `ui/spectator_dialogs.py`, `application/commands.py`, `application/command_reference.py`, `presentation/command_help.py`, both workspace dialogs.

- Test saved PGN and engine line history after live updates, gaps, reconnect and correction. Use only validated cursor history; preserve source metadata where available and keep file I/O off the UI thread.
- Derive line numbering and preceding moves from current validated history, not an old export snapshot.
- Document a capability/help matrix for offline, online, PGN, spectator, broadcast, hypothetical and engine-preview contexts; unsupported commands explain why, but exhaustive input parity still requires manual NVDA checks.

### Stage 5 — Full cross-cutting verification and reports

- Inspect engine settings propagation, fair-play boundaries, worker generations/cancellation, UI focus, sound preferences/asset licensing, and resource cleanup against the requested contract.
- Revalidate current Lichess API schemas and collect bounded, read-only public stream/broadcast evidence. Label captured and synthetic cases accurately; do not mutate accounts or games.
- Run deterministic event-sequence and integration tests across transport → session → source → workspace → presentation, plus full suite, Ruff, architecture check, Pyright, SCons and package validation.
- Update architecture and user docs. Produce the audit report, per-file implementation report, architecture report, behavior/input parity matrix, exact test report, concrete manual NVDA checklist and remaining-risk list in `docs/comprehensive_behavioral_stabilization_report.md`.
- Do not claim NVDA runtime validation unless the installed add-on is exercised under a running NVDA instance. Record unavailable live targets as unverified.

## Review focus

- Clock/metadata revision must preserve both the displayed position and a valid move request, while an intervening opponent move rejects it.
- A single missing stream move must not masquerade as complete history or enable invalid cursor navigation.
- A correction immediately after an anchor preserves that anchor; a correction at or before it invalidates it.
- New history for the same FEN does not cancel analysis; a changed engine input does.
- Own move confirmation never raises or duplicates an opponent announcement; repeated UCI moves at different plies remain distinct events.
- A pinned historical/branch/variation position gets no unrelated move sound or speech, and Return to Live remains available.
- Invalid, stale or obsolete-generation corrections never overwrite the newest confirmed source state.
- Offline/PGN functionality and fair-play restrictions remain intact across all input mechanisms.
