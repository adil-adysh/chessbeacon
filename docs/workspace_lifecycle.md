# Workspace lifecycle

`application.workspace_lifecycle.WorkspaceLifecycle` is the one authoritative
phase machine for a workspace instance. It is separate from
`application.lifecycle`, which owns background worker lifetimes and shutdown
admission, and separate from position readiness: a workspace can be `ACTIVE`
while its position readiness is `WAITING`.

## Phases

| Phase | Meaning |
| --- | --- |
| `CREATED` | Controls and dependencies are allocated; the workspace has never been presented. |
| `STARTING` | The first presentation is establishing subscriptions and services. |
| `ACTIVE` | The activity is foreground and accepts interaction. |
| `SUSPENDED` | The activity is hidden; its state is preserved and foreground effects are suppressed. |
| `FAILED` | Activation failed part-way; the workspace must start again before it can be presented. |
| `CLOSING` | Retirement is in progress; no new application operation is accepted. |
| `CLOSED` | Owned resources have been released and the native window may be destroyed. |

Allowed transitions:

```text
CREATED   -> STARTING -> ACTIVE -> SUSPENDED -> ACTIVE
                    \-> FAILED -> STARTING
CREATED | STARTING | ACTIVE | SUSPENDED | FAILED -> CLOSING -> CLOSED
```

`activate()` from `SUSPENDED` is the resume path. Repeated `activate()` while
`ACTIVE`, `suspend()` while `SUSPENDED`, `begin_close()` while `CLOSING`, and
`close()` while `CLOSED` are idempotent no-ops. Impossible transitions raise
`WorkspaceTransitionError` instead of silently leaving partial state.

Every successful transition advances a generation and notifies the optional
listener after state is committed. A failing listener is logged and cannot break
the transition. The generation is available in `WorkspaceLifecycleSnapshot` for
diagnostics and future callback fencing.

## Native workspace mapping

`ChessDialog` (Offline, Online, Review & Analyze, Settings) owns one lifecycle:

| Operation | Implementation |
| --- | --- |
| Construction | Allocates controls, stores and services; phase stays `CREATED`. |
| `show()` | Starts `CREATED`/`FAILED`, activates `STARTING`/`SUSPENDED`, shows the window, then reconciles activation. |
| `hide()` | Preserves focus and cancels transient seeks, hides the window and suspends the phase. |
| `_shutdown_engine()` | Begins closing before any release, then finishes at `CLOSED` after every step was attempted. |
| Failed `show()` | Records `FAILED` with `activationFailed`; the next `show()` starts cleanly. |

`show()` refuses a `CLOSING` or `CLOSED` workspace, so a stale cached dialog
cannot be presented after retirement. The NVDA plugin discards a newly created
workspace that failed to open, and also discards a cached workspace whose
lifecycle reached `FAILED`; a cached workspace that failed only an unrelated
refresh (for example an online list reload) keeps its live session.

## Activation reconciliation

Every time a workspace becomes foreground, `_reconcile_activation()` attempts:

1. Refresh effective engine preferences from the saved store.
2. Reconcile the engine configuration with the current options.
3. Revalidate policy authorization and cancel now-disallowed searches.
4. Reconcile analysis requests that another activity invalidated.
5. Re-render the currently displayed board, controls and candidate list.

Then focus is restored through the existing focus policy. Each step is
independently guarded: a stale control refresh cannot stop the board from
rendering. Automatic analysis restarts only when the user had requested it, the
engine controller is no longer running it (another workspace superseded it), and
the current interaction mode permits analysis. A superseded branch auto-analysis
request is re-issued only while Analyze mode and the same branch remain valid.

The workspace preserves its source, PGN, current move, branch history, candidate
preview, orientation and selected square across suspension; activation never
resets them.

## Required tests

- `tests/unit/test_workspace_lifecycle.py` pins the transitions, idempotency,
  retry after failure, safe closure before starting, listener containment and
  generation reporting.
- `tests/unit/test_workspace_activation.py` pins show/hide/reopen activation
  counts, refusal after closure, failed-activation recovery, guarded activation
  steps and eligible-analysis restart rules.
