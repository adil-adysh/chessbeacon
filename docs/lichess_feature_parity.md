# Lichess feature parity

This document records what ChessBeacon can do natively through the documented
Lichess API, what it does partially, what must stay in the Lichess website, and
what the API does not support at all. It is the reference for every Play Online
and Friends decision; update it whenever an endpoint, scope or workflow changes.

## Sources and verification

| Source | Use |
|---|---|
| [OpenAPI specification, v2.0.186](https://github.com/lichess-org/api/tree/master/doc/specs) | Endpoint, parameter, scope and response authority |
| [lila `conf/routes`](https://github.com/lichess-org/lila/blob/master/conf/routes) | Current website routes, used to resolve changed URLs |
| [lila controllers](https://github.com/lichess-org/lila/tree/master/app/controllers) | Server-side behavior that the specification does not spell out |
| [lichess.org/api](https://lichess.org/api) | Human-readable API landing page |
| [Blind mode tutorial](https://lichess.org/page/blind-mode-tutorial) | Behavioral reference for keyboard-first play |

The specification was inspected directly from `lichess-org/api` at commit time.
Every endpoint listed as native below appears in that specification. Two useful
routes exist only in lila's routing table and are deliberately **not** used:
`DELETE /api/board/seek` (mobile seek cancellation) and
`POST /challenge/rematch-of/{gameId}` (website rematch). Neither is documented
in the public API, so ChessBeacon must not depend on them.

### Resolved website routes

| Workflow | Current official URL |
|---|---|
| Home / quick pairing | `https://lichess.org/` |
| Lobby offers (website only) | `https://lichess.org/lobby` |
| Custom game setup | `https://lichess.org/` (Quick pairing → Custom) |
| Player search | `https://lichess.org/player` |
| Player profile | `https://lichess.org/@/{username}` |
| Following list | `https://lichess.org/@/{username}/following` |
| Create challenge | `https://lichess.org/challenge` |
| Open challenge link | `https://lichess.org/challenge/{id}` |
| Ongoing and finished games | `https://lichess.org/games` |
| Preferences (including blind mode) | `https://lichess.org/account/preferences` |
| Notifications | `https://lichess.org/notify` |
| Inbox (private messages) | `https://lichess.org/inbox` |

## Status legend

- **Native** — implemented through a documented endpoint, inside ChessBeacon.
- **Partial** — implemented, but the API exposes fewer capabilities than the
  website, or ChessBeacon deliberately supports a narrower subset.
- **Browser** — no documented API; ChessBeacon explains the limitation and opens
  the official page.
- **Unsupported** — neither native support nor a useful browser hand-off; the
  feature is not advertised.

## Terminology and social semantics

Lichess calls followed players *friends* on the website, but following is
one-directional. The API exposes the current account's following list only
(`GET /api/rel/following`); it does not expose who follows the current account,
so ChessBeacon cannot compute mutual friendships. Every collection is therefore
labelled **Following** unless a future endpoint provides reciprocal data.

Presence comes from `GET /api/users/status` with `withGameIds=true`. `online`
and `playing` are booleans; `playingId` is the public game when one exists. A
missing user in the response means *presence unavailable*, never *offline*.

## Account and OAuth permissions

| Scope | Needed for | Required for basic play |
|---|---|---|
| `board:play` | Board API games, seeks, moves, draw/resign/abort | Yes |
| `challenge:read` | Challenge list and challenge details | No |
| `challenge:write` | Create, accept, decline, cancel challenges, AI games | No |
| `follow:read` | Following list, presence batch, friend-flavoured search | No |
| `follow:write` | Follow and unfollow | No |
| `study:read` | Reserved for study access; not used by Play Online | No |

Tokens saved by earlier versions contain only the original scopes. They must
keep working for gameplay, and social operations must detect the missing scope
and offer one explicit re-authorization instead of silently failing. Declining
that consent must leave gameplay untouched.

## Current implementation baseline

Before this work the add-on already provided: authenticated standard play with
moves, draw offers, resignation and clocks; a custom public seek form with clock,
increment, rating range, color and rated status; the incoming/outgoing challenge
list with accept, decline and cancel; a direct challenge form limited to
real-time standard games; ongoing-game discovery and resumption; completed-game
recovery, PGN save and Review & Analyze; and Arena/broadcast spectating. It had
no presets, no lobby hand-off, no correspondence creation, no open or AI
challenge, no following, search, profiles or presence, no friends activity, no
takeback/claim operations, no notification preferences, and no social caching.

The current branch adds the Friends and Following activity with player search,
public profiles and profile actions, follow/unfollow, account-scoped following
caching, batched presence, and watching a followed player's public game through
the existing spectator workspace. The OAuth request now includes `follow:read`
and `follow:write`, while an older token without them still restores and plays.
Play Online now offers the Lichess quick-pairing presets, custom real-time and
correspondence seeks, a documented lobby fallback for bullet and blitz, open
challenge links, correspondence challenges, and Lichess computer games. Ongoing
games show move number, remaining time and correspondence deadlines; takeback
and claim actions follow the documented stream state; the finished-game actions
include opening the official page because the Board API has no rematch.
Notification permissions are centralized in Settings (challenge, game, move,
offer, disconnect and correspondence turn events; friend presence is opt-in and
suppressed during play). Player search can open an exact username directly
through the profile endpoint even when it is shorter than the autocomplete
minimum.

The matrix below reports the **target** status for this work; the workflow
sections separate current behavior from the target where the two differ.

## Feature matrix

| Feature | Target status | Implementation / limitation |
|---|---|---|
| Quick pairing | Partial | `POST /api/board/seek` with clock, increment, color, rating range. Lichess limits public Board seeks to rapid and classical clocks (40-move estimate of at least 8 minutes); bullet and blitz presets open the website lobby instead. |
| Custom matchmaking | Partial | Native clock, increment, rated/casual, color, rating range, standard variant. Correspondence seek uses `days` and returns a seek id. No variant choice beyond standard because gameplay decoding only accepts standard. |
| Rating range | Native | `ratingRange=min-max`; defaults to the player's rating for the selected perf ±100. |
| Rated and casual | Native | `rated` form field. |
| Color preference | Native | `color=white|black`; omitted for random. |
| Correspondence games | Partial | Creation through `days` on seek or challenge; ongoing correspondence appears in `/api/account/playing`. No documented cancellation for a correspondence seek, and no move deadlines in the playing payload beyond `secondsLeft`. |
| Public lobby browsing | Browser | No documented endpoint lists lobby offers; `/lobby/seeks` is not part of the public API. ChessBeacon offers **Open Lichess lobby**. |
| Accept arbitrary lobby offer | Browser | Same reason; no documented accept operation. |
| Challenge a player | Native | `POST /api/challenge/{username}`, real-time or correspondence, color, rated, variant, optional keep-alive stream. |
| Incoming challenges | Native | `GET /api/challenge` plus `in` array; accept, decline with reason, show details, view/follow challenger. |
| Outgoing challenges | Native | `out` array; cancel, show details, recreate explicitly after expiry or decline. |
| Accept challenge | Native | `POST /api/challenge/{id}/accept`, optional color. |
| Decline challenge | Native | `POST /api/challenge/{id}/decline` with a documented reason. |
| Cancel challenge | Native | `POST /api/challenge/{id}/cancel`. |
| Shareable challenge link | Native | `POST /api/challenge/open` returns `url`, `whiteUrl`, `blackUrl`; create, copy, open, and cancel while the creating token is authorized. |
| Lichess computer | Native | `POST /api/challenge/ai` with level 1–8, color, clock or `days`, variant, optional FEN. Starts a server-owned game; moves use the Board API. Distinct from local engine play. |
| Player search | Native | `GET /api/player/autocomplete` requires at least four characters. `object=true` returns titles and online flags in the same response, avoiding a profile lookup per result. |
| Player profiles | Native | `GET /api/user/{username}`; title, bio, federation, creation date, last activity, counts, per-perf ratings, provisional flags, online/playing state. |
| Follow and unfollow | Native | `POST /api/rel/follow/{username}`, `POST /api/rel/unfollow/{username}`. |
| Following list | Native | `GET /api/rel/following`, NDJSON. |
| Online presence | Native | `GET /api/users/status`, up to 100 ids per request. |
| Watch public games | Native | A `playingId` from presence opens the existing spectator workspace through `GET /api/stream/game/{id}`. |
| Challenge followed player | Native | Uses the same challenge operation with the known username. |
| Ongoing games | Native | `GET /api/account/playing` includes real-time and correspondence games, most urgent first, with FEN, color, turn, opponent, `secondsLeft`, speed and variant. |
| Resume games | Native | `GET /api/board/game/stream/{gameId}` and the existing online session. |
| Rematch | Browser | The documented API has no rematch operation. The website route is undocumented, so ChessBeacon opens the finished game page for a rematch. |
| Game history | Native | Existing completed-game repository and My Games activity. |
| Post-game analysis | Native | Existing Review & Analyze workspace over the authenticated PGN, subject to fair play. |

## Workflow detail

### Quick pairing and custom games

Official behavior: the lobby offers one-click presets (1+0, 2+1, 3+0, 3+2,
5+0, 5+3, 10+0, 10+5, 15+10, 20+10, 30+0, 30+20), plus a custom form for clock,
increment, rated/casual and color, and a correspondence option in the custom
form. Public seeks are visible to other players; accepting a seek pairs the game
and delivers it through the account event stream.

Target behavior (this work): a preset list, a custom configuration and one **Find
opponent** action. Presets whose clocks the Board API rejects are shown as
browser fallbacks rather than being offered as broken native actions. The last
valid choice is remembered.

API capability: `POST /api/board/seek` with `time`, `increment`, `rated`,
`color`, `ratingRange`, `variant`, or `days`. Real-time seeks stream empty lines
until paired and are cancelled by closing the connection. Correspondence seeks
return `{"id": ...}` immediately and stay on the server.

Limitations: no documented correspondence seek cancellation; no documented
lobby listing; Board API seeks are not a substitute for browsing other players'
offers.

Accessible design: one list of presets announced as "Blitz, three minutes plus
two seconds" and a summary before starting; status text plus speech for
searching, cancelled, matched and interrupted; focus stays on the cancel action
while searching and moves to the board only when an authoritative position
arrives.

### Challenges

Official behavior: incoming and outgoing challenges are listed with challenger,
rating, variant, clock, rated status and status. Accepting starts a game whose id
equals the challenge id. Real-time challenges expire after 20 seconds unless the
creator keeps a stream open; correspondence challenges persist. A challenge can
be declined with a reason and cancelled by its creator. Open challenges produce
a shareable URL that any two players may use.

Target behavior (this work): challenge list with filters, accept/decline/cancel,
details, direct challenge form, open challenge creation and AI challenge. A new
challenge updates the list without stealing focus and announces the challenger
and clock.

API capability: list (`challenge:read`), show, create, accept, decline, cancel,
AI, open (`challenge:write` for creation; open creation is unauthenticated but
authenticated creation allows cancellation).

Limitations: no documented rematch; no direct "challenge from game" API; open
challenge links rely on the recipient using a browser.

Accessible design: one list item per challenge announced as
"`DynamiteOP`, rated 1280. Rated classical. Twenty minutes plus fifteen seconds.
You play White."; actions shown only when the direction and status permit them;
decline reasons in a labelled choice.

### Friends, following and player discovery

Official behavior: `/player` searches usernames; profiles show ratings and
activity; following is one-directional; presence is refreshed cheaply; the
website displays followed players with online and playing badges.

Target behavior (this work): Friends activity organised as Online, Playing now,
Following and Find a player. Cached following data is shown immediately and
refreshed in the background. Actions adapt to presence and game visibility.

API capability: autocomplete (`object=true`), user lookup, following NDJSON,
follow/unfollow mutations, batched presence.

Limitations: no mutual-friend data; presence is a point-in-time snapshot; the
`following` stream has no documented page size, so it is consumed to completion
and stored account-scoped.

Accessible design: list items such as "`PlayerOne`. Online. Rapid 1450.
Following."; presence refresh never moves focus or re-announces the whole list;
search debounces, ignores stale responses and preserves typed text.

### Watching a friend

Official behavior: clicking a playing friend opens their game as a spectator.

Target behavior (this work): **Watch game** resolves `playingId`, opens the existing
spectator workspace and returns to the same player when the spectator closes.

API capability: `GET /api/stream/game/{id}` (public spectator stream). If the
game has ended, the stream closes immediately.

Limitations: only public games; no spectator chat; no guarantee the game still
exists by the time the stream opens.

Accessible design: the existing spectator board, clocks and engine rules apply
unchanged; if the game ended, speak it and refresh presence rather than showing
an empty board.

### Ongoing games and correspondence

Official behavior: `/games` lists ongoing games with opponent, color, clock and
turn, most urgent first; correspondence games show deadlines.

Target behavior (this work): ongoing list with resume, refresh, opponent, color, turn,
move number, remaining time when reliable, and a **My turn** indicator.
Correspondence games are labelled as correspondence and use server deadlines
rather than a ticking local clock.

API capability: `GET /api/account/playing`.

Limitations: `secondsLeft` is a snapshot, not a live clock; move deadlines for
correspondence are not part of the response.

### Gameplay actions

Official behavior: move, offer/accept/decline draw, request/accept/decline
takeback, resign, abort, claim victory or draw when the opponent has left, and
optional chat.

Target behavior (this work): moves, draw actions, resign and abort are native. Takeback,
claim victory/draw and chat are implemented only when the corresponding Board API
operation is enabled for the current state; the server remains authoritative.

API capability: `/api/board/game/{id}/move/{uci}`, `draw/yes|no`,
`takeback/yes|no`, `resign`, `abort`, `claim-victory`, `claim-draw`, `berserk`,
`chat`.

Limitations: rematch and post-game chat are not in the Board API.

### Post-game

Official behavior: result, rating change, rematch offer, analysis and history.

Target behavior (this work): result and termination from the final event, rating change
when the event or account synchronization provides it, Review & Analyze, save
PGN, return to Play Online, follow opponent and open the official page. Rematch
opens the website.

API capability: final `gameState`, event stream, PGN export, account playing
list.

Limitations: the Board API does not return rating changes for the finished game;
only account-level synchronization can provide them, and only when available.

## Browser-only and unsupported workflows

| Workflow | Reason | ChessBeacon response |
|---|---|---|
| Browse lobby offers | No documented listing endpoint | **Open Lichess lobby** with a one-line explanation |
| Accept arbitrary lobby offer | No documented accept endpoint | Same; user starts the game in the browser, account synchronization picks it up |
| Rematch | No documented operation | **Open finished game on Lichess** |
| Private messages / inbox | No documented messaging API | Not advertised |
| Notifications inbox | No documented notification API | Native events cover challenges and games; the inbox is not reproduced |
| Team, forum, study browsing | Out of scope for Play Online | Existing broadcast and study work unchanged |
| Non-standard variants in live play | The Board API decoder supports standard only | Variant choice limited to standard; documented |
| Mutual friends | Following is one-directional | Collection labelled Following |

## Required OAuth permissions by workflow

| Workflow | Scopes |
|---|---|
| Sign in and play online | `board:play` |
| Challenge list / details | `board:play` `challenge:read` |
| Create, accept, decline, cancel challenge; AI game | `board:play` `challenge:write` |
| Open challenge link creation | `challenge:write` (authentication optional, needed for cancellation) |
| Following list, friend-flavoured search | `follow:read` |
| Follow / unfollow | `follow:write` |
| Presence batch | `follow:read` (public read, but requested with the social set) |
| Player search and profiles | none beyond the account token |

## Accessibility contract for every workflow

- All destinations are reachable with Tab and arrow keys; Enter activates the
  primary action and Escape returns one level.
- Lists preserve selection and focus across background refreshes; new challenges
  never steal focus.
- Announcements are short and semantic: no raw JSON, status enums or exception
  text.
- Board focus moves only after an authoritative position exists.
- Presence and sync announcements are suppressed during active play except for
  game-critical events.
- Browser fallbacks are explicit, open the exact official page, and never
  pretend to be a native list.

## Known gaps to close

The implementation status above is the target for the current work. Items not
yet native at the time of writing are tracked in the repository roadmap and in
`docs/online_play.md`, `docs/friends_and_following.md` and `docs/challenges.md`.
