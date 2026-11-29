# ChessBeacon Main Menu and Shared Workspace Design

> **Superseded note:** Watch Live was initially scoped as unavailable. The implemented flow now browses active Arena tournaments and opens public spectator games; see `2026-11-29-tournament-watch-design.md`.

Date: 2026-11-29

## Intent

Replace the single multipurpose ChessBeacon dialog with a keyboard-first application flow. Users should open a focused main menu, choose an activity, enter an accessible chess workspace, and return to the menu without losing an offline session, an online stream, pending move state, or engine ownership. Existing chess rules, session logic, OAuth, Lichess networking, fair-play guards, PGN review, and engine services remain the sources of truth.

## Goals

- Add a native wx main menu for Continue Game, Play Offline, Play Online, Watch Live, Review & Analyze, Settings, and Help.
- Support arrow navigation, Enter activation, Tab traversal, Escape/back, useful accessible names, concise announcements, and predictable focus restoration.
- Keep one application coordinator alive while switching between menu and workspace surfaces.
- Reuse existing controller, session, OAuth, challenge, game, PGN, and engine services; online resumes must reconnect and synchronize before enabling moves.
- Extract a reusable workspace that presents board state and only the actions allowed by the active session.
- Preserve server-authoritative online state, account-wide engine restrictions, offline unsaved-progress protections, and asynchronous worker ownership.
- Route Watch Live to current Arena tournament/game discovery and the public read-only spectator viewer. Official broadcast round discovery remains a separate future workflow.
- Update architecture, keyboard, roadmap, README, and NVDA checklist documentation as behaviors migrate.

## Non-goals

- Implementing official broadcast round discovery or a BroadcastSession.
- Rewriting chess rules, creating a second Lichess client, or changing OAuth/token storage.
- Claiming rated-game readiness or NVDA runtime accessibility based on mocked tests.
- Renaming `accessibleLichess`, `accessible_lichess`, or the add-on ID.

## Current state and constraints

`nvda_integration.py` contains `ChessDialog`, which creates and owns the offline session/controller, engine service, online OAuth/client/session/streams, a 64-button board, offline game controls, engine controls, PGN review, and online controls. Its close path shuts down the engine and online streams and closes the offline controller/session. Closing this dialog to show a menu would therefore violate session preservation. The smallest safe initial structure is an application coordinator that keeps the existing workspace instance alive and hides it while the menu is active; later extraction can move its board and mode-specific controls into cohesive UI modules without transferring ownership to short-lived windows.

PR #5 remains open on GitHub and diverges from `origin/main`. Current `main` includes reworked reliability behavior and the additional fair-play guard. This work starts at `afca0d3` (`origin/main`) and must preserve those current-main semantics rather than importing or overwriting the stale PR head.

## Approaches considered

1. **One dialog with swapped panels.** Smallest initial patch and keeps service ownership together, but leaves navigation and session lifecycle coupled to one large dialog and makes independent menu/workspace focus management awkward.
2. **Application coordinator plus persistent workspace (selected).** A longer-lived coordinator owns menu/workspace visibility and activity navigation; the existing workspace is retained while hidden, then extracted incrementally. This directly supports the required lifecycle separation while minimizing changes to proven chess/network services.
3. **Independent windows per activity with service reconstruction.** Could isolate each flow visually, but rebuilding services risks duplicate streams/workers, stale authoritative state, and lost offline/engine state. Rejected.

## Architecture

- Add a small application coordinator in the UI presentation layer. It owns the menu, the persistent workspace instance, navigation state, and orderly application termination.
- Add a main-menu view using native wx controls with a list-style keyboard model. It routes destinations; it does not create or mutate chess/network state.
- Keep the workspace and its service/session objects alive across a menu round-trip. Returning to the menu hides the workspace and restores its prior logical board focus on re-entry. It does not close, resign, abort, reset pending moves, or create duplicate workers/streams.
- Extract board presentation and focus behavior into a reusable workspace component. It accepts the current mode/session capabilities and delegates commands to existing controllers/services. Historical PGN/online views and engine PVs remain read-only snapshots independent of authoritative game state.
- Route Continue Game through explicit available-session choices. An online choice first re-establishes the game stream and applies an authoritative snapshot before move submission is enabled.
- Treat application termination separately from returning to the menu. Termination runs existing bounded worker shutdown and preserves active-game fair-play markers. Offline unsaved changes retain Save/Discard/Cancel protection.
- Keep NVDA/wx imports in the UI adapter and existing NVDA integration boundary. Navigation policy and destination selection should be testable without importing NVDA or wx.

## Interaction details

- NVDA+Alt+C opens or raises the main menu; when a ChessBeacon window is already active, the gesture exposes the menu without destroying the workspace.
- Main-menu arrow keys change the selected entry; Enter activates it; Tab and Shift+Tab traverse controls; Escape returns to the previous surface or dismisses the menu according to the navigation stack.
- F1 opens contextual help. Ctrl+Shift+M is not added unless its interaction with current NVDA/app shortcuts is verified; it is not required for this design.
- Board shortcuts remain scoped to board focus; command input keeps native text behavior. No global interception is added beyond the existing opening gesture.
- Watch Live opens the current Arena tournament browser; selecting a started standard chess game opens its separate public spectator workspace.
- Focus moves into the workspace at the remembered square and that square is announced once. Async opponent updates refresh the board and speech without changing focus or selecting a piece.

## Delivery phases

1. **Navigation shell:** Add an independently testable navigation model, native main menu, coordinator, and safe menu/workspace switching. Keep current board behavior intact and add focus/session-preservation regression tests.
2. **Workspace extraction:** Move board, square focus, keyboard handling, and board announcements behind a reusable workspace boundary. Keep chess/controller behavior unchanged.
3. **Offline destinations:** Route new/resume/local/engine/freeform workflows and game actions through focused workflow views; preserve save/discard prompts and offline session state.
4. **Online lobby and game actions:** Present account, ongoing games, and challenges using the existing OAuth/client/session APIs. Require stream synchronization before moves; reuse existing server-authoritative submission and game actions.
5. **Review and analysis:** Route local PGN, Lichess completed-game import, history, and eligible analysis into the workspace; preserve temporary-board and fair-play boundaries.
6. **Accessibility and cleanup:** Remove obsolete multipurpose UI paths, update docs, audit focus/lifecycle/errors, and complete the available automated and manual checks.

Each phase must leave the add-on buildable. Phases may be adjusted if repository evidence shows a safer boundary, but no phase may weaken the session or fair-play rules.

## Verification and limits

Automated tests will cover navigation, menu activation policy, focus restoration decisions, destination routing, session retention, no accidental resignation/reset, no duplicate workers/streams, online selection/reconnect gating, review isolation, and fair-play policy. Run the requested pytest, Ruff, SCons, and archive validation commands before delivery. Actual NVDA speech/focus and real-account online gameplay require the available NVDA installation and authorized account; report them as unverified when not performed. No live rated-game readiness claim is permitted without the complete end-to-end journey.

## Implementation choices left to the builder

Use the smallest set of cohesive UI modules consistent with the current package and test conventions. Avoid broad extraction before the navigation shell is covered by tests. Keep the existing external behavior available during migration, and document any acceptance journey that cannot be exercised in this environment.
