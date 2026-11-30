# Phase 4 Position Source Adapters Implementation Plan

**Goal:** Give the shared workspace narrow, testable ports for reading positions, navigating history and submitting real moves, with source adapters that preserve each source's ownership and supported operations.

**Spec:** The user-provided ChessBeacon production architecture master prompt, Phase 4.

## Design decisions

- Keep `PositionReader`, `HistoryNavigator` and `MoveSubmitter` as separate structural protocols. A read-only source does not inherit or stub move submission.
- Use the existing frozen `PositionRef` and `SourceIdentity` values. Source IDs are stable for an adapter's lifetime; cursor IDs distinguish displayed positions, and revisions retain the source's own revision semantics.
- Offline and online game adapters delegate move ownership to their existing sessions. The online adapter returns the server session's request ID and never changes its confirmed position speculatively.
- PGN review gets an independent review cursor so adapter navigation cannot change the caller's imported review cursor or mainline.
- Spectator and official broadcast sources share `SpectatorCursor` navigation. Official broadcast identity is namespaced separately from Arena spectator identity.
- Adapters expose structural support only. Fair-play and other policy checks remain at their existing controller/service boundaries.

## Tasks

### Task 1: Define source ports and shared values

**Files:**
- Create: `accessible_lichess/application/position_sources.py`
- Test: `tests/unit/test_position_sources.py`

- [x] Define immutable `HistoryState` and the three capability-specific protocols.
- [x] Make reader subscriptions deliver immutable `PositionRef` values and return idempotent unsubscribe callables.
- [x] Add a small shared listener publisher that snapshots listeners before callbacks and removes listeners cleanly.
- [x] Verify a source can satisfy only the protocols it actually supports.

### Task 2: Adapt offline games and PGN review

**Files:**
- Modify: `accessible_lichess/application/position_sources.py`
- Modify: `accessible_lichess/chess_core/pgn.py` (only to provide an independent review cursor copy if needed)
- Test: `tests/unit/test_position_sources.py`

- [x] Adapt `GameSession` snapshots and events to stable source/cursor identities; delegate real move requests with revision checks.
- [x] Adapt `PGNReview` as a read-only history source with previous/next/first/latest navigation.
- [x] Keep PGN move data and the caller-owned cursor isolated; provide no `MoveSubmitter` operation for review.
- [x] Cover identity stability, navigation bounds, notification delivery/unsubscribe, stale move rejection and PGN isolation.

### Task 3: Adapt online and spectator sources

**Files:**
- Modify: `accessible_lichess/application/position_sources.py`
- Modify: `accessible_lichess/lichess/online_session.py`
- Modify: `accessible_lichess/sessions/spectator.py` only if an adapter-facing accessor is needed
- Test: `tests/unit/test_position_sources.py`, `tests/unit/test_lichess_online_session.py`

- [x] Add immutable snapshot-change subscriptions to `OnlineGameSession`, notifying only after accepted authoritative stream updates and outside its lock.
- [x] Build online history positions from the confirmed server move list; preserve the live-follow cursor separately from a fixed historical cursor.
- [x] Submit online moves only from the current live position and return the original pending request ID; leave reconciliation and server revisions in `OnlineGameSession`.
- [x] Adapt `SpectatorCursor` as a read-only source with its live-follow and history behavior.
- [x] Add an official broadcast adapter that reuses spectator behavior with a distinct source namespace.
- [x] Test server updates, historical cursor stability, live-follow, move request identity, read-only structural support and listener cleanup.

### Task 4: Document the port boundary and verify Phase 4

**Files:**
- Modify: `docs/architecture.md`, `docs/architecture_inventory.md`
- Modify: this plan

- [x] Document the protocol/adapters and distinguish structural support from policy authorization.
- [x] Run focused source/session tests (**51 passed**), full pytest (**610 passed**), Ruff, SCons, archive validation, `py_compile` and `git diff --check` (all passed).
- [x] Record that NVDA UI behavior remains a manual acceptance check.

## Exit criteria

- A new read-only position source can implement the reader/history ports without changing `BoardWorkspaceSession`.
- PGN and spectator/broadcast sources do not satisfy `MoveSubmitter`.
- Offline/online move submission remains revision-bound and owned by the existing game sessions.
- Tests demonstrate stable source identity, distinct cursor identity, history/live-follow behavior, source isolation, unsupported operations and subscription cleanup.
