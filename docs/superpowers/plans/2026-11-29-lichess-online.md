# Lichess Online Gameplay Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build optional, server-authoritative Lichess standard gameplay while preserving offline chess and fair-play protections.

**Architecture:** Extend the injectable Lichess transport with explicit authenticated request and stream ownership, then compose typed OAuth, account-event, and game-session services beside the existing public lookup client. Keep network work off the UI thread and make confirmed server state the only source of online board truth.

**Tech Stack:** Python 3.11+, urllib, threading/queue, bundled python-chess, pytest, Ruff, SCons.

**Spec:** `docs/superpowers/specs/2026-11-29-lichess-online-design.md`

## Global Constraints

- Keep package ID/import names `accessibleLichess` and `accessible_lichess` unchanged.
- Never require network, account, or Stockfish for offline board and PGN review.
- Never run HTTP, blocking streams, or UCI on the NVDA UI thread.
- The server is authoritative for accepted moves, clocks, status, and results.
- Engine recommendations, AI move suggestions, and external evaluations stay unavailable in active competitive play.
- Standard chess only until another variant is explicitly supported end-to-end.
- Never persist OAuth tokens in plaintext or log them.

## Review Focus

- Concurrent account/game streams must not block short API calls; test separate response ownership and bounded cancellation.
- Invalid OAuth callback state/code and missing scopes must leave credentials unchanged; test both paths.
- A submitted move that times out or races a server update must not be appended to authoritative history or blindly resent; test reconciliation.
- Duplicate/replayed stream events and stale reconnect events must not roll back state; test idempotence and generation checks.
- Competitive online context cannot be downgraded to offline analysis to access the engine; test all engine capability entry points.

---

### Task 1: Authenticated transport and stream ownership

**Files:** modify `lichess/transport.py` and `lichess/client.py`; create focused transport tests in `tests/integration/test_lichess_client.py`.

**Interfaces:** Preserve public user lookup and current fake transport compatibility. Add an authenticated request client with GET/POST form or JSON bodies, bearer headers, HTTP classification, serialization for ordinary requests, stream response handles not sharing the ordinary lock, and close/cancel ownership.

- [x] Add tests proving authorization headers and POST encoding, 429 cooldown, and independent streams do not hold the ordinary request lock.
- [x] Implement transport methods while retaining injectable deterministic response fakes.
- [x] Run the targeted Lichess integration tests.

### Task 2: OAuth PKCE and protected token storage

**Files:** create `lichess/auth.py`, `lichess/credentials.py`, and `tests/unit/test_lichess_auth.py`.

**Interfaces:** Provide PKCE verifier/challenge and state generation, authorization URL creation, callback validation, token exchange via injected authenticated transport, scope/account validation, logout/revocation, and protected store protocol.

- [x] Test state mismatch, malformed callback, denied/missing scope, successful code exchange, logout, and credential-store behavior.
- [x] Implement OAuth with S256 and minimum requested scopes; never use passwords or query-string tokens.
- [x] Run OAuth and client tests.

### Task 3: Account stream and event contract

**Files:** create `sessions/events.py`, `lichess/streams.py`, and `tests/unit/test_lichess_streams.py`.

**Interfaces:** Typed event envelopes, bounded queue delivery, reconnect/cancel lifecycle, duplicate-event handling, and account events for challenge/game lifecycle.

- [x] Test malformed, duplicate, disconnected, cancelled, and stream-close behavior with controlled streams.
- [x] Implement bounded dispatch and explicit stream ownership.
- [x] Run account stream tests.

### Task 4: Authoritative standard game session

**Files:** create `lichess/models.py`, `lichess/online_session.py`, and `tests/unit/test_lichess_online_session.py`; narrowly extend capability policy as needed.

**Interfaces:** Game metadata/state snapshots, standard-position reconstruction, pending move records, monotonic clock projection, draw/resign/abort actions, reconnect generations, and immutable event publication.

- [x] Test `gameFull`/`gameState`, legal UCI move translation, pending confirmation/rejection, stale replay protection, clocks, actions, and terminal states.
- [x] Implement reconciliation so only server move lists mutate authoritative history; reject unsupported variants.
- [x] Test competitive capability enforcement through direct controller/service entry points.
- [x] Run online session tests.

### Task 5: Challenge, history, and accessible UI integration

**Files:** online API helpers under `lichess/`; NVDA-only controls in `nvda_integration.py`; `docs/keyboard_commands.md`, `docs/architecture.md`, `README.md`, and corresponding tests.

- [x] Add tests for challenge creation/accept/decline/cancel and completed PGN import.
- [x] Implement UI dispatch via worker and `wx.CallAfter`, preserve focus, and expose status/move/clock controls.
- [x] Keep broadcasts as a separate read-only follow-up after gameplay lifecycle is stable.
- [x] Run full pytest, Ruff, SCons, and package validation; report manual NVDA and live-account checks separately.\n