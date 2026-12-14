# NVDA accessibility acceptance checklist

## Engine analysis refactor acceptance — 2026-12-12

The worktree build was installed in the active NVDA add-on directory and checked live on 2026-12-13 (NVDA 2026.3.1). The branch's `board_workspace.py` and `ui/workspace_dialog.py` were recopied after a fix and NVDA reloaded. The source-result candidate preview, preview-position V query, candidate switching and Escape restoration were exercised; see the dated results below. The broader progressive-speech and live-broadcast scenarios remain pending.

Follow-up candidate-preview regression: a live Shift+G attempt exposed a mismatch between the engine position ID and the offline source history cursor. The workspace now validates against the engine-position ID while retaining the FEN and active-viewer checks. The fix was exercised in the active NVDA session below.

| Scenario | Action | Expected result | Observed result | Pass |
| --- | --- | --- | --- | --- |
| Shift+G move announcement | From a freeform board in View, press Shift+G; after the move is applied, query `context`, then Escape | Wait for a complete best-move result, apply only to the hypothetical branch, announce the accepted move, and restore the source position | Live 2026-12-13 (NVDA 2026.3.1): Shift+G applied e2-e4; NVDA spoke “White pawn from e2 to e4.” `context` reported Analyze mode, variation from move 1, one ply explored, Black to move. Escape restored the original White-to-move source position. | Pass |
| Reopen Review & Analyze and make a move from View | Restart NVDA; open Review & Analyze, play e2-e4, Escape to the main menu, reopen Review & Analyze, then select e2 and e4 | A legal destination automatically enters Analyze and applies the hypothetical move; an illegal destination keeps View active | Automated regression covers legal and illegal destinations. Manual validation against the updated installed package is pending. | Pending |
| Shift+G from a candidate preview | On the starting position, request G, open Alt+1, then press Shift+G; query `context` and Escape | Continue from the preview cursor, apply and announce the accepted move, then restore the original source | Live 2026-12-13 (NVDA 2026.3.1): G returned a first choice of e2-e4; Alt+1 opened the line after e4. Shift+G queried that displayed position, applied Black e7-e5 and spoke “Black pawn from e7 to e5.” `context` reported Analyze mode, a variation from move 1, two plies explored, White to move. Escape returned to the starting position (E5 was again announced empty). | Pass |
| Progressive query speech | With Z enabled and automatic announcements Off, press V, G, and `best 2` as provisional and final results arrive; repeat while each same search is pending | Speak at most the first interim answer; suppress duplicate interim/final wording; announce a changed final answer once even with automatic announcements Off | Pending current package installation | |
| Repeated queries and candidate preview | On a completed PGN, enable Z, repeat V/G, open Alt+1, step four plies, query V/G, then Escape | Reuse compatible work; analyze the displayed preview position; restore source cursor and focus | Partial live check 2026-12-13: source Alt+1 opened after e4; V completed at the displayed after-e4 FEN. In Analyze, Alt+2 opened after d4. After advancing four plies, Alt+1 then Alt+2 returned to candidate two's first move at d4, leaving the source FEN and branch root unchanged. A branch-owned line was rejected after returning to source, then the matching source candidate reopened. Escape returned first to the Analyze branch root, then to the source in View with E4 focus. A preview V returned an evaluation for the displayed Nf3 position; G spoke `Best move: Black knight from g8 to f6.` without changing mode or board. | Partial |
| Shift+O key repeat | Press Shift+O twice quickly, then hold the keys long enough to trigger OS key auto-repeat | Two intentional presses produce concise then detailed feedback; OS repeats do not flood speech | Automated key-event policy test covers wx auto-repeat suppression in both workspace and spectator handlers. Live Shift+O query and detail repeat were previously checked; holding Shift+O for OS repeat has not been tested under NVDA. | Partial |
| Live branch and announcements | In an official broadcast, disable automatic announcements, query G, create a hypothetical move, inspect a candidate while updates arrive, return to the branch and then live | Explicit query is spoken; background results stay quiet; branch and preview survive live updates; source is unchanged | Partial live checks 2026-12-13 (NVDA 2026.3.1): the official-broadcast discovery loaded 100 events and 50 rounds, including an unfinished game. In a separate Watch Live attempt, the public tournament index found 56 active games; selecting “TIMA188 versus Slevin_Kelevra_7” and activating “Watch selected game” returned to the browser list. No watcher stayed visible, so branch analysis during live updates remains unverified. NVDA's process remained responsive, but the bridge became unreachable afterward. | Partial |
| Cancellation and reopen | Start a long calculation, navigate rapidly, close and reopen the activity | No UI freeze, stale speech or orphaned process; current position is analyzed | Pending current package installation | |

The Stockfish 19 executable selected in this profile is `%LOCALAPPDATA%\ChessBeacon\engines\stockfish-19\stockfish\stockfish-windows-x86-64-universal.exe` (SHA-256 `45BC8E4969147DB9C2EB533810637994619BFF0EACC81CCFD9854394901BCBD0`). NVDA's active `nvda.ini` confirms this path; a duplicate engine copy also exists under `%APPDATA%\nvda\chessbeacon\engines`. The real-engine benchmark evidence is recorded in [engine integration](engine_integration.md); it does not measure keyboard dispatch or audible speech.

The installed-build observations dated 2026-11-29 below document an earlier package. They do not verify the account-control, cache, refresh-coalescing, or tournament-selection changes in the current implementation branch.

## Phase 8 extraction note

The main workspace and spectator dialogs now live in `ui.workspace_dialog` and `ui.spectator_dialogs`. The keyboard adapter, accessibility wrapper, NVDA speech delivery and settings registration also moved under `accessible_lichess.ui`. Complete the manual checks below against the built archive to verify these relocated adapters under the supported NVDA runtime; headless tests do not exercise native focus, speech, labels or key interception.

Record one run per built add-on package. Use NVDA Speech Viewer and note its exact text; also note the focused control's name and role after each action. Speech Viewer records text submitted to NVDA speech. It does not independently prove audible playback.

The live-sync, audio and variation checks in this change have not been run in an installed NVDA session. Headless tests and package validation are tracked separately; use the scenarios below and record focused control identity, Speech Viewer text and audible output.

| Scenario | Action | Expected focus/speech/sound | Observed result | Pass |
| --- | --- | --- | --- | --- |
| Following broadcast | Focus a board square and wait for a confirmed update | Board and square names update, one cue plays, focus and orientation remain | Not run in this session | |
| Pinned history | Review an earlier position while live updates arrive | Displayed board stays pinned; history grows; no unsolicited live cue | Not run in this session | |
| Analysis variation | Open a PV and wait for metadata and live moves | PV root/cursor remain available until explicit return | Not run in this session | |
| Sound settings | Change volume, mute, theme, choose a valid custom pack and preview | Changes apply in existing and newly opened workspaces; muted playback is silent | Not run in this session | |
| Shutdown | Close watcher and unload/restart NVDA after audio | Audio worker, streams and subscriptions close without errors | Not run in this session | |

