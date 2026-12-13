# Online and social validation

This record covers the Play Online, challenges, Friends and notifications work,
now merged to `main` from `feature/online-social-experience`. Automated results
are reproducible; live results were observed through NVDA 2026.3.1 on Windows
with the installed add-on.

## Automated

| Check | Result |
|---|---|
| `python -m pytest -q` | 2580 passed, 7 skipped |
| `python -m ruff check ...` | passed for every changed module and test |
| `python scripts/check_architecture.py --base-ref 57f0d2f` | boundaries passed |
| `scons -c` + `scons` | built `accessibleLichess-0.1.0.nvda-addon` |
| `python scripts/validate_addon_package.py` | validated |

New deterministic coverage includes: social repository fencing and caching,
account switching, missing-scope behavior, presence batching and merge,
superseded search terms, player search/profile parsing, matchmaking presets and
validation, correspondence/open/AI challenge request forms, ongoing-game
deadline parsing, takeback and claim actions, notification preferences and
suppression, and the Friends projection and wording.

## Live NVDA evidence

- Authorizing the additional permissions from the Friends action produced a
  token with `follow:read` and `follow:write`; the following list loaded
  "10 followed players. 4 online. 1 playing".
- Presence rows rendered as "Boris-Trapsky. BOT. Playing a game" and
  "maia3-79m_800. BOT. Offline"; the background presence refresh changed a row
  from "Presence unavailable" to "Offline" without moving focus.
- **Watch game** opened the existing spectator workspace for a live bot game:
  "White BOT Boris-Trapsky, rating 2099 versus Black BOT zion-bot, rating 2681",
  "Spectator connection: connected and synchronized", validated history to move
  8. Escape returned to Friends with the previous selection.
- **Quick pairing** selected "Rapid. Ten minutes plus five seconds." and filled
  the clock (10 + 5) and the rating range (1050–1250). A Blitz 5+3 preset
  announced the lobby fallback and exposed **Open Lichess lobby**.
- **Game type: Correspondence** replaced the clock with **Days per move 3** and
  switched the default rating range to the correspondence perf.
- The challenge editor showed correspondence mode, days, computer level,
  **Create challenge link** and **Play Lichess computer**.
- A searched profile rendered "Magnus1. Presence unavailable. Classical 1500"
  with ratings, account creation and last-seen fields in a readable document.
  The profile action row (**Challenge…**, **Follow/Unfollow**, **Close profile**)
  was laid out correctly after the panel-layout fixes.
- Settings exposes the **Lichess notifications** section with incoming
  challenge and friend-presence checkboxes; friend presence is off by default.
- A post-merge NVDA pass confirmed the main menu announces **ChessBeacon
  activities** as the list name, Friends announces **Followed Lichess players**
  and **Filter by name**, My Games announces **Filter by your color**, **Filter
  by game result**, **Filter by rated or casual**, **Sort downloaded games** and
  **Completed Lichess games**, and the player search box announces **Search
  username, at least four characters**.
- Closing My Games or Friends with Escape returned focus to the matching main
  menu item after the deferred focus change.

## Bugs found live and fixed

- Opening Play Online raised `AttributeError: '_on_ongoing_filter_changed'`
  and left the activity unusable: the filter bound a handler that was never
  defined. The handler now re-renders from the full ongoing list and announces
  the visible count.
- Best-move or evaluation searches in an unloaded spectator game raised
  `RuntimeError: No spectator position is available`, logged a traceback and
  told the user to check the engine path. Both paths now answer that no
  confirmed position is ready yet and do not start the engine.
- Friends announced its name filter as "Name filter:" and had no label for the
  player search box; My Games filter choices had no accessible names at all.
  Labels lost their stray punctuation, the search box gained a visible label,
  ambiguous refresh and challenge buttons were renamed, and the list controls
  now carry authored accessible names.
- Focus restoration after modal Friends/My Games/account/engine/broadcast
  dialogs could race the closing window and land outside ChessBeacon; it is now
  deferred with `wx.CallAfter`.
- A queued `CallAfter` render touched a destroyed Friends `ListBox` after the
  dialog closed; the dialog now disposes resources before the host destroys it
  and guards the render.
- Dynamically shown authorize, search-result and profile-action controls were
  stacked at the panel origin because layout ran on the dialog instead of the
  panel; the panel is now laid out when sections appear.
- The lobby-fallback focus move raced the choice event and stole focus from the
  preset selector. The delayed focus change was removed; choosing a
  browser-only preset now only fills the clock and announces the lobby
  fallback.

## Post-audit behaviour fixes

A follow-up audit found lifecycle and eligibility defects that unit tests of
single methods had not covered. Each was fixed at the shared projection or
transition boundary and covered by a regression test.

