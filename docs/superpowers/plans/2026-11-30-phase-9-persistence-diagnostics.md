# Phase 9 Persistence and Diagnostics Implementation Plan

**Goal:** Keep existing user-data formats stable and add useful, privacy-minimized diagnostics for application and asynchronous lifecycle outcomes.

**Architecture:** Preserve current persistence adapters; add a small application diagnostic event contract, an infrastructure logging adapter and optional sink injection into shared application services. The diagnostic path must not affect functional outcomes.

**Spec:** `docs/superpowers/specs/2026-11-30-phase-9-persistence-diagnostics-design.md`.

## Global constraints

- Do not add a database or change PGN, preferences or credential formats.
- Do not persist analysis branches; they remain session-only.
- Never record OAuth tokens, FENs, moves, account/game IDs, or raw exception text.
- Do not let logging block UI work or change authorization/result acceptance.
- Keep application modules free of wx/NVDA and concrete storage/log adapters.

## File map

- `application/diagnostics.py`: immutable event, event kinds, sink protocol and failure-contained reporting helper.
- `infrastructure/logging_diagnostics.py`: standard-library logging implementation.
- `application/analysis_jobs.py`: correlated engine-job lifecycle events.
- `application/board_workspace.py`: command outcome, source-cursor change and close events.
- `policies/service.py`: stable policy-denial events.
- `ui/workspace_dialog.py`, `ui/spectator_dialogs.py`, `nvda_integration.py`: explicit sink composition and add-on shutdown event.
- `tests/unit/test_diagnostics.py` and focused application tests: lifecycle, privacy and sink isolation.
- `docs/architecture.md`, `docs/architecture_inventory.md`, ADR and this plan: persistence compatibility and implemented diagnostics.

## Tasks

### Task 1: Define the diagnostic event contract

- [x] Add failing tests for frozen events, stable event IDs, optional correlation IDs and safe handling of a failing sink.
- [x] Add `DiagnosticKind`, `DiagnosticEvent`, `DiagnosticSink` and `record_diagnostic` in the application layer.
- [x] Add a logging adapter that writes only approved fields.

### Task 2: Instrument application outcomes

- [x] Add job start, completion, failure, cancel, stale-result rejection and manager-close events correlated by job ID.
- [x] Add command outcome and source-cursor-change events correlated to the same command, without command argument text.
- [x] Add policy-denial events with action and stable reason code only.
- [x] Wire one logging sink through plugin composition to workspace, policy and job services; record add-on shutdown.
- [x] Add tests proving sink failure does not alter command, policy or job behavior.

### Task 3: Verify persistence boundaries and close Phase 9

- [x] Confirm PGN save/load/resume, preferences and credential-store boundaries remain unchanged and existing compatibility tests pass.
- [x] Run focused tests, the full suite, Ruff, in-memory source compilation, SCons, package validation and `git diff --check`.
- [x] Document that analysis branches remain in-memory and that manual NVDA/Windows credential acceptance remains separate.

## Verification record

- Focused diagnostics, analysis-job, policy, board-workspace, engine-controller, PGN persistence, preferences and auth tests: **97 passed**.
- Full `python -m pytest`: **684 passed**.
- `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`: passed.
- In-memory compilation: **80 non-vendor Python files** passed.
- `scons`: built `accessibleLichess-0.1.0.nvda-addon`; `python scripts/validate_addon_package.py`: passed.
- Archive inspection confirmed `application/diagnostics.py` and `infrastructure/logging_diagnostics.py` are included.
- `git diff --check`: passed with expected LF-to-CRLF working-copy notices.
- Manual NVDA acceptance and native Windows Credential Manager behavior were not tested.

## Exit criteria

- Existing persistence formats and ownership remain unchanged.
- Correlated diagnostics cover commands, source navigation, policy denials, engine job lifecycle, stale results and shutdown.
- Logged events contain no board or credential content.
- Diagnostic sink errors cannot alter application outcomes.
