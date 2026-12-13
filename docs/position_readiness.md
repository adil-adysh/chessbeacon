# Position readiness

A workspace lifecycle and its position readiness are separate facts. A spectator or
official-broadcast workspace is legitimately **active** while it is still waiting for
its first confirmed position, and it stays **active** after a failed load so the user
can retry, leave the activity or ask for help. Conflating the two produced two
recurring defects:

- opening a broadcast or Arena spectator before the first position crashed while
  refreshing engine controls, because availability was discovered by asking for the
  position;
- closing a workspace before the first position raised while publishing the close
  event, and every remaining cleanup step was skipped.

## States

`application.workspace.PositionReadiness` has four values:

| Value | Meaning |
| --- | --- |
| `EMPTY` | The workspace has no source and no pending request (for example, a fresh local board). |
| `WAITING` | A source is connecting or streaming and has not published a position yet. |
| `READY` | A complete, valid position exists. |
| `FAILED` | The position request failed; the workspace remains active and may retry or close. |

The readiness union is `application.workspace.ReadyPosition | WaitingForPosition |
PositionFailure`. `ReadyPosition` wraps a `WorkspaceSnapshot`, so a ready state always
carries the same strong guarantee as before: workspace identity, revision, a source
`PositionRef`, one displayed `PositionRef`, focus and interaction mode. Waiting and
failure states carry only the workspace identity, revision, a reason or message, and
(for failure) whether a retry is possible. They never fabricate a board.

## BoardWorkspaceSession contract

`BoardWorkspaceSession` accepts an optional `position_readiness` callback. When the
callback reports anything other than `READY`:

- `availability()` returns a `WorkspaceAvailability` with `source_position=None`,
  `enabled_operations=frozenset()`, and a stable denial reason for every operation:
  `waitingForPosition` for `EMPTY`/`WAITING`, `positionUnavailable` for `FAILED`.
  Rendering can therefore disable controls without reading the missing position.
- `snapshot()` raises `PositionUnavailable` (a `RuntimeError` carrying the workspace
  identity and readiness). It never calls the snapshot provider.
- `dispatch()` rejects chess commands with a user-safe message, records a diagnostic
  and publishes no event.
- `close()` publishes `WorkspaceClosed(workspace_id, revision)`, which carries no
  snapshot, cannot fail because of a missing position, and is idempotent.
- `position_state()` returns the explicit union for callers that need the reason or
  retryability.

Source binding still requires a real reader and real position. The spectator dialogs
bind their source after the first confirmed position arrives; readiness gates only the
rendering and command paths before that point.

## UI invariants

1. A rendering or control-enablement function asks the workspace for its availability
   projection; it never calls `snapshot()`, source readers or cursor views to discover
   whether a position exists.
2. Readiness never authorizes an operation. Commands revalidate source, mode and
   policy when executed.
3. A borrowed shared service must not be closed by a workspace. The global plugin owns
   the shared analysis job manager; workspaces cancel only their own jobs and close
   only a manager they created.
4. Every retirement step is attempted even if an earlier step fails, so a failing
   mode transition, source close or engine shutdown cannot strand later resources.

## Required regression tests

- `tests/unit/test_workspace_readiness.py` pins the waiting/failed projections,
  snapshot refusal, command rejection, ready transition, close-before-position and
  pre-close hook failure.
- `tests/unit/test_broadcast_retry.py` pins the spectator dialog's engine-control
  projection before the first position, closure of an uninitialized spectator
  workspace, and shared-versus-owned analysis manager shutdown.
