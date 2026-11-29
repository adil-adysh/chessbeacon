# Main Menu and Shared Workspace Implementation Plan

> **Superseded note:** The initial plan treated Watch Live as unavailable. It now opens the Arena tournament browser described in `2026-11-29-tournament-watch.md`.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the single-screen entry experience with an accessible ChessBeacon main menu and activity-focused workspace navigation that preserves offline, online, review, and engine sessions across menu transitions.

**Architecture:** Add a pure-Python navigation model for activity and back-stack decisions, then connect it to native wx menu and workspace surfaces in `nvda_integration.py`. Keep `ChessDialog` and its services alive while hidden; reorganize existing controls into activity pages and route current functionality through those pages rather than duplicating services.

**Tech Stack:** Python 3.11+, wxPython/NVDA UI adapter, pytest, existing Lichess/OAuth, game session, PGN, engine, and capability modules.

**Spec:** `docs/superpowers/specs/2026-11-29-main-menu-workspaces-design.md`

## Global Constraints

- Preserve `accessibleLichess`, `accessible_lichess`, and the add-on ID.
- Chess rules stay in bundled python-chess and existing controllers.
- Lichess moves remain server-authoritative; online continuation requires a fresh synchronized stream snapshot.
- Engine recommendations remain denied during any active competitive Lichess game, including through menu navigation.
- Returning to the menu must not close/resign/abort games, discard offline progress, clear pending moves, or start duplicate workers/streams.
- Network and UCI operations remain off the NVDA UI thread.
- Watch Live opens current Arena tournaments and their started games through the separate spectator browser.
- Do not claim NVDA runtime or live-rated-play verification from unit tests.

## Review Focus

- Returning to the menu while an online move is pending must retain its request ID and pending status; add a navigation retention test in Task 1 and a wx-routing check in Task 2.
- An account-wide active-game fair-play guard must remain effective after switching into Review & Analyze; add a capability regression in Task 3.
- No-game Continue Game must announce an explicit empty state without initializing or resetting a game; add a route test in Task 1 and an integration handler in Task 4.
- Command input and text controls must retain native typing behavior while menu shortcuts are active; add a keyboard-context regression in Task 3.
- Closing the application must remain distinct from returning to the menu and must retain Save/Discard/Cancel and worker shutdown; add lifecycle behavior in Task 2 and document runtime verification limits in Task 5.

---

### Task 1: Navigation model and activity routing

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/__init__.py`
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/navigation.py`
- Test: `tests/unit/test_ui_navigation.py`

**Interfaces:**
- Produces `Activity` values `MAIN_MENU`, `OFFLINE`, `ONLINE`, `REVIEW_ANALYZE`, `SETTINGS`, `HELP`, and `WATCH_LIVE`.
- Produces `NavigationModel.open(activity) -> Activity`, `back() -> Activity`, and `remember_square(coordinate) -> None`; returning from an activity changes navigation state only and never owns or closes a game session.

- [ ] **Step 1: Write failing tests** for opening each activity, returning to the previous activity, preserving the selected square through menu round-trips, and ensuring navigation holds no session-close/resign callback.
- [ ] **Step 2: Run** `python -m pytest tests/unit/test_ui_navigation.py -q`; confirm expected missing-module failures.
- [ ] **Step 3: Implement** the small enum and navigation model with validation for board coordinates and predictable stack behavior.
- [ ] **Step 4: Run** `python -m pytest tests/unit/test_ui_navigation.py -q`; confirm all new cases pass.

### Task 2: Native main menu and application lifecycle coordinator

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py`
- Test: `tests/unit/test_ui_navigation.py`

**Interfaces:**
- Add `MainMenuDialog` with accessible heading, activity list, account-status text, and Enter/arrow/Tab/Escape behavior.
- Update `GlobalPlugin` to own the menu and a persistent `ChessDialog`; opening/returning to the menu hides the workspace, and resuming it restores the last valid logical square.
- Keep termination routed through the existing safe close/shutdown behavior.

- [ ] **Step 1: Extend navigation tests** for menu/workspace switching and focus-square retention; verify the app coordinator does not invoke session shutdown when returning to the menu.
- [ ] **Step 2: Run** `python -m pytest tests/unit/test_ui_navigation.py -q`; confirm the new lifecycle assertions fail before implementation.
- [ ] **Step 3: Implement** the native wx menu and coordinator hooks; change `NVDA+Alt+C` to open/raise the menu while retaining the current workspace instance.
- [ ] **Step 4: Run** `python -m pytest tests/unit/test_ui_navigation.py -q` and `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`.

### Task 3: Activity-focused workspace pages and keyboard/fair-play preservation

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py`
- Modify: `tests/unit/test_ui_navigation.py`
- Modify: `tests/unit/test_keyboard.py`
- Modify: `tests/unit/test_controller.py`

**Interfaces:**
- Provide workspace pages for Offline, Online, and Review & Analyze using the existing game, online, engine, and PGN controls.
- Add `ChessDialog.show_activity(activity)` to select the activity page, restore board focus, and speak one concise activity/selected-square announcement.
- Preserve existing input-context rules and capability checks; menu navigation never broadens engine permissions.

- [ ] **Step 1: Add failing tests** for activity destinations, text-input shortcut pass-through, and denied engine recommendations after routing from an active online game to Review & Analyze.
- [ ] **Step 2: Run** the targeted navigation, keyboard, and controller tests; confirm failure is due to the new routing contract.
- [ ] **Step 3: Implement** activity page organization and route actions into existing methods; do not create second OAuth, engine, session, or stream instances.
- [ ] **Step 4: Run** `python -m pytest tests/unit/test_ui_navigation.py tests/unit/test_keyboard.py tests/unit/test_controller.py -q` and Ruff.

### Task 4: Continue Game, account actions, Watch Live, Settings, and Help

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/navigation.py`
- Modify: `tests/unit/test_ui_navigation.py`

**Interfaces:**
- Continue Game routes to an in-memory offline game, an existing Lichess game after authoritative reconnect, or an accessible choice/empty-state dialog. Saved offline games remain selectable through the existing PGN resume flow.
- The menu account summary displays “Not connected” or the username. The Play Online page uses existing connect/logout methods and never displays tokens.
- Watch Live opens tournament discovery; Settings and Help open accessible activity views.

- [x] **Step 1: Add failing tests** for no-game choices, offline/online session selection, account summary formatting, and Watch Live routing.
- [x] **Step 2: Run** `python -m pytest tests/unit/test_ui_navigation.py -q`; confirm the new behavior failed before implementation.
- [x] **Step 3: Implement** menu routing by calling existing PGN/OAuth/game/session methods; do not mutate online board state before stream synchronization.
- [x] **Step 4: Run** targeted tests, full pytest, and Ruff.

### Task 5: Documentation, package build, and acceptance record

**Files:**
- Modify: `README.md`
- Modify: `docs/architecture.md`
- Modify: `docs/keyboard_commands.md`
- Modify: `docs/roadmap.md`
- Modify: `docs/nvda_accessibility_test_checklist.md`
- Create: `docs/ui_navigation.md`

- [x] **Step 1: Document** menu entries, account login/logout, activity pages, navigation keys, focus restoration, session retention, reconnect gating, and fair-play behavior.
- [x] **Step 2: Run** `python -m pytest`, `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`, `scons`, and `python scripts/validate_addon_package.py`.
- [x] **Step 3: Record** exact results and manual NVDA/real-Lichess journeys that could not be exercised; no rated-play readiness claim is made.
