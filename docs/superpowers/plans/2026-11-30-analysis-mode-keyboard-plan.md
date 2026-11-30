# Analysis Mode Keyboard and Speech Follow-up Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make every documented board shortcut behave consistently across View, Analyze, Play, and spectator contexts, with clear feedback and preserved source/branch isolation.

**Architecture:** Keep `controller.keyboard` as the canonical gesture map. Normalize history aliases and dispatch semantic actions consistently from both board keys and typed commands. Add a branch-backed engine position source so engine shortcuts in Analyze remain attached to the branch and are cancelled/rechecked on branch or policy changes.

**Tech Stack:** Python 3.11+, bundled python-chess, pytest, wx/NVDA adapter in `nvda_integration.py`.

**Spec:** `docs/superpowers/specs/2026-11-30-analysis-mode-keyboard-design.md`

## Global Constraints

- Do not consume board gestures while a native text control has focus.
- Do not route hypothetical moves through the source game/session.
- Recheck `ENGINE_RECOMMENDATIONS` capability at search and branch-move boundaries.
- Speak every unavailable action or navigation boundary; avoid duplicate speech when NVDA already announces a changed square focus.
- Do not perform engine I/O on the NVDA UI thread.

## Tasks

### 1. Lock down key routing and mode-specific policy with tests

- [x] Add keyboard-map tests for every documented gesture, spectator exclusions, and command/text-focus passthrough.
- [x] Add tests for source history actions from Analyze and for the distinct source-history versus branch-line actions.
- [x] Add tests for branch-aware result ownership, Shift+G branch application, and policy revocation preventing branch mutations/searches.
- [x] Verify expected failures before implementation.

### 2. Unify history and shared shortcut dispatch

- [x] Route Shift+A/Shift+D and Page Up/Page Down through the same semantic previous/next move handler as typed commands.
- [x] Ensure Analyze returns to View before source history movement and preserves the per-position branch.
- [x] Handle every action produced by `map_board_gesture` in each applicable dialog; make spectator-only exclusions pass through.

### 3. Make engine shortcuts branch-aware

- [x] Add a testable branch position source with capability checks, current-position identity, and position-change notifications.
- [x] Use it for automatic/one-shot engine work in Analyze, cancel on mode/source/policy changes, and discard stale results.
- [x] Route Shift+G to the branch in Analyze and verify the source board/session stays unchanged.
- [x] Route Alt+Shift+A/D and candidate selection to results for the active branch; retain temporary PV inspection and announce boundaries.

### 4. Close speech and shortcut gaps

- [x] Add explicit spectator clock and FEN handlers; keep Ctrl+O unconsumed in Watch Game.
- [x] Announce board orientation changes, board-edge attempts, and focus requests that leave the logical square unchanged.
- [x] Ensure every shortcut path speaks a result, current status, boundary, or policy explanation exactly once.
- [x] Update keyboard references and the NVDA checklist with mode-specific expectations.

### 5. Verify and deliver

- [x] Run focused keyboard, branch, engine-controller, command, and speech tests.
- [x] Run full pytest, Ruff, compileall, SCons and package validation.
- [ ] Install the rebuilt package, run live NVDA checks for each supported shortcut/mode group, and check NVDA logs.
- [ ] Push the follow-up commit to PR #10 and wait for GitHub build completion.