| Defect | Fix and evidence |
|---|---|
| Play again reused an unrelated cancelled seek | The seek configuration is now owned by the confirmed game (`_game_seek_config` / `_game_seek_game_id`), cleared on account change and lobby return. `_play_again_same_settings` refuses without that association. |
| Ongoing filter disappeared after playing | The renderer explicitly shows `ongoing_filter` whenever the lobby has games; a transition test hides and restores it. The lobby status also reports the filtered count, such as "1 of 3 ongoing games (My turn)". |
| Challenge filters vanished at zero matches | Filter visibility now depends on the repository total or an active filter, not the filtered row count; the status line reports the total and clearing path. |
| Filtering changed game opening | `continue_online_game` searches `_all_ongoing_games`; a game hidden by the My turn filter still opens. |
| Correspondence discovery false positives | `correspondence_turns_started` treats an unknown game as a discovery, and account changes reset the baseline. |
| Quick pairing stole focus | The delayed `wx.CallLater` focus move was deleted. |
| Claim victory before the countdown | `project_online_game_controls` exposes claims only when eligible; the dialog tracks `claimWinInSeconds`, announces disconnect/readiness/reconnect, and hides claims on reconnect. `gameState` no longer clears the opponent-gone fact. |
| Takeback offered while reconnecting | Takeback request/accept/decline now share the active-session, offer and busy projection; accept/decline are disabled during a pending operation. |
| Focus restoration bypassed Resume eligibility | `focus()` recomputes openability before restoring a remembered control and focuses the game list; Resume enables only from `project_ongoing_game_openability()`. |
| Follow opponent shown without relationship data | Follow requires a human opponent, loaded following data, and an opponent not already followed; the opponent account id is used for the mutation. |
| Matchmaking settings survived account changes | Seek configuration, claim state and the correspondence baseline reset on account change. |
| Post-game actions were not contextual | New projection fields drive Review, Save PGN, Follow, Find another opponent, Challenge opponent again and Open on Lichess independently. |
| Hidden correspondence field stayed in the tab order | The bulk seek-configuration visibility pass re-showed "Days per move" in real-time mode. `_update_seek_controls` now re-applies the clock/days choice after the bulk pass; live Shift+Tab from Seek minutes moved to the game-type choice instead of the hidden field. |

Automated coverage includes lobby → game → lobby, filter-at-zero, hidden-game
opening, preset focus, cancelled-seek ownership, claim countdown and reconnect,
takeback eligibility, contextual post-game controls, and correspondence
discovery/account-switch baselines.

A post-fix NVDA pass with the rebuilt add-on on 2026-12-13 confirmed:

- Play Online opened from the main menu without an add-on error.
- **Find Public Game…** opened the configuration and focused **Seek minutes**.
- Shift+Tab from **Seek minutes** reached **Real-time or correspondence game**;
  the hidden **Days per move** field is no longer in the tab order.
- Selecting **Bullet. One minute.** announced "Bullet. One minute. This clock
  needs the Lichess lobby. Use Open Lichess lobby, or choose a rapid or
  classical preset." and focus stayed on **Quick pairing preset** with no
  delayed focus change.
- Repeated native-log searches for `accessibleLichess` at ERROR/CRITICAL or
  WARNING returned zero records for the session. The only error in the window
  was an unrelated NVDA add-on-store `KeyError: 'virusTotal'`.

Live re-validation of the changed buttons is still limited by the absence of
in-progress and completed games on the test account; see the limitations below.

## Not validated live

These require explicit authorization for account mutations or a second account:

- Following or unfollowing a real player (unit-tested; UI action enabled only
  when authorized).
- Sending, accepting, declining or cancelling a real challenge.
- Starting a rated or casual seek, a correspondence seek, or a Lichess computer
  game; the request forms and adapters are tested, but no game was created.
- Rematch: the Board API has no rematch operation, so **Challenge opponent
  again** only opens a prefilled direct challenge form; no rematch request is
  sent. Sending that challenge remains an account mutation.
- Performance under NVDA for cached lists was not instrumented; local list
  projection is pure Python and the network work stays off the UI thread.

## API constraints confirmed

- Lobby offers cannot be listed or accepted through the documented API.
- Correspondence seeks cannot be cancelled through a documented endpoint.
- The Board API has no rematch operation.
- Only standard chess is supported for live gameplay.
- `/api/player/autocomplete` requires at least four characters; exact usernames
  are resolved through `/api/user/{username}`.
- `/api/users/status` is limited to 100 ids per request.

## Performance

The cached Friends projection (filtering 500 followed players by name and
presence) measured **0.042 ms** per view on the development machine, well inside
the 100 ms cached-presentation target. This excludes wx rendering and network
latency; no UI-thread network work was observed, and all repository refreshes run
on the application runtime or workers.

## Presence notifications

Confirmed online/playing transitions are announced only after the first
baseline and only when the corresponding Settings preference is enabled. They
are suppressed during the user's own active game and during initial
synchronization. The Settings section was observed live in NVDA with incoming
challenge enabled and friend presence off by default.
