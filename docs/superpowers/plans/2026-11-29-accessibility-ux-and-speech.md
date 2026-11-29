# ChessBeacon UI/UX and Speech Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make menu activation, activity navigation, focus restoration and speech policy deterministic while preserving ChessBeacon sessions and offline behavior.

**Architecture:** Keep wx integration in `nvda_integration.py` and pure policies under `accessible_lichess.ui` / `presentation`. The menu/workspace remain retained modeless windows; nested pickers remain modal and explicitly destroyed. The speech coordinator emits through a GUI-thread sink and never owns game or worker state.

**Tech Stack:** Python 3.11+, wxPython supplied by NVDA, NVDA `ui.message`, pytest, Ruff.

**Spec:** `docs/superpowers/specs/2026-11-29-accessibility-ux-and-speech-design.md`

## Global Constraints

- Preserve offline functionality; do not rewrite chess, networking, engine or fair-play logic.
- NVDA/wx code stays in `nvda_integration.py` or UI adapters; policy and formatting are wx-free.
- Do not perform HTTP, stream reads, engine I/O, parsing or waits on the UI thread.
- Returning to Main Menu hides a retained workspace without resigning, discarding, stopping clocks, or closing services.
- A forced close event must not be vetoed; add-on termination is not ordinary navigation.
- Do not use message text as the sole speech deduplication key; user-requested reads must remain repeatable.
- Real NVDA speech/focus behavior is only claimed after exercising the built add-on.

## Review Focus

- Enter/Space on Open, Back, a menu list and unrelated controls: assert one action or native behavior.
- Forced versus vetoable close, repeated close, and plugin termination: assert no ordinary back action during shutdown.
- Repeated menu/workspace transitions: assert no redundant Main Menu history and no unrelated activity reopened.
- Repeated identical user reads versus repeated semantic server events: assert user reads repeat and a server transition speaks once.
- Workspace controls destroyed/disabled between hide and show: assert focus falls back to a valid activity target without stealing focus on background updates.

---

### Task 1: Add the interaction audit

**Files:**
- Create: `docs/ux_interaction_audit.md`
- Read: `docs/ui_navigation.md`, `docs/keyboard_commands.md`, menu/navigation/integration source

- [x] Record each menu and return/close path, focus, keyboard handling, announcements, background work, error behavior, session effects and destructive actions.
- [x] Label source-confirmed defects separately from real NVDA verification requirements.
- [x] Include official wx close/modal lifecycle references and add-on termination findings.

### Task 2: Make menu key routing and close handling explicit

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/navigation.py`
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/main_menu.py`
- Test: `tests/unit/test_ui_navigation.py`

**Interface:** Add a wx-independent `MenuKeyAction` policy that maps key/focus context to `ACTIVATE`, `HELP`, `BACK`, or `PASS`; the key hook consumes only actions it owns.

- [x] Add tests proving Enter activates only the activity list, F1/Escape map once, and Enter on Open/Back/other controls passes to native wx behavior.
- [x] Run the focused tests and observe expected failures.
- [x] Implement the focus-scoped action policy and have `_on_key` use it.
- [x] Guard a menu back callback against duplicate close/key delivery; veto only when `CanVeto()` is true and let forced close proceed.
- [x] Run the focused tests and `python -m ruff check addon/globalPlugins/accessibleLichess/accessible_lichess/ui tests/unit/test_ui_navigation.py`.

### Task 3: Clarify navigation semantics and focus restoration

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/navigation.py`
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py`
- Test: `tests/unit/test_ui_navigation.py`

**Interface:** Add explicit navigation action semantics and a pure `FocusPolicy` that stores logical focus per activity and returns a fallback when a target is absent/disabled.

- [x] Add tests for no duplicate menu history, menu return to the immediately previous activity, direct Back-to-menu behavior, and valid focus fallback.
- [x] Run focused tests and observe expected failures.
- [x] Implement navigation transitions without repeated menu history and use activity focus capture/restore in the retained workspace.
- [x] Ensure modal dialog `finally` blocks restore their initiating controls only if valid; keep the existing modal `ShowModal()`/`Destroy()` pairing.
- [x] Ensure global-plugin termination explicitly invalidates callbacks, stops timers/services, and destroys owned modeless dialogs without invoking Back.
- [x] Run navigation, controller and relevant lifecycle tests.

### Task 4: Add centralized speech policy

**Files:**
- Create: `addon/globalPlugins/accessibleLichess/accessible_lichess/presentation/speech.py`
- Modify: `addon/globalPlugins/accessibleLichess/nvda_integration.py`
- Test: `tests/unit/test_speech.py`

**Interface:** Define `AnnouncementCategory`, `AnnouncementPriority`, immutable `SpeechEvent`, and `SpeechCoordinator.announce(event, sink)`. A supplied semantic key is deduplicated by session and revision; user-requested events are repeatable. Session invalidation rejects stale callbacks. No global cancellation or general-purpose queue.

- [x] Add tests for priority/category policy, same semantic event dedupe, different revisions/sessions, repeated user requests, background suppression during user requests, and invalidated sessions.
- [x] Run the focused tests and observe expected failures.
- [x] Implement the coordinator and route workspace/menu speech through a single GUI-thread adapter.
- [x] Replace forced text-only dedup with intentional event identity for connection transitions, confirmed online moves, spectator move revisions and save completion. Keep square reads and explicit information requests repeatable.
- [x] Reuse existing chess formatters for move, clock, result and engine wording; adjust only messages shown to conflict with action-pending/confirmed/failed semantics.
- [x] Run focused speech and relevant online/spectator/announcement tests.

### Task 5: Align navigation and accessibility docs

**Files:**
- Modify: `docs/ui_navigation.md`
- Modify: `docs/keyboard_commands.md`
- Modify: `docs/nvda_accessibility_test_checklist.md`
- Modify: `docs/architecture.md`
- Modify: `AGENTS.md` only if stable architecture guidance changed

- [x] Document actual menu close/back semantics, focus restoration, lifecycle ownership, speech priorities and quiet background policy.
- [x] Align Escape/F1/Tab instructions with implemented key handling and current visible instructions.
- [x] Add focused manual checks for menu native activation, close/termination, duplicate speech, background updates and restored logical controls.
- [x] Record NVDA checks as observed or pending; do not infer runtime success from unit tests/build output.

### Task 6: Full validation and pull request

**Files:** branch changes from Tasks 1–5

- [x] Run `python -m pytest`.
- [x] Run `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`.
- [x] Run `scons` and `python scripts/validate_addon_package.py` (remove only verified duplicate generated add-on archives if the validator requires exactly one).
- [ ] Perform a safe installed-package NVDA pass, first confirming no active session will be disrupted; report any unrun steps.
- [x] Review diff and branch status; create a PR against `main` without merging.
