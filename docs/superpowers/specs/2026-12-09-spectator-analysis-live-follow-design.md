# Spectator Analyze Live-Follow Design

## Intent

When a confirmed move arrives in a public spectator or official broadcast while Analyze mode is active, the visible board should advance automatically to the newest confirmed source position. The user should hear the move arrival sound and a concise announcement of the latest move without needing to press Shift+D. Analysis branches from earlier source positions must remain saved and available when returning to those positions.

## Current behavior

The spectator cursor receives and stores live positions. In Analyze mode, its position-change callback deliberately leaves the current analysis branch active, so the displayed board stays at the old branch position. The live sound planner also treats Analyze as pinned and suppresses the arrival cue. Existing docs state that live updates never replace an open branch.

## Approaches

1. Keep the current branch visible and play only the arrival sound. This preserves analysis focus but does not address the reported need to press Shift+D to see the current game.
2. Advance the source to the latest confirmed position, activate or resume the branch keyed to that source position, and play the arrival sound. The prior branch remains owned by `AnalysisWorkspace` under its original source position. **Selected by the user.**
3. Leave Analyze mode and display the live source board. This changes the interaction mode on the user's behalf and is not selected.

## Behavioral contract

- New confirmed live positions advance the spectator cursor and visible analysis branch to the latest source position while Analyze mode remains active and the source is following live.
- A branch already created for the arriving source position is resumed; otherwise, a new branch is created. Branches for previous source positions are retained.
- Each newly confirmed move may emit its normal move/capture/check/castling/promotion sound through the shared sound service, including during Analyze. Sound preferences and stable move identities continue to control playback and deduplication.
- Analyze mode speaks the latest new confirmed move for ordinary updates and catch-up batches, without narrating every skipped move. View mode retains its existing live-only single-move speech and concise catch-up announcement behavior.
- An authoritative history correction updates the source and analysis anchor but does not emit an ordinary move-arrival sound for corrected history.
- Catch-up batches announce only the latest confirmed move. Temporary engine-line previews stay pinned and speak “Live game” followed by the confirmed move and play its normal cue when sound is enabled in both View and Analyze. Plain history review stays pinned and continues to report live arrivals in Analyze.
- View mode, explicit history navigation, engine-line navigation, engine policy, and move-submission restrictions keep their existing ownership and authorization boundaries.

## Verification

Production-component regressions will exercise both public spectator and official broadcast arrivals during Analyze, verify the visible position follows the latest source, confirm earlier branches remain intact, and assert a move sound is emitted once. Correction and catch-up cases must preserve their existing no-replay behavior. Full pytest, Ruff, architecture, Pyright, SCons, package validation, and `git diff --check` will run after implementation. NVDA focus and audio playback still require the documented manual acceptance environment.
