# ChessBeacon UI navigation

## Main menu

Press **NVDA+Alt+C** from any application to open ChessBeacon's native wx main menu. It contains:

1. Continue a game
2. New offline game
3. Play online
4. My games
5. Watch an Arena game
6. Browse official broadcasts
7. Review a game or analyze a position
8. Lichess account
9. Settings
10. Help

Use Up/Down to choose an action. Enter on the activity list opens it; Tab/Shift+Tab moves through the list and action buttons with native wx behavior. Each list item says what it opens. Escape, **Close menu**, and the window Close action dismiss the main menu. **Return to previous activity** explicitly resumes the board or activity when available. F1 opens contextual help. The main menu opens immediately without waiting for network verification and displays the centralized Lichess account status (restoring, verified username, offline cached identity, or signed out). Choose **Lichess account** to sign in, verify credentials, inspect account details, or sign out. **My games** opens the persistent, locally filterable completed-game browser. **Watch an Arena game** opens the public tournament browser; no sign-in is needed to watch. **Browse official broadcasts** opens the public event browser; cached events display immediately and local filtering works while signed out, while remote search, event/round details, completed PGN and live round streaming require `study:read` and automatically resume after sign-in when applicable. In the broadcast browser, Enter opens the highlighted event or round, Escape/Alt+Left and Back move to the previous logical level, and returning from a game preserves the selected round session.

The broadcast dialog also provides **Open broadcast URL**, **Recently watched**, **Event details**, and a **Broadcast command** field. Direct URLs are limited to validated `lichess.org/broadcast/...` event, round or game paths; they resolve through the authenticated application client. Recently watched stores game identity and display names only. Commands reuse the existing filter/navigation models. The session, rather than the dialog, owns round event draining and history correction; timer ticks apply immutable snapshots on the wx thread.

You can load an upcoming round and leave it open. If its live stream ends before
play starts, ChessBeacon continues checking the round in the background. When
Lichess publishes a game's PGN, the game list or an already open board updates
automatically. A pending direct game selection opens once that game's PGN arrives.

**Continue a game** offers the current unfinished offline game, active/ongoing Lichess games, and a saved offline PGN picker. If a connected account has no known ongoing-game rows, it offers **Check Lichess for ongoing games** alongside the saved-game choice; it does not assume that an unchecked online list is empty. An online selection first connects and synchronizes with Lichess; its cached position is not treated as authoritative. **New offline game** always opens the new-game setup. Use Continue a game to resume existing play.

## Activities and account flow

The application retains separate gameplay and local review workspaces. Review & Analyze opens a local board for PGN files and position analysis, with its own focus and position. It leaves a running Lichess game in the gameplay workspace. Choosing **New offline game** opens new-game setup immediately; cancel leaves the existing offline state available. **Continue a game** resumes a selected session or saved PGN without opening new-game setup. Other activity choices hide the menu and select their page directly. The board workspace keeps a single **Main menu** return action; it does not repeat the activity list. Returning to the menu hides the workspace; it does not close an offline session, resign/abort an online game, or stop its live services. Reopening the same activity reuses the workspace and existing session state. The menu is also reachable through NVDA+Alt+C while a workspace is open.

Account sign-in and credential restoration belong to the application-level `LichessAccountService` and **Lichess account** dialog rather than individual game or broadcast workspaces. Play Online and My Games subscribe to shared repositories and automatically load available cached data plus background refreshes. When signed out on Play Online, actions prompt or navigate to sign-in and automatically resume non-mutating data operations once verified. Official broadcasts uses cached public discovery immediately, auto-highlights loaded events, auto-loads the selected/default round's games when opening an event while signed in, and preserves filters, selection, and pending searches across contextual sign-in without duplicating account-management panels. The public Arena browser has no account controls. Connect uses the existing Authorization Code with PKCE browser flow; credentials stay in Windows Credential Manager, and saved credentials restore asynchronously on startup without opening a browser or revoking tokens during temporary network outages. **Sign out** revokes access and clears the stored token, and is refused while a competitive game is actively playing. Network operations and `redb` persistence run off the NVDA UI thread.

The Online page reports when account lists are refreshing, when they were last checked, and whether a failure left the previous rows visible. Bursts of challenge/game events are coalesced to one active refresh and one queued follow-up. Creating, accepting, declining, or canceling a challenge schedules a fresh list refresh even when the server response is ambiguous. Challenge data can be reused for up to 15 seconds; ongoing games are requested fresh for every authoritative policy reconciliation. Cached or stale display results never clear account activity or authorize engine features.

The Online page is grouped as **Lichess account**, **Your Lichess games**, **Lichess challenges**, and **Completed game history**, with **Browse My Games…** opening the full synchronized game browser while direct game-ID import remains available for individual games. Ongoing games and the current game status appear before challenge creation. Refresh games and challenges remains available optionally alongside automatic background synchronization and reports the last successful check. Current online gameplay supports standard chess. Unsupported variants are identified. Engine assistance remains unavailable for the user's own active or correspondence game.

## Watch Live

