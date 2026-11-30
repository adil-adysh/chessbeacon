# Unified View, Analyze, and Play Modes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add explicit View/Analyze/Play interaction state, isolated analysis branches, and bounded line exploration for PGN and spectator workflows without changing source games.

**Architecture:** Keep source activity and capability policy in their existing owners. Add a separate interaction-mode model and `AnalysisBranch`, then a staged exploration controller over the single serialized `EngineService`. Extend typed commands and connect the branch/result flow to the existing board dialogs and centralized speech coordinator.

**Tech Stack:** Python 3.11+, bundled python-chess 1.11.2, pytest, Ruff, SCons, wx/NVDA adapter.

**Spec:** `docs/superpowers/specs/2026-11-29-unified-analysis-modes-design.md`

## Global Constraints

- “Keep `python-chess` authoritative for legality, SAN/UCI, board copies, and engine interfaces.”
- “Reuse the single serialized `EngineService` UCI process; do not start a process per line or branch.”
- “Keep blocking engine work off the NVDA UI thread.”
- “Retain source activity (`GameContext`/session identity), interaction mode, and fair-play capability as independent state.”
- “Bounds: at most 4 root candidates, 8 explicit rank selectors, 20 requested plies, 4 retained candidate paths, and one active exploration job per shared engine service. Report invalid bounds; never silently truncate.”
- “Scores are represented White-oriented and tied to the exact position searched. Partial PVs are reported as partial.”
- “A currently active live game may switch between Play and read-only View while its game session, clocks, and server updates continue. Analyze is available only when fair-play policy permits it; active competitive account state denies engine use and hypothetical analysis.”
- “Entering Analyze while an engine PV is being inspected starts from the underlying source position.”
- “Switching View → Analyze again at the same source position resumes the existing in-memory branch and cursor for that app session.”
- No spectator path may submit a move through the authenticated game API. Preserve existing key-focus boundaries, package identity, and offline functionality.

## Review Focus

- **Live spectator advances while Analyze is open:** copied branch and results remain current; view restoration uses the selected source snapshot and never rewrites the cursor from a worker. Test in Task 4 with `test_watch_game_live_update_does_not_replace_analysis_branch`.
- **Account becomes competitive during an exploration stage:** cancel and suppress future stages/result speech, including View `line`/`lines`. Test in Task 2 with `test_exploration_rechecks_policy_between_stages` and Task 5 with `test_stale_disallowed_exploration_is_not_announced`.
- **Engine supports fewer MultiPV candidates or returns a short/illegal PV:** return only legal engine output and mark partial/available count. Test in Task 2 with `test_exploration_reports_available_candidates_and_short_pv`.
- **Explicit selector path changes the position at each step:** rank N is chosen from a fresh MultiPV result at that current position, never from the original PV. Test in Task 2 with `test_line_rank_path_selects_each_rank_at_its_stage`.
- **Mode/command misuse on writable and read-only sources:** View rejects hypothetical moves; Analyze cannot bypass policy; Play routes only through the owning game session; malformed commands stay editable. Test in Tasks 1, 3, and 4 with `test_interaction_modes_are_separate_from_game_context`, `test_view_mode_rejects_moves_and_play_uses_session`, and `test_invalid_analysis_command_preserves_input`.

---

### Task 1: Interaction modes and isolated analysis branch

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/interaction_mode.py`
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/engine/branch.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/controller.py`
- Test: `tests/unit/test_interaction_mode.py`
- Test: `tests/unit/test_analysis_branch.py`
- Test: `tests/unit/test_controller.py`

