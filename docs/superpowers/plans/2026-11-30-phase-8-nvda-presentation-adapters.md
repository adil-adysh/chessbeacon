# Phase 8 NVDA Presentation Adapter Extraction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Move native dialog implementations into focused presentation modules and leave the global plugin as the retained-window composition root without changing user-visible behavior.

**Architecture:** `ui.workspace_dialog` owns the main native workspace, while `ui.spectator_dialogs` owns Watch Live, broadcast browsing and Watch Game. Shared NVDA accessibility, speech delivery, keyboard conversion and config helpers live in small UI adapters. The plugin imports and re-exports dialogs, retains lifecycle/navigation ownership and passes the shared engine service and `AnalysisJobManager`.

**Tech Stack:** Python 3.11+, wxPython/NVDA runtime, pytest, Ruff, SCons.

**Spec:** `docs/superpowers/specs/2026-11-30-nvda-presentation-adapters-design.md`; master prompt Phase 8 in the user-provided ChessBeacon production architecture prompt.

## Global Constraints

- Keep wx/NVDA imports out of domain and application modules.
- Preserve dialog class names and add-on identity.
- Keep the existing shared `EngineService`, `AnalysisJobManager`, session and policy ownership unchanged.
- Do not change keyboard commands, accessible names, focus restoration, speech content or dialog close semantics.
- Do not claim NVDA runtime success from headless tests.

## Review Focus

- A spectator module importing the global plugin would create a circular dependency; keep workspace hosting structural or import one-way.
- Dialog movement could drop the shared analysis manager; verify Live and broadcast child viewers receive the same manager.
- Key-event conversion can change special-key and modifier behavior; pin representative events with a fake wx-like event.
- Accessibility and speech helpers are NVDA-only; preserve call ordering and labels, then clearly leave runtime behavior for manual validation.
- SCons archive collection could omit relocated modules; validate the built archive includes both dialog modules.

## File Map

- `accessible_lichess/ui/accessibility.py`: `_NamedAccessible` wx accessibility wrapper.
- `accessible_lichess/ui/keyboard_adapter.py`: pure event-to-`KeyGesture` conversion; takes the wx special-key mapping from its caller.
- `accessible_lichess/ui/nvda_speech.py`: map `AnnouncementPriority` to NVDA `speechPriority` and deliver through `ui.message`.
- `accessible_lichess/ui/settings_adapter.py`: existing engine/game config keys and registration.
- `accessible_lichess/ui/workspace_dialog.py`: `ChessDialog` and its workspace/service composition; no spectator-dialog imports.
- `accessible_lichess/ui/spectator_dialogs.py`: `WatchLiveDialog`, `OfficialBroadcastsDialog`, `WatchGameDialog`, and the structural `WorkspaceHost` contract.
- `accessibleLichess/nvda_integration.py`: retained global plugin, navigation and dialog construction; re-export dialog names.
- `tests/unit/test_keyboard_adapter.py`: key conversion behavior without importing wx or NVDA.
- `docs/architecture.md`, `docs/architecture_inventory.md`, `docs/nvda_accessibility_test_checklist.md`: implemented boundaries and unverified manual acceptance.

## Tasks

### Task 1: Extract shared presentation adapters

**Files:** Create `ui/accessibility.py`, `ui/keyboard_adapter.py`, `ui/nvda_speech.py`, `ui/settings_adapter.py`; modify `nvda_integration.py`; test `tests/unit/test_keyboard_adapter.py`.

**Interfaces:**

- `key_gesture_from_event(event, named_keys: Mapping[int, str]) -> KeyGesture` converts `GetKeyCode`, `ShiftDown`, `ControlDown` and `AltDown` into the existing canonical gesture.
- `deliver_speech_message(text: str, priority: AnnouncementPriority) -> None` preserves the current NVDA priority mapping.
- `NamedAccessible` exposes the existing MSAA control name behavior.
- `register_engine_config() -> None` preserves current configuration section/key names.