## Run details

- Date/time: 2026-11-29 (local runtime session)
- Windows version: not recorded by the bridge
- NVDA version: 2026.3.1
- ChessBeacon package version and archive path: 0.1.0, `accessibleLichess-0.1.0.nvda-addon`
- Speech Viewer open during acceptance: yes
- Unexpected speech, focus changes, or add-on log errors: None in the exercised scenarios; NVDA health snapshot reported zero errors.

## Board interaction

| Scenario | Action | Expected focus/speech | Observed text and focus name/role | Pass |
| --- | --- | --- | --- | --- |
| Open board | NVDA+Alt+C | One board square receives focus and is announced once as a button; no “selected” suffix | `E4, empty`, button | Pass |
| Empty square | Right from e4 | Focus announces F4 empty once; no summary rewrite | `F4, empty`, button; Speech Viewer: `F 4, empty button` | Pass |
| Occupied square | Down twice from e4 | Focus announces E2 white pawn | `E2, white pawn`, button | Pass |
| Edge navigation | At a8 press Up | No focus change or stale announcement | | |
| Move selection | Space on e2 (Enter also checked) | Explicit pawn-origin message; button name says move origin, not selected | Speech Viewer: `Selected white pawn on e2. Choose a destination.`; focus `E2, white pawn, move origin`, button | Pass |
| Preserve origin | Move focus to e3 | Origin remains e2 while focus follows e3 | | |
| Invalid destination | Activate e5 from e2 | Error spoken once; board and e2 origin remain unchanged | Speech Viewer: `Illegal move from e2 to e5. Choose a legal destination or cancel selection.`; focus stays E5, button | Pass |
| Cancel selection | Return to e2 and press Space | Selection clears and cancellation is spoken once | | |
| Legal move | e2, Space, e4, Space | e2/e4 names update, summary updates once, move is spoken once | Speech Viewer: `White pawn moves from e2 to e4: e4.`; focus `E4, white pawn`, button | Pass |
| Capture | Play e4xd5 | Captured piece and SAN are announced correctly | | |
| Castling | Load a castling position and castle | King and rook squares update | | |
| En passant | Load an en-passant position and capture | Source, destination, and victim squares update | | |
| Promotion choices | Promote once each to queen, rook, bishop, knight | Choice dialog preserves board/origin if cancelled; each choice produces the selected piece | | |
| Check and result | Play check, checkmate, stalemate/draw positions | Move and status are accurate without a duplicate focus utterance | | |

## Main menu and account navigation — installed build from 2026-11-29 (historical)

Installed-package run: 2026-11-29, NVDA 2026.3.1, built from this branch as `accessibleLichess-0.1.0.nvda-addon`, installed and activated after NVDA restart. Focus was checked through the NVDA bridge; Speech Viewer text was not captured for this run. An authorized Lichess account was used; no challenge or game was created.

| Scenario | Action | Expected focus/speech | Observed text and focus name/role | Pass |
| --- | --- | --- | --- | --- |
| Open main menu | NVDA+Alt+C | Main menu heading and activity list; no unsolicited board summary | NVDA focus `Continue Game`, list item; account state exposed in menu ancestry | Pass |
| Choose activity | Down/Enter on Play Offline; Up/Down/Enter on Play Online | Activity opens; focus moves to board square or account action | `E4, empty`, button; signed-out `Connect account`, signed-in `Refresh games`, buttons | Pass |
| Return and preserve | Play `e2e4`, open menu, visit Online, return Offline | Same offline session and logical square remain | `E4, white pawn`, button; FEN showed e2-e4 and black to move after return | Pass |
| Signed-out account | Restart NVDA, open Play Online | Focus starts at Connect account; status is signed out | `Connect account`, enabled; Disconnect and Refresh disabled | Pass |
| Sign-in | Activate Connect account and complete browser OAuth | Connected username/status appears; no credential is spoken | Existing token first loaded; after sign-out, browser authorization completed and account reconnected. Username omitted here. | Pass |
| Sign-out | Activate Disconnect and log out with no active games | Token revoked/cleared; Connect re-enabled and signed-in state removed | `Not connected`; Connect enabled, Disconnect and Refresh disabled; active-game count was zero | Pass |
| Active-game disconnect guard | Try Disconnect and log out while a game is playing | Disconnect is refused; active game remains connected | | Not run — no active game available |
| Refresh account lists | Activate Refresh games | Lists update without blocking NVDA | Lichess returned zero ongoing games and zero challenge rows; worker exited | Pass |
| Context help | F1 from menu and workspace | Relevant help opens without changing game/session state | | Not run |
| Live online move journey | Open active game, submit move, observe server confirmation/opponent reply | Server-authoritative position and clocks update without focus theft | No ongoing game was available; no challenge/game was created | Not run |

## Account controls, caching, and UX clarity acceptance — current implementation pending

Run these checks against the add-on built from the current implementation branch. Keep the account signed out for browsing-only rows; use an account with no active competitive game for connect/disconnect checks. The earlier installed-package results above do not cover these changes.

| Scenario | Action | Expected result | Observed result | Pass |
| --- | --- | --- | --- | --- |
| Signed-out account controls | Open Play Online and Official broadcasts while signed out; then open Watch Live | Online and Official broadcasts show `Not connected`, enabled `Connect account`, and disabled `Disconnect and log out`; Watch Live has no account controls and can browse public Arena games | `test_online_control_projection.py` | Partial (live 2026-12-07): Play Online shows enabled `Connect account` and no Resign, draw, or `Send challenge` controls. Official broadcasts and Watch Live were not rechecked. |
| Connected account controls | Connect from Official broadcasts, then open Play Online and Watch Live | Online and Official broadcasts show the same username and separate connect/disconnect actions; Watch Live remains a public browser without account controls | Not run on current implementation | Pending |
| Account change propagation | Leave Official broadcasts open while connecting or logging out from Play Online | Official broadcasts updates account status and enabled actions without reopening; Watch Live does not depend on the account state | Not run on current implementation | Pending |
| Active-game guard | While a competitive game is active, activate `Disconnect and log out` | Status stays connected and the user is told to finish or resign first | Not run on current implementation; no active game available | Pending |
| Logout result | Log out without an active game; then repeat with Lichess revocation unavailable | Successful logout clears rows and enables Connect; failed remote revocation clearly reports the local signed-out state | Not run on current implementation | Pending |
| Main menu labels and outcomes | Open every main-menu item; compare Open/Return label and Escape instruction; press F1 with and without a previous activity; activate each entry | Labels and F1 describe their outcome; **New offline game** always opens setup; Continue resumes; a connected account with unknown online-game state offers **Check Lichess for ongoing games** | Not run on current implementation | Pending |
| Online task groups and status ownership | Open Play Online, start or reconnect a game, then inspect list refresh failure | Account username stays in account status; game connection/result and refresh failure appear in separate named statuses; current games precede challenge creation | Not run on current implementation | Pending |
| Challenge list freshness | Refresh lists twice within 15 seconds, then after expiry; activate Refresh games for a forced update | Fresh cache avoids the repeat challenge request; expiry and manual refresh request new data | Not run on current implementation | Pending |
| Authoritative game reconciliation | Observe an account/game event burst and list refresh | Ongoing games are fetched from Lichess; stale/cache data never authorizes engine analysis in the user's own active game context | Not run on current implementation | Pending |
| Engine account-check scope | With Lichess signed out or activity unknown, use engine analysis on an offline position, PGN, and watched public game; then open the user's own active and correspondence games | Local and watched-public analysis remain available without account checks; engine assistance stays disabled in the user's own active and correspondence game contexts | Not run on current implementation | Pending |
| Refresh error handling | Cause an account-list request to fail after rows have loaded | Previous rows remain visible; accessible status says refresh failed and gives last successful update | Not run on current implementation | Pending |
| Watch Live selection | Load games and single-select one; clear the selection or change tournaments | Single selection enables **Watch selected game**; clearing or changing tournament disables it and invalidates the prior list | Not run on current implementation | Pending |
| Official Broadcasts filter clarity | Type a partial event name, pause, then activate **Search all broadcasts** | Status distinguishes filtering loaded events from remote search and reports source/count; meaningful result and error summaries are announced without scan chatter | Not run on current implementation | Pending |
| Tournament switch during stream | Load tournament A games, select tournament B before A finishes | A's games clear immediately; late A events do not appear or enable Watch in B | Not run on current implementation | Pending |
| Modal focus restoration | Open and close Watch Live and Official Broadcasts nested game viewers with Escape and Main menu | Focus returns to the initiating control only if it still exists, is enabled, shown, and owned by the dialog; otherwise focus returns to the game list | Not run on current implementation | Pending |

