# Shared analysis and command behavior

The same semantic operation must have one implementation regardless of whether it
was triggered by a keyboard gesture, a typed command or a UI button (ARCH-06 and
ARCH-07). This page records the shared owners and the behaviors that remain
dialog-specific.

## Command dispatch

`BoardWorkspaceSession.dispatch()` is the central boundary for both board
workspaces. Keyboard gestures, the command field and engine/candidate buttons
all produce a `BoardCommand`; the session resolves mode, branch, preview and
source history and returns one `CommandResult` for speech and presentation.

- Candidate selection (`analysis_best`, `analysis_branch`, `selectline`) and
  hypothetical editing (`move` in Analyze) already go through this dispatcher.
- Tactical inspection (`inspect_*`) reads the resolved displayed position.
- Real move submission is owned by the active `MoveSubmitter` and revalidated
  when the command executes.
- `workspace_session.availability()` is only a rendering projection; commands
  recheck mode, source and policy before acting.

## Engine toggle

`presentation.engine_analysis_controls.execute_engine_toggle()` owns the
stateful Analyze/Stop decision. It projects the current state once, resolves the
target (`stop`, `branch`, `position`) and invokes supplied application
operations. A branch start that is rejected disables branch auto-analysis again;
a denied Analyze guard performs no branch work. Both the workspace and spectator
dialogs call this function with thin callbacks, so the toggle cannot drift to
one window.

## Escape

`application.escape_behavior.resolve_escape_action()` owns Escape precedence:
leave a temporary engine line, leave Analyze for the source view, then leave the
activity. The workspace maps the last action to the menu; the spectator viewer
maps it to closing the modal. Settings leaves immediately because it has no
board layer.

## Permission enforcement

`application.capability_probe.CapabilityProbe` delegates to the source-specific
requirement callback. Dialogs use it for “is this capacity allowed?” and “what
denial should be spoken?” instead of duplicating `try/except PolicyError`. The
policy decision itself remains in `policies`; the probe never grants access and
does not cache a result, so every execution path still revalidates policy.

## Dialog-specific responsibilities

Rendering, focus, speech delivery, native control enablement and source-specific
presentation stay in `ui.workspace_dialog` / `ui.spectator_dialogs`. They supply
facts and callbacks; they do not implement a second command router or policy
matrix.

## Required tests

- `tests/unit/test_engine_analysis_controls.py` pins projection and every
  `execute_engine_toggle` target, including rejected and denied branch starts.
- `tests/unit/test_escape_behavior.py` pins Escape precedence.
- `tests/unit/test_capability_probe.py` pins allow/deny and denial reporting.
- `tests/unit/test_board_workspace.py` covers shared command dispatch and source
  history behavior for the application boundary.
