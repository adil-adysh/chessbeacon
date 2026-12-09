# ChessBeacon Behavioral Stabilization Report

## Scope and evidence

This audit was run on 2026-12-09 against local `main` at `5c8526760733d0a52432f099a295872732c4abe2`, based on fetched `origin/main` at `0d43b9e7f2ccb7e6c68cbf144380e192c2b7291d`. The work was performed on `codex/comprehensive-behavioral-stabilization`. Existing changes were preserved; the audit added focused behavior changes and regressions.

The starting baseline was 1,458 passed and 3 skipped tests. The final result is recorded below. Automated tests do not validate NVDA speech, focus, keyboard capture or installed add-on behavior.

## A. Validated findings

| ID | Severity | Status | Evidence, cause and correction |
|---|---|---|---|
| CB-01 | P2 | Confirmed and fixed | Public Arena game clocks came from a stream delayed by three plies, with no running-side field. Treating delayed FEN turn as live clock owner was unsafe. Spectator readings are now fixed historical/delayed values and speech names the delay. `test_spectator_stream.py`, `test_game_clock.py`. |
| CB-02 | P1 | Confirmed and fixed | History could stop at a gap without distinguishing partial history from complete history or reliably retrying stale export reconciliation. The cursor exposes latest validated ply, completeness and reconciliation-needed state; navigation does not cross an unknown tail; complete PGN is installed atomically and stale reconciliation is rate limited. Spectator session and history-control regressions cover gap, recovery and metadata-only updates. |
| CB-03 | P1 | Confirmed and fixed | History-prefix acquisition changed engine identity even when source, ply and FEN were unchanged. Engine targets now use semantic source position identity; history availability does not cancel equivalent analysis. Position-source regression covers unchanged FEN. |
| CB-04 | P1 | Confirmed and fixed | Correction events conflated the unchanged boundary and first affected ply, risking unnecessary or late engine-anchor invalidation. `HistoryCorrection` carries both; anchors on the shared boundary survive and anchors at/after the affected ply are cleared. Tests cover correction after and at an anchor, plus pure extension. |
| CB-05 | P1 | Confirmed and fixed | A clock-only revision could invalidate a valid move request. Submission now validates expected FEN and move history atomically in the online session; transport revision alone is not the semantic guard. Clock update before submission is tested. Opponent-move and reconnect race cases remain outside the test matrix. |
| CB-06 | P1 | Confirmed and fixed | Online move feedback had a runtime failure and inconsistent own/opponent handling. A shared planner validates appended UCI history and gives opponent events stable game/ply/move identities; own confirmation stays on the pending-move path. Multi-opponent-move batches now produce one speech summary. Tests cover own moves, captures, repeated UCI, corrections and catch-up wording. |
| CB-07 | P1 | Confirmed and fixed | Online history cursor state existed in both controller and source. The online source now owns the navigation cursor; controller state only renders the source-selected FEN and confirmed move history. Keyboard navigation dispatches through the workspace. Regressions cover live advance while pinned and Return to Live. |
| CB-08 | P1 | Confirmed and fixed | Broadcast round resync identified corrected games but the viewer discarded that meaning. Correction game IDs now travel in round snapshots to atomic replacement, and correction moves do not receive ordinary move sounds. Session tests cover correction IDs; UI boundary checks cover forwarding. |
| CB-09 | P2 | Confirmed and fixed | Return to Live availability ignored a detached displayed position when the source cursor itself still followed live. Projection now considers displayed-position detachment and source availability. Projection test added. |
| CB-10 | P2 | Partially fixed | Shared workspace source navigation now drives sound and speech for online/PGN paths, and pinned catch-up sound is suppressed. The command/shortcut/button parity surface still has separate native UI paths and needs manual input verification. Existing planner and workspace tests cover selected paths, not every control/context pair. |
| CB-11 | P1 | Confirmed and fixed for validated history | Spectator PGN saving and line history could use a stale exported prefix. Current validated cursor history now drives both; serialization preserves template headers and annotations on the unchanged prefix. Gaps export only known history, and reconciliation can fetch again with throttling. Serialization/session tests cover freshness; end-to-end save dialogs remain unverified in NVDA. |
| CB-12 | P2 | Partially audited | Source capability policy is explicitly tested across every `GameContext` and `Capability`; contextual command help is catalog-backed. Watch Live rejects unsupported write commands in plain language. A complete executable matrix of every typed command, shortcut and native control for all seven workspace contexts is not present; treat exhaustive command parity as unresolved. |
| CB-13 | P2 | Confirmed and fixed for live online feedback | Pinned online live changes no longer announce moves or play ordinary catch-up sounds. Catch-up sound uses one latest-move cue; multiple opponent moves use one summary announcement. Existing sound-plan and announcement tests cover policy. Branch/variation speech and sound still require manual NVDA acceptance. |
| CB-14 | P1 | Confirmed and fixed for online and offline result cues | Online terminal statuses distinguish player victory/defeat, draw, abort/no-start and unknown no-winner completion. Offline results now distinguish draw and human-versus-engine victory/defeat; two-human or unknown-role decisive outcomes use a neutral completion cue. Spectator results remain neutral. Result classifier tests cover these mappings. |
| X-01 | P1 | Confirmed and corrected in online workspace | `application/game_updates.py` was covered by unit tests but unused in production. Online accepted snapshots now pass through the classifier; clock/metadata changes do not rebuild the board, and confirmed moves/corrections do. A source contract test prevents the production path from bypassing it again. Spectator/broadcast retain source-specific transition logic because their history and correction models differ. |
| X-02 | P2 | Confirmed and fixed | When the bounded sound queue was full, result and low-time cues could be dropped behind ordinary move sounds. Important result/start/low-time cues now evict a queued ordinary cue where possible. A saturated-queue regression verifies result priority. |

