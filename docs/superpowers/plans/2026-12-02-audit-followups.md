# ChessBeacon Audit Follow-up Plan

> Authorized implementation follow-up to the read-only audit. Preserve the clarified policy: offline, PGN, and watched public spectator engine analysis do not depend on account activity; the user's own active competitive-game and correspondence contexts remain blocked.

## Task 1: Make cache writes and invalidation reliable

- [x] Do not cache an Official Broadcasts result when its request was cancelled before the stream completed.
- [x] Invalidate challenge-list cache after every attempted mutation, including ambiguous request failures.
- [x] Prevent superseded Arena tournament refreshes from committing stale results to the shared cache.

## Task 2: Scope account refresh and engine authorization lifecycles

- [x] Give each account-list refresh a coordinator generation/session identity; stale completions must not complete a newer refresh.
- [x] Keep account activity revisions from cancelling or invalidating engine searches whose context explicitly skips account checks.
- [x] Align existing policy assertions with the clarified account-check behavior without adding or running tests.

## Task 3: Make browser state feedback current and accessible

- [x] Announce Official Broadcast account transitions once when the shared account state changes.
- [x] Cancel or supersede delayed filter announcements whenever Official Broadcast status or selection changes.
- [x] Announce actionable Watch Live validation and request errors while keeping incremental progress quiet.

## Task 4: Review integration and architecture

- [x] Review all touched source and existing changes for consistency with the clarified policy and cache guarantees.
- [x] Keep account, game, and browser state ownership explicit; avoid broad workspace dependencies where practical.
- [x] Refresh visible challenge rows after each attempted challenge mutation, including ambiguous outcomes.
- [x] Run only non-test checks permitted by the task instructions and record remaining runtime validation needs.

The implementation passed Ruff, architecture-boundary, bytecode-compilation, and `git diff --check` checks. Automated tests and NVDA runtime acceptance were not run in this follow-up.
