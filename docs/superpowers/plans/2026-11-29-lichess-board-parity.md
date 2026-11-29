# Lichess Board Interaction Parity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Give the offline NVDA board Lichess Blind Mode's focusable square grid, board queries, move-history controls, and local keyboard move interaction.

**Architecture:** Keep move/state and ray queries in the existing controller/core, with a pure command parser for the Lichess-style input field. The wx dialog renders 64 persistent named buttons and translates gestures into controller actions; docs describe only implemented commands.

**Tech Stack:** Python 3.13, wxPython/NVDA runtime, bundled python-chess, pytest, ruff, SCons.

**Spec:** `docs/superpowers/specs/2026-11-29-lichess-board-parity-design.md`

## Global Constraints

- Core chess features must work without AI, network connectivity, or MCP whenever those services are not required.
- The chess controller remains independent of NVDA, network services, and the Lichess API.
- Do not globally intercept ordinary keyboard commands while the dialog is inactive.
- No network calls on NVDA's main thread.
- The NVDA interface uses accessible labels and concise speech; PGN errors preserve the current position.
- Do not modify unrelated projects or files and do not commit changes.

## Review Focus

- Screen-reader focus must stay on the same square as button names are refreshed; live NVDA test the focused square across arrow movement and a board flip.
- Orientation must keep arrows spatial and piece/file ordering intuitive; unit test edge clamps and orientation.
- Repeated piece searches must cycle predictably and stop at the board edge; unit test forward and reverse cycling.
- Illegal local moves and captures must not corrupt state; unit test board FEN preservation and captured-piece reporting, including en passant.
- PGN review must not be mutated by local move commands; unit test rejected move input in PGN mode and unchanged history position.

---

### Task 1: Core board interaction and command parser

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/chess_core/board.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/controller.py`
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/controller/commands.py`
- Test: `tests/unit/test_chess_core.py`
- Test: `tests/unit/test_controller.py`
- Create: `tests/unit/test_commands.py`

**Interfaces:**
- `ChessController.play_move(from_square: str, to_square: str) -> MoveRecord` commits a legal local move in `AppMode.OFFLINE_BOARD` or offline `AppMode.ANALYSIS`; it leaves the board unchanged on invalid input and enters `AppMode.ANALYSIS` after a valid move. It rejects `PGN_REVIEW`.
- `ChessController.cycle_piece(piece_symbol: str, reverse: bool = False) -> str | None` selects the next matching square in orientation order, wrapping once; returns `None` when absent.
- `ChessController.squares_on_rank(rank: int) -> list[str]` and `squares_on_file(file_letter: str) -> list[str]` return coordinates in board-reading order.
- `ChessController.scan_ray(diagonal: bool, reverse: bool = False) -> list[list[str]]` returns the four rays from current square, each ray ordered nearest to farthest.
- `parse_board_command(text: str) -> BoardCommand` parses `b|board <square>`, `p <piece-prefix>`, `s <rank-or-file>`, or `help`; malformed/unsupported input raises `ValueError`.
- `MoveRecord.captured_piece: str | None` is populated by board state from the pre-move position, including en passant.

- [x] **Step 1: Write failing tests** for captured-piece data (normal and en-passant capture), local move legality/mode guards, piece cycling, rank/file ordering, ray scan bounds/reversal, and each command grammar/invalid command.
- [x] **Step 2: Run `python -m pytest tests/unit/test_chess_core.py tests/unit/test_controller.py tests/unit/test_commands.py -q`** and confirm the new behaviors fail because the APIs are missing.
- [x] **Step 3: Implement the core methods and pure command parser** with the signatures above; preserve controller state on rejected moves.
- [x] **Step 4: Rerun the focused pytest command** and confirm all new and existing focused tests pass.

### Task 2: Lichess-style NVDA board and gestures

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py`

**Interfaces:**
- Consumes the controller and `BoardCommand` APIs from Task 1.
- Renders persistent square buttons keyed by algebraic coordinate; the current square button has keyboard focus.
- Command input is a labeled text control focused by `i`, executed by Enter, and exited with Escape.

- [x] **Step 1: Replace the existing shortcut reference** with the parity commands, including conflict mappings `f` = flip and `o` = announce square.
- [x] **Step 2: Render the 8×8 square button grid** in orientation order; initialize at e4; update accessible names and selection without recreating focused controls.
- [x] **Step 3: Route Lichess gestures**: arrows, Space move selection, `o/c/l/m/f`, piece cycling, rank/file access, `Shift+a/d`, and `x`/`Alt+x`; preserve `Ctrl+o`, `Ctrl+f`, `Page Up/Down`, and Escape.
- [x] **Step 4: Add and wire the command input** for square, piece, rank/file, and help queries; return focus to the selected square after command execution.
- [x] **Step 5: Handle unsupported queries and PGN review safely** with concise announcements and no state mutation.

### Task 3: Documentation and verification

**Files:**
- Modify: `docs/keyboard_commands.md`
- Modify: `README.md`

- [x] **Step 1: Document the command map and offline/PGN limitations** from the design spec.
- [x] **Step 2: Run `python -m pytest -q`** and confirm the complete suite passes.
- [x] **Step 3: Run `python -m ruff check .`** and confirm lint passes.
- [x] **Step 4: Run `scons`** and confirm the `.nvda-addon` package builds.
- [x] **Step 5: Run `python scripts/validate_addon_package.py`** and confirm the package validates.
- [x] **Step 6: Install the package in NVDA, restart NVDA, and verify in the live dialog:** initial e4 focus; arrows through occupied and empty squares; `o`, `m`, `f`, `c`, `l`; rank/file and piece-cycle keys; `i` command field; Space selection and legal/illegal local move; Shift+A/D PGN stepping; PGN state preservation; no accessibleLichess errors in NVDA logs.

