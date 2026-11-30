# Phase 9 Persistence and Diagnostics Design

## Context

The repository already has concrete, compatible persistence boundaries: offline games serialize to PGN with ChessBeacon headers, PGN collections are parsed and resumed by `offline.persistence`, preferences use NVDA's configuration mapping, and Lichess OAuth tokens use the `CredentialBackend` port backed by Windows Credential Manager. Analysis branches are explicitly session-only. There is no analysis-tree persistence use case or storage migration requirement in this phase.

The remaining operational gap is correlating application outcomes across command handling, policy checks and asynchronous engine jobs without logging chess content or credentials.

## Decision

- Preserve the current PGN, NVDA config and Windows Credential Manager formats. Do not add a database or persist analysis branches.
- Add immutable `DiagnosticEvent` values and a narrow `DiagnosticSink` protocol in the application layer.
- Add a logging adapter at the infrastructure boundary. Events contain a generated event ID, optional correlation ID, event kind, operation, outcome and stable policy reason code. They do not carry FEN, move text, account/game IDs, tokens or exception messages.
- Instrument shared command dispatch, policy denial and analysis-job lifecycle. Use a job ID as the engine-job correlation ID and one generated ID to correlate a command outcome with a source-cursor change caused by that command.
- Keep diagnostics observational: a failing sink is contained and cannot change command acceptance, policy decisions, cancellation or engine cleanup.
- Keep user-facing error messages in the existing presentation flow; structured diagnostics do not replace speech.

## Consequences

The logger can show whether a command was accepted, a policy decision denied an operation, an engine job started/completed/failed/canceled, a stale result was rejected, or a workspace/add-on closed. Job events can be correlated without identifying the underlying game or position. Existing user data remains compatible. New adapter types remain replaceable in tests.

## Validation

Test event immutability and redacted fields, command source-change correlation, stable policy denial codes, job completion/cancellation/stale-result events and sink-failure isolation. Continue to run existing PGN/preferences/credential tests. Headless tests do not replace Windows Credential Manager or NVDA runtime validation.