**Interfaces:**
- Produces: `InteractionMode(str, Enum)` with `VIEW`, `ANALYZE`, `PLAY`; a separate interaction state property and `set_interaction_mode(mode: InteractionMode, *, can_analyze: Callable[[], bool], can_play: Callable[[], bool]) -> InteractionMode`. Entering Analyze or Play requires its source callback to authorize it; switching mode never mutates `GameContext` or changes the engine policy.
- Produces: `AnalysisNode(node_id, parent_node_id, san, uci, fen, ply_depth, source, position_id, evaluation, child_ids)` and `AnalysisBranch(source_session_id: str, source_position_id: str, root_fen: str)` with `board -> chess.Board`, `current_fen -> str`, `current_node_id -> str`, `position_id -> str`, `revision -> int`, `history -> tuple[AnalysisNode, ...]`, `push_notation(notation: str, source: str = "user") -> AnalysisNode`, `undo() -> AnalysisNode | None`, `redo(child_id: str | None = None) -> AnalysisNode | None`, `parent() -> AnalysisNode | None`, `root() -> AnalysisNode`, `select_node(node_id: str) -> AnalysisNode`, and `associate_engine_result(result: AnalysisResult) -> None`.
- Consumes: existing `GameContext`, `Capability`, `PolicyError`, and `BoardState`; no NVDA/wx imports.

- [x] **Step 1: Write failing branch and mode tests**

Add tests proving an analysis branch copies the root, legal SAN/UCI moves affect only its board, illegal notation preserves cursor/state, undo/redo/parent/root/select-node work across sibling variations, node SAN/UCI/FEN/source metadata and revisions are correct, and results are associated with the exact analyzed node. Add mode tests that unauthorized Analyze/Play transitions fail closed and that a mode switch leaves `GameContext` unchanged.

- [x] **Step 2: Run focused tests to verify failure**

Run: `python -m pytest tests/unit/test_analysis_branch.py tests/unit/test_interaction_mode.py tests/unit/test_controller.py -q`
Expected: FAIL because the branch and independent interaction mode are not implemented.

- [x] **Step 3: Implement mode state and `AnalysisBranch`**

Use a copied `chess.Board` rooted from the validated FEN; retain an in-memory parent/children tree and cursor so a user move can branch without destroying sibling lines. Keep app/session `AppMode` and interaction state separate. `set_interaction_mode` receives source capability callbacks and fails closed for Analyze/Play; engine searches still check their service/controller guards separately. Have `ChessController` reject board move entry in `VIEW`; leave session-owned move submission for the later UI routing task.

- [x] **Step 4: Run focused tests**

Run: `python -m pytest tests/unit/test_analysis_branch.py tests/unit/test_interaction_mode.py tests/unit/test_controller.py -q`
Expected: PASS; source PGN and original controller board remain unchanged by branch moves.

- [x] **Step 5: Commit stage 1**

```bash
git add addon/globalPlugins/accessibleLichess/accessible_lichess/controller/interaction_mode.py addon/globalPlugins/accessibleLichess/accessible_lichess/engine/branch.py addon/globalPlugins/accessibleLichess/accessible_lichess/controller/controller.py tests/unit/test_interaction_mode.py tests/unit/test_analysis_branch.py tests/unit/test_controller.py
git commit -m "feat: add isolated analysis branches and interaction modes"
```

