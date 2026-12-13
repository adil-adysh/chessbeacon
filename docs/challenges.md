# Challenges

ChessBeacon uses the documented Lichess challenge API for direct challenges,
incoming and outgoing challenge management, shareable open challenge links, and
games against the Lichess computer.

## Lists

The Play Online challenge section shows incoming and outgoing challenges in one
list with filters for opponent, rating range, format and rated status. Each row
carries the opponent, rating, variant, time control, rated status and status.

The filters are never hidden by their own result count. Filtering down to no
matches keeps every filter control available, leaves the list empty, and the
status line reports how many challenges exist and that clearing the filters
shows all of them. A blind player therefore always has a keyboard path back to
the full list.

- **Accept** is available for an incoming challenge that is still `created`.
- **Decline** is available for an incoming challenge; a documented reason can
  be chosen.
- **Cancel challenge** is available for an outgoing challenge you created.
- Details, the opponent profile and follow/unfollow use the same player
  information as Friends.

A new challenge updates the list without opening the challenge, changing the
selection or stealing focus, then announces a concise notification. A challenge
received during a game never interrupts the board.

## Creating a challenge

**Create Challenge…** opens a compact editor:

- Username (prefilled when the challenge starts from Friends or a profile).
- Game type: real-time or correspondence.
- Real-time clock and increment, or 1, 2, 3, 5, 7, 10 or 14 days per move.
- Rated or casual.
- Random, white or black.
- Computer level 1–8 for the Lichess computer action.

A real-time challenge is created with `keepAliveStream`, so it stays valid
until the opponent responds or the client closes the stream; the editor
therefore keeps the stream open while waiting. A correspondence challenge is a
single request that persists on Lichess.

**Send challenge** reports "Challenge sent to PlayerName; waiting for a
response." and refreshes the outgoing list. A declined or expired challenge is
never resent automatically.

## Shareable open challenge links

**Create challenge link** creates an open challenge with the editor's time
control and rated choice. ChessBeacon copies the official URL to the clipboard,
shows it in the challenge status line, and announces it. Open challenges can be
cancelled on Lichess while the creating session is authorized. The link is not
sent through any external service.

## Lichess computer

**Play Lichess computer** starts a server-owned game with the selected level
(1–8), color, clock or correspondence days. This is different from playing a
local engine: it needs an online connection and the game follows the Lichess
server lifecycle. Moves are submitted through the normal Board API, but the
opponent is the Lichess AI rather than a human account. Fair-play rules for the
user's own human games are unchanged; the local engine is not used to assist a
human Lichess game.

## Incoming event behaviour

When a challenge arrives, the list updates in place, the current selection and
keyboard focus stay where they are, and a short notification is spoken when
allowed. The challenge is not opened automatically. Accepting starts the game
whose id is the challenge id and hands it to the normal online game activation
path; no second game session is created.

## Failure handling

- A challenge that disappeared before acceptance reports that it is no longer
  available and refreshes the list.
- Cancelling while the opponent accepts reconciles through the account event
  stream instead of claiming the game was cancelled.
- Missing `challenge:read` limits listing; missing `challenge:write` disables
  creation and acceptance. The account section offers re-authorization without
  signing out.
- Unsupported variants and invalid clocks are refused with a user-safe reason
  before any request.

## Speech examples

- "Challenge sent to PlayerName; waiting for a response."
- "Challenge link created and copied. https://lichess.org/…"
- "You received a Lichess challenge." followed by the refreshed list.
- "Could not create challenge. The Lichess account connection changed."

## Limitations

- Lichess has no documented rematch operation. After a completed game,
  **Challenge opponent again** returns to Play Online with the opponent's
  username prefilled in the direct-challenge editor; **Open on Lichess** opens
  the official game page.
- Open challenge management and cancellation follow the website's rules.
- Only standard chess is supported for live play.
- Private messages and the notification inbox are not available through the
  documented API.

See [online_play.md](online_play.md) and
[lichess_feature_parity.md](lichess_feature_parity.md).
