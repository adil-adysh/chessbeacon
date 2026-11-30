# Phase 1 Defect Stabilization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix confirmed PR #10 regressions before extracting application workflows, while preserving server authority, fair-play policy and keyboard behavior.

**Architecture:** Keep the current module boundaries for this phase. Add small pure-Python state and result contracts where they let tests cover behavior without importing NVDA or wx; adapt both dialog adapters to propagate those outcomes.

**Tech Stack:** Python 3.11+, bundled python-chess, pytest, Ruff, SCons and the existing NVDA/wx adapter.

**Spec:** `docs/architecture_inventory.md` and the user-provided ChessBeacon production architecture master prompt.

## Global Constraints

- Keep Python 3.11 compatibility, tabs, type hints, Ruff's 110-character line limit and no new runtime dependencies.
- Keep source, analysis branch and temporary engine preview separate.
- Preserve account-wide fair-play checks and server-authoritative online move confirmation.
- Do not claim headless tests verify native NVDA focus, speech or wx construction.
- Do not change add-on IDs, package names, vendored code, endpoints or credentials.

## Review Focus

- Root analysis node has no UCI move; line navigation must preserve a valid focused square and remain reversible.
- Denied/invalid semantic commands must retain text; accepted async online moves must not be confused with server confirmation.
- A historical source cursor blocks real moves but must not block an eligible Analyze branch move.
- A canceled engine callback arriving after a new same-position request must not replace the newer result.
- The extracted spectator view state can be tested headlessly, but native dialog construction still requires NVDA/wx runtime validation.

---

### Task 1: Make spectator initial view state testable

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/spectator_view_state.py`
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py` (`WatchGameDialog.__init__`)
- Test: `tests/unit/test_spectator_view_state.py`

**Interfaces:**
- Produces `SpectatorBoardViewState(focused_square: str = "e4", white_at_bottom: bool = True)` with an initialized `analysis_square` derived from `focused_square`.
- The dialog copies the initialized values from this component before creating controls.

- [x] Add tests for default focus/orientation and for deriving `analysis_square` from a supplied focused square.
- [x] Run `python -m pytest tests/unit/test_spectator_view_state.py -q`; confirmed collection failed because the component was absent.
- [x] Implement the small immutable view-state component and use it before any dialog field reads.
- [x] Re-run the focused test and `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`.

### Task 2: Make branch-root navigation safe

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/engine/branch.py`
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py` (both line-navigation paths)
- Test: `tests/unit/test_analysis_branch.py`

**Interfaces:**
- Adds `AnalysisNode.destination_square: str | None`, returning the destination coordinate for a non-root UCI move and `None` at the root.
- Dialogs use the current focused square as the root fallback.

- [x] Add root/non-root destination-square tests and a `Root → Move 1 → Move 2 → Move 1 → Root` cursor sequence.
- [x] Run the focused branch test; it failed as expected because `AnalysisNode.destination_square` was absent.
- [x] Use the optional destination property in both dialogs and preserve their current focused square at the root.
- [x] Re-run `python -m pytest tests/unit/test_analysis_branch.py tests/unit/test_engine_variation.py -q`.

### Task 3: Propagate command outcomes

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/commands.py`
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py` (both command handlers and semantic dispatchers)
- Test: `tests/unit/test_commands.py`

**Interfaces:**
- Adds frozen `CommandResult(accepted: bool, clear_input: bool, message: str | None = None, focus_target: str | None = None)`; keep `CommandExecution` as a compatibility alias with `succeeded`/`error` accessors.
- `execute_board_command` accepts a Boolean or `CommandResult` callback and returns a `CommandResult`.
- Dialog command fields clear only when `clear_input` is true. Online move submission may be accepted while retaining text until server confirmation.

- [x] Add tests for denied semantic results, accepted results that retain input, explicit clear behavior and single executor invocation.
- [x] Run `python -m pytest tests/unit/test_commands.py -q`; confirmed new outcome cases failed because `CommandResult` was absent.
- [x] Return actual nested outcomes from both dialog dispatchers; report async search acceptance separately from eventual completion and preserve pending online text behavior.
- [x] Re-run command, controller, analysis-mode, spectator-session and Lichess online-session tests.

### Task 4: Unify historical move intent ordering

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/interaction_mode.py`
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py` (keyboard and command move paths)
- Test: `tests/unit/test_interaction_mode.py`

**Interfaces:**
- Adds a pure helper `historical_position_blocks_real_move(mode: InteractionMode, is_historical: bool) -> bool`.
- Analyze routes to the isolated branch before historical real-move rejection; Play still rejects historical source positions.

- [x] Add tests for historical Analyze versus historical Play/View routing.
- [x] Run `python -m pytest tests/unit/test_interaction_mode.py -q`; confirmed the helper was absent.
- [x] Apply the same ordering in keyboard square activation and command-based real-move dispatch.
- [x] Re-run interaction-mode, command, controller and analysis-mode tests.

### Task 5: Pin restoration and stale-result behavior

**Files:**
- Modify: `tests/unit/test_analysis_modes.py`
- Modify: `tests/unit/test_engine_controller.py`

**Interfaces:**
- Extend existing contracts only; no new production service is introduced in this task.

- [x] Assert PGN and spectator View restoration retain the captured cursor, focused square and orientation.
- [x] Add a deterministic canceled-search callback test followed by a new request at the same FEN; deliver the old callback after the new request and assert it is ignored.
- [x] Run focused analysis-mode and engine-controller tests.

### Task 6: Verify Phase 1 and document observed behavior

**Files:**
- Modify: `docs/architecture_inventory.md`
- Modify as needed: `docs/analysis_modes.md`, `docs/keyboard_commands.md`, `docs/nvda_accessibility_test_checklist.md`

- [x] Run `python -m pytest` → 563 passed.
- [x] Run `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts` → passed.
- [x] Run `scons` and `python scripts/validate_addon_package.py` → passed; no existing artifacts were removed.
- [x] Record that actual NVDA/wx acceptance remains unverified for this refactor until exercised under the declared runtime.