## Watch Live tournament and spectator acceptance — installed build from 2026-11-29 (historical)

Installed-package run: 2026-11-29, NVDA 2026.3.1, rebuilt and reinstalled `accessibleLichess-0.1.0.nvda-addon`. The installed `spectator_stream.py` and `nvda_integration.py` SHA-256 hashes matched the workspace build. The Lichess account was disconnected and had no active games. Speech Viewer text was not captured; control names and status labels below came from NVDA UI Automation.

| Scenario | Action | Expected focus/speech | Observed text and focus name/role | Pass |
| --- | --- | --- | --- | --- |
| Open tournament browser | NVDA+Alt+C, choose Watch Live | Separate dialog; no tournament list on the normal board | `ChessBeacon — Watch Live`; 14 active Arena tournaments; tournament list received focus | Pass |
| Load tournament games | Select a standard Arena and activate Load games | Network scan runs off the UI thread; only started games appear | Selected Arena returned 32 in-progress entries while its stream was scanning; list items exposed players, time control, variant and game ID | Pass |
| Open public game | Open a listed standard game using a custom starting FEN | Read-only spectator dialog connects and renders confirmed position | `Spectator connection: connected`; board square `E4, white pawn`; history label: `Validated PGN history is available through the latest confirmed position.` | Pass |
| Review PGN previous/next move | Shift+A / Shift+D on the board | Board follows the selected PGN move; announce move number, color and SAN (for example, `18, black, Nd4.`) | Installed build hash matched source. NVDA speech journal captured `2, white, Nf3.` and `2, black, Nc6.` on Shift+A/Shift+D. | Pass |
| Review Watch Live previous/next move | Shift+A / Shift+D on a spectator board | Announce move number, color and SAN; keep the cursor independent from live updates | The shared formatter and cursor logic are covered by unit tests. Runtime Watch Live retest was blocked because Load games remained unavailable while the tournament request was active. | Pending |
| Return to live | Home on the board | Return to latest available spectator position | Status changed to `Following latest available position`; subsequent stream updates continued changing the board while focus stayed on a square button | Pass |
| Standard custom start | Watch a game marked `fromPosition` by Lichess | Treat its valid FEN as standard chess | Spectator stream connected and rendered the custom-FEN game after the session variant fix | Pass |
| Engine analysis control and eligibility | Inspect and activate Analyze current position while account is disconnected | Analysis control is available when own account has no active competitive game | `Analyze current position` was present and enabled. No UCI executable is configured, so an engine search/result and PV exploration could not be verified in this run. Account-active denial is covered by `test_spectator_analysis_checks_account_guard_and_tracks_only_viewed_position`. | Partial |

Known limitation: if the spectator stream reconnects several plies ahead, End may remain at the last position reconciled from the earlier PGN export until history refresh is added. Home still returns to the latest server-confirmed live snapshot, and the viewer does not infer missing moves.

## Official broadcast browser and live game acceptance — installed build from 2026-11-29 (historical)

Installed-package run: 2026-11-29, NVDA 2026.3.1, ChessBeacon 0.1.0 from `accessibleLichess-0.1.0.nvda-addon`. The connected Lichess account authorized the existing OAuth flow with `study:read`. No competitive game was created. Speech Viewer text was not captured; focus/control names came from NVDA UI Automation, and stream state was checked in the running add-on.

| Scenario | Action | Observed result | Pass |
| --- | --- | --- | --- |
| Public discovery | Open Official broadcasts and wait for the public index | 100 official broadcasts loaded asynchronously. Search edit was named `Tournament name for official broadcast search` and remained 395 px wide. The lists were independently named `Official tournaments`, `Rounds`, and `Live games`. | Pass |
| Local championship filter | Enter `World Chess Championship` | Public index filtered to `FIDE World Chess Championship 2026` without requiring sign-in. | Pass |
| Remote championship search | Connect and activate Search all broadcasts | Page 1 returned 20 official events, including the 2026, 2023 and 2021 World Chess Championships. Paging controls were enabled. | Pass |
| Round and live stream | Select the 2026 event, `Game 5, live`, then Load selected round games | Authenticated PGN worker listed Sindarov, Javokhir versus Gukesh D and continued receiving updates in the background. | Pass |
| Read-only board | Open the listed game | Watch Official Broadcast Game showed the players, connected state, latest move and validated PGN history. Board focus was `E4, white pawn`. | Pass |
| History and focus | Press Shift+A, then Home | Shift+A moved the review cursor back one ply while focus stayed on E4. Home returned to the latest received ply (`following_live=True`) without moving focus. | Pass |
| Nested modal close | Escape from game viewer | Viewer closed; browser focus returned to Watch selected game. | Pass |
| Browser close paths | Activate Main menu, reopen, then Alt+F4 the browser | Main menu returned each time; modal loops ended without a stuck dialog. | Pass |
| Diagnostics | Query recent add-on errors after final package install | NVDA 2026.3.1 health check was clear; recent ChessBeacon error query returned zero records. | Pass |
| Broadcast game render regression — 2026-12-07 | Open Official broadcasts, select a live round, then Watch selected game | Initial attempt raised `AttributeError: 'SpectatorCursor' object has no attribute 'last_move_record'` four times between 19:49:18 and 19:49:37, leaving the viewer unrendered. `SpectatorCursor.last_move_record` now returns the move record for the displayed ply from PGN history, including the first ply returning `None`; covered by `test_spectator_session.py`. Rebuilt package installed; live viewer retest pending reconnection. | Partial |