## B. Implementation report

| Files | Change and verification |
|---|---|
| `application/position_sources.py`, `controller/controller.py` | Removed the second online history cursor and made the source-selected FEN the rendered controller position. Tested through online source/workspace navigation and server updates. |
| `application/sound_events.py`, `presentation/announcements.py`, `presentation/sound_feedback.py` | Added online/offline result classification, validated opponent move announcements, catch-up summary wording, and pinned catch-up sound suppression. Unit tests cover outcomes, move facts, stable IDs and pinned policies. |
| `lichess/online_session.py` | Revalidates expected semantic FEN/history atomically for move submission, independent of clock-only revisions. Online session tests pass. |
| `lichess/spectator_stream.py`, `presentation/game_clock.py` | Marked public spectator readings historical/delayed and stopped presenting a delayed turn as the current running side. Stream and clock tests pass. |
| `presentation/history_controls.py`, `sessions/spectator.py` | Added history completeness/gap/reconciliation state, correction boundaries, atomic replacement, validated history serialization and analysis-anchor invalidation. Session/history tests pass. |
| `sessions/broadcast_round.py`, `ui/spectator_dialogs.py` | Preserved authoritative correction IDs through UI dispatch; refreshed/reconciled history and suppressed ordinary correction feedback. Broadcast/session and UI contract tests pass. |
| `ui/workspace_dialog.py` | Routed online snapshot interpretation through the semantic classifier, used source-owned navigation, summarized opponent catch-up, and selected role-aware result cues. Full suite and Pyright pass. |
| `ui/sound_player.py` | Prioritized results, game start and low-time sounds over queued ordinary move sounds. Saturated-queue regression passes. |
| `docs/clock_synchronization.md`, `docs/keyboard_commands.md` | Documented fixed delayed public clocks and online catch-up feedback behavior. |
| `tests/unit/test_board_view.py`, `test_broadcast_round_session.py`, `test_game_clock.py`, `test_history_controls.py`, `test_lichess_online_session.py`, `test_position_sources.py`, `test_sound_events.py`, `test_sound_player.py`, `test_spectator_session.py`, `test_spectator_stream.py`, `test_ui_presentation_boundaries.py`, `test_online_move_announcements.py` | Added or updated regressions for the defects and boundaries described above. |

