# NVDA Chessboard Accessibility Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make square navigation, move selection, board updates, and speech accurate and predictable in NVDA while preserving the native 64-button board.

**Architecture:** Keep chess legality in bundled python-chess and interaction state in `ChessController`. Separate the focused coordinate from the move origin, add structured move/position presentation, and route the wx dialog through scoped view operations so navigation only focuses a square and board mutations only update changed squares. Reorder existing controls, including tab order, on board flip.

**Tech Stack:** Python 3.11+, NVDA 2026.3.1 runtime for live acceptance, wxPython, bundled python-chess, pytest, Ruff, SCons.

**Spec:** `docs/superpowers/specs/2026-11-29-nvda-board-accessibility-design.md`

## Global Constraints

- Start from `main` commit `30c0280` on a dedicated fix branch. The user's latest instruction supersedes the earlier PR-only handoff: merge the completed and live-tested changes to `main`.
- Preserve offline-first behavior, command input, PGN review, and the bundled python-chess boundary. Adopt Lichess Blind Mode's board commands, including F to flip and O to announce the focused square, alongside the existing nonconflicting commands.
- No online gameplay, engine, network, or unrelated branding work.
- Normal square focus must not imply a selected chess piece. Push buttons must not report an MSAA `SELECTED` state.
- Do not announce ordinary arrow navigation with `ui.message()`; native focus owns that speech.
- No full-board widget updates, summary writes, layout calls, or repeated `SetFocus()` calls on arrow navigation.
- No arbitrary speech timers or delays to suppress duplicate accessibility events.
- Board refresh after an external update must preserve keyboard focus and use a semantic announcement independent of widget changes.
- Use tabs for Python indentation and the current Ruff rules.
- Do not claim NVDA runtime success without installing/reloading the built package and checking actual NVDA Speech Viewer output and focus.
- Review the completed branch, merge it to `main` after live NVDA acceptance, and push the updated `main` as explicitly requested.

## Review Focus

- The user changes focus or moves the board window during an interaction; board navigation must not steal focus back from a text field or the parent application.
- Promotion is cancelled or changed after a choice prompt; the board and move origin must remain in the pre-move state.
- PGN navigation is invoked at the first/final ply or on a loaded one-move game; direction announcements and boundary messages must remain correct.
- Flipped orientation changes Tab order as well as arrow mapping; a square must occupy the expected visual and focus-order position.
- Repeated `O`/last-move queries intentionally repeat identical speech, while normal navigation to an unchanged edge square emits no false focus or stale-name event.

---

### Task 1: Explicit controller interaction state and move deltas

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/controller.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/chess_core/board.py`
- Test: `tests/unit/test_controller.py`
- Test: `tests/unit/test_chess_core.py`

**Interfaces:**
- Produce `ChessController.focused_square: str`, `move_origin: str | None`, and `legal_destinations: tuple[str, ...]`.
- Produce `select_move_origin(coordinate: str) -> tuple[str, ...]`, `cancel_move_selection() -> None`, and `play_selected_destination(coordinate: str, promotion: str | None = None) -> MoveRecord`.
- `MoveRecord` gains the moving piece name and `changed_squares: tuple[str, ...]`, including castling rook and en-passant capture squares.
- Existing `play_move`/`play_notation` continue to validate through python-chess and leave the board unchanged on errors; successful moves clear the origin and leave the focused square on the destination.

- [ ] **Step 1: Write failing controller tests** for focused-square navigation without an origin, origin selection and replacement, cursor movement preserving origin, origin cancellation, legal destination execution, invalid destination preserving board and origin, and successful typed SAN clearing selection.
- [ ] **Step 2: Run focused controller tests and verify the expected failures.**

  Run: `python -m pytest tests/unit/test_controller.py -q`

  Expected: the new state/API and transition assertions fail against current controller state.
- [ ] **Step 3: Write failing move-delta tests** for ordinary moves, captures, castling, en passant, and each promotion piece. Assert literal changed-square coordinates and piece names.
- [ ] **Step 4: Run focused chess-core tests and verify the expected failures.**

  Run: `python -m pytest tests/unit/test_chess_core.py -q`

  Expected: new move metadata assertions fail because `MoveRecord` does not yet expose the changed squares/moving piece.
- [ ] **Step 5: Implement the controller interaction API and move metadata** using python-chess move data; preserve valid selection state on rejected moves.
- [ ] **Step 6: Run both focused test files.**

  Run: `python -m pytest tests/unit/test_controller.py tests/unit/test_chess_core.py -q`

  Expected: all focused tests pass.

### Task 2: Structured square, move, and game-status presentation

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/presentation/announcements.py`
- Test: `tests/unit/test_announcements.py`

**Interfaces:**
- Produce `square_accessible_name(board: BoardState, coordinate: str, *, is_move_origin: bool = False) -> str`.
- Produce `format_move_announcement(move: MoveRecord, board: BoardState, *, action: str = "played") -> str`; accepted actions are `played` and `undone`.
- Produce a summary formatter that excludes the focused square and reports side to move, last move, check/checkmate, and terminal state.
- Move language comes from structured move data; `action="undone"` never says the move was newly played.

- [ ] **Step 1: Write failing presentation tests** for empty/occupied names with and without an actual move origin, played/undone wording, capture identity, promotion choice, check, checkmate, stalemate/draw, and concise status summary.
- [ ] **Step 2: Run `python -m pytest tests/unit/test_announcements.py -q` and verify failures.**
- [ ] **Step 3: Implement the presentation functions** using `MoveRecord` and the current post-move `BoardState`; do not place chess wording in wx handlers.
- [ ] **Step 4: Rerun the focused presentation tests and verify they pass.**

### Task 3: Scoped view updates, focus routing, and orientation

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py`
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/presentation/board_view.py`
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/keyboard.py`
- Test: `tests/unit/test_board_view.py`
- Test: `tests/unit/test_keyboard.py`
- Modify: `tests/unit/test_controller.py` (orientation traversal cases if needed)

**Interfaces:**
- Produce a wx-free `BoardViewDriver` with injected callbacks for reading focused coordinate, focusing one square, updating one square name, updating the game summary, and reordering controls. Its methods are `focus_square(coordinate: str) -> None`, `update_squares(names: Mapping[str, str]) -> None`, `update_summary(text: str) -> None`, and `reorder_squares(coordinates: Sequence[str]) -> None`.
- `BoardViewDriver.focus_square(coordinate)` performs no operation when that same square already owns focus.
- `BoardViewDriver.update_squares(names)` updates only supplied changed accessible names; `update_summary(text)` writes only when text changes.
- Produce `KeyGesture(key: str, shift: bool = False, control: bool = False, alt: bool = False)`, `BoardKeyAction(name: str, argument: str | None = None)`, and `map_board_gesture(gesture: KeyGesture, *, board_focused: bool, command_focused: bool) -> BoardKeyAction | None`.
- `map_board_gesture` returns no action for text input, unsupported modifiers, or unknown keys; Space and Enter both map to exactly one `activate` action. Existing shortcuts map to one named action each.
- `ChessDialog` uses the driver. Arrow navigation calls only `focus_square`; game/PGN changes pass `MoveRecord.changed_squares` and a new summary; external updates use the no-focus update path.

- [ ] **Step 1: Write failing key gesture tests** for Space/Enter single activation, text-field passthrough, supported Shift/Alt shortcuts, and unknown Ctrl/Alt combinations.
- [ ] **Step 2: Run `python -m pytest tests/unit/test_keyboard.py -q` and verify the expected failures.**
- [ ] **Step 3: Implement the pure gesture mapper and rerun its focused tests.**
- [ ] **Step 4: Write failing driver tests** asserting navigation calls one focus callback and zero square/summary/layout callbacks, unchanged focus calls nothing, board mutation updates only supplied squares and summary once, and a no-focus update never calls focus.
- [ ] **Step 5: Run `python -m pytest tests/unit/test_board_view.py -q` and verify the expected failures.**
- [ ] **Step 6: Implement `BoardViewDriver` and run its focused tests.**
- [ ] **Step 7: Refactor the NVDA dialog** to use the gesture mapper and driver; remove `_refresh()` from navigation; keep accessible names independent of focus; consume Space/Enter exactly once; preserve command-field text and modifiers; update board names only from changed-square deltas.
- [ ] **Step 8: Implement orientation rendering** by re-adding existing button instances in display order and using `MoveAfterInTabOrder` to match; keep the same logical square focused and announce flip once.
- [ ] **Step 9: Run the full non-NVDA regression suite.**

  Run: `python -m pytest -q`

  Expected: all tests pass; driver assertions prove no full-view work occurs on arrow navigation.

### Task 4: PGN direction, explicit action speech, documentation, and checklist

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py`
- Modify: `docs/keyboard_commands.md`
- Modify: `docs/architecture.md`
- Create: `docs/nvda_accessibility_test_checklist.md`
- Test: `tests/unit/test_announcements.py`
- Test: `tests/unit/test_controller.py`

**Interfaces:**
- `_navigate_pgn(forward=...)` formats moves through `format_move_announcement` and announces `Beginning of game.` / `End of game.` at boundaries.
- The checklist records NVDA version, package version, exact spoken text, focused object name/role, and unexpected events for each acceptance step.

- [ ] **Step 1: Add failing PGN boundary/direction tests** for forward move, backward undo, beginning, end, and no-op summary inspection.
- [ ] **Step 2: Run the focused PGN/presentation tests and verify the expected failures.**
- [ ] **Step 3: Route PGN speech through the presentation layer** and implement first/final boundary messages.
- [ ] **Step 4: Update docs and create the NVDA checklist** with startup, empty/occupied arrows, selection, legal/illegal move, capture, castling, en passant, four promotions, check/end state, orientation/tab/piece/rank/file, command text, PGN, repeated queries, close/reopen, add-on reload/disable, and outside-dialog navigation.
- [ ] **Step 5: Rerun focused tests and review the docs against the implemented shortcuts.**

### Task 5: Full validation, live NVDA acceptance, and merge

**Files:**
- Validate: add-on archive and running NVDA session
- Commit: dedicated fix branch; merge and publish to `main` only after validation

- [ ] **Step 1: Run the required validation commands.**

  Run: `python -m pytest`

  Expected: full suite passes.

  Run: `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`

  Expected: all checks pass.

  Run: `scons`

  Expected: `accessibleLichess-0.1.0.nvda-addon` builds.

  Run: `python scripts/validate_addon_package.py`

  Expected: package validator succeeds.

  Run: `git diff --check`

  Expected: no whitespace errors.

- [ ] **Step 2: Inspect the generated archive** for required entry paths, changed modules/docs, and absence of stale bytecode.
- [ ] **Step 3: Install/reload the archive in NVDA 2026.3.1 and work through the manual checklist with Speech Viewer open.** Record the actual output/focus for each scenario and inspect `accessibleLichess` logs for errors. Revert the dialog orientation and close the test dialog when finished.
- [ ] **Step 4: Fix any acceptance failure test-first** and rerun all required validations plus the affected live scenario.
- [ ] **Step 5: Commit changes on the fix branch, review the final diff, merge to `main`, and push `main`.** Report the merge commit and repository status.