### Task 2: Bounded staged engine exploration

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/engine/exploration.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/engine/service.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/engine/models.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/engine/configuration.py`
- Test: `tests/unit/test_engine_exploration.py`
- Test: `tests/unit/test_engine_service.py`

**Interfaces:**
- Produces immutable `ExplorationResult(job_id, source_position_id, lines, requested_plies, complete, error)` and line results containing `rank_path`, UCI/SAN sequence, `final_fen`, White-oriented final score, depth/settings, completeness, and explanation.
- Produces `ExplorationBudgets(per_stage_seconds: float = 10.0, overall_seconds: float = 60.0)` and `EngineExplorationService(engine_service: EngineService)` with `explore_line(fen, source_position_id, rank_path, requested_plies, options, *, budgets, authorize, is_current, callback) -> str`, `explore_lines(fen, source_position_id, count, requested_plies, options, *, budgets, authorize, is_current, callback) -> str`, and `cancel(job_id: str) -> bool`.
- Consumes: `EngineService.start_analysis(...)`/`stop_analysis(...)`, `AnalysisResult`, `Variation`, `EngineOptions`, and branch legal move validation. The exploration service owns one job at a time per `EngineService`; it never creates a second process.

- [x] **Step 1: Write failing staged-search tests**

Use deterministic fake UCI output to test rank 2 at root followed by rank 1 after the chosen move; separate search at each explicit selector; one PV for the remainder; final evaluation at the final FEN; `lines` uses root MultiPV PVs but separately evaluates each final line FEN; missing MultiPV and short PV are partial; malformed/illegal PV is rejected; per-stage/overall time bounds stop work; cancellation and capability changes prevent later stages; concurrent exploration requests do not overlap. Verify the exploration request uses no more than four candidates even if general engine preferences allow more.

- [x] **Step 2: Run the focused test to verify failure**

Run: `python -m pytest tests/unit/test_engine_exploration.py -q`
Expected: FAIL because the exploration service and result types are not present.

- [x] **Step 3: Implement immutable results and bounded exploration orchestration**

Orchestrate each stage through the existing service callback and retain the active underlying search ID for cancellation. Apply exact bounds from the design, set the requested PV length for the remaining continuation, validate every selected move using python-chess, push only on a temporary copy, and obtain a fresh final-position score (including one final-position search per `lines` candidate). Check `authorize()` and `is_current()` before each stage and again before delivery. Enforce both configured per-stage and overall budgets, including for depth-limited searches. Preserve the engine's actual candidate count; do not clamp invalid user requests.

- [x] **Step 4: Run focused exploration and engine-service tests**

Run: `python -m pytest tests/unit/test_engine_exploration.py tests/unit/test_engine_service.py tests/unit/test_engine_controller.py -q`
Expected: PASS; existing engine process ownership, engine-opponent service, and fair-play checks still hold.

- [x] **Step 5: Commit stage 2**

```bash
git add addon/globalPlugins/accessibleLichess/accessible_lichess/engine/exploration.py addon/globalPlugins/accessibleLichess/accessible_lichess/engine/service.py addon/globalPlugins/accessibleLichess/accessible_lichess/engine/models.py addon/globalPlugins/accessibleLichess/accessible_lichess/engine/configuration.py tests/unit/test_engine_exploration.py tests/unit/test_engine_service.py
git commit -m "feat: add staged MultiPV line exploration"
```

### Task 3: Exploration command grammar and dispatch

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/commands.py`
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py`
- Test: `tests/unit/test_commands.py`

**Interfaces:**
- Produces typed `BoardCommand` arguments for `view`, `analyze`, `play`, `line`, `lines`, `nextline` alias, `selectline N`, `readline`, `branch`, `parent`, `root`, `back`, `undo`, and `redo`. `branch` summarizes/selects available child variations, `parent` moves to the parent node, `root` returns to the branch root, and `back` exits the branch to its saved View snapshot. `undo`/`redo` move backward/forward along the active branch while preserving sibling children.
- Produces validated exploration command values with rank path, requested plies, or candidate count; `parse_board_command(text: str) -> BoardCommand` continues to reject malformed input with `ValueError` and `execute_board_command` continues to preserve failed input.
- Grammar: `line <rank-path>(<length>)`; `lines <count>(<length>)`; `nextline` followed by the same rank-path form; whitespace around tokens is accepted; length is positive plies or a positive integer followed by `m` meaning twice that many plies.

- [x] **Step 1: Add parser tests for valid syntax and boundaries**

Add tests for all supplied forms including `line 1(4)`, `line 2>1(4)`, `line 2>1>2(6)`, `line 1(4m)`, `lines 4(8)`, and `nextline 2>1(4)`, including whitespace/case variation. Test invalid ranks/counts/lengths, >8 selectors, >20 converted plies, >4 root lines, malformed parentheses, and length shorter than selector count. Test branch-specific `back` does not parse as `prev` history navigation.

- [x] **Step 2: Run parser tests to verify failure**

Run: `python -m pytest tests/unit/test_commands.py -q`
Expected: FAIL for the new commands and validation cases.

- [x] **Step 3: Implement typed command parsing and dispatch cases**

Parse and normalize typed values in the command module; keep command parsing independent of UI/policy. Route mode/branch/line actions to typed handlers, while leaving existing SAN/UCI and online move handling unchanged. Add explicit help strings for the new forms.

- [x] **Step 4: Run command and relevant controller tests**

Run: `python -m pytest tests/unit/test_commands.py tests/unit/test_controller.py tests/unit/test_spectator_session.py -q`
Expected: PASS; current history and SAN/UCI commands retain their behavior.

- [x] **Step 5: Commit stage 3**

```bash
git add addon/globalPlugins/accessibleLichess/accessible_lichess/controller/commands.py addon/globalPlugins/accessibleLichess/nvda_integration.py tests/unit/test_commands.py
git commit -m "feat: add branch exploration commands"
```

### Task 4: Board dialogs, session routing, and speech

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/analysis_modes.py`
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/presentation/speech.py`
- Test: `tests/unit/test_analysis_modes.py`
- Test: `tests/unit/test_speech.py`
- Test: `tests/unit/test_controller.py`
- Test: `tests/unit/test_engine_controller.py`

**Interfaces:**
- Consumes mode, branch, exploration, and command contracts from Tasks 1–3.
- Produces `AnalysisModeCoordinator(source, mode_state, exploration, *, dispatch_to_ui, announce)` for `ChessDialog` and `WatchGameDialog`, with `set_mode(mode: InteractionMode) -> None`, `branch_for(source_session_id: str, source_position_id: str, root_fen: str) -> AnalysisBranch`, `restore_view() -> ViewSnapshot`, `select_line(rank: int) -> ExplorationLineResult`, and `next_line_move() -> str | None` / `previous_line_move() -> str | None`. It owns branch lifetimes and view snapshots but calls existing source session methods for Play moves.
- Produces source-aware behavior: View/Analyze switches, session-owned Play move routing, source-view snapshot restoration, branch position rendering, line selection/navigation, and worker-result dispatch to the UI thread.
- Produces centralized speech events for mode changes, line request/completion, concise `lines` summaries, line selection, and hypothetical move navigation. Add an explicit `readline` handler without automatic full-line speech.

- [x] **Step 1: Add UI-coordinator tests for source and branch lifecycles**

Test PGN View→Analyze→View, spectator View→Analyze→View, repeated Analyze resumes the branch, opening Analyze from PV starts at source FEN, active game supports Play↔View but denies Analyze under active-game policy, Play from historical online viewing requires returning to the latest confirmed position, Play moves go only through the owning session, live updates continue without replacing the frozen branch, and focus/orientation/source cursor are restored.

- [x] **Step 2: Run focused UI-adapter model tests to verify failure**

Run: `python -m pytest tests/unit/test_analysis_modes.py tests/unit/test_controller.py tests/unit/test_engine_controller.py -q`
Expected: FAIL for new coordinator lifecycles and mode transitions.

- [x] **Step 3: Integrate workers and accessible board behavior**

Keep UI board display bound to the branch only while Analyze is active, stop/suppress stale jobs on source/mode/policy changes, restore the snapshot on View, preserve native command input typing, and restore focus after notifications. Ensure line browsing does not mutate the underlying PGN, spectator, offline session, or online session. When returning to Play from a historical online view, require the explicit latest-position action before accepting moves.

- [x] **Step 4: Add concise semantic speech and run focused tests**

Test exactly one mode announcement; `lines` summary only; rank/move/final score/depth and partial wording for a selected line; explicit full-line read; correct move-number/side as the line cursor moves; no speech from canceled or unauthorized results. Run: `python -m pytest tests/unit/test_speech.py tests/unit/test_analysis_modes.py tests/unit/test_controller.py tests/unit/test_engine_controller.py -q`.
Expected: PASS; notifications do not steal focus and hypothetical actions are clearly identified.

- [x] **Step 5: Commit stage 4**

```bash
git add addon/globalPlugins/accessibleLichess/nvda_integration.py addon/globalPlugins/accessibleLichess/accessible_lichess/ui/analysis_modes.py addon/globalPlugins/accessibleLichess/accessible_lichess/presentation/speech.py tests/unit/test_analysis_modes.py tests/unit/test_speech.py tests/unit/test_controller.py tests/unit/test_engine_controller.py
git commit -m "feat: integrate analysis modes with accessible board workflows"
```

### Task 5: Regression suite, documentation, packaging, and PR

**Files:**
- Modify: `docs/architecture.md`
- Modify: `docs/engine_integration.md`
- Modify: `docs/keyboard_commands.md`
- Modify: `docs/lichess_keyboard_compatibility.md`
- Modify: `docs/ui_navigation.md`
- Modify: `docs/nvda_accessibility_test_checklist.md`
- Create: `docs/analysis_modes.md`
- Create: `docs/branch_exploration_syntax.md`
- Modify as needed: tests from Tasks 1–4

**Interfaces:**
- Documents exact mode/source/policy boundaries, command grammar, search strategy, output score semantics, focus/speech behavior, and manual NVDA/Stockfish acceptance checks.
- Clearly labels `line`, `lines`, `nextline`, and branch commands as ChessBeacon-specific extensions, not official Lichess commands.

- [x] **Step 1: Complete cross-cutting regression tests**

Cover stale result suppression after source move or policy transition, pending-job cancellation, one shared active job, branch result association with exact analysis FEN, requested plies including `m`, move-number speech, unchanged spectator/PGN source histories, and the active competitive account guard for `eval`, `best`, `line`, `nextline`, `lines`, and automatic analysis.

- [x] **Step 2: Run the full test suite and lint**

Run: `python -m pytest`
Run: `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`
Expected: all tests pass and Ruff reports no issues.

- [x] **Step 3: Update requested user and contributor documentation**

Document mode transition rules, exact command syntax and bounds, `back` versus history `prev`, `selectline N` and `readline`, final-position score semantics (including per-line final evaluation for `lines`), partial PV handling, account-wide engine policy, live spectator freezing/restoration, and manual NVDA/real-Stockfish acceptance steps. Correct the engine guide's inaccurate spectator permission sentence.

- [x] **Step 4: Build and validate the add-on archive**

Run: `scons`
Run: `python scripts/validate_addon_package.py`
Expected: one valid `accessibleLichess-*.nvda-addon`, required modules present, and no bytecode. Remove only old generated add-on artifacts if the validator requires a single archive.

- [x] **Step 5: Complete manual checks and report limitations**

With NVDA 2026.3.1 and a configured local UCI engine, manually installed and exercised the add-on: opening, mode announcements and gating, hypothetical moves, branch choices and undo, staged engine line search/selection/readback, selected-line navigation, source restoration, and branch resume. NVDA reported zero errors. PGN and live spectator UI, both orientations, active-account denial, cancellation, and shutdown remain covered by automated tests or the manual checklist and were not exercised in this live session; report those limits explicitly.

- [x] **Step 6: Commit stage 5, push branch, and open a draft PR without merging**

```bash
git add docs tests
git commit -m "docs: cover unified analysis modes and branch exploration"
git push -u origin codex/unified-analysis-modes
gh pr create --base main --head codex/unified-analysis-modes --title "Add unified analysis modes and branch exploration" --body-file <prepared-body-file>
```

The final PR report includes the URL, five-stage changes, validation evidence, actual NVDA/Stockfish verification, and remaining limitations. Do not merge or publish a release.
