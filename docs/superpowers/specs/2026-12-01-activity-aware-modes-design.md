# ChessBeacon Activity-Aware Modes Design

> **Policy update (2026-12-02):** The later user clarification supersedes the account-activity engine restriction below. Engine recommendations for offline analysis, PGN review, and watched public spectator games do not require a Lichess account-activity check. Engine assistance remains denied in the user's own active competitive-game and correspondence contexts. The separate hypothetical-branch editing restriction for public live games remains account-aware.

## Goal

Make activity selection lead directly to the appropriate interaction, preserve navigation and analysis branches across source history, and enforce source-aware capabilities at the application and owning-session boundaries. The acceptance basis is the 10 product requirements and 15 invariants in the supplied ChessBeacon requirements brief.

## Audit findings

| Finding | Classification | Evidence and effect |
| --- | --- | --- |
| New/resumed offline sessions do not select Play. | Confirmed defect | `ui/workspace_dialog.py:_install_session` installs and renders a session; `application/board_workspace.py:set_position_source` demotes Analyze to View and otherwise preserves the prior mode. A new game can therefore open in View. |
| Online Play is selected before the first server snapshot. | Confirmed defect | `controller/controller.py:begin_online_game` selects Play before `OnlineGameSession` has synchronized. UI move readiness is not tied to the accepted snapshot transition. |
| PGN, spectator and broadcast source installation does not select the authorized default mode. | Confirmed defect | PGN uses `controller.load_review` and source binding; `WatchGameDialog._ensure_position_source` binds spectator/broadcast readers. Neither resolves Analyze/View from source policy. |
| Source replacement while analyzing always changes to View, with no incoming-source default. | Confirmed defect | `BoardWorkspaceSession.set_position_source` calls `_change_mode(View)` before replacing ports. It can also stop work before the new source is validated. |
| Source-history commands leave Analyze before attempting navigation. | Confirmed defect | `BoardWorkspaceSession.dispatch` changes to View before `_navigate_source`; a boundary failure still changes mode. Existing test `test_source_history_boundary_failure_still_leaves_analyze_for_view` codifies this behavior. |
| Mode-transition cleanup occurs before transition authorization. | Confirmed defect | `_change_mode` runs `_before_mode_change` before `AnalysisModeCoordinator.set_mode` validates Analyze/Play. A rejected transition can cancel unrelated valid work. |
| Hypothetical branch edits and engine recommendations share one permission. | Confirmed design limitation | `Capability` has no branch-edit capability; `PolicyService` classifies `ANALYSIS_MUTATION` as an engine action; both workspace and spectator mode guards ask for `ENGINE_RECOMMENDATIONS`. Branch editing consequently depends on engine/fair-play permission. |
| Main-workspace analysis permission is read from the controller context, not a unified active-source contract. | Confirmed design risk | `ChessDialog._can_analyze_mode` asks `ChessController.require_capability`; source identity and policy context are separate. This makes defaults and authorization vulnerable to drift when sources change. |
| `OfflineGamePositionSource.submit_move` uses a fixed offline-analysis context. | Confirmed adapter mismatch; not a demonstrated bypass | The adapter's check is context-inaccurate, but `OfflineGameSession` and `OfflineGameController` recheck move ownership and readiness before mutation. Retain the owning-session check and make adapter context source-aware. |
| Square and typed moves use different UI paths. | Acceptable boundary split with a consistency obligation | Square selection handles origin/destination and promotion; typed SAN/UCI goes through command dispatch. Both ultimately use `BoardWorkspaceSession` for branch moves or an owning game session for real moves. Add equivalence coverage and keep authorization below both paths. |
| Main and spectator dialogs duplicate presentation adapters. | Acceptable incremental structure | Both already use `BoardWorkspaceSession` and `AnalysisModeCoordinator`; source-specific callbacks remain necessary for rendering, focus, and announcements. Keep semantic decisions in shared pure-Python owners. |
| Docs describe source navigation switching to View. | Stale documentation | `docs/analysis_modes.md`, `docs/keyboard_commands.md`, `README.md`, and `docs/architecture.md` describe the behavior the new requirements replace. |

`ChessController.set_position_snapshot` intentionally preserves the current mode during revisions of the same session. That is appropriate for independent position updates; source installation, session readiness and policy changes should drive mode resolution instead of resetting mode on every snapshot.

## Current workflow trace