- [x] Write failing tests for ASCII key conversion, special-key mapping, modifiers and out-of-range key codes.
- [x] Run `python -m pytest tests/unit/test_keyboard_adapter.py -q`; confirm the new import/API is missing.
- [x] Extract helpers without changing their behavior; make `ChessDialog._gesture_from_event` delegate to the adapter while keeping its compatibility method.
- [x] Run the keyboard adapter test and Ruff on the changed adapter files.

### Task 2: Move the main workspace dialog

**Files:** Create `ui/workspace_dialog.py`; modify `nvda_integration.py` and adapter imports.

**Interfaces:** `ChessDialog` keeps its current constructor and public fields/methods. `nvda_integration.py` imports and re-exports the same `ChessDialog` name. The workspace module imports `settings_adapter`, `accessibility`, `keyboard_adapter` and `nvda_speech`, and does not import `spectator_dialogs` or `nvda_integration`.

- [x] Add an AST boundary regression asserting the workspace dialog has no import from `nvda_integration` or `spectator_dialogs`.
- [x] Run the AST boundary tests after extraction and confirm they pass.
- [x] Move the `ChessDialog` class and only its required imports/helpers into the presentation module; keep plugin lifecycle methods in `GlobalPlugin`.
- [x] Run the boundary test, focused workspace/controller tests, Ruff and source compilation.

### Task 3: Move spectator and broadcast dialogs

**Files:** Create `ui/spectator_dialogs.py`; modify `nvda_integration.py`.

**Interfaces:** `WorkspaceHost` is a structural Protocol for `controller`, `engine_service`, `analysis_job_manager` and `_engine_options()`. Watch Live receives the shared manager; both Live and broadcast browsers pass it to Watch Game. Dialog names remain re-exported from `nvda_integration.py`.

- [x] Add an AST boundary test asserting `spectator_dialogs.py` does not import `nvda_integration.py`.
- [x] Run the AST boundary tests after extraction and confirm they pass.
- [x] Move the three spectator classes and replace concrete `ChessDialog` references with the `WorkspaceHost` Protocol or one-way workspace import for the key converter.
- [x] Preserve `wx.CallAfter`, workspace cancellation, policy subscriptions, shared manager identity and modal `ShowModal()`/`Destroy()` behavior.
- [x] Run spectator, tournament, analysis-job and workspace tests, Ruff and source compilation.

### Task 4: Reduce the global plugin and verify Phase 8

**Files:** Modify `nvda_integration.py`, `docs/architecture.md`, `docs/architecture_inventory.md`, `docs/nvda_accessibility_test_checklist.md`.

- [x] Remove dialog-only imports and helper definitions from `nvda_integration.py`; keep plugin registration, retained-window lifecycle, navigation and composition.
- [x] Run the full pytest suite, Ruff, in-memory compilation of non-vendor production Python files, `scons`, archive validation and `git diff --check`.
- [x] Record exact commands/results and note that NVDA runtime acceptance remains unverified.
- [x] Confirm archive validation finds exactly one `.nvda-addon` and its contents include the relocated UI modules.

## Final verification

- Focused keyboard, boundary, job-manager and engine-controller tests: **41 passed**.
- `python -m pytest`: **674 passed**; `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`: passed.
- In-memory compile: **77** non-vendor production Python files; `scons` and package validation passed; zip inspection found all six relocated UI modules; `git diff --check` reported configured LF-to-CRLF notices only.
- NVDA runtime checks for native accessibility, speech, focus, key routing and braille remain unverified.

## Exit Criteria

- `nvda_integration.py` is primarily global-plugin lifecycle, navigation and explicit composition.
- Workspace and spectator dialogs are separate UI adapters with no import cycle to the plugin.
- Common input conversion, accessibility naming, speech delivery and settings registration have clear presentation owners.
- Keyboard behavior and shared job/policy ownership are unchanged in headless tests; manual NVDA scenarios remain clearly unverified.
