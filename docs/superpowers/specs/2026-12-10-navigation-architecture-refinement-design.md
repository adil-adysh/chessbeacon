# ChessBeacon Navigation Architecture Refinement

**Status:** Draft for user approval  
**Repository base:** fetched `origin/main` at `a280c2f805cca5c11d8000dd25f181f38b04c40a`  
**Baseline:** `python -m pytest -q` → 1,536 passed, 3 skipped

## Intent

Give chess history, user analysis branches and engine variation previews stable, independent navigation meanings. A user should know what a key or command will move before invoking it, regardless of branch contents or whether an engine preview is open. Keep state changes, policy checks, feedback and rendering aligned with one semantic operation.

## Goals

- Page Up/Down always navigate actual source history.
- Shift+Page Up/Down undo and redo the active hypothetical branch.
- Ctrl+Page Up/Down move within the selected engine variation only.
- Preserve existing source, analysis-workspace and `EngineLineViewer` cursor ownership.
- Add non-destructive actual-history navigation to offline gameplay, using confirmed session snapshots instead of the session's destructive game undo action.
- Make typed commands, keyboard aliases and native controls dispatch the same semantic operation.
- Keep engine candidate selection separate from variation movement.
- Validate policy, source capability and domain boundary before closing a preview, changing a cursor, cancelling analysis or producing feedback.
- Preserve branches when changing source-history positions; preserve source and branch cursors while moving within an engine preview.
- Route speech, sound, focus and engine invalidation from the accepted navigation outcome.
- Preserve active-game fair-play restrictions and the behavior that detached spectator/broadcast analysis remains displayed during unrelated live updates.

## Non-goals

- Add previous/next-candidate keyboard shortcuts or command-only candidate cycling. Candidate selection remains available through Alt+1–8, `selectline N`, and the engine result list.
- Persist hypothetical branches across workspace or add-on restarts.
- Change chess legality, Lichess APIs, engine strength settings, or unrelated board shortcuts.
- Add native controls for every branch-tree operation; `undo`, `redo`, and `branch N` remain command operations.

## Current behavior and verified gaps

`controller.keyboard.map_board_gesture` currently maps unmodified Page Up/Down to `previous_board_move` / `next_board_move`. `BoardWorkspaceSession._resolve_board_navigation` chooses source history or branch undo/redo according to the active branch node, so a key's meaning changes with hidden branch state. Ctrl+Page Up/Down maps to `analysis_prev_line` / `analysis_next_line`; those commands move a selected preview when one exists and otherwise invoke the dialog's engine-candidate cycling callback. This conflates candidate selection with movement inside a selected line.

The source, analysis branch and engine preview already have distinct owners. PGN, online, spectator and broadcast readers provide history cursors. `OfflineGamePositionSource` currently provides no `HistoryNavigator`; the immutable `SessionSnapshot` does contain initial FEN and confirmed UCI history. Native history buttons use semantic source commands. Engine-result list handlers currently create preview viewers directly in the dialogs, bypassing `BoardWorkspaceSession` candidate-selection dispatch.

The fetched base is `a280c2f805cca5c11d8000dd25f181f38b04c40a`. The working tree also contains uncommitted feedback consolidation from a separately paused Phase 2 goal; this work will preserve those files and changes.

## Approaches

1. **Remap keys and patch dispatch conditions.** This is smaller, but UI feedback and engine transitions would continue to infer effects from command names and current state. It does not resolve the underlying architecture request.
2. **Explicit operations through the existing workspace, with a semantic outcome.** Keep cursor ownership in source adapters, `AnalysisWorkspace`, and `EngineLineViewer`; remove dynamic Page Up/Down resolution and implicit candidate cycling; extend `CommandResult` with a navigation outcome consumed by both UI adapters. Add the missing offline source-history cursor. **Selected.** This changes the shared contract without adding a second cursor-owning coordinator.
3. **Create a new coordinator that owns all navigation cursors.** This centralizes ownership by moving state out of existing source, branch and preview objects, creating a broad migration and risking duplicate mutable state. It is unnecessary for explicit operation dispatch.

## Navigation contract

| Input | Semantic operation | Command route |
|---|---|---|
| Page Up / Shift+A | Previous actual source move | `prev` / `previous_move` |
| Page Down / Shift+D | Next actual source move | `next` / `next_move` |
| Shift+Page Up | Undo hypothetical branch move | `undo` / `analysis_undo` |
| Shift+Page Down | Redo hypothetical branch move | `redo` / `analysis_redo` |
| Ctrl+Page Up / Alt+Shift+A | Previous move in selected engine variation | `prev line` / explicit engine-preview command |
| Ctrl+Page Down / Alt+Shift+D | Next move in selected engine variation | `next line` / explicit engine-preview command |
| Alt+1–8, `selectline N`, result list | Select and open one engine candidate | `analysis_select_line` |
| `insertline` | Explicitly copy selected engine line into the branch | `analysis_insert_line` |

Aliases share the canonical command and implementation. `previous_board_move` and `next_board_move` are removed after migrating their callers. `analysis_prev_line` and `analysis_next_line` are migrated to names that state they move within an engine preview; the human-readable `prev line` / `next line` grammar and Alt+Shift aliases remain compatible. Candidate cycling is removed from engine-preview movement. With no selected line, Ctrl+Page Up/Down returns concise no-line feedback and changes no state.

The command field retains normal typing. Board gestures remain scoped to board focus; Shift+A/D remain source-history aliases. The wx key adapter must pass Shift and Control with Page Up/Down without dispatching the same event twice.

## State ownership and display

- **Source history cursor:** its `HistoryNavigator` owns the selected actual ply and follows the source's latest confirmed position when not detached. For a detached cursor, later moves extend the latest boundary without moving the selected ply, consistently across online, spectator and broadcast sources. If a correction removes the selected ply, reconcile to the latest still-validated ply. Offline navigation is added to its source adapter as a read-only cursor over `SessionSnapshot.initial_fen` and `move_uci`; it never calls `OfflineGameSession.perform_action(UNDO)`.
- **Hypothetical branch cursor:** `AnalysisWorkspace` continues to own the persistent sibling-preserving branch keyed to its source position. Actual-history navigation in Analyze activates the branch for the new source position; returning restores the saved branch. Branch undo/redo does not change source history.
- **Engine variation cursor:** `EngineLineViewer` continues to own selected candidate and preview ply. Selecting a candidate starts at that line's captured root. Moving in the preview does not change source history or branch state and does not retarget/restart the root engine analysis.
- **Displayed position:** workspace snapshot derivation selects a temporary engine preview when active; otherwise an Analyze branch when active; otherwise the source cursor. All inspection and square queries use this effective display.
- **Offline Play behavior (design call):** navigating away from the latest offline position moves the workspace to read-only View while retaining Play readiness. Returning to the latest source position restores Play only if the offline session remains writable. A move submission from a detached cursor is rejected at the source owner. Incoming offline moves while reviewing a historical ply extend the latest boundary without displacing the selected ply.
- **History identity:** source cursor identities must remain stable when moves append after an earlier ply so its analysis branch remains recoverable, and must distinguish a replacement/divergent history at that ply so stale branches cannot attach to a different position.

## Domain transitions and boundaries

1. **Source history during Analyze:** validate and move the source cursor; close an engine preview only after the source move is accepted; activate the branch for the resulting source identity; preserve every previous branch. Reanalyze only if the active target changes and the policy permits.
2. **Branch movement during engine preview:** validate Analyze authorization and branch undo/redo availability first. On acceptance, close the preview, move the branch once, then refresh the displayed position and analysis target. At an unavailable boundary, preserve the preview and all other state.
3. **Source history during engine preview:** validate source-history availability first. A rejected boundary leaves the preview open. An accepted source move closes the preview and follows source-history behavior above.
4. **Engine preview movement:** require a selected, authorized line; advance only its viewer cursor. Do not restart the captured root search or modify source/branch state.
5. **Candidate selection:** validate engine authorization and rank availability, then select the candidate through the shared workspace dispatch. A candidate selection resets that preview to the candidate's root; it does not alter the analysis branch or source cursor.
6. **Live source updates:** all streaming source adapters follow the same cursor rule: while following live, their selected source position advances; after a user detaches to an earlier history ply, keep that selected ply while extending the latest available boundary. `live` / return-to-live explicitly rejoins the newest position. If an authoritative correction removes the selected ply, clamp to the latest still-validated ply and report the correction. Apply source-specific policy and clock behavior independently.
7. **Analyze live-follow versus active exploration:** while the source follows live and the visible Analyze branch is still at its source root, a new confirmed move advances to the branch for the new source position and keeps the existing move-arrival speech/sound behavior. Once the user makes a hypothetical branch move or opens an engine preview, treat that display as detached: preserve its branch/preview and focus during live updates and suppress unrelated arrival feedback. This narrows the earlier broad Analyze-arrival behavior for actively explored branches/previews to match this request's explicit Scenario E; the user can correct this interpretation during design approval.