| Workflow | Current behavior | Required behavior |
| --- | --- | --- |
| Continue offline / new local human / new engine game | Session installation can preserve View or force View from Analyze. | Play immediately; pause/engine wait changes readiness, not conceptual mode. |
| Resume offline PGN | Restored session starts paused, then installs without selecting Play. | Play while paused; no move accepted until resumed. |
| Online connect/challenge/start/resume | Controller enters Play in `begin_online_game`, before confirmed snapshot. Stream later applies authoritative state. | View or synchronizing readiness until first current server snapshot; then Play. Historical cursor remains View-only. |
| Freeform board | Analysis-only session can retain previous mode. | Analyze when branch editing is authorized; otherwise View. |
| Local PGN / completed Lichess import | `load_review` selects View; source binding does not promote it. | Analyze when branch editing is authorized; otherwise View. |
| Watch Live / official broadcast | Reader/cursor is installed; default remains whatever the coordinator held, normally View. | Analyze when branch editing is authorized; otherwise View. |
| Source history and return live | Analyze is demoted before navigation; branch objects remain keyed by source position. | Stay in Analyze when still authorized; cancel only work tied to the old displayed position after successful navigation; restore the branch keyed to the new position. |
| Settings/menu/reopen activity | Page selection and hiding preserve the workspace and session. | Continue preserving source, mode, branch, sessions and workers; page selection alone does not end a game. |
| Add-on restart | Protected online activity marker makes engine authorization unknown/denied until refresh; saved offline PGN resumes paused. | Keep unknown activity fail-closed for assistance; allow navigation; resume offline game in Play after source installation. |

## State and policy decisions

Keep one interaction-mode owner. Resolve the mode from activity intent, source identity, source capabilities, execution readiness and current policy; do not add a second mode state machine.

1. **Separate capabilities.** Keep board inspection and source-history navigation independent from engine authorization. Add a distinct hypothetical-branch-edit capability. Keep engine recommendations, external/AI assistance and real move submission separately authorized.
2. **Hypothetical editing.** Permit it for freeform analysis and completed-game review without an installed engine. Deny it on an active competitive/correspondence source. For spectator/broadcast branches, require authoritative account activity with no active competitive games. This prevents spectator analysis from bypassing the existing account-wide fair-play boundary.
3. **Engine assistance.** Preserve the current account-wide restriction: active or unknown account activity denies recommendations in offline, PGN, spectator and broadcast workspaces. Preserve denial in local human-versus-human games, including paused sessions; retain the existing allowed paused engine-practice workflow and never-connected offline analysis.
4. **Real moves.** Only the owning offline or online session can mutate the game. Require Play, source writability, fresh position and session authorization. Online submission additionally requires an accepted current snapshot, live cursor and no unresolved duplicate pending request; Lichess remains authoritative.
5. **Mode defaults.** New/resumed local games default to Play even if paused. Active online games default to Play only after authoritative synchronization. Freeform, PGN, spectator and broadcast sources default to Analyze when branch editing is permitted, otherwise View. Historical positions of an active online game remain View-only.
6. **Rejected operations.** Validate policy and transition eligibility before cleanup. A failed mode request or boundary navigation preserves source, mode, branch, focus, notation and unrelated jobs. A successful source-position navigation cancels jobs tied to the old position, preserves its branch, then restores/creates the target branch.
7. **Live updates.** Keep source cursor, live-follow state, persistent branch cursor and temporary engine-PV cursor distinct. Live updates may advance the source while an analysis branch remains displayed. `live`/Home returns to the latest source position and its matching branch without deleting older branches.

## Authorization and data boundaries

- The shared application dispatcher authorizes semantic branch edits and mode changes for both typed and square-selected actions.
- Source adapters expose source identity, policy context, history and move submission only where supported; adapters never grant policy by themselves.
- `PolicyService` remains the sole policy authority. Engine search checks remain in `EngineAnalysisController`/service boundaries and result presentation; active source/session checks remain in offline/online owners.
- `AnalysisWorkspace` remains the owner of copied, sibling-preserving branches keyed by source session and source position. It never writes to PGN, offline session, online game or spectator stream.
- `AnalysisJobManager`, `AnalysisOrchestrator`, `EngineLineViewer` and `EngineExplorationService` retain their existing job identity, cancellation, temporary-board and stale-result roles.
- UI adapters keep wx/NVDA work on the UI thread, preserve logical focus, and announce one concise mode/source transition. No network or engine I/O moves to the UI thread.

## Traceability

| Requirements | Implementation focus | Invariants protected |
| --- | --- | --- |
| PR-01, PR-07 | Source-aware mode resolver and readiness transitions | INV-02, INV-06, INV-14, INV-15 |
| PR-02 | Navigation capabilities and control state | INV-04, INV-05, INV-13 |
| PR-03, PR-09 | Separate branch and engine capabilities | INV-01, INV-03, INV-04, INV-07, INV-08, INV-09 |
| PR-04, PR-05 | History cursor and branch switching | INV-05, INV-07, INV-09, INV-12 |
| PR-06 | Shared semantic dispatch and owning-session moves | INV-02, INV-10, INV-11 |
| PR-08 | Stable source-aware policy decisions and denial messages | INV-03, INV-04, INV-15 |
| PR-10 | Focus, labels, speech and text-control behavior | INV-12, INV-13, INV-14 |

## Acceptance evidence

Automated coverage will exercise default modes/readiness, branch identity on history navigation, branch preservation at boundaries and live updates, typed/square move parity, online not-ready and historical move rejection, policy denial by source/context, stale asynchronous results, and rejected-operation state preservation. Full pytest, Ruff, architecture checks, SCons and package validation are required. Pure-Python tests do not prove NVDA focus, speech or key interception; those remain manual acceptance checks.