Watch Live opens immediately with any cached public Arena tournaments while refreshing in the background; **Refresh tournaments** bypasses the cache on demand. When tournaments appear, Watch Live selects the first available tournament and loads its running (`status=started`) games automatically without requiring a manual **Load games** click; switching tournament selection debounces 300 ms and reloads that tournament's running games automatically. Changing tournament clears the previous games immediately, cancels that request generation, and ignores late events from it. Selecting a game enables **Watch selected game**. Unsupported variants and actionable selection/request errors are announced; incremental scan progress stays quiet. The watcher uses the delayed public spectator feed, opens in Analyze when hypothetical editing is permitted, and supports PGN history navigation. Engine analysis of a watched public game requires the account activity guard to permit it. Engine assistance remains unavailable when the current source is the user's own active or correspondence game. Meaningful load and empty states are announced. The selected game's board has **Home** to return to the latest available live position and **End** to return to the latest confirmed PGN history position. `Shift+A` / `Shift+D` move through history while Analyze remains active; incoming updates never steal focus or replace the selected branch.

## Shared board workspace

The command field supports separate **View**, **Analyze**, and **Play** modes. Source installation resolves the default: offline games use Play, eligible freeform/PGN/spectator sources use Analyze, and online games use Play only after their first authoritative synchronization. A paused game may stay in Play while its session owner rejects moves until resumed. View remains read-only while its source game and spectator stream continue. Analyze displays a copied branch and resumes its tree/cursor when revisited at the same source position; it does not require an installed engine. Play routes moves through the offline or online session owner; navigating online history switches to View, and returning to the synchronized live position restores Play. On watched games, hypothetical editing is denied while account activity is active or unknown, engine assistance also requires separate authorization, and no spectator move can be submitted. See [analysis modes](analysis_modes.md).

Review & Analyze uses its own modeless window. Offline, Online, and Settings share the gameplay window. Watch Live and its selected-game viewer are separate modal flows. Board navigation follows the existing Lichess Blind Mode-inspired commands documented in [keyboard_commands.md](keyboard_commands.md). Opening an activity restores its last valid logical control; if it was removed or disabled, the workspace chooses that activity's default control. Focus stays on its current square when asynchronous game snapshots update the board.

Board keys are scoped to a board square. Command text controls and other native controls retain normal typing and navigation. Escape from a board returns to the menu; Escape in the command field clears/leaves the field according to its existing command-input behavior. F1 opens contextual help. Tab/Shift+Tab use native wx control traversal.

The shared Settings page exposes chess sound enable, theme, volume, custom-pack folder, preview, history, hypothetical, variation, result and low-time choices. Settings apply immediately across all open activities. Custom WAV packs use a local `soundpack.json` manifest and remain outside the add-on. See [board sound architecture](board_sound_architecture.md).

## Window lifecycle and speech

The main menu and workspace are modeless top-level dialogs owned by the global plugin. Navigation uses `Show()` and `Hide()`; hiding does not tear down sessions or workers. A user close request runs the dialog's `EVT_CLOSE` cleanup and destroys the window with `Destroy()`. If a vetoable close is prevented by a save or policy guard, the handler calls `Veto()` and leaves the window alive. Forced closes are never vetoed. Add-on termination is final cleanup, not Back: it stops workspace timers and services, invalidates speech sessions, then destroys the owned modeless windows.

Watch Live and its selected-game viewer are modal. Their owner calls `ShowModal()` and destroys each dialog in `finally`, including after a title-bar close. Closing the browser closes its nested viewer so the nested modal loop returns and the owner can complete destruction. Short-lived pickers and confirmation dialogs use the same `ShowModal()`/`Destroy()` pairing. After a modal dialog returns, focus is restored to the initiating control only when that control still exists, is enabled, and is shown.

These patterns follow [wx.Dialog](https://docs.wxpython.org/wx.Dialog.html), the [wxPython window deletion overview](https://docs.wxpython.org/window_deletion_overview.html), and [wx.CloseEvent](https://docs.wxpython.org/wx.CloseEvent.html). Speech events carry category, priority, source, session, and revision; identical semantic events are deduplicated, explicit user reads can repeat, background progress stays quiet for two seconds after a user read, noncritical events from hidden sessions are suppressed, and critical game results can interrupt. The NVDA adapter uses `ui.message()` so announcements remain available to speech and braille.

## Session and fair-play rules

- Hiding the workspace is not equivalent to ending a game. Online resignation and offline discard remain explicit user actions.
- Online moves, clocks, and results come from Lichess. Continue Game reconnects and synchronizes before move entry is enabled.
- PGN/history review uses its own cursor and does not mutate a live game's authoritative position.
- The standalone Review & Analyze workspace uses positions from local files and manual board input. Account-based engine restrictions still apply in gameplay, Arena and broadcast workspaces.
- Add-on termination closes UI and workers using the existing lifecycle cleanup; returning to the main menu alone does not close workers or streams.

## Implementation boundary

Navigation and menu presentation live in `accessible_lichess.ui`. `ui.workspace_dialog` owns the retained gameplay workspace, `ui.spectator_dialogs` owns Watch Live and spectator dialogs, and `ui.broadcast_dialog` owns the official broadcast browser. The NVDA integration module provides plugin lifecycle, navigation, shared-service composition and compatibility re-exports. Chess, OAuth, game-session, engine and fair-play logic continue to be owned by their existing services. Real-account end-to-end acceptance is not claimed by the navigation layer.

See [nvda_accessibility_test_checklist.md](nvda_accessibility_test_checklist.md) for observed and pending runtime checks.
