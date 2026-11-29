# Roadmap

## M0 — offline foundation

Implemented scope: standard chess position, square inspection/navigation, legal move listing, orientation, FEN, PGN review, accessible NVDA dialog, fair-play capability policy boundary and mocked public Lichess user lookup.

## M1 — online standard chess

Implemented: optional Lichess OAuth with PKCE and Windows Credential Manager storage, authenticated Board API client, account/game streams with reconnect and cooldown behavior, direct challenges, ongoing-game resume, server-authoritative standard chess moves and clocks, draw/resign actions, and completed game import/save. Session snapshots are applied on the UI timer, account-level active games gate engine analysis, reconnect revisions stay monotonic, and authoritative move history supports capture announcements and a separate review cursor. Engine recommendations remain denied while any competitive game is active. The ChessBeacon navigation shell now has a main menu, persistent activity workspace, Play Online account sign-in/sign-out controls, and offline/review/settings pages. Automated tests use mocked HTTP and stream responses. The installed NVDA menu/account/offline-preservation flow and real account refresh/sign-in/sign-out were tested on 2026-11-29; live online move acceptance remains outstanding because no active game was available. See [UI navigation](ui_navigation.md) and the [Lichess keyboard compatibility matrix](lichess_keyboard_compatibility.md) for supported and unsupported shortcuts and typed commands.

Watch Live lists current Arena tournaments from Lichess and the currently started games in a selected tournament, then opens standard chess games in the public read-only spectator viewer. Other variants remain listed but cannot be opened in this standard-board viewer. History navigation, Home/End return positions, and engine analysis of other users' games are available while the user's own account has no active competitive game. Installed NVDA acceptance confirmed tournament/game discovery, a connected public spectator stream, PGN history, previous-move review, and Home return on 2026-11-29. Engine search results still need a configured UCI executable for manual acceptance.

Not implemented in this phase: matchmaking, broad completed-game browsing UI, abort/claim-victory controls, and official broadcast discovery or round viewing.

## M2 — live broadcast reader

Implement read-only official broadcast tournament and round discovery plus a PGN stream workflow. The official-broadcast index is public, while round details/export and streaming use the Broadcasts API contract. Keep this distinct from the Arena tournament game browser in Watch Live. Parse streaming PGN updates without blocking NVDA's main thread, and support cancellation/reconnect without duplicate move announcements. Add stream lifecycle integration tests before exposing broadcast mode in the dialog.

## M3 — local engine analysis

Implemented: optional external UCI engine configuration, asynchronous local analysis, three-line MultiPV by default, search controls, cancellation, PV navigation on a temporary board, and controller-level fair-play checks. Analysis is available for offline positions, completed-game review, and read-only public spectator positions. The account-wide competitive-game guard applies in every context. See [engine integration](engine_integration.md).

## Later

Puzzle/training mode, opening explorer, cloud evaluations, and an optional MCP adapter may follow. Active competitive play must continue to deny engine/AI/external evaluations at the controller/service boundary. Engine analysis is not exposed to an online game context.