The browser reports only positions Lichess has published in received PGNs. It does not submit moves to broadcast games.

## Lichess commands and traversal

| Scenario | Action | Expected focus/speech | Observed text and focus name/role | Pass |
| --- | --- | --- | --- | --- |
| Flip | F | Orientation announced once; same logical square remains focused | Focus stayed on `E4, white pawn`, button; Speech Viewer: `Board flipped. Black at bottom.` | Pass |
| Flipped arrows | Right after flip | Physical direction, coordinate, and displayed square agree | Focus changed from E4 to `D4, empty`, button | Pass |
| Flipped Tab order | Tab from D4 | Order follows the displayed board | Focus moved to `C4, empty`, button | Pass |
| Square query | O twice on same square | Same exact square description spoken twice | Two Speech Viewer lines: `e4, white pawn.` | Pass |
| Piece cycle | K/Q/R/B/N/P and Shift+letter | Matches on-screen orientation; Shift reverses | | |
| Rank and file | Shift+1 from e4 | File destination and focus agree; shifted digit survives Windows key translation | `A4, empty`, button | Pass |
| Other board commands | C, L, M, Shift+M, X, Shift+X, Alt+X | Captures, last move, legal moves and rays are correct | | |

## Text entry and PGN

| Scenario | Action | Expected focus/speech | Observed text and focus name/role | Pass |
| --- | --- | --- | --- | --- |
| Command field typing | I, type F, then replace with `e4` and Enter | Text is not captured by board shortcuts; Enter runs one command and returns to board | F remained in the field; `e4` played and focus returned to `E4, white pawn`, button | Pass |
| Modified key passthrough | Ctrl+unknown, Alt+unknown | Add-on does not consume unsupported gestures | | |
| PGN forward/back | Shift+D then Shift+A | Played and undone wording is directional | | |
| PGN boundaries | Shift+A at start; Shift+D at end | “Beginning of game.” / “End of game.” | | |
| Repeated PGN query | Navigate to a move, then last-move query twice | Identical query is spoken twice | | |
| One-move PGN | Open and traverse a one-move game | First/final boundary messages are correct | | |

## Lifecycle and focus ownership

The isolated menu-modeless run below is historical evidence from before package installation. Installed-package modal coverage for Watch Live and Official broadcasts is recorded above; this run did not repeat every workspace, offline-game and Watch Live lifecycle scenario.

| Scenario | Action | Expected focus/speech | Observed text and focus name/role | Pass |
| --- | --- | --- | --- | --- |
| Reopen | Close and reopen board | Initial board focus is announced once | | |
| Close | Escape | Dialog closes and focus returns to parent | | |
| Modeless hide/show | Open menu, return to workspace, reopen menu | Workspace and game remain alive; each surface restores its last valid focus target | | |
| Menu close key scope | Press Enter on list, Open, and Back; press Escape on list and Open | One action per activation; unrelated/native controls keep wx behavior; forced close never vetoes | | |
| Modal close/destroy | Close Watch Live and Official broadcasts with Escape, Main menu and Alt+F4 | Both browser dialogs returned to the main menu; Watch Live reopened with tournament-list focus. Official game-view Escape returned to its browser at Watch selected game. | Pass |
| Repeated open/close | Open and close menu/workspace repeatedly, then reopen with NVDA+Alt+C | No stale plugin references, duplicate callbacks, or redundant activity history | | |
| Outside navigation | Navigate in another application | ChessBeacon shortcuts do not intercept keys | | |
| Add-on reload/disable | Reload or disable ChessBeacon | Dialog closes safely; no add-on errors | | |
| Forced shutdown | Disable/reload with a dialog open and no veto available | Dialogs are destroyed; cleanup runs without a save prompt or ordinary Back navigation | | |
| Speech ownership | Switch activities while background online/spectator/save events arrive | Hidden background speech is suppressed; stale session events are discarded; critical outcomes remain announced | | |
| External board update | Apply a test update without a board action | Names/summary update with no focus theft | | |

### Isolated branch menu run

On 2026-11-29, the branch's `main_menu.py` and `ui/navigation.py` were imported from the workspace into the running NVDA process as a temporary test dialog. The installed ChessBeacon add-on was left untouched. NVDA UI Automation observed the dialog role, the focused list item name `Continue Game — Resume unfinished play`, and the concise labels for all seven activities. Enter on the list called its test activation callback once; Tab then Enter on **Open** called it once; Tab then Enter on **Back** called only the back callback. F1 called the help callback once, and Escape called the back callback once. A forced `Close(True)` destroyed the temporary dialog and NVDA focus returned to the existing ChessBeacon board at `E1, white king`. No NVDA errors were reported in the health snapshot. Speech Viewer text was not captured, and this did not verify the installed package, actual application navigation callbacks, or modal dialogs.

## Offline gameplay acceptance — pending for this implementation

The board-only observations above predate the offline-gameplay workflow. The dialogs, clock, save/resume flow, and engine-opponent interaction below have **not** been run under NVDA for this branch. Record a fresh run before claiming these scenarios pass.

| Scenario | Action | Expected focus/speech | Observed text and focus name/role | Pass |
| --- | --- | --- | --- | --- |
| Play Offline setup and human-versus-engine moves | Choose Play Offline; verify New Game opens directly; select White and Engine; confirm; select e2 then e4 with Space/Enter | New Game opens without a second click; game remains in Play; human e4 is accepted and a legal engine reply follows without typing `play`; focus stays on a square button | Parameterized application regression `test_play_offline_engine_game_accepts_user_move_and_starts_engine_reply_without_mode_command` covers SAN/UCI dispatch with a deterministic legal engine reply. It does not invoke native square controls; native NVDA focus, speech and engine executable behavior remain unverified. | Not run |
| New local game | Choose the freeform analysis board, two local players, both colors, and random color | Every setting has a spoken label; analysis mode has no clock; board orientation follows auto-flip only when enabled | | Not run |
| New engine game | Choose an installed UCI engine, each strength, and confirm | Missing path is explained; engine turn starts asynchronously without freezing NVDA | | Not run |
| Move against engine | Make a legal move; wait for engine response | Accepted move is announced once; engine move is announced once; focus stays on the same square button | | Not run |
| Illegal/rejected move | Submit invalid UCI through command input | Error is spoken; board, focus, and move origin remain usable | | Not run |
| Pause and retry | Pause/resume a game; simulate engine startup/search failure and retry | Clock freezes while paused/error; retry is explicit and does not assign a result | | Not run |
| Engine-game undo | Make a full human/engine turn and undo | The last complete turn is removed and the matching board position is rendered | | Not run |
| Local-human fair play | Pause a two-human game and activate Analyze | Policy error is announced and no engine search starts | | Not run |
| Engine practice analysis | Pause a computer game and analyze, then resume | Analysis works only while paused; resume cancels it and no result leaks into the active game | | Not run |
| Clock status | Set a clock, inspect it, and let it cross warning thresholds | Read Clock is concise; each low-time warning occurs once; no per-second speech | | Not run |
| Clock result | Let a side flag, including a position with insufficient mating material | One accurate time-forfeit result is announced, with correct draw handling | | Not run |
| Save PGN | Save an unfinished game to a user-selected path | Save runs without blocking the board; headers, moves, result and clock metadata are preserved | | Not run |
| Multi-game review | Open a collection containing valid and malformed entries; navigate and return | Valid entries remain selectable; invalid entry is reported; current game and focus are restored | | Not run |
| Resume PGN | Resume an unfinished local file and try a completed/online file | Eligible game restores full history paused; unsupported files are refused without changing the current session | | Not run |
| Unsaved replacement | Start a replacement game or close with edits; choose Save, Discard, Cancel | Each choice behaves as labeled; Cancel leaves the current game and focus available | | Not run |
| Unload cleanup | Close/reload NVDA during clock and engine activity | Timer stops, worker result is ignored, UCI process exits, and no orphan remains | | Not run |

