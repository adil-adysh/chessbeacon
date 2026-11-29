# Lichess Online Gameplay Design

## Intent

Add optional Lichess account connectivity and online standard chess to ChessBeacon while preserving offline board, PGN review, and engine workflows. The Lichess server remains authoritative for moves, clocks, and results. Online networking runs off the NVDA UI thread. Active competitive games must remain protected from engine, AI, and external evaluation services.

## Goals and boundaries

- Build authenticated HTTP and owned NDJSON streams without holding the normal request lock for the stream lifetime.
- Use OAuth 2.0 Authorization Code with PKCE/S256, scoped access, explicit logout, and a protected token store.
- Model account and game session lifecycles independently from chess position state; reconcile only server-confirmed history.
- Support standard chess, challenges, moves, clocks, game actions, reconnects, and completed-game import through documented Lichess APIs.
- Preserve offline behavior and package compatibility; do not rename `accessibleLichess` or `accessible_lichess`.
- Keep broadcasts read-only and lower priority than stable gameplay. Explicitly defer unsupported variants and unsupported matchmaking behavior.
- NVDA runtime behavior and real-account flows require manual validation; mocked tests cannot establish them.

## Approaches considered

1. Add authenticated calls and streams directly to `LichessClient`. This is the smallest diff but couples independent streams, OAuth, and request serialization, and keeps the known long-held stream lock.
2. Add a focused online layer beside the public client, reusing the injectable transport while giving every stream explicit ownership and lifecycle. This is the selected approach because it protects public lookup and offline boundaries and permits deterministic lifecycle tests.
3. Replace the synchronous transport with an async HTTP stack. This adds runtime dependencies and NVDA compatibility work without a current need; it is not selected.

## Implementation decisions

- Keep `LichessClient` as the public synchronous lookup surface; introduce auth, protected storage, authenticated API access, streaming event/session types, and typed online models in the Lichess package.
- Use injected browser, callback, token-store, transport, and clock interfaces so OAuth and stream behavior is testable without a live account.
- Give account and game streams dedicated response ownership, bounded queues, cancellation, backoff, and idempotent shutdown. Serialize non-stream HTTP calls per client and honor server cooldowns.
- Use `python-chess` as the legal-move and PGN authority. Maintain submitted moves as pending until the stream confirms them; never retry a timed-out move blindly.
- Expose online capabilities through trusted controller/service boundaries; an online competitive session cannot be changed to an analysis context.
- Add user controls only after the core service contracts are stable; UI changes remain in the NVDA adapter.

## Builder choices

The builder may choose small dataclasses, enums, and protocols that match adjacent modules. Token storage should use the current Windows user protection APIs and keep only encrypted bytes in NVDA user configuration; if this cannot be implemented and verified within repository compatibility constraints, do not fall back to plaintext persistence.\n