# Roadmap

## M0 — offline foundation

Implemented scope: standard chess position, square inspection/navigation, legal move listing, orientation, FEN, PGN review, accessible NVDA dialog, fair-play capability policy boundary and mocked public Lichess user lookup.

## M1 — online standard chess

Implemented: optional Lichess OAuth with PKCE and Windows Credential Manager storage, authenticated Board API client, account/game streams with reconnect and cooldown behavior, direct challenges, ongoing-game resume, server-authoritative standard chess moves and clocks, draw/resign actions, and completed game import/save. Session snapshots are applied on the UI timer, account-level active games gate engine analysis, reconnect revisions stay monotonic, and authoritative move history supports capture announcements and a separate review cursor. Engine recommendations remain denied while any competitive game is active. The ChessBeacon navigation shell now has a main menu, persistent activity workspace, Play Online account sign-in/sign-out controls, and offline/review/settings pages. Automated tests use mocked HTTP and stream responses. The installed NVDA menu/account/offline-preservation flow and real account refresh/sign-in/sign-out were tested on 2026-11-29; live online move acceptance remains outstanding because no active game was available. See [UI navigation](ui_navigation.md) and the [Lichess keyboard compatibility matrix](lichess_keyboard_compatibility.md) for supported and unsupported shortcuts and typed commands.

Not implemented in this phase: matchmaking, broad completed-game browsing UI, abort/claim-victory controls, and read-only broadcast spectating.

## M2 — live broadcast reader

Implement a read-only broadcast discovery and PGN stream workflow. The public official-broadcast index is unauthenticated NDJSON, but the current OpenAPI marks individual round PGN export and live PGN streaming as requiring OAuth `study:read`. Keep offline chess and the public metadata index account-free; explain that live PGN access needs authorization unless Lichess changes the endpoint contract or another public source is verified. Parse streaming PGN updates without blocking NVDA's main thread, and support cancellation/reconnect without duplicate move announcements. Add stream lifecycle integration tests before exposing broadcast mode in the dialog.

## M3 — local engine analysis

Implemented: optional external UCI engine configuration, asynchronous local analysis, three-line MultiPV by default, search controls, cancellation, PV navigation on a temporary board, and controller-level fair-play checks. Analysis is available for offline positions and completed-game review only. See [engine integration](engine_integration.md).

## Later

Puzzle/training mode, opening explorer, cloud evaluations, and an optional MCP adapter may follow. Active competitive play must continue to deny engine/AI/external evaluations at the controller/service boundary. Engine analysis is not exposed to an online game context.
