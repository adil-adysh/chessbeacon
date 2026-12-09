# Spectator Analyze Live-Follow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep the spectator board following confirmed live moves during Analyze, preserve branches at their original source positions, and sound and announce the latest new move.

**Architecture:** `SpectatorCursor` remains the source-history authority and `AnalysisModeCoordinator` retains branches keyed by source position. On a live cursor update, the dialog activates the branch for that new position and renders it; live move sounds and announcements are planned from confirmed source updates, not branch mutations. Public spectator and official broadcast adapters share the semantic live-announcement planner.

**Tech Stack:** Python 3.11+, pytest, Ruff, existing NVDA/wx adapters, `SpectatorCursor`, `AnalysisModeCoordinator`, `SoundFeedbackService`, and `SpeechCoordinator`.

**Spec:** `docs/superpowers/specs/2026-12-09-spectator-analysis-live-follow-design.md`

## Global Constraints

- Preserve offline functionality and current package/add-on identifiers.
- Network, engine, parsing, and unbounded waits stay off the NVDA UI thread.
- New state must remain owned by existing cursor, analysis workspace, sound, and speech services.
- Branches are retained by source position; a live update must not overwrite an earlier branch.
- No Lichess move submission or capability-policy relaxation is introduced.
- Do not claim manual NVDA speech, focus, or audio success from headless tests.

## Review Focus

- Live arrival while Analyze is active: the display should advance to the newest confirmed source position and resume/create that position's branch.
- Existing branch from an older position: the branch must remain in `AnalysisWorkspace` and return intact when that position is revisited.
- Ordinary Analyze update: the latest move should be spoken and sounded once, with sound preferences and event deduplication applied.
- Multi-move catch-up: announce and sound only the latest confirmed move; do not replay skipped moves.
- Authoritative correction, metadata-only update, and explicit historical review: do not misreport a correction as a newly played move or disturb a pinned cursor.

---

### Task 1: Auto-follow analysis branches on live spectator position changes

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/ui/spectator_dialogs.py`
- Test: `tests/unit/test_analysis_modes.py`, `tests/unit/test_broadcast_retry.py`

**Interfaces:** Use `AnalysisModeCoordinator.activate_source_position()` to resume or create the branch for the current source identity/position. Keep `SpectatorCursor.view.following_live` as the test for whether the cursor is following live.

- [x] **Step 1: Add a failing production-adapter regression** named `test_live_spectator_arrival_advances_analysis_branch_and_preserves_previous_branch`. Start in Analyze on a branch with a user move, install a newer confirmed live snapshot, and assert the cursor is live, the displayed branch root matches the new source FEN, and the old branch still contains its user move in `AnalysisWorkspace`.
- [x] **Step 2: Run that test and verify it fails** because the current `_on_view_position_changed` returns while a branch is active.
- [x] **Step 3: Implement the minimal live-follow transition** in `WatchGameDialog._on_view_position_changed`: when Analyze is active and the spectator cursor follows live, call `analysis_modes.activate_source_position()`, update `_analysis_branch` to the returned branch, invalidate display/search state owned by the prior position, and render the new branch. Preserve early-return behavior for pinned history and temporary previews where applicable.
- [x] **Step 4: Run the targeted test and related analysis-mode tests** and verify the old branch is retained and the new branch is displayed.

### Task 2: Speak and sound the latest newly confirmed move during Analyze

**Files:**
- Modify: `addon/globalPlugins/accessibleLichess/accessible_lichess/presentation/spectator_live.py`, `ui/spectator_dialogs.py`
- Test: `tests/unit/test_spectator_live_announcements.py`, `tests/unit/test_broadcast_retry.py`

**Interfaces:** Add an optional `analysis_mode: bool = False` argument to `plan_spectator_live_announcement`. In Analyze, allow a confirmed move announcement even when the visible pre-update board is not the live source; for multi-ply catch-up announce only the latest move. Public spectator UCI deltas must be converted to the latest `MoveRecord.san` before planning speech. Pass `pinned=False` to live sound planning in Analyze while retaining normal deduplication and preferences.

- [x] **Step 1: Add failing planner coverage** for an Analyze update while not visibly following live, and for a multi-ply catch-up that must speak only the latest move.
- [x] **Step 2: Run those tests and verify they fail** because the planner currently suppresses all analysis speech and catch-up speech returns only a position summary.
- [x] **Step 3: Add failing adapter integration coverage** for public spectator and official broadcast updates while Analyze is active; assert the latest move is spoken, the corresponding sound cue reaches the real sound sink, and the event is not replayed on duplicate updates. Include a correction followed by a genuine move to ensure only the genuine move gets arrival feedback.
- [x] **Step 4: Implement the smallest planner and adapter changes** in `spectator_live.py` and both public/broadcast update paths; preserve current View-mode announcements and correction suppression.
- [x] **Step 5: Run planner, spectator, broadcast, and sound tests** and verify expected speech and cue counts.

### Task 3: Update behavior contracts and verify the repository

**Files:**
- Modify: `docs/analysis_modes.md`, `docs/keyboard_commands.md`, `docs/behavioral_stabilization_phase_2_report.md`, this plan

- [x] Update the Analyze contract: live-follow updates activate the latest position's branch, prior branches remain available, and the latest live move is spoken and sounded during Analyze.
- [x] Update keyboard/spectator help text to distinguish Analyze live arrivals from explicit history review and engine-line preview.
- [x] Run full pytest, Ruff, architecture check, application Pyright, SCons, package validation, and `git diff --check`; report exact outputs and the unverified NVDA runtime checks.
- [ ] Commit the verified implementation and documentation on the authorized current `main` checkout; do not push unless separately requested.
