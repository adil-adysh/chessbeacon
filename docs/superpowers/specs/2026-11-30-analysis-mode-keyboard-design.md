# Analysis Mode Keyboard and Speech Design Addendum

**Date:** 2026-11-30  
**Related design:** `2026-11-29-unified-analysis-modes-design.md`  
**Related PR:** #10

## Intent

Keep the existing ChessBeacon keyboard commands usable in View, Analyze, and Play, including read-only spectator boards. Every consumed shortcut should either cause an accessible focus change or speak the result, boundary, or reason the action is unavailable. Board shortcuts remain scoped to board focus; text fields retain native typing.

## Current findings

The shared key map is followed by separate, incomplete dialog dispatchers. In `ChessDialog`, Shift+A/Shift+D and Page Up/Down bypass the semantic history handler, so source history can move without leaving Analyze's branch display. Shift+G may mutate the source board while Analyze is active. Z toggles source analysis instead of branch analysis. In `WatchGameDialog`, mapped T and Ctrl+F lack handlers, Ctrl+O is not meaningful there, and F flips the board without speech. Board-edge and same-square navigation can also be silent.

## Approaches

1. Patch each dialog independently. This is small but keeps duplicated action routing and can reintroduce gaps.
2. Keep one canonical key map and route shared actions through mode-aware semantic handlers, while keeping source-specific callbacks in the dialog. Add a branch-aware engine position source for automatic and one-shot analysis. **Chosen:** it preserves key meanings, limits refactoring to the existing boundaries, and makes parity testable.
3. Replace all shortcuts with a new global command framework. This is broader than needed and risks intercepting native controls.

## Behavior

- Existing gestures keep their documented meanings. No new keys are assigned.
- Shift+A/Shift+D and Page Up/Page Down navigate the source history. From Analyze they return to View before moving; the branch remains cached for its source position.
- In Analyze, V/G/Z/Shift+G and Alt+Shift+A/D use the active branch's position and results. Shift+G appends the best move to that branch only. Candidate/PV inspection remains temporary until a move is explicitly applied.
- View remains read-only. Play routes moves through its owning session. Fair-play policy is rechecked for each branch search and hypothetical move; denial cancels branch analysis and returns to View.
- Spectator mode supports applicable shared actions (clock, FEN, square inspection, analysis and history). Ctrl+O remains pass-through there because the spectator workspace does not open a separate PGN collection.
- Focus-moving gestures rely on the square's accessible name when focus changes. At edges or when focus does not change, ChessBeacon speaks a concise boundary/square message. Board flip, unavailable actions, commands, and engine status transitions speak explicit feedback.

## Constraints

Preserve the board-only focus scope, offline operation, account-wide fair-play guard, source/branch separation, and worker/UI-thread boundary. Keep semantic state separate from spoken strings. Test routing and policy in pure Python; verify speech, focus, and key interception in NVDA after rebuilding.
