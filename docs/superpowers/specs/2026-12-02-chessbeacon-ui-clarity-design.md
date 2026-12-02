# ChessBeacon UI Clarity Design

## Intent

Make ChessBeacon's primary actions predictable for keyboard and screen-reader users. A user should be able to tell whether an action resumes, starts, plays, watches, or reviews a game, and should be able to revisit account and request state without guessing which status label owns it.

## Goals

- Use action-first menu labels that describe what opens.
- Keep Continue Game choices explicit when Lichess games have not yet been checked.
- Make the menu's Back/Escape instruction match whether it returns to an activity or closes the menu.
- Organize the Online page by user task: account, games, challenges, completed-game history.
- Keep the account status separate from the current-game status and preserve useful refresh errors in the UI.
- Make Watch Live and Official Broadcasts selection, status, and focus behavior consistent and reviewable.
- Do not require Lichess account activity checks for local offline/PGN engine use or public spectator engine analysis; keep engine assistance disabled when the current source is the user's own active or correspondence game.

## Non-goals

- Replace the keyboard-first wx interface with a mouse-first or web-style design.
- Change chess, OAuth, Lichess API, engine, or fair-play rules.
- Merge the Arena and Official Broadcasts services or redesign the board workspace.
- Remove sign-in controls required for protected broadcast features.

## Approaches

1. **Create a new navigation hub and guided wizards.** This could make the app's categories more prominent, but adds steps to common tasks and requires a larger navigation rewrite.
2. **Clarify the existing entry points and organize each page around its task.** This preserves the existing menu, retained workspace, and transient browsers while making outcomes and state boundaries explicit. **Chosen.**
3. **Patch only the two browser defects.** This is low risk but leaves the misleading Continue/Offline labels and overloaded Online page unchanged.

The chosen approach makes focused changes at existing UI boundaries. It favors accessible names that match visible labels, a stable account status, explicit empty/loading/error copy, and focus restoration to a valid initiating control.

## Constraints

- Preserve keyboard-only operation and native control behavior outside board focus.
- Keep account policy and game state owned by the existing workspace/services.
- Keep network work on background workers; UI updates and speech stay on the UI thread.
- Preserve current public browsing and authentication requirements.

## Files and implementation outline

- `accessible_lichess/ui/navigation.py`: action-first menu copy and an explicit choice for checking Lichess games.
- `accessible_lichess/ui/main_menu.py`, `nvda_integration.py`: context-aware Close/Return action and explicit Continue routing.
- `accessible_lichess/ui/workspace_dialog.py`: task-specific Online groups, stable account status, current-game status, game-first ordering, consistent refresh naming, and persistent refresh failure detail.
- `accessible_lichess/ui/spectator_dialogs.py`: Watch Live selection enablement, accurate Official Broadcasts filter state, concise announcements for meaningful request outcomes, and guarded focus restoration.
- `accessible_lichess/policies/service.py`: scope account activity checks away from local analysis and public spectator engine use while preserving own active-game/correspondence restrictions.
- UX/navigation/accessibility docs: record the updated task model and remaining manual NVDA checks.

## Acceptance

- Visible action labels describe their consequence; accessible names do not contradict them.
- No unverified online-game state silently opens the saved-PGN picker as the only choice.
- The account username remains available after a game starts or ends.
- Offline/PGN and watched public-game engine use do not depend on account sign-in or activity freshness; own active and correspondence game contexts remain blocked.
- Returning to the Online page makes the user's current game easy to find before challenge creation.
- Selecting a Watch Live game enables the watch action; clearing selection disables it.
- Official Broadcasts always reports the visible filtered count and whether results are from the public index or remote search.
- Closing the nested game viewer restores focus to the initiating control only if it remains valid, otherwise to a sensible list control.
- Actual speech and focus behavior remains a manual NVDA acceptance item.
