# NVDA Presentation Adapter Extraction

## Intent

Reduce the global-plugin module's responsibility for native dialogs while preserving ChessBeacon's established NVDA, wx, keyboard and speech behavior. Keep user interface code in the presentation layer and retain one explicit plugin composition root.

## Goals

- Move the main chess workspace dialog and spectator/broadcast dialogs into focused `ui` modules.
- Extract shared NVDA accessibility naming, key-event conversion and speech delivery helpers.
- Keep the global plugin responsible for retained-window lifecycle, navigation and shared-service composition.
- Preserve existing dialog class import names from `nvda_integration.py` during the move.
- Keep application and domain modules independent of wx and NVDA.

## Non-goals

- Change board layout, menu flow, keyboard gestures, spoken text, focus behavior, game rules, session ownership or policy decisions.
- Extract every control or online form into a new object hierarchy in this phase.
- Claim runtime accessibility verification from headless tests.

## Approaches

1. **Move only the small helpers.** This has the lowest risk but leaves the several-thousand-line dialogs in the global-plugin module, so it does little to clarify presentation ownership.
2. **Move workspace and spectator dialogs into separate presentation modules, with shared adapters and plugin re-exports.** This removes native dialog implementations from the plugin entry point while keeping service and session composition explicit. A narrow `WorkspaceHost` protocol avoids importing the global integration module from spectator presentation. This is the selected approach because the dialogs already form cohesive ownership units and share services through constructors.
3. **Rebuild the dialogs as many small panels and controllers at once.** This could create smaller files but would change widget lifecycles and callback ownership across a large, manually verified accessibility surface. The cost is not justified before the current dialog boundaries are extracted.

## Constraints and compatibility

- Preserve `ChessDialog`, `WatchLiveDialog`, `OfficialBroadcastsDialog` and `WatchGameDialog` import names from the global-plugin module.
- Keep all new wx/NVDA dependencies under `accessible_lichess.ui` or the plugin composition root.
- Do not change the add-on ID, runtime dependencies or persisted configuration keys.
- Preserve the shared `AnalysisJobManager` and `EngineService` ownership when spectator dialogs move.
- Existing tests and archive packaging must continue to work; focus, speech, key routing and braille still need manual NVDA acceptance.

## Implementation choice

Create `workspace_dialog.py`, `spectator_dialogs.py`, `accessibility.py`, `keyboard_adapter.py`, `nvda_speech.py` and `settings_adapter.py`. The spectator module may import the workspace dialog for its existing key helper and host contract, but the workspace module must not import spectator dialogs. The plugin module re-exports the dialog classes for compatibility and owns only plugin/window lifecycle.

## Verification

Run a focused keyboard-adapter unit test with a fake wx-like event, full pytest, Ruff, in-memory compilation, SCons and archive validation. No NVDA runtime is available in this workflow; report the manual checklist as unverified.
