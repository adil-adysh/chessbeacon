# NVDA Chessboard Accessibility Design

## Intent

Fix ChessBeacon's offline board interaction so NVDA reports the square under keyboard focus accurately and once, represents move selection independently from navigation, and does not announce stale square names during ordinary movement. The change should improve the existing native wx dialog before any live Lichess gameplay is added.

## Current evidence

- The current `main` is `30c0280` (PR #1 merge). The work will start on a dedicated fix branch from this commit. PR #2, which adds repository `AGENTS.md`, remains open; its proposed contributor/accessibility guidance was reviewed but is not part of `main`.
- The current dialog uses 64 persistent `wx.Button`s. `ChessController.selected_square` is the keyboard cursor, while `ChessDialog._move_origin` separately tracks the source of a move.
- Every arrow calls `_refresh()`. That rewrites the position text, updates the accessible name of all 64 squares, lays out the grid, and calls `SetFocus()` on the cursor button. The opening path calls `SetFocus()` from `_refresh()`, `ChessDialog.__init__`, and `GlobalPlugin._show_dialog` as well.
- Live NVDA 2026.3.1 Speech Viewer reproduced the problem. Moving from E4 to F4 emitted `E4 empty` followed by `F4 empty selected button`. The first utterance is the old focused square after its name changes; the second describes focus but falsely calls the cursor selected. The controller did not move a chess piece.
- Live testing also confirmed that pressing F announces a flip and changes arrow mapping, but the square buttons keep their original visual order. In the flipped position, Right from E2 focused D2 while the displayed grid stayed in the white-at-bottom arrangement.
- Space on E2 produced the explicit selection message `Selected white pawn on e2. Choose a destination.` This confirms the native button grid and explicit move-selection action already work as useful building blocks.

## Goals

- Maintain distinct controller state for the logical focused square and the selected move origin. Derive legal destinations from the origin; do not represent ordinary focus as chess-piece selection.
- Make a normal arrow move cause one native focus transition whose square name identifies only its coordinate and occupant. Do not update the position summary, any square name, or layout during arrow navigation.
- Give explicit actions one speech owner: native focus for navigation; presentation-layer messages for selection, moves, errors, queries, orientation, and PGN review.
- Update only squares whose contents changed after a move or PGN step. Keep the focused square stable for state updates that do not result from direct keyboard navigation.
- Make board order, arrows, tab order, piece cycling, and rank/file reading agree in both orientations while preserving the logical coordinate under focus when flipping.
- Preserve keyboard-only use, command input, legal chess behavior, PGN read-only behavior, and focus within text entry. Adopt Lichess Blind Mode's F flip and O square query commands while retaining existing nonconflicting commands.
- Add controller/presentation tests, testable UI dispatch/update seams where feasible, and a reproducible live NVDA Speech Viewer checklist. Report runtime checks separately from unit tests.
- Keep the architecture ready for future external position/move updates that refresh changed squares and announce semantic events without taking focus.

## Non-goals

- No online gameplay, opponent stream, clock, authentication, engine, or network behavior.
- No new chess rules or duplicate rules implementation; bundled python-chess remains authoritative.
- No replacement of the board UI with a custom virtual-child control unless evidence demonstrates that the current native controls cannot meet the contract.
- No arbitrary timers or speech delays to mask duplicate events.
- No unrelated branding, engine, or API changes.

## Anti-goals

- Do not append “selected” merely because a square has keyboard focus.
- Do not announce both native focus output and `ui.message()` for one navigation event.
- Do not refresh all widgets or force focus after every controller update.
- Do not lose a valid move origin after an invalid destination or rejected promotion.
- Do not let board shortcuts capture input while the command edit field is focused, and do not change keys outside the active dialog.

## Approaches considered

1. **Keep the 64 native square buttons and separate state/update paths (recommended).** Native NVDA focus already reaches and announces each square. Keep that model, move cursor/origin/destination state into the controller, limit navigation to a single focus change, update square content only after board changes, and reorder the persistent controls and tab order on flip. This makes the smallest change while addressing the observed event source. Its main risk is wx/MSAA name and state behavior, which must be verified in live NVDA.
2. **Replace the grid with one custom board window and 64 virtual MSAA children.** This could centralize key handling, but would require implementing child navigation, hit testing, focus/selection state, and object-change events. The current controls are already exposed and keyboard-focusable, so no evidence shows this larger provider would be more accessible or reliable.

The implementation will use approach 1, following the request to retain the existing interface unless replacement is demonstrated to be better.

## Design

### Interaction state and selection

- Rename the ambiguous controller cursor API to `focused_square` and store move selection as `move_origin` in the controller. Expose a read-only collection of legal destination coordinates derived from the current board and origin.
- Add controller methods for selecting/replacing/clearing the move origin and attempting a destination. A failed move leaves the board and valid origin intact. Selecting another movable piece replaces the origin. Re-activating the selected origin can cancel it, with a concise explicit announcement.
- Keep orientation in the controller. All coordinate navigation, piece cycling, and rank/file order derive from the same display order.

### Accessible square and event handling

- Each button's accessible name is a description of its square and occupant, such as `C3, empty` or `E2, white pawn`; only a true move origin may add a clear `move origin` qualifier. Focus alone never adds a selected suffix or state. The squares remain push buttons, whose MSAA state contract does not include `SELECTED`; selection feedback comes from the explicit selection command, and destination navigation remains concise.
- Arrow keys update the controller cursor and call `SetFocus()` only on a different square button. Navigation does not call the move announcer or mutate other controls. Unchanged edge navigation causes no focus operation.
- Space and Enter route through the same activation operation, with the character hook consuming handled keys so native button activation cannot also run. Mouse activation forwards into that same operation. Unsupported modified shortcuts are passed through; F flips the board and O repeats the square announcement. Text input continues to receive ordinary typing and Enter.
- Accessible square contents are queried from current controller state. The view must not emit name-change speech for an unrelated old focused square before transferring focus. The live acceptance check will inspect actual Speech Viewer text, focus role/name, and repeated key behavior.

### Scoped rendering, speech, and semantic updates

- Replace `_refresh()` with named paths: initial view creation, focused-square movement, changed-square rendering, game-summary rendering, orientation rendering, and explicit focus restoration when a user action requires it.
- Ordinary navigation does not update the read-only summary. The summary describes game/turn/last-move/check/terminal state; the focused square is announced by its button, and `O` repeats that square on request.
- Move and PGN transition functions return or carry structured move/state information. Presentation functions format forward, backward, capture, promotion, check, checkmate, and game-result text; wx event handlers do not assemble chess wording.
- For a board mutation, calculate the exact changed coordinates (including the captured square for en passant and rook squares for castling), update only those accessible square contents, and update the summary once. The action's semantic announcement is independent of widget refresh.
- Centralize rendering so it can be called with an explicit focus policy. Current keyboard navigation may focus its requested square; future external updates use a preserve-focus path and announce a structured event without calling `SetFocus()`.

### Orientation and traversal

- On F, retain the coordinate under logical focus, rebuild the sizer order using existing button instances in the controller's orientation order, and update native tab order to match. Focus remains on that same square if the board owns focus. The flip announcement is emitted once.
- Validate the same physical arrow direction, square mapping, Tab traversal, piece-cycle sequence, and rank/file order after the flip.

### PGN and game state

- Forward review announces a move played in the historical line; backward review announces that the move was undone. Reaching the first or final position announces `Beginning of game.` or `End of game.` respectively.
- Position/move presentation reports captures and promotion choice and appends check/checkmate or terminal result using python-chess state. A board update does not imply a newly played move unless the controller operation represents one.
- Opening/closing the dialog should create one initial focus transition and return focus to the parent application. An asynchronous future update must never force board focus.

## Test and acceptance design

- Controller tests: cursor movement never creates a move origin; origin selection/replacement/cancellation; focused cursor moves while origin persists; legal destination execution; illegal destination preservation; castling/en-passant changed-square sets; four promotion choices; check/checkmate/result data; orientation order and coordinate mapping; PGN forward/back/beginning/end.
- Presentation tests: concise empty/occupied square names; selection announcement only after explicit selection; forward versus undo phrasing; captures, promotions, check, checkmate, and terminal results.
- UI adapter/dispatch tests (without importing NVDA where possible): navigation only focuses the destination, no summary/name updates occur for unrelated squares, an unchanged square does not re-focus, Space/Enter dispatch exactly once, modified keys are not intercepted, and command-field typing remains untouched.
- Documentation: update the keyboard contract and add a manual NVDA checklist covering startup; empty/occupied movement; selection; legal and illegal moves; captures; castling; en passant; all promotion choices; check/game end; flip and Tab order; piece/rank/file shortcuts; command editing; PGN forward/back/start/end; repeated square query; open/close/reopen; add-on reload/disable; and ordinary keyboard behavior outside the dialog.
- Manual evidence: with NVDA Speech Viewer open, record the spoken text and observed focus name/role after each scenario. Specifically confirm one accurate announcement per arrow, no false selected output, one move result, correct flipped grid/focus order, no text-control shortcut interception, and no add-on errors. Speech Viewer captures text submitted by NVDA for synthesis; any inability to independently confirm audible playback must be reported as a limitation.

## Constraints and references

- Start from the latest `main` on a dedicated branch and preserve PR #2 and other work. The user later explicitly asked to merge to `main` after live testing, superseding the initial PR-only handoff.
- Follow the current repo's tab indentation, Ruff rules, bundled python-chess boundary, and existing pytest/SCons/package workflow.
- Official references: [NVDA Developer Guide: events and focus](https://github.com/nvaccess/nvda/blob/master/projectDocs/dev/developerGuide/developerGuide.md); [wxPython `Accessible`](https://docs.wxpython.org/wx.Accessible.html); [wxPython `Window`](https://docs.wxpython.org/wx.Window.html); [Microsoft MSAA Push Button contract](https://learn.microsoft.com/en-us/windows/win32/winauto/push-button); [Lichess Blind Mode Tutorial](https://lichess.org/page/blind-mode-tutorial).

