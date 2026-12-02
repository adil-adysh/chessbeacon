# ChessBeacon UI Clarity Implementation Plan

> This plan continues the user's standing authorization to review and improve the ChessBeacon UI. Keep all changes in the existing checkout and preserve the already present reliability/account UX changes.

## Task 1: Make menu choices describe their outcomes

**Files:** `ui/navigation.py`, `ui/main_menu.py`, `nvda_integration.py`.

- [x] Rename the offline entry to **New offline game** and describe the setup dialog it opens.
- [x] Use action-first labels for continue, online play, Arena viewing, official broadcasts, review, settings, and help.
- [x] When a connected account has no known ongoing-game rows, include an explicit **Check Lichess games** choice next to saved games; route it to Online and request a fresh list.
- [x] Make the menu button and Escape instructions state-aware: **Return to previous activity** when a workspace is saved for return, otherwise **Close menu**.
- [x] Keep F1 help accurate in both states by describing Escape as the action named on the final button.
- [x] Keep Enter/Space behavior native on buttons and scoped to the activity list.

## Task 2: Give the Online page clear task groups

**Files:** `ui/workspace_dialog.py`.

- [x] Split the single Lichess Online group into Account, Your games, Challenges, and Completed games groups.
- [x] Put current/ongoing games before challenge composition so returning players reach their game first.
- [x] Keep `LichessAccountControls.status` exclusively for account connection state.
- [x] Add a named current-game status for reconnect warnings, active-game ID, and final result.
- [x] Align the refresh button's visible and accessible wording and keep the latest error plus retry guidance in the persistent status control.
- [x] Preserve existing Online-page focus defaults and remembered logical focus when controls are reorganized.
- [x] Remove account activity freshness from offline/PGN and public-spectator engine authorization while keeping engine denied for the user's own active and correspondence game contexts.

## Task 3: Fix Watch Live selection and request feedback

**Files:** `ui/spectator_dialogs.py`.

- [x] Update the Watch button whenever the game-list selection changes; clear/disable it whenever the list is cleared.
- [x] Remove account connect/logout controls from the public Arena browser; account and challenge management stays in Play Online.
- [x] Keep public spectator engine availability independent of Lichess account status, with own active/correspondence game contexts still denied.
- [x] Use a scoped status announcer for completed, empty, and failed requests. Keep incremental scan progress quiet.
- [x] Keep tournament and game selection dependent: a tournament change invalidates the prior game list and watch action.

## Task 4: Make Official Broadcasts filtering and return focus consistent

**Files:** `ui/spectator_dialogs.py`.

- [x] Explain the two existing search behaviors: typing filters loaded results; Search all queries Lichess.
- [x] Derive the persistent status from result source, total rows, visible rows, and query so success/empty text cannot contradict the list.
- [x] Announce meaningful search/list failures and completion summaries without announcing every stream update.
- [x] Apply the same existence/enabled/shown/ownership guards as Watch Live before restoring focus from the nested game viewer; otherwise focus the game list.
- [x] Label the event, round, and game columns as sequential browse steps while preserving direct list access.

## Task 5: Update the audit record and interaction guidance

**Files:** `docs/ux_interaction_audit.md`, `docs/ui_navigation.md`, `docs/nvda_accessibility_test_checklist.md`.

- [x] Append current-source findings with severity and mark runtime speech/focus results as unverified.
- [x] Document the updated main-menu and Online-page mental model.
- [x] Add manual NVDA acceptance rows for the new labels, empty Continue states, account/game status separation, Watch Live selection, broadcast filter announcements, and nested-dialog focus restoration.
- [x] Review the final diff for accidental scope expansion; preserve existing unrelated/untracked user files.
