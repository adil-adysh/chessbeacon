# Friends and following

ChessBeacon shows the players the signed-in account follows on Lichess, their
confirmed presence, and a way to search for other players. The activity opens
from **Friends and following** in the main menu.

## What the activity shows

- **Followed players** in server order, with title, online/offline state and
  "Playing a game" when Lichess reports a current public game.
- **Presence unavailable** for a followed player missing from the status
  response. The activity never turns missing data into "offline".
- **Following counts** such as "10 followed players. 4 online. 1 playing".
- **Saved information** when the list came from the account-scoped cache and
  has not been refreshed yet.

Lichess following is one-directional and its public API does not expose the
reverse list, so ChessBeacon labels the collection **Following**. It does not
claim that a followed player is a mutual friend.

## Keyboard and focus

| Control | Behaviour |
|---|---|
| Show | All followed players, Online only, or Playing now |
| Filter by name | Local substring filter, applied without network work |
| Followed players list | Up/Down move the selection and announce the row |
| Refresh list | Reload the following list and presence; F5 works anywhere in the dialog |
| Refresh presence | Confirm online/playing flags again |
| View profile | Open the selected player's public profile in the dialog |
| Unfollow | Remove the relationship on Lichess after the server confirms |
| Challenge… | Close the dialog and open Play Online with the direct challenge editor prefilled |
| Watch game | Open the selected player's live public game in the existing spectator workspace |
| Open on Lichess | Open the player's profile in the browser |
| Find a player | Search Lichess usernames; at least four characters |
| Search username | Type at least four characters, then Search or Enter |
| Main menu | Return to the ChessBeacon main menu |

Selection and typed filter text survive background refreshes. A presence
refresh never moves focus or re-announces the whole list. When a watched game
closes, the Friends activity reopens with the previous selection.

## Player search and profiles

Search uses `/api/player/autocomplete?object=true`, which returns the username,
title and online flag in the same response, so a result row needs no profile
request. The typed term is debounced; an earlier response arriving after a newer
search is discarded and cannot replace the visible results.

Profiles use `/api/user/{username}` and show title, presence, per-perf ratings
(including provisional markers), federation, account creation, last seen,
games played and biography. A profile summary is announced first; the details
are available in a read-only text control rather than being spoken at once.

## Permissions

| Operation | Scope |
|---|---|
| Following list, presence, friend-flavoured search | `follow:read` |
| Follow / unfollow | `follow:write` |

New authorizations request both scopes. A token saved by an earlier version
keeps working for gameplay and challenges; the activity explains the missing
permission and shows **Authorize Lichess access**, which requests consent again
without signing out or restarting. Declining leaves every existing capability
intact.

## Caching and account scope

The following list is stored per account (`social/<account>:following`) with a
24-hour freshness window and 30-day retention. It is shown immediately on the
next open while a refresh runs in the background. Presence is short-lived and
never persisted. Search results live only in memory, and a response is accepted
only when its account, session generation and request generation still match.

## Watching a followed player

**Watch game** uses the `playingId` from the presence response, opens the
existing `WatchGameDialog` stream and returns to Friends afterwards. If the game
ends before it can be opened, the stream closes and ChessBeacon explains that
the game is no longer available instead of showing a loading board forever.

## Limitations

- No mutual-friend or reverse-follow data.
- Presence is a point-in-time snapshot; the activity does not poll continuously.
- Private or unlisted games cannot be watched.
- Friends presence notifications are not enabled by default.
- Lichess has no documented API for private messages or the notification inbox.

See [lichess_feature_parity.md](lichess_feature_parity.md) for the full matrix.

## Profile actions

A loaded profile shows its own action row: **Challenge…** closes Friends and
opens Play Online with the direct challenge editor prefilled, **Follow** or
**Unfollow** changes the relationship through the social repository, and
**Close profile** returns to the list with the same selection. These actions
stay disabled while a relationship change is pending, so a double press cannot
send two mutations.

**Open exact username** resolves the typed value through `/api/user/{username}`
even when it is shorter than the four-character autocomplete minimum. A profile
also offers **View games on Lichess**, which opens the player's public games page
in the browser because no documented endpoint lists a player's games for native
browsing; completed games remain available in My Games.
