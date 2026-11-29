# ChessBeacon UI navigation

## Main menu

Press **NVDA+Alt+C** from any application to open ChessBeacon's native wx main menu. It contains:

1. Continue Game
2. Play Offline
3. Play Online
4. Watch Live
5. Review & Analyze
6. Settings
7. Help

Use Up/Down and Enter, or Tab/Shift+Tab to move among the list, Open, and Back. Escape returns to the previous ChessBeacon screen. F1 opens contextual help. The selected entry's description is displayed beside the list. Watch Live opens a separate browser for current Arena tournaments and their ongoing games. It does not add tournament controls or a second activity list to the board. The main menu shows the Lichess account state and points to Play Online for account actions.

Continue Game offers the current unfinished offline game, active/ongoing Lichess games, and a saved offline PGN picker. If multiple sessions are available, choose one from the accessible list. An online selection first connects and synchronizes with Lichess; its cached position is not treated as authoritative. With no open session, the menu explains how to locate a saved game or connect to Lichess.

## Activities and account flow

The application retains one workspace with Offline, Online, Review & Analyze, and Settings pages. Opening an activity hides the menu and selects its page. The board workspace keeps a single **Main menu** return action; it does not repeat the activity list. Returning to the menu hides the workspace; it does not close an offline session, resign/abort an online game, or stop its live services. Reopening the same activity reuses the workspace and existing session state. The menu is also reachable through NVDA+Alt+C while a workspace is open.

Play Online opens at the account controls. When signed out, focus begins at **Connect account**. When signed in, focus begins at **Refresh games**. The status line includes the Lichess username. Connect uses the existing Authorization Code with PKCE browser flow; credentials stay in Windows Credential Manager. ChessBeacon does not request a Lichess password and never speaks or logs an OAuth token. **Disconnect and log out** revokes access and clears the stored token. The action is refused while a competitive game is actively playing; finish or resign before disconnecting. Network operations and stream cleanup run off the NVDA UI thread.

The Online page also provides incoming/outgoing challenge lists, direct challenge creation, ongoing-game selection, active-game controls, and completed-game import/save. Current online gameplay supports standard chess. Unsupported variants are identified and continue to hold the account-wide engine restriction until authoritative account state confirms all competitive games have ended.

## Watch Live

Watch Live loads the public current Arena tournament list in a background worker. Choose a tournament and activate **Load games** to read its game stream; only entries with status `started` appear. Choose a game and activate **Watch selected game**. The watcher remains read-only, uses the delayed public spectator feed, and supports PGN history navigation and engine analysis. Engine analysis is disabled whenever the user's account has any active competitive game. The selected game's board has **Home** to return to the latest available live position and **End** to return to the latest confirmed PGN history position. `Shift+A` / `Shift+D` move through history; incoming updates never steal focus.

## Shared board workspace

Offline, Online, Review & Analyze, and Settings use the same persistent workspace window. Watch Live and its selected-game viewer are separate menu flows. Board navigation follows the existing Lichess Blind Mode-inspired commands documented in [keyboard_commands.md](keyboard_commands.md). Opening an offline, online, or review activity focuses the remembered board square. Settings focuses its first settings control. Opening Play Online focuses its account entry control. Focus stays on its current square when asynchronous game snapshots update the board.

Board keys are scoped to a board square. Command text controls and other native controls retain normal typing and navigation. Escape from a board returns to the menu; Escape in the command field clears/leaves the field according to its existing command-input behavior. F1 opens contextual help. Tab/Shift+Tab continue to use native wx control traversal.

## Session and fair-play rules

- Hiding the workspace is not equivalent to ending a game. Online resignation and offline discard remain explicit user actions.
- Online moves, clocks, and results come from Lichess. Continue Game reconnects and synchronizes before move entry is enabled.
- PGN/history review uses its own cursor and does not mutate a live game's authoritative position.
- Engine recommendations remain denied while any account-level competitive game is active, even when the user switches to Review & Analyze.
- Add-on termination closes UI and workers using the existing lifecycle cleanup; returning to the main menu alone does not close workers or streams.

## Implementation boundary

This is a phased UI refactor. Navigation and menu presentation live in `accessible_lichess.ui`; the existing gameplay controls and wx integration remain in the NVDA integration module and are presented as pages in the retained workspace. Chess, OAuth, game-session, engine, and fair-play logic continue to be owned by their existing services. Full module extraction and real-account end-to-end acceptance are not claimed by the navigation layer.

See [nvda_accessibility_test_checklist.md](nvda_accessibility_test_checklist.md) for observed and pending runtime checks.
