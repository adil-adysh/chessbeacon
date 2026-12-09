# Headless Workspace Integration Harness Design

## Intent

Add reusable headless integration coverage for ChessBeacon's cross-component behavior. The harness serves regression tests that need to follow a real source, workspace, analysis coordinator and feedback path through asynchronous event sequences without requiring wx or NVDA.

## Goals

- Construct production source adapters and `BoardWorkspaceSession` instances with deterministic test dependencies.
- Inject authoritative source events through their actual session/cursor APIs and advance a fake monotonic clock where a production clock consumer is under test.
- Execute production semantic commands and the existing keyboard mapping and command parser.
- Observe production workspace snapshots, history availability, engine requests, speech plans, sound events and close/cancellation effects.
- Cover realistic broadcast correction and delayed-consumer sequences first, then add equivalent source-specific sequences for online, PGN and offline workflows where their production owners differ.
- Keep the helper limited to dependency wiring and observation; assertions and event ordering remain in individual integration tests.

## Non-goals

- Simulate wx controls, NVDA focus, screen-reader output or physical audio. Those require manual NVDA acceptance.
- Reimplement chess rules, history reconciliation, cursor movement, clock calculations, analysis branching, policy, or feedback selection in test code.
- Require a live Lichess connection, credentials, Stockfish, or a new runtime dependency.
- Collapse source-specific lifecycles into a generic fake source that hides their differences.

## Approaches

1. **Thin wrapper around production components — selected.** A test-only harness wires actual source/session/workspace/analysis/feedback objects and supplies deterministic clocks, fake external engine/audio boundaries and event recorders. This exercises production decisions while keeping setup reusable.
2. **Extend dialog test fixtures.** This reuses wx-adapter stubs but keeps setup tied to individual dialogs and does not provide a common semantic workspace harness.
3. **Build a standalone simulated workspace model.** This could make event injection simple, but duplicates behavior and would not establish that production components remain coherent.

The selected approach follows the phase objective's requirement to exercise production components and avoids importing NVDA or wx into the harness.

## Test scope

The first event-sequence test will compose a real broadcast/spectator cursor, position source, board workspace, analysis coordinator and feedback services. It will record state after initial history and clocks, backward navigation, branch creation or engine request, live continuation, authoritative correction, a later ordinary move, delayed consumption, history/clock reconciliation, return to Live, terminal state, workspace close and late callback delivery. A second test will prove source-specific behavior for online queued snapshots or PGN/offline ownership rather than forcing those lifecycles through the spectator fixture.

## Constraints and implementation calls

- Put reusable wiring in test-only support code; production APIs stay unchanged unless the integration tests expose a demonstrated defect.
- Prefer synchronization events and a manually advanced monotonic clock over sleeps.
- Record actual production results and events. The harness must not decide which move is latest, which clock applies, or whether a result is current.
- Keep fair-play tests within deterministic policy fixtures; do not test prohibited assistance during a rated live game.
- No live API write or authenticated mutation.

## Remaining implementation choices

The builder may settle the precise support-module name, how many focused tests share the fixture, and which existing fake engine/sound adapters can be reused without coupling to unit-test internals. Any feature behavior remains owned by current production modules.
