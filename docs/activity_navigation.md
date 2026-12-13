# Activity navigation and workspace identity

`application.activity_registry.ActivityRegistry` is the one authority for which
workspace instance belongs to each application activity. It replaces the three
independent dialog pointers (`_dialog`, `_review_dialog`, `_offline_dialog`) that
the NVDA plugin used to keep, and the duplicate activity-selection logic that
lived in `_active_workspace_for_current_activity`, `_help_parent` and
`_show_workspace`.

The registry is generic over the workspace type and the activity key, so the
application layer does not import wxPython, NVDA or the UI `Activity` enum. The
composition root supplies one factory per slot and an optional disposer.

## Slots and mapping

| Slot | Factory | Activities |
| --- | --- | --- |
| `main` | full ChessDialog (account, offline and online pages) | Play Online |
| `offline` | offline-only ChessDialog | New/Continue offline game, Settings |
| `review` | review-only ChessDialog | Review & Analyze |

Several activities may share one slot. Creating an activity is lazy: the factory
runs only on the first request for that slot, and every later request returns the
same cached workspace.

## Registry contract

| Operation | Behaviour |
| --- | --- |
| `register(activity, slot)` | Bind an activity key to an existing slot. An unknown slot is rejected. |
| `slot_for(activity)` | Return the slot name or `None`; unmapped activities never fall back to an unrelated workspace. |
| `resolve(activity)` | Return the cached workspace without creating one. |
| `get_or_create(activity)` | Create through the slot factory on first use. |
| `instance(slot)` / `instances()` | Read cached workspaces without changing identity. |
| `install(slot, workspace)` | Adopt an externally created workspace into an empty slot. |
| `drop(slot)` | Forget a workspace whose owner already destroyed it. |
| `retire(slot)` | Dispose and forget a workspace; repeated calls are safe, and a failing disposer still forgets it. |
| `slot_of(workspace)` | Identify which slot holds this exact instance. |
| `close_all()` | Retire every cached workspace, attempting each disposal independently. |

## Plugin flow

1. `_show_workspace(activity)` resolves the activity's slot.
2. A cached workspace whose lifecycle is no longer reusable (`CLOSING`/`CLOSED`)
   is retired before a new one is created.
3. Otherwise the registry returns the cached workspace or creates it through the
   slot factory.
4. The coordinator presents the activity; navigation history is committed by the
   existing `NavigationModel` after `open_activity` succeeds.
5. If activation fails, a newly created workspace, or one whose lifecycle reached
   `FAILED`, is retired; a cached workspace whose unrelated refresh failed keeps
   its live session. The coordinator drops the failed reference, navigation
   returns to the menu and the failure is announced.
6. `_on_dialog_destroy` drops the matching slot, so a destroyed native window can
   never be restored from a stale pointer.
7. Add-on termination stops every cached workspace once, schedules native
   destruction and drops all slots so late callbacks cannot present a workspace
   whose window is being removed.

`ApplicationCoordinator.return_to_previous_activity()` and `back()` can restore a
transient activity (Watch Live, broadcasts, help, engines) that remains on the
history after its modal closed. Presenting it must not hide the menu and then
fail: if the activity has no workspace page, the coordinator hides the workspace,
clears the navigation history and re-shows the menu. This prevents the window-less
state that otherwise forces the user to press `NVDA+Alt+C` to recover.

Help-window parent selection and the modal-dialog search read the registry
instead of choosing among three pointers, so context help always belongs to the
workspace the navigation model actually restored.

## Required tests

- `tests/unit/test_activity_registry.py` covers lazy creation, shared slots,
  install/drop/retire, disposer failure containment, slot lookup and close-all.
- `tests/unit/test_workspace_navigation_recovery.py` covers failed-workspace
  retirement, unrelated-refresh preservation, closed-workspace replacement and
  the Offline/Settings/Online/Review slot mapping.
- `tests/unit/test_ui_navigation.py` covers transient-activity restoration
  recovering to the menu instead of leaving no visible window.
