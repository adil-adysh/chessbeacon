# Play Offline New Game Dialog Design

## Intent

Selecting **Play Offline** from the main menu should open the existing new-game settings dialog immediately, so the user can choose freeform analysis, local players, or an engine opponent before seeing the board.

## Approaches

- Reuse the existing dialog after selecting the Offline workspace page (recommended). This preserves the current dialog, validation, session ownership, and keyboard behavior; the menu activation simply invokes it without an extra click.
- Move game setup into the main menu flow. This would require broader dialog ownership and navigation changes without adding user-visible value.

## Behavior and constraints

- On confirmation, create and install the selected game, then show the Offline board.
- On cancel, leave the Offline workspace open and preserve its prior source/session and board state.
- Do not change Continue Game, PGN review, online play, or the separate freeform analysis workflow.
- Keep the flow keyboard accessible and avoid focusing the board before setup completes.

## Acceptance

- Activating Play Offline opens the existing New Game dialog without a second activation.
- Confirming each supported game type opens the expected board and mode.
- Canceling does not replace the prior source or session.
- A UI navigation test covers this routing; NVDA runtime focus and speech remain manual checks.
