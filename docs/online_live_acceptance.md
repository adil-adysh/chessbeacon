# Live online acceptance — remaining audit checks

These checks cover the only acceptance criteria that cannot be exercised while signed out. Use a Lichess account with **no active competitive game** and a second account or a cooperative opponent. Do not use engine assistance in a human game; the fair-play guard must remain authoritative.

Record the build commit, NVDA version, account state, and observed speech/UIA names for each step.

## Prerequisites

- Install the add-on built from the current `main`.
- Restart NVDA with debug logging enabled.
- Sign in from **Play online** and confirm `Connect account` changes to the signed-in state.
- Confirm the account has no game in progress before starting analysis-related checks.

## A. Incoming challenge

1. From the second account, send an unrated challenge to the test account.
2. Select the incoming challenge in **Pending challenges**.
3. Confirm **Accept challenge** and **Decline challenge** become enabled and **Cancel challenge** remains disabled.
4. Activate **Decline challenge**.
5. Confirm the challenge disappears, controls return to disabled, and no stale success message appears.

## B. Outgoing challenge

1. Enter the second account's username and activate **Send challenge**.
2. Select the outgoing challenge.
3. Confirm **Cancel challenge** becomes enabled and **Accept challenge**/**Decline challenge** remain disabled.
4. Activate **Cancel challenge** and confirm the entry disappears.

## C. Active game actions

1. Start an unrated standard game with the second account.
2. Confirm **Offer draw** and **Resign** are visible and enabled.
3. Confirm **Accept draw** and **Decline draw** are absent until the opponent offers a draw.
4. Have the opponent offer a draw; confirm **Accept draw** and **Decline draw** appear and **Offer draw** disappears.
5. Activate **Decline draw**; confirm the offer controls disappear and the game continues.
6. Make one legal move from the board and confirm the move is submitted once with no duplicate announcement.
7. Activate **Resign** and confirm the game ends, game actions disappear, and the final status is announced once.

## D. Finished and stale states

1. After the game ends, reopen **Play online**.
2. Confirm no Resign or draw controls are present.
3. While the dialog is open, have the second account send a challenge; confirm the challenge list updates and accepts only a selected incoming challenge.
4. Close and reopen the workspace; confirm no stale control from the finished game remains.

## E. Fair-play guard

1. With an active game on the account, attempt engine analysis on an offline position, a PGN, and a watched public game.
2. Confirm engine actions are unavailable and explained, not merely hidden.
3. Finish the game and confirm engine analysis becomes available again.

## Evidence to capture

| Check | Expected | Observed | Pass |
| ----- | -------- | -------- | ---- |
| Incoming challenge selection | Accept/Decline enabled; Cancel disabled | | |
| Outgoing challenge selection | Cancel enabled; Accept/Decline disabled | | |
| Draw offer direction | Offer OR Accept/Decline, never both | | |
| Resign | Enabled only during active game | | |
| Finished game | No game actions | | |
| Move submission | One accepted move, one announcement | | |
| Fair-play denial | Engine unavailable during active game | | |

Do not mark the audit complete until these rows have observed evidence.
