# ChessBeacon UI navigation

## Main menu

Press **NVDA+Alt+C** from any application to open ChessBeacon's native wx main menu. It contains:

1. Continue Game
2. Play Offline
3. Play Online
4. Watch Live
5. Official broadcasts
6. Review & Analyze
7. Settings
8. Help

Use Up/Down to choose an activity. Enter on the activity list opens it; Tab/Shift+Tab moves through the list, Open, and Back with native wx behavior. Escape on the activity list or Open returns to the previous ChessBeacon screen. The Back button also returns there. F1 opens contextual help. Each list item includes its short purpose in its accessible name. Watch Live opens a separate browser for current Arena tournaments and their ongoing games. Official broadcasts opens a separate public-event browser with local filtering and refresh; authenticated paged search and live round PGN streaming require `study:read`. It can be used to find and follow an official World Chess Championship broadcast when Lichess has published one. The main menu shows Lichess account state and points to Play Online for account actions.

Continue Game offers the current unfinished offline game, active/ongoing Lichess games, and a saved offline PGN picker. If multiple sessions are available, choose one from the accessible list. An online selection first connects and synchronizes with Lichess; its cached position is not treated as authoritative. With no open session, the menu explains how to locate a saved game or connect to Lichess.

## Activities and account flow

The application retains one workspace with Offline, Online, Review & Analyze, and Settings pages. Choosing **Play Offline** opens the existing New Game dialog immediately, before focus moves to the board; confirm to start a new game or cancel to keep the current offline state. **Continue Game** resumes the selected game or saved PGN without opening New Game setup. Other activity choices hide the menu and select their page directly. The board workspace keeps a single **Main menu** return action; it does not repeat the activity list. Returning to the menu hides the workspace; it does not close an offline session, resign/abort an online game, or stop its live services. Reopening the same activity reuses the workspace and existing session state. The menu is also reachable through NVDA+Alt+C while a workspace is open.

Play Online opens at the account controls. When signed out, focus begins at **Connect account**. When signed in, focus begins at **Refresh games**. The status line includes the Lichess username. Connect uses the existing Authorization Code with PKCE browser flow; credentials stay in Windows Credential Manager. ChessBeacon does not request a Lichess password and never speaks or logs an OAuth token. **Disconnect and log out** revokes access and clears the stored token. The action is refused while a competitive game is actively playing; finish or resign before disconnecting. Network operations and stream cleanup run off the NVDA UI thread.

The Online page also provides incoming/outgoing challenge lists, direct challenge creation, ongoing-game selection, active-game controls, and completed-game import/save. Current online gameplay supports standard chess. Unsupported variants are identified and continue to hold the account-wide engine restriction until authoritative account state confirms all competitive games have ended.

## Watch Live

Watch Live loads the public current Arena tournament list in a background worker. Choose a tournament and activate **Load games** to read its game stream; only entries with status `started` appear. Choose a game and activate **Watch selected game**. The watcher uses the delayed public spectator feed, opens in Analyze when account policy permits hypothetical editing, and supports PGN history navigation. Engine analysis is a separate capability and is disabled whenever the user's account has active or unconfirmed competitive activity. The selected game's board has **Home** to return to the latest available live position and **End** to return to the latest confirmed PGN history position. `Shift+A` / `Shift+D` move through history while Analyze remains active; incoming updates never steal focus or replace the selected branch.

## Shared board workspace

The command field supports separate **View**, **Analyze**, and **Play** modes. Source installation resolves the default: offline games use Play, eligible freeform/PGN/spectator sources use Analyze, and online games use Play only after their first authoritative synchronization. A paused game may stay in Play while its session owner rejects moves until resumed. View remains read-only while its source game and spectator stream continue. Analyze displays a copied branch and resumes its tree/cursor when revisited at the same source position; it does not require an installed engine. Play routes moves through the offline or online session owner; navigating online history switches to View, and returning to the synchronized live position restores Play. On watched games, hypothetical editing is denied while account activity is active or unknown, engine assistance also requires separate authorization, and no spectator move can be submitted. See [analysis modes](analysis_modes.md).

Offline, Online, Review & Analyze, and Settings use the same persistent modeless workspace window. Watch Live and its selected-game viewer are separate modal flows. Board navigation follows the existing Lichess Blind Mode-inspired commands documented in [keyboard_commands.md](keyboard_commands.md). Opening an activity restores its last valid logical control; if it was removed or disabled, the workspace chooses that activity's default control. Focus stays on its current square when asynchronous game snapshots update the board.

Board keys are scoped to a board square. Command text controls and other native controls retain normal typing and navigation. Escape from a board returns to the menu; Escape in the command field clears/leaves the field according to its existing command-input behavior. F1 opens contextual help. Tab/Shift+Tab use native wx control traversal.

## Window lifecycle and speech

The main menu and workspace are modeless top-level dialogs owned by the global plugin. Navigation uses `Show()` and `Hide()`; hiding does not tear down sessions or workers. A user close request runs the dialog's `EVT_CLOSE` cleanup and destroys the window with `Destroy()`. If a vetoable close is prevented by a save or policy guard, the handler calls `Veto()` and leaves the window alive. Forced closes are never vetoed. Add-on termination is final cleanup, not Back: it stops workspace timers and services, invalidates speech sessions, then destroys the owned modeless windows.

Watch Live and its selected-game viewer are modal. Their owner calls `ShowModal()` and destroys each dialog in `finally`, including after a title-bar close. Closing the browser closes its nested viewer so the nested modal loop returns and the owner can complete destruction. Short-lived pickers and confirmation dialogs use the same `ShowModal()`/`Destroy()` pairing. After a modal dialog returns, focus is restored to the initiating control only when that control still exists, is enabled, and is shown.

These patterns follow [wx.Dialog](https://docs.wxpython.org/wx.Dialog.html), the [wxPython window deletion overview](https://docs.wxpython.org/window_deletion_overview.html), and [wx.CloseEvent](https://docs.wxpython.org/wx.CloseEvent.html). Speech events carry category, priority, source, session, and revision; identical semantic events are deduplicated, explicit user reads can repeat, background progress stays quiet for two seconds after a user read, noncritical events from hidden sessions are suppressed, and critical game results can interrupt. The NVDA adapter uses `ui.message()` so announcements remain available to speech and braille.

## Session and fair-play rules

- Hiding the workspace is not equivalent to ending a game. Online resignation and offline discard remain explicit user actions.
- Online moves, clocks, and results come from Lichess. Continue Game reconnects and synchronizes before move entry is enabled.
- PGN/history review uses its own cursor and does not mutate a live game's authoritative position.
- Engine recommendations remain denied while any account-level competitive game is active, even when the user switches to Review & Analyze.
- Add-on termination closes UI and workers using the existing lifecycle cleanup; returning to the main menu alone does not close workers or streams.

## Implementation boundary

Navigation and menu presentation live in `accessible_lichess.ui`. `ui.workspace_dialog` owns the retained gameplay workspace, while `ui.spectator_dialogs` owns Watch Live and spectator dialogs. The NVDA integration module provides plugin lifecycle, navigation, shared-service composition and compatibility re-exports. Chess, OAuth, game-session, engine and fair-play logic continue to be owned by their existing services. Real-account end-to-end acceptance is not claimed by the navigation layer.

See [nvda_accessibility_test_checklist.md](nvda_accessibility_test_checklist.md) for observed and pending runtime checks.
