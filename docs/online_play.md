# Play Online

Play Online is the central Lichess activity. It shows the current account, your
ongoing games, pending challenges, and the controls to start a new game through
the documented Board API.

## Opening the activity

Cached account information, ongoing games, challenges and followed-player data
are shown before any network request finishes. Sign-in restoration and list
refreshes continue in the background; the activity never waits for all of them
before becoming usable. A game already being played is reopened from the
workspace rather than duplicated.

## Finding a game

### Quick pairing

**Quick pairing** lists the Lichess lobby presets in order:

| Preset | Board API |
|---|---|
| Bullet 1+0, 2+1 | Lichess lobby only |
| Blitz 3+0, 3+2, 5+0, 5+3 | Lichess lobby only |
| Rapid 10+0, 10+5, 15+10 | Native seek |
| Classical 30+0, 30+20 | Native seek |

Choosing a preset fills the clock and announces it, for example
"Rapid. Ten minutes plus five seconds." A bullet or blitz preset explains that
the Board API only matches rapid and classical clocks and points to **Open
Lichess lobby**; it is never started as a native seek that Lichess would reject.

**Open Lichess lobby** opens `https://lichess.org/lobby` in the browser for
bullet, blitz and arbitrary lobby offers, which have no documented API. A game
started there is picked up by the existing account event synchronization when
Lichess reports it.

### Custom game

**Find Public Game…** opens the custom configuration:

- Initial clock (1–180 minutes) and increment (0–180 seconds), or
- **Game type: Correspondence** with 1, 2, 3, 5, 7, 10 or 14 days per move.
- Rated or casual.
- Random, white or black.
- Optional opponent rating range; the default follows the account rating for the
  selected perf until the user edits it.

The configuration is validated before any request. A real-time clock below the
rapid threshold is refused with a reason instead of sending an unsupported
seek. The same wording is used for the confirmation and for the search status.

### Seek lifecycle

A real-time seek opens `POST /api/board/seek` only after the account event
stream is connected. The stream stays open while searching so closing it
cancels the seek. A game start is accepted only from the authoritative account
event, plus the existing reconciliation that checks whether a game started while
the search was being cancelled. Cancellation never silently abandons a game the
server already paired.

A correspondence seek returns a seek id immediately. It cannot be cancelled
through a documented API, so ChessBeacon says so and leaves management to the
Lichess website. The seek stays active until an opponent accepts it.

## Challenges

The challenge section lists incoming and outgoing challenges with filters. A
challenge row includes the opponent, rating, variant, clock, rated status and
requested color. Accept, decline, cancel and details are enabled only when the
direction and status allow them. A new challenge updates the list, keeps the
current selection and focus, and announces the challenger without opening the
challenge or interrupting a game.

**Create Challenge…** opens a compact editor. When opened from Friends,
**Challenge…** prefills the username and opens the same editor, so a known
player never has to be typed again.

## Ongoing games

The ongoing list keeps the selected game across refreshes. Opening a game uses
the existing `OnlineGameSession` and board workspace; the server remains
authoritative for moves, clocks and results. Real-time and correspondence games
share the list, but correspondence games are not modelled with a ticking
real-time clock.

## Keyboard

| Key | Behaviour |
|---|---|
| Tab / Shift+Tab | Move between controls |
| Up/Down | Change a choice or list selection |
| Enter | Activate the focused action or open a selected game |
| Escape | Return one level, including leaving the challenge editor |
| F1 | Contextual help for the activity |
| F5 | Refresh games and challenges |

Board shortcuts remain scoped to the board and are unchanged.

## Speech

- "Rapid. Ten minutes plus five seconds."
- "Standard chess. Rated. Ten minutes plus five seconds. Random color."
- "Searching for a public standard game. Use Cancel search to stop."
- "Correspondence seek created. It stays active on Lichess until an opponent accepts."
- "You received a Lichess challenge." followed by the refreshed list.

Technical error text is not read aloud; the activity reports what failed in
user terms and keeps the previous state usable.

## Limitations

- Lobby offers cannot be browsed or accepted natively.
- A correspondence seek cannot be cancelled from ChessBeacon.
- Rematch is not in the Board API. **Challenge opponent again** opens a
  prefilled direct-challenge form; no rematch request is sent automatically.
- Only standard chess is supported for live games.

### Ongoing-game filters

The **Ongoing games** list has a filter for **All**, **My turn**, **Correspondence**, and
**Correspondence, my turn**. Filtering is local, preserves the selected game when it
is still visible, and announces the resulting count. A filter that matches no
games stays visible and announces the authoritative total, so the list cannot
look mysteriously empty. The status line also reports the filtered count, for
example "1 of 3 ongoing games (My turn)". The filter itself is restored with the
lobby after a game, and game lookup for opening by ID uses the full ongoing
collection rather than the filtered list. Correspondence rows show days per move
instead of a ticking clock.

### Finished-game actions

The completed state offers only the actions that make sense for that game:

- **Review & Analyze** needs confirmed moves.
- **Save PGN** needs exportable game data.
- **Open on Lichess** needs a valid game identity.
- **Follow opponent** needs a human opponent who is not already followed.
- **Find another opponent with these settings** appears only when this game was
  created by the stored public seek; it reuses that game's validated settings,
  not a cancelled earlier search.
- **Challenge opponent again** returns to Play Online with the opponent's
  username prefilled in the direct-challenge editor.
- **Return to Play Online** is always available.

Claim victory/draw buttons appear only after the documented opponent-gone
countdown; the activity announces the disconnect and when claiming becomes
available, and removes the actions immediately if the opponent reconnects.
Takeback actions require an active playable session and no pending operation.