All boundaries are domain-specific: source history announces beginning/end or unavailable later history; branch undo/redo reports branch-specific boundary or missing-Analyze feedback; engine-preview movement reports start/end or “No engine line selected. Select a line from the engine results.” A rejected operation does not close a preview, switch modes, mutate another cursor, invalidate valid engine work, move focus or play a move sound.

## Semantic outcome and presentation

Use a typed navigation outcome attached to the existing `CommandResult`, rather than introducing a component that owns cursors. The outcome records navigation domain and direction, previous/resulting source and display identities, effective-display/source/branch cursor change flags, preview opened/closed effects, and whether the effective engine target changed. Existing `CommandResult.move`, message and focus target remain the move facts, concise feedback and focus instruction. Failed navigation retains its rejection message and does not carry a successful outcome.

Both UI adapters consume this outcome for move wording, moving-side color, domain context, sound preference/origin, focus restoration and engine-work invalidation. Successful branch and engine-line steps announce the move applied or undone. A concise context cue may occur on domain entry; `status` reports the active navigation domain without exposing cursor IDs or implementation details. Capture, check, promotion, castling and terminal details continue to come from the existing `MoveRecord` presentation authority. Duplicate callbacks for one operation produce at most one automatic announcement and cue; repeated intentional navigation remains audible.

History sounds use the history preference; branch sounds use the hypothetical preference; preview sounds use the variation preference. Sound routing comes from the accepted domain outcome, not individual key handlers. Engine target invalidation is requested for a real source/branch target change, not for a preview ply change.

## UI and policy

Keep existing source-history and engine-preview controls where relevant; expose analysis branch undo/redo through the specified keyboard bindings and command help rather than adding redundant buttons. Update button enabled state from source history bounds and selected preview availability. Native engine-result selection dispatches the same `analysis_select_line` operation as Alt+rank and `selectline N`. A focused control that disappears during a successful transition returns focus to the board; source/branch navigation initiated from command input does not steal focus unless its result explicitly requests it.

Engine authorization is checked for candidate selection and every preview move. Policy revocation clears or rejects cached results through the existing policy and analysis coordinators. Game-history navigation remains read-only. No keyboard binding or hidden control is treated as a policy boundary.

## Verification

Automated tests will cover:

- Canonical and compatibility gesture mappings, including Shift/Control combinations and no dispatch when a text control owns focus.
- Source history, branch undo/redo, and engine-preview movement against offline, online, PGN, spectator and broadcast sources where their capabilities allow.
- Offline move-history review without mutating the owning session; append while detached, return-to-latest, move rejection while detached, session undo/restart and divergent-history identity.
- Actual history while an analysis branch or engine preview is displayed; branch navigation while a preview is open; preserve preview at rejected source/branch boundaries.
- Candidate selection via Alt-rank, typed `selectline N` and native result list; no implicit candidate cycling from Ctrl+Page.
- Source, branch and preview cursor isolation; no unnecessary engine restart on preview movement; stale result and policy revocation behavior.
- One speech/sound outcome per accepted navigation, correct domain preference, no feedback on rejected/boundary operations, and status/help text.
- Detached analysis preservation during live-source updates, including board display and focus.

Run focused tests followed by full pytest, Ruff, architecture checks, Pyright, SCons, add-on package validation and `git diff --check`. Manual NVDA acceptance must verify modifier normalization/interception, command-field typing, labels/disabled buttons, speech, focus, sounds, and the boundary/domain transitions; mocked tests cannot stand in for this runtime check.

## Remaining builder decisions

Stable offline history identity must distinguish line replacement while preserving branch identity for unchanged prefixes. The implementation plan should choose a deterministic source cursor token from the authoritative initial position and move prefix, or add an equivalent immutable history-line identity to the offline snapshot/source contract. Preserve policy enforcement in source and engine owners regardless of this identity choice.
