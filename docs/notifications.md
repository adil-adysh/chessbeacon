# Notifications

ChessBeacon centralizes online notification permissions in
`application/notifications.py`. The Settings activity exposes the switches in
the **Lichess notifications** section; values are stored in the NVDA
configuration section `chessbeaconNotifications`, so they survive restarts.

## Defaults

| Event | Default |
|---|---|
| Incoming challenge | On |
| Challenge accepted / declined | On |
| Game start | On |
| Opponent move | On |
| Draw offer | On |
| Takeback offer | On |
| Opponent disconnect | On |
| Correspondence turn | On |
| Followed player comes online | **Off** |
| Followed player starts a game | **Off** |

Game-critical events always have the highest speech priority. Challenge and
offer announcements are normal/high priority; friend presence is low priority.

## Suppression rules

- Friend presence is never announced during the user's own active game.
- Friend presence is never announced during the initial following-list
  synchronization, so opening Friends does not read a burst of "now online".
- Routine successful synchronization stays silent; the list and status line
  update without speech.
- Turning a preference off suppresses only that event class; it does not cancel
  unrelated NVDA speech and does not change board feedback, clocks or results.

## What is announced

Only confirmed transitions are announced after the baseline is established:
a challenge event from the account stream, a draw or takeback offer newly
present in the authoritative game state, a game start, and a challenge
acceptance or decline. Presence text at first load is rendered in the list and
read when the user navigates it; it is not spoken as a notification.

## Priority mapping

| Class | Events |
|---|---|
| Critical | Game start, game result, time-critical state |
| High | Opponent move, draw/takeback offer, disconnect, correspondence turn, accepted challenge |
| Normal | Incoming challenge, declined challenge, rematch request |
| Low | Friend online, friend starts playing |
| Silent | Routine refresh success |

The UI maps these classes to the existing `AnnouncementPriority` values used by
the speech coordinator; no module calls NVDA speech directly.

## Limitations

- The Lichess website notification inbox has no documented API; ChessBeacon
  reports account events, not the full website inbox.
- Friend presence depends on the batched status API and is only as fresh as the
  last confirmed refresh.
- Correspondence turn notifications depend on account event or refresh
  reconciliation; they are not a continuous poller.

## Correspondence turns

When the ongoing-game refresh shows a correspondence game that has newly become
the user's turn, ChessBeacon announces "Your turn in the correspondence game
against NAME." once. The first refresh establishes a baseline, the currently
open game is skipped, and the event obeys the Correspondence turn switch and the
normal suppression rules. It depends on the periodic ongoing-game refresh, not
a separate poller.

A game that appears for the first time already on the user's turn is a
discovery, not a turn change: it is added to the baseline without speech, just
like the first refresh. Only a game already confirmed as the opponent's turn in
the previous snapshot can produce the announcement. Clearing the ongoing list
when the account changes establishes a fresh baseline for the new account, so
that account's existing turns are not announced as newly due.
