# Play Online and Friends implementation report

Starting commit: `57f0d2f` (`main`, 2026-12-13).
Final code commit: `180fa6b`; this report is updated on the branch head that follows it. on `feature/online-social-experience`.
PR #14 (`0f85d5b`) is integrated by cherry-pick onto the refactoring branch.

## 1. Official workflows investigated

Reviewed the current Lichess OpenAPI specification (`lichess-org/api`,
v2.0.186), lila's `conf/routes` and the controllers for `Setup`, `Challenge` and
`Relation`, plus the website routes for lobby, player search, profiles,
challenges, games, preferences and notifications. Confirmed that the documented
API covers seeks, challenges, autocomplete, profiles, relations, presence,
ongoing games, Board gameplay and PGN export, and that it does not document
lobby offer listing, lobby offer acceptance, rematch, or the notification inbox.

## 2. Existing features reused

Authentication and PKCE, Windows Credential Manager, the API gateways and rate
limit authority, account events and game streams, `OnlineGameSession`, the
spectator workspace, My Games, Review & Analyze, the workspace lifecycle,
activity registry, speech coordinator, sound service, settings stores and the
fair-play policy service were all reused. No second platform, database, event
bus or engine path was introduced.

## 3. Architectural changes

- `application/notifications.py` centralizes notification permissions,
  priorities and suppression.
- `application/matchmaking.py` centralizes lobby presets, real-time and
  correspondence configuration, validation and spoken summaries.
- `application/social.py` owns the Friends projection and user operations;
  `SocialPort` keeps it independent of HTTP.
- `lichess/social_repository.py` owns account-scoped following data, the
  persistent cache, short-lived presence, fenced search/profile work and
  relationship mutations.
- `lichess/players.py`, `relations.py`, `usernames.py`, `social.py` are the
  adapter layer; `ui/friends_dialog.py` is the only new wx surface.
- Challenges, games persisted deadlines and game actions were extended in the
  existing adapters and workspace rather than duplicated.

## 4. Files added

```
application/matchmaking.py
application/notifications.py
application/social.py
lichess/players.py
lichess/relations.py
lichess/social.py
lichess/social_repository.py
lichess/usernames.py
presentation/social.py
ui/friends_dialog.py
docs/lichess_feature_parity.md
docs/online_play.md
docs/friends_and_following.md
docs/challenges.md
docs/notifications.md
docs/online_social_validation.md
```

Tests added: `test_lichess_players.py`, `test_lichess_relations.py`,
`test_matchmaking_presets.py`, `test_notification_preferences.py`,
`test_social_repository.py`, `test_social_presentation.py`,
`test_online_social_scenarios.py`, plus additions to the challenge, game,
session, auth, account-service and navigation suites.

## 5. Implemented API endpoints

Social: `GET /api/rel/following`, `POST /api/rel/follow/{username}`,
`POST /api/rel/unfollow/{username}`, `GET /api/users/status` (100 ids per call),
`GET /api/player/autocomplete`, `GET /api/user/{username}`,
`POST /api/users`.

Matchmaking and challenges: `POST /api/board/seek` (real-time and
correspondence), `GET /api/challenge`, `POST /api/challenge/{username}`,
`POST /api/challenge/{id}/accept|decline|cancel`, `POST /api/challenge/ai`,
`POST /api/challenge/open`.

Games: `GET /api/account/playing`,
`GET /api/board/game/stream/{id}`, `POST /api/board/game/{id}/move/{uci}`,
`draw/yes|no`, `takeback/yes|no`, `resign`, `abort`, `claim-victory`,
`claim-draw`.

## 6. OAuth scopes

Requested: `board:play`, `challenge:read`, `challenge:write`, `study:read`,
`follow:read`, `follow:write`. Required for restore: the original four scopes;
`follow:*` is optional for older tokens and can be granted through one explicit
re-authorization without signing out.

## 7. Play Online navigation

Play Online contains the account section, ongoing games, a compact
**Find Public Game…** editor (Quick pairing preset, game type, clock/days,
rated, colour, rating range), **Open Lichess lobby**, the challenge section
(filters, incoming/outgoing list, accept/decline/cancel, challenge editor with
open link and Lichess computer actions), and the game/board sections.

Presentation is derived from the projected activity state on every render:

- The ongoing-game filter is restored whenever the lobby is shown, even after a
  game hid it. A filter that matches no games keeps the filter control and
  announces the total, so the list cannot silently appear empty.
- Challenge filters stay available at zero matches and the status line reports
  the total and how to clear the filters.
- Opening a game by ID searches the authoritative ongoing collection, not the
  filtered presentation list, so a filter cannot make an existing game
  unreachable.