## Unified modes and branch exploration — current implementation

Unit tests cover the branch/mode model, command grammar, deadlines, authorization rechecks and semantic speech. Live NVDA checks must be recorded against the rebuilt package below; do not mark runtime scenarios as passed from pytest alone.

Current branch build on 2026-12-12: `scons` generated `accessibleLichess-0.1.0.nvda-addon`, and `scripts/validate_addon_package.py` accepted it. The running NVDA instance reports `accessibleLichess` loaded from `%APPDATA%\\nvda\\addons\\accessibleLichess`; it is not this rebuilt package. Installing/replacing the add-on was rejected by automatic approval review, so the following refactor scenarios remain unverified against this branch in NVDA.

| Scenario | Action | Expected focus/speech | Observed text and focus name/role | Pass |
| --- | --- | --- | --- | --- |
| PGN View to Analyze | Load a PGN, type `analyze` | One Analyze mode message; board stays on source square and branch FEN matches the selected PGN position | | Not run |
| Isolated move | In Analyze, enter `e4` or select e2/e4 | Hypothetical move is spoken; source PGN FEN/history remain unchanged | | Not run |
| Resume branch | Type `view`, then `analyze` at the same source position | Existing branch tree and cursor return | | Not run |
| Branch tree | Create sibling moves, type `branch`, then `branch 2` / `undo` / `redo` | Numbered choices are spoken as natural move descriptions; selected child is rendered; focus stays on a square | | Not run |
| Rank path | Configure UCI, run `line 2>1(2)` | Ranks are re-searched at successive positions; final score is from the exact final FEN | | Not run |
| Root candidates | Run `lines 4(4)`, then `selectline 2` and `readline` | Only returned candidates are available; selection speaks concise summary; the move list window opens with one heading per section | | Not run |
| Move list window | With a line selected mid-game, type `readline` | Browseable window titled "Move list" with `Previous moves` (h1) and `Current line` (h2); each half-move is its own list item, naming the color in words; Copy and Close buttons are present and Ctrl+Shift+C copies the list | NVDA 2026.3.1 via the MCP bridge on the fifth-audit build: after a hypothetical `e4` in Analyze and `lines 1(2)`, the document read `Previous moves / 1. White pawn to e4 / Current line / 1. Black pawn to e5 / 2. White knight to f3`; reading targets reported level 1 "Previous moves" and level 2 "Current line", three list items reading "• 1. White pawn to e4" and so on; Copy placed exactly that text on the clipboard; the source square names read "E4, white pawn" | Yes |
| Move list from the first move | Start a line at the game's first position and type `readline` | A single heading lists the line; no empty previous-move section | NVDA 2026.3.1 via the MCP bridge on the fifth-audit build, after `lines 3(6)` from the starting position: the document read `Current line / 1. White pawn to d4 / 1. Black knight to f6 / 2. White pawn to c4 / 2. Black pawn to e6 / 3. White knight to c3 / 3. Black bishop to b4`; reading targets reported one level-1 heading "Current line" and six list items, no level-2 heading; Copy put the same text on the clipboard | Yes |
| Move list without copy support | Run `readline` on an NVDA build without browseable-message buttons | The document still opens; only the speech fallback is used if the window cannot be shown | The parameter check is unit-tested; no pre-2024.4 NVDA was available | Not run |
| Browse selected line | Select a completed line; type `next line` then `prev line` | SAN moves are spoken one at a time; branch board advances and returns without changing source history | | Not run |
| Return selected line to root | Step forward twice, then back twice through a selected line | Focus remains on a valid square at the root and each move can be reversed | | Not run |
| Partial PV and bounds | Use a short PV or invalid count/path/length | Partial status and actual count are spoken; invalid text stays editable | | Not run |
| Cancellation/policy | Stop a search or make an account-policy transition during a stage | Search stops; stale or unauthorized result is not announced | | Not run |
| Spectator live update | Analyze a spectator position while new stream snapshots arrive, then type `view` | Branch stays frozen during updates; source view restores selected snapshot; focus does not jump | | Not run |
| Active-game denial | Open the user's own active competitive game and correspondence game, then request `analyze`, `line`, and `lines`; also inspect a watched public game while an account game is active | Engine assistance is denied in the user's own active and correspondence sources; the watched public game can still use engine analysis without checking account activity | | Not run |
| Command typing | Focus command field and type mode/line text including `L` | Native text entry is preserved; successful command clears once; invalid command remains editable | Partial live 2026-12-07: `e4` was accepted, spoke "White pawn from e2 to e4.", and cleared the field while the board updated; `line 2>1(40)` remained editable after its error. `L` and online confirmation were not tested. | Partial |
| Online command confirmation | Submit a move through the command field in an eligible online game | Text remains while confirmation is pending; only the matching confirmed move clears it; rejection leaves it editable | | Not run |
| Historical Analyze routing | Review a historical position, enter Analyze, then make a hypothetical move; try the same from Play | Analyze changes only its branch; Play cannot submit from history; View remains read-only | | Not run |
| Source-history boundary from Analyze | At the first position type `analyze`, then `prev`; repeat at the last position with `next` for PGN, spectator and online history | Mode changes once to View before navigation; a boundary error is announced and focus stays on the same board square | | Not run |
| Pinned spectator during live updates | Pin a historical spectator position, open a temporary engine line, and wait for multiple stream updates | Historical source and hypothetical branch remain unchanged; background updates do not move focus or repeat speech | | Not run |
| Follow Live and preview invalidation | Follow live while a new confirmed position arrives, then explicitly return to live after pinning | Follow mode shows the newest confirmed position; explicit source navigation clears an origin-bound preview once | | Not run |
| Shared analysis lifecycle | Start a branch search, replace it with a second request, cancel the second request, then close the workspace | Only current authorized results render; cancellation and close stop owned work without orphan callbacks | | Not run |
| Reuse and rapid queries | With real Stockfish, start Z then press V five times and G five times; repeat requests for a completed result | One compatible search serves queries; no obsolete speech backlog; candidate availability is preserved | | Not run on current branch package |
| Automatic speech policy | Set automatic announcements Off, enable Z in a branch, and allow the result to complete; then press V and G | No unsolicited evaluation; explicit questions answer; provisional data is labeled only when explicitly requested | | Not run on current branch package |
| Preview target and restoration | Open Alt+1, advance four moves, request V and G, then Escape | Answers describe the inspected position; Escape restores the source/branch cursor and square focus | | Not run on current branch package |
| Focused-square tactical inspection | With automatic analysis off, press Shift+O on occupied, empty, king and selected-piece destination squares; repeat quickly on one square | Correct local concise/detailed facts; no engine request, board/cursor/focus change; selected destination describes only a legal move | Partial live check 2026-12-13: on empty E4 in an engine preview, quick repeated Shift+O spoke `E 4 is empty and uncontrolled.` followed by detailed controller counts. Displayed FEN, preview cursor, focus, mode, engine result and active engine request stayed unchanged. Occupied, king, and selected-destination feedback remain to be checked live. | Partial |
| Typed move transition | Type a legal SAN/UCI move in eligible View and from a candidate preview; then type an illegal move in View | Legal input enters Analyze and edits only the hypothetical branch, preserving source history; invalid input leaves View and branch untouched; preview copies only its inspected prefix | `test_board_workspace.py` | Not run on current branch package |
| Local inspection and line-cursor processing time | Run `python scripts/benchmark_square_inspection.py` | Measure command creation, chess facts, formatting, candidate activation, variation navigation and preview restoration separately from screen-reader speech | Script run on the initial position, 1,000 samples/case: occupied concise 0.0332 ms median / 0.0394 ms p95; occupied detailed 0.0425 / 0.0480 ms; empty concise 0.5023 / 0.7461 ms; selected legal destination 0.4693 / 0.5609 ms. Engine-line core: candidate activation 0.0185 / 0.0206 ms; next move 0.0266 / 0.0314 ms; cursor restoration 0.0002 / 0.0003 ms. UI rendering, key dispatch, NVDA speech and engine searches excluded. | Pass for measured local computation targets; full NVDA latency not measured |
| Context command | Type `context` while viewing source, preview and Analyze branch; open F1 help | Each report identifies the displayed mode and position without moving it or starting a search; help lists the command | `test_commands.py`, `test_command_reference.py` | Not run on current branch package |
| Shift+G transitions and move announcement | In eligible View, preview, Analyze and Play contexts, press Shift+G with completed, pending, unavailable and cached results | One authorized move at most; View/preview creates only a hypothetical continuation after a completed result; every applied branch move is named from its validated `MoveRecord`; Play remains owned by the game session | Partial live check 2026-12-13: in a preview after Nf3, Shift+G materialized the inspected prefix and applied exactly Black Nf6. Analyze showed the branch after two plies while the original source stayed at its initial FEN. It spoke `Analyze mode.` then `Black knight from g8 to f6.` A follow-up found cached Analyze results announced only a generic success message; both workspace and spectator cached paths now use shared move-result presentation and hypothetical-move sound feedback. `test_shift_g_with_cached_branch_result_announces_the_applied_move` covers both paths. Pending/unavailable and Play policy cases remain automated. | Partial |
| Z in Analyze with a compatible cached result | Turn Z on and off at an analyzed hypothetical branch | Automatic analysis preference remains independent of current search activity and does not replace the branch | Live 2026-12-13: from Analyze with a completed compatible result and no active search, Z enabled branch automatic analysis (`branch_analysis_auto_enabled=True`, no new search ID), preserving branch FEN and mode; a second Z disabled it. | Pass |
| Live variation retention | Open a candidate in a followed broadcast, receive multiple live updates, then return to live | Preview and branch remain stable; live return reaches newest confirmed position; clock updates do not restart analysis | | Not run on current branch package |
| Close during calculation | Start a long search, navigate rapidly, close, then reopen the activity | No UI freeze, stale speech, invalid callback, or orphan engine process | | Not run on current branch package |

