# ADR 0002: Preserve persistence formats and add privacy-minimized diagnostics

**Status:** Accepted for Phase 9

## Context

Offline games already use PGN with ChessBeacon metadata; preferences are stored through NVDA configuration; OAuth credentials are protected by Windows Credential Manager. Analysis branches are in-memory and there is no concrete request to persist them. Operationally, application and asynchronous engine outcomes are difficult to correlate across layers.

## Decision

Keep all existing persistence formats and owners. Do not introduce a database or analysis-tree migration. Add immutable diagnostic events and an injectable sink, with a logging adapter composed at the plugin boundary. Events may identify an event, operation, stable denial reason and correlation ID, but may not contain FEN, moves, account/game identifiers, tokens or raw exception messages. Logging failures must not change application behavior.

## Consequences

PGN, preferences and credentials retain their compatibility guarantees. Engine jobs and command/source changes gain correlation IDs. Diagnostics are replaceable in unit tests, do not create a worker queue, and remain separate from user-facing accessible announcements. Analysis trees remain session-scoped.