- Resume availability always comes from `project_ongoing_game_openability()`;
  returning to Play Online focuses the game list and lets Enter resume an
  eligible game instead of enabling the button from focus code.
- Selecting a browser-only quick-pairing preset no longer moves focus after a
  delay; focus stays on the preset selector.
- Takeback and claim controls share `project_online_game_controls()`. Takeback
  actions require an active playable session, a clear offer, and no pending
  operation. Claim actions appear only after the documented
  `claimWinInSeconds` countdown, are announced at disconnect and readiness, and
  disappear immediately on reconnect.
- Completed-game actions are contextual. Review requires confirmed moves; Save
  PGN requires exportable data; Follow requires a human opponent who is not
  already followed; **Find another opponent with these settings** appears only
  when this game was matched by the stored public seek; **Challenge opponent
  again** opens a prefilled challenge form; **Open on Lichess** requires a game
  URL; and **Return to Play Online** is always available.

## 8. Friends and Following navigation

Followed-player list with presence filter and local name filter; actions
Refresh list, Refresh presence, View profile, Unfollow, Challenge…, Watch game,
Open on Lichess; player search with debounce, superseded-response rejection and
exact-username lookup; profile panel with ratings, biography, federation,
dates, Challenge, Follow/Unfollow, View games on Lichess and Close profile.

## 9. Keyboard and speech

Tab/Shift+Tab, arrows, Enter/Space, Escape (profile → activity → menu), F5
refresh, F1 help. Presets announce as "Rapid. Ten minutes plus five seconds.";
quick-pairing status, challenge notifications, presence transitions, offer
prompts and errors use the same semantic speech architecture. Technical
exception text is not read during routine use.

## 10. Feature parity matrix

| Feature | Status | Note |
|---|---|---|
| Quick pairing | Partial | Rapid/classical native; bullet/blitz browser lobby |
| Custom matchmaking | Native | Clock, increment, rating range, colour, rated |
| Rating range | Native | `ratingRange` |
| Rated/casual | Native | Form field |
| Colour preference | Native | White/black/random |
| Correspondence | Native | Seek and challenge with documented `days`; seek cannot be cancelled from the client |
| Public lobby browsing | Browser | No documented listing |
| Accept lobby offer | Browser | No documented operation |
| Challenge a player | Native | Direct, correspondence, keep-alive real-time |
| Incoming/outgoing challenges | Native | List, filters, details, actions |
| Accept/decline/cancel | Native | Decline reasons supported |
| Shareable challenge link | Native | Open challenge, copied URL |
| Lichess computer | Native | Level 1–8, clock or days |
| Player search | Native | Autocomplete + exact profile lookup |
| Player profiles | Native | Public fields and actions |
| Follow/unfollow | Native | Account-scoped cache refresh |
| Following list / presence | Native | NDJSON + batched status |
| Watch public game | Native | Existing spectator workspace |
| Challenge followed player | Native | Prefilled editor |
| Ongoing games | Native | Move number, time, correspondence deadline, My turn/Correspondence filters |
| Resume games | Native | Existing session/board |
| Rematch | Browser | No documented Board API operation; **Challenge opponent again** opens a prefilled direct challenge |
| Game history / analysis | Native | My Games and Review & Analyze |
| Chat | Not implemented | Deliberately omitted; privacy and configuration |

## 11. Validation

- `python -m pytest -q`: 2579 passed, 7 skipped (including the post-audit lobby,
  filter, post-game, claim-countdown and seek-visibility regressions).
- Ruff, architecture boundaries, clean SCons build and package validation pass.
- Live NVDA: social scope re-authorization, following/presence, Watch game,
  search/profile, preset and correspondence controls, challenge editor actions,
  Settings notification switches, focus preservation.
- Live mutations (follow, challenge, seek, computer game, rematch) were **not**
  executed because they change the real account and were not explicitly
  authorized. Their adapters and UI paths are covered deterministically.

## 12. Performance

Cached 500-player Friends projection: **0.042 ms** per filtered view (excluding
wx rendering and network). Network work runs on the application runtime or
workers; no UI-thread blocking call was added.

## 13. Remaining limitations

- No live acceptance of the mutation flows listed above; a controlled test
  account or explicit authorization is required.
- Rematch, lobby browsing and lobby-offer acceptance remain browser-only.
- Correspondence seeks cannot be cancelled natively.
- Chat is not offered.
- The parallel-feature matrix still labels some items Partial/Browser as the API
  requires; nothing undocumented is claimed as native.

## 14. Packaged add-on

`D:\nvda-addons\lichess\accessibleLichess-0.1.0.nvda-addon`, installed into the
current NVDA profile for manual review.

Post-game actions also include **Follow opponent**, which uses the social
repository and reports success only after the confirmed relationship change.
Challenge rows now include the opponent's title and the requested colour.