## Speech feedback audit — current implementation

Unit tests pin every wording and numbering rule. Live checks below must be recorded against the installed package; set NVDA's punctuation level to none, then some, then all and confirm the chess information stays understandable.

| Scenario | Action | Expected focus/speech | Observed text and focus name/role | Pass |
| --- | --- | --- | --- | --- |
| Black to move engine root | Analyze a position with Black to move, then open the move list with `readline` | The first line move names Black and the real move number | NVDA 2026.3.1 via the MCP bridge on the fifth-audit build: rooted after White's `e4`, the document's current line began `1. Black pawn to e5`, `2. White knight to f3` | Yes |
| Line starting at move 25 | Analyze a late position, run `best 1` and `readline details` | Move 25 is preserved in speech and in the document | | Not run |
| Castling and promotion in a line | Analyze a position where the engine suggests castling, then one with promotion | "White castles kingside" and "White pawn ... becomes a queen" are spoken | | Not run |
| En passant | Play an en passant capture and type `l` | "captures the black pawn en passant on d6" is spoken once | | Not run |
| Ambiguous knight move | In a position with two knights able to reach one square, make the move and type `l` | The description includes the originating square and matches `readline` history | | Not run |
| Ambiguous pawn capture | In a position where two pawns can capture the same square, capture with each and type `l` | Each says "Black pawn from c5 captures ..." versus "from e5", so the capturing pawn is unambiguous | | Not run |
| Check is said once | Deliver a check, then a checkmate | "check" or "Checkmate. ... End of game." is spoken once, not twice | | Not run |
| Same move different features | Compare the board summary, `l`, `prev`/`next` history and `readline` for one game | All name the same color, piece and move number | | Not run |
| Spectator variation last move | Watch a game, open an engine line, step into it, then type `l` and `c` | Last move and capture describe the displayed variation position, not the live game | | Not run |
| Duplicate move confirmation | In an online game, submit a move whose UCI text occurred earlier | The confirmation names the submitted move and its own move number | | Not run |
| Clock under several thresholds | Let the clock jump from 70 seconds to 8 seconds | "White has 8 seconds remaining." is spoken once; no earlier threshold is announced | | Not run |
| Friendly engine error | Point the engine at a missing executable and request analysis | A short explanation is spoken; no path or exception text reaches speech | | Not run |
| Priority and interruption | Request `l` while exploration progress is being announced | The query is spoken immediately and not suppressed as background speech | | Not run |

## Interaction and presentation consolidation — pending installed-build checks

Automated projection and contract tests cover the state rules below. Record installed-package NVDA results here when the next manual run is available.