The implementation plan is in [the stabilization plan](superpowers/plans/2026-12-09-comprehensive-behavioral-stabilization.md).

## C. Architecture report

- **Authoritative position:** online session owns server-confirmed game state; `OnlineGamePositionSource` owns online history selection; controller renders the selected FEN and retains confirmed move facts. Spectator cursor owns validated history and its cursor. Broadcast round session owns authoritative round PGNs and correction IDs. Offline session remains authoritative for local board and clocks.
- **Event flow:** accepted online snapshots are semantically classified before workspace rendering and feedback. Stream workers publish snapshots; UI timers apply them on the UI thread. Broadcast callbacks carry a generation and are discarded if the round/session generation changed. Spectator history replacement validates before atomically swapping state.
- **Position identity:** engine identity uses source/cursor/FEN; transport revision, clock and metadata alone do not invalidate a search. Changed FEN/history corrections invalidate only affected analysis anchors.
- **Clock synchronization:** authenticated Board API values use the current authoritative turn; public spectator values are fixed delayed observations; broadcast round details and PGN clocks retain source-specific freshness. See [clock synchronization](clock_synchronization.md).
- **Navigation:** the online source is the only online history cursor. The controller’s offline/PGN navigation remains owned by its existing session/review APIs. Engine PV preview remains read-only and uses its own preview cursor.
- **UI and feedback:** workspace availability and source capabilities drive major affordances; command errors are presented as plain text. Typed online move announcements and sound events have stable identities. Result and low-time sounds receive bounded-queue priority.
- **Lifecycle:** stream/session closure, workspace generation checks and engine job tickets protect many asynchronous paths. Sound playback is bounded and nonblocking.

Remaining architecture weaknesses: offline and PGN navigation do not yet share the same cursor ownership model as online; every command/control/input path does not yet derive from one executable operation matrix; queued or currently playing sound cannot be canceled by workspace after it has entered the audio sink; actual NVDA focus, speech and shutdown behavior still need manual acceptance.

## D. Behavioral compatibility matrix

`Yes` means supported when the named capability or source data is available. `Conditional` means the noted policy/mode applies. `No` means intentionally unavailable.

| Operation | Offline game | Online game | PGN review | Arena spectator | Official broadcast | Hypothetical branch | Engine variation preview |
|---|---|---|---|---|---|---|---|
| Board, piece, rank/file inspection | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Source history navigation | Yes | Yes, read-only while detached | Yes | Conditional on validated history | Conditional on validated PGN | Branch tree/undo/redo | PV previous/next only |
| Return to latest/live position | N/A | Yes | Latest PGN position | Yes | Yes | Return to source/branch | Return to captured root |
| Real move submission | Play mode | Play mode at live writable position | No | No | No | No; branch moves only | No |
| Hypothetical branch editing | Analyze mode | No on competitive game | Analyze mode | Analyze mode | Analyze mode | Yes | No |
| Engine recommendations | Conditional on source policy and mode | No for active competitive game | Conditional on account-wide policy | Conditional on account-wide policy | Conditional on account-wide policy | Conditional on source policy | Existing result can be inspected; new search is policy checked |
| Clock/status/last-move queries | Source data available | Current server state | Historical PGN data | Delayed/live or historical data | PGN/broadcast data | Branch position | Preview position |
| Typed command help | General catalog | General catalog plus policy denials | General catalog | Context-filtered spectator topics | Context-filtered viewer topics | Branch/analysis topics | Line-preview topics |

Typed commands and many shortcuts route through `BoardWorkspaceSession`; online history keyboard actions were moved to that route. Several native actions still use specialized handlers. **Exhaustive** command × workspace × keyboard/button parity has not been proven by automation and is an explicit residual item.

## E. Testing and external evidence

Final commands and results:

```text
python -m pytest
1477 passed, 3 skipped

python -m ruff check addon/globalPlugins/accessibleLichess tests scripts
All checks passed

python scripts/check_architecture.py
Architecture boundaries passed

python -m pyright addon/globalPlugins/accessibleLichess/accessible_lichess/application
0 errors, 0 warnings, 0 informations

scons
Built accessibleLichess-0.1.0.nvda-addon

python scripts/validate_addon_package.py
Validated accessibleLichess-0.1.0.nvda-addon
```

The three skips were two opt-in live API integration tests and one engine-dependent test requiring `CHESSBEACON_UCI_ENGINE`. No authenticated move, account mutation or remote write was performed.

The current [Lichess public game-stream specification](https://raw.githubusercontent.com/lichess-org/api/master/doc/specs/tags/games/api-stream-game-id.yaml) documents a three-move delay for ongoing public games. The [broadcast round PGN stream specification](https://raw.githubusercontent.com/lichess-org/api/master/doc/specs/tags/broadcasts/api-stream-broadcast-round-broadcastRoundId-pgn.yaml) describes an initial round PGN followed by full updated PGNs and game-add updates. A read-only request to one currently listed broadcast round returned HTTP 200 and round metadata but no games, so it did not establish observed live game event behavior. A public TV-feed probe timed out; its behavior remains unobserved. The public endpoint and broadcast API documentation support the source-specific clock/history rules, but no live move sequence was captured in this audit.

No Lichess audio assets were added. Existing generated ChessBeacon sounds and the custom-pack import path remain; this change did not independently establish redistribution rights for Lichess sound files.

## F. Manual NVDA acceptance checklist

The installed add-on was **not** manually exercised. NVDA’s process was present, but no NVDA window was exposed by the desktop automation interface; therefore installation/restart and actual speech/focus acceptance were not claimed.

When a targetable NVDA session is available:

1. Install the built add-on, restart NVDA, open/close/reopen ChessBeacon with `NVDA+Alt+C`.
2. Navigate all board edges in both orientations; verify square names, speech and focus restoration.
3. In offline play, exercise a normal move, capture, castling, en passant and all four promotion choices; verify move speech, sounds and terminal result cue.
4. Load valid and invalid PGNs; navigate with square focus and command focus; verify history, FEN, focus and sound behavior.
5. In authenticated online play, verify a confirmed own move is announced once, an opponent move once, a rejected move does not change the board, and a clock-only update does not reject a move. Do not use a rated game for this check.
6. Pin online history and analyze a branch while live events arrive; verify no unrelated move speech/sound, then Return to Live and verify the latest position and appropriate mode.
7. In Watch Live, verify the public clock says it is delayed/historical and does not count down as exact; test a history gap, recovery, correction and PGN save.
8. In official broadcasts, verify round PGN updates, correction handling, navigation and result feedback.
9. Exercise typed commands, keyboard shortcuts and native controls for status, clocks, last move, history, Return to Live, engine lines and engine stop; check focus while using text fields.
10. With an installed UCI engine, inspect analysis settings propagation, cancel searches, switch sources, close the workspace and unload/reload; verify stale results and sounds do not appear after closure.

## G. Remaining risks

- Full typed-command/shortcut/native-control parity across every workspace remains unverified.
- NVDA runtime speech, braille, focus behavior, key interception, installed package lifecycle and actual audio playback were not observed.
- Authenticated move race tests do not yet cover every opponent-move/reconnect/terminal transition combination.
- Live Lichess event behavior remains partially unobserved: broadcast metadata had no games, and the TV-feed request timed out.
- Sound queue priority reduces loss of important cues, but audio already playing and queued workspace cues cannot be canceled per workspace.
- Offline/PGN cursor ownership remains separate from the online-source model.
- The audit did not change fair-play policy. Existing policy tests keep engine assistance denied in active competitive/correspondence contexts; manual UI checks must still exercise cached/stale analysis paths.
- No claim is made that this add-on is ready for rated play.