Status 2026-12-07: NVDA 2026.3.1 is running `accessibleLichess` from the normal per-user add-on directory. The fixed build was copied into that directory and NVDA was restarted before the live regression check below.

Live regression check 2026-12-07 after installing the fixed build and restarting NVDA: Review & Analyze, New offline game, Settings, Watch Live and Official broadcasts all opened. The earlier activity-launch failure (`AttributeError: 'function' object has no attribute 'can_previous'`) came from reading `BoardWorkspaceSession.history_state` as data while it was a method; the installed fixed build exposes it as a property. No `accessibleLichess` ERROR records appeared in the NVDA log after the restart.

| Scenario | Action | Expected focus/speech | Automated coverage | Pass |
| --- | --- | --- | --- | --- |
| Activity launch regression | Open Review & Analyze, New offline game, Settings, Watch Live and Official broadcasts | Each activity opens without a traceback; focus lands on a meaningful control | `test_board_workspace.py::test_history_state_is_a_property_projection_of_the_navigator` | Pass (live 2026-12-07) |
| Engine opponent | Start a New offline game against the engine as Black | Engine makes a legal first move and speaks a natural move description | `test_engine_opponent.py` | Pass (live 2026-12-07): Stockfish played Nf3; after Black played e5 it replied Nxe5 with capture wording |
| Engine-line selection after analysis | Run Analyze current position, select the first candidate, then press Alt+1 | The selected line opens in preview and announces its moves; native line controls are reachable above the candidate list | `test_engine_line_controls.py`, `test_shared_ui_helpers.py` | Pass (live 2026-12-07): Alt+1 speaks the summary once; "Previous engine move" is hidden at ply 0; the native "Next engine move" button is at top 726, receives focus, and Enter speaks "Position 1 of 12 in this engine line. White knight from g1 to f3." |
| History without a navigator | Open a source with no review history and use Page Up / Shift+A | History controls are disabled and the navigation attempt explains that Undo is the available action | `test_history_controls.py` | Automated only; live button-state confirmation pending |
| Finished offline game | Finish or resign an offline game | Resign and undo are disabled; Save stays available for a played game | `test_game_control_projection.py`, `test_interaction_projection_contracts.py` | Not run |
| Engine opponent failure | Make the engine-opponent search fail | Retry appears; focus is not stranded if it was on Retry when it hid | `test_game_control_projection.py` | Not run |
| Save in progress | Save a PGN and immediately Tab back to Save | Save is disabled until the worker finishes | `test_operation_coordinator.py`, `test_game_control_projection.py` | Not run |
| Online game controls | Open an online game, then finish it | Draw/resign controls appear only while active; Accept/Decline only for an opponent offer | `test_online_control_projection.py` | Not run |
| Challenge selection | Select incoming, then outgoing challenges | Accept/Decline enable only for incoming; Cancel only for outgoing | `test_online_control_projection.py` | Not run |
| Engine-line boundaries | Select a line and step to its start and end | Preview controls appear only with a line; each boundary disables its direction | `test_engine_line_controls.py` | Not run |
| Stop analysis state | Start analysis, let it complete, then stop automatic analysis | Stop is hidden when no cancellable work exists and shown/enabled while analysis or automatic analysis is active | `test_engine_analysis_controls.py` | Pass (live 2026-12-07): Stop analysis is absent at idle, appears enabled while analysis is running, stays available after the result because automatic analysis remains enabled, and disappears after activation. |
| History boundaries | Navigate to first and latest positions | First/Previous and Next/Latest disable at their boundaries | `test_history_controls.py` | Not run |
| Settings activity | Open Settings and press board shortcuts | Board is hidden; board shortcuts are inactive; F1 and Escape still work; returning restores focus | `test_activity_state.py` | Pass (live 2026-12-07): no board square was exposed, Shift+D changed nothing, F1 opened ChessBeacon Help, Escape returned to Settings and then to the menu with focus on the Settings item |
| Rejected command | Enter `line 2>1(40)` | Error names the value and recovery example; text remains editable | `test_commands.py`, `test_ui_presentation_boundaries.py` | Pass (live 2026-12-07): text stayed `line 2>1(40)`; NVDA spoke "Requested 40 plies, but line and nextline allow 1 to 20. Try line 2>1(4)." |
| Contextual help | Press Command help; enter `help`, `help line`, `help all`, `help pieces`, `help navigaton` | Topics, shortcuts and examples are spoken; command-name aliases resolve to their topic; typo suggests navigation | `test_command_reference.py` | Pass for Command help (live 2026-12-07): `help` listed all topics. `help pieces` spoke "Board inspection. Focus squares, list pieces by type, or scan a rank or file. Examples: b e4, board e4, p k, pieces, s e, scan e." |
| Five branch alternatives | Create five root alternatives, type `branch`, then `branch 5` | All five are numbered naturally and selectable | `test_board_workspace.py` | Not run |

## Broadcast browser refactor acceptance — installed build, 2026-12-08

Installed artifact was rebuilt from local `main`, invoked through PowerShell, and installed after the authenticated-discovery and default-round-selection fixes. SHA-256: `1A47475C05819A57B371F8DF38FB66E8412C5CB1832826933EAE552B464DB100`. NVDA 2026.3.1 restarted after installation; MCP reported exactly one `accessibleLichess` instance running from `%APPDATA%\nvda\addons\accessibleLichess`. The bridge reported zero NVDA errors. Before this rebuild, a native log scan examined 25,300 records and found zero add-on WARNING/ERROR/CRITICAL records. After this rebuild, opening Official broadcasts left public discovery at “Loading broadcast discovery in the background…” during the observed window; the newly restarted NVDA session was signed out and no add-on errors were logged. This is partial live evidence, not a full accessibility sign-off. NVDA MCP observed the event list item as a `LISTITEM` with the name “8th Yerevan Open Tournament, 9 rounds”; the new quick-command edit and action buttons were named and focusable.

| Scenario | Acceptance check | Result |
| --- | --- | --- |
| Public discovery | Open broadcasts while signed out | Pass: browser opened; public list loaded 100 events; account status said “Not connected.” |
| Local event filter | Filter text, then clear it | Pass: “yerevan open” reduced the list to 1 of 100; clearing restored 100. The page stayed open. |
| Event status filters | Select Live, Upcoming and Completed; restore All | Pass: Live showed 9, Upcoming 88, Completed showed no matches; All restored the public list. |
| New control accessibility | Inspect quick command, Recently watched and Event details | Pass: controls had accessible names and were focusable buttons/edit fields. |
| Broadcast command | Run `events upcoming` with Enter | Pass: status control changed to Upcoming and visible list count updated. |
| Startup/log regression | Install, restart NVDA, open Official broadcasts | Pass: add-on loaded; MCP error count remained zero; NVDA log search returned zero accessibleLichess ERROR/CRITICAL records. |
| Default round action | Open an event with a default round | Regression test confirmed that the default round is now highlighted in controller state and enables the Load selected round games action; the rebuilt package is installed. Live repeat could not proceed because public discovery stayed loading after restart. |
| Remote search and pagination | Sign in, search, page after editing the query | Partial: before the final default-round fix, installed build `3207E615…` returned 20 of 20 results for `world chess championship` on page 1, confirming authenticated remote search. A subsequent `unrelated` query remained at “Loading broadcast discovery in the background…” for more than 40 seconds; NVDA logged no add-on warning/error. Pagination after editing the query remains unverified. |
| Preview details and `study:read` | Open a remote preview and retrieve complete event/round details | Not run: requires an authenticated account. |
| Hierarchical navigation | Enter Events/Rounds/Games and return with Escape, Alt+Left and Back | Not run: opening round details requires authentication in this session. |
| Round/game filtering | Filter round names and players while preserving the round | Not run: requires authenticated round details. |
| Live round and retry | Receive confirmed moves, retry, preserve history | Not run: requires an authenticated live round. |
| Completed round | Review a completed broadcast without a persistent stream | Not run: requires authenticated round details. |
| Game details and PGN export | Inspect metadata; export multiple PGNs atomically | Not run: requires authenticated round details and a chosen save path. |
| Return from game | Return to the same selected game and round | Not run on the rebuilt artifact. A prior installed build loaded live game `CGzsDd3j`; that result predates this artifact. |
| Speech and custom starts | Verify no background chatter and Black-to-move move numbering | Not run: current observation was structural; no audio transcript was captured. |
| Fair play | Verify read-only spectator and account-wide engine policy | Automated policy tests passed; live account transition not run. |
| Account transitions | Switch accounts, reconnect, test authorization expiry | Partial: existing account connected as `adish2026`; account switching and authorization expiry were not tested. |
| Shutdown with pending request | Close during pending work; verify no orphaned resources | Restart after install passed; pending-request shutdown was not exercised. |

## Remote clock synchronization acceptance — 2026-12-08 implementation

The shared clock implementation adds a read-only two-sample broadcast probe and deterministic fake-monotonic tests. Installed acceptance below is for the built package; do not start a real game or submit moves. Use an existing public broadcast or spectator game and record Speech Viewer output separately from audible NVDA output.

| Scenario | Action | Expected result | Observed result | Pass |
| --- | --- | --- | --- | --- |
| Broadcast countdown | Open an ongoing official broadcast; read `T`, wait 10 seconds, read `T` again | Estimated running side decreases; the other side stays fixed | Pending installed package test | |
| Clock without board redraw | Start/inspect engine analysis, then wait for clock refresh | Board cursor, engine line/result, focus and variation stay unchanged | Headless semantic tests pass; installed test pending | |
| Historical clock | Load PGN with `%clk`, review a recorded ply, press `T`, then type `clock live` | Historical time is fixed and labeled; live time is separately identified | Parser tests pass; installed test pending | |
| Return and sync | Review history, use `live`, then `sync` | Board returns to latest received position; status says following/connected as applicable | Existing command tests pass; installed test pending | |
| Public spectator limitation | Press `T` on Watch Live | Rounded, delayed reading is identified as estimated; no exact running-side claim | Pending installed package test | |
| Connection loss | Interrupt and restore the public stream under controlled conditions | Last reading is marked stale; replayed duplicate does not reset baseline | Headless lifecycle tests pass; installed test pending | |
| Clock query/focus | Press `T`, then `clock live` from command input | Useful speech; focus stays on originating board square or field; no repeated tick speech | Pending installed package test | |
| Low-time alert | Use a test environment with the user's fresh clock below 60/30/10 seconds | Each configured own-clock threshold alerts once; spectator estimates do not generate alerts | Tracker unit tests pass; installed test pending | |

## Puzzle training acceptance — installed build, 2026-12-14

Installed `accessibleLichess-0.1.0.nvda-addon` in NVDA 2026.3.1 and restarted
NVDA. MCP reported the add-on running with zero errors. The Puzzles activity
opened and loaded daily puzzle `KzuXs`; the board exposed labeled square
buttons with piece names. On the puzzle's initial position, **L** spoke
“Last move: Black king from c6 to d7,” matching Lichess's `lastMove` and game
PGN. This confirms the launch-time last-move color and square for that puzzle.
The rows marked Pending still require manual NVDA validation; unit tests do not
replace these checks.

| Scenario | Action | Expected result | Observed result | Pass |
| --- | --- | --- | --- | --- |
| Puzzle board opens | Open Puzzles and load daily puzzle `KzuXs` | A labeled 64-square board appears with initial focus on the side to move; piece names are present in square labels | Live 2026-12-14: board appeared; MCP exposed labeled square buttons and piece names; initial focus was A2, a white pawn | Pass |
| Launch last move | Press **L** immediately after puzzle load | Announce the preceding game move with the correct moving color and squares | Live 2026-12-14: “Last move: Black king from c6 to d7,” matching API `lastMove` and PGN | Pass |
| View navigation and reports | Use arrows, **F**, **O**, **C**, **M**, **Shift+M**, piece cycling, **Ctrl+F**, and command input **I** | View-mode square navigation and shared inspection/speech are available; engine commands are absent; text controls retain normal typing | Automated command/navigation coverage exists; installed NVDA run pending | Pending |
| Solve and feedback | Enter a correct move, an incorrect legal move, and an illegal move; retry, request hint, reveal solution | Correct move advances and speaks shared move feedback; legal mistake is recorded without changing position; illegal move is rejected; assistance marks practice | Automated puzzle-session tests exist; installed NVDA run pending | Pending |
| Orientation and focus | Flip orientation and repeat edge navigation, wrong/correct moves, Retry, Escape and return | Spatial arrows follow displayed orientation; focus remains useful and is restored on return | Automated state coverage exists; installed NVDA run pending | Pending |
| Special moves | Solve positions requiring castling, en passant, check/capture and all promotion choices using UCI | Legal moves are accepted and spoken correctly; promotion choice follows entered UCI | Core legality uses python-chess; installed NVDA run pending | Pending |
| Personalized result | Complete one independent personalized attempt and inspect Lichess-confirmed result | Submit once; speak a rating change only when confirmed; assisted/retried practice is not rated again | No personalized result was submitted during installed smoke run | Pending |
| Review handoff and fair play | Open Review & Analyze and return; with an active competitive game, attempt engine analysis | Puzzle context/focus returns; shared account policy blocks engine assistance during active play | Automated policy and workspace tests pass; active-game NVDA scenario pending | Pending |
| Offline and Racer paths | Select an imported CSV puzzle; create a Puzzle Racer and follow the official handoff | Offline outcomes remain local; Racer opens the Lichess race page for join/start | Not exercised in installed smoke run | Pending |
| Pending work and shutdown | Close the activity while a request is pending, then reopen | No stale speech, leaked work or corrupted puzzle state | Generation-fence and lifecycle tests exist; installed NVDA scenario pending | Pending |
