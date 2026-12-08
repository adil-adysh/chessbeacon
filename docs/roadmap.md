# Roadmap

## M0 — offline foundation

Implemented scope: standard chess position, square inspection/navigation, legal move listing, orientation, FEN, PGN review, accessible NVDA dialog, fair-play capability policy boundary and mocked public Lichess user lookup.

## M1 — online standard chess

Implemented: optional Lichess OAuth with PKCE and Windows Credential Manager storage, authenticated Board API client, account/game streams with reconnect and cooldown behavior, direct challenges, ongoing-game resume, server-authoritative standard chess moves and clocks, draw/resign actions, and completed game import/save. Session snapshots are applied on the UI timer, account-level active games gate engine analysis, reconnect revisions stay monotonic, and authoritative move history supports capture announcements and a separate review cursor. Engine recommendations remain denied while any competitive game is active. The ChessBeacon navigation shell now has a main menu, persistent activity workspace, Play Online account sign-in/sign-out controls, and offline/review/settings pages. Automated tests use mocked HTTP and stream responses. The installed NVDA menu/account/offline-preservation flow and real account refresh/sign-in/sign-out were tested on 2026-11-29; live online move acceptance remains outstanding because no active game was available. See [UI navigation](ui_navigation.md) and the [Lichess keyboard compatibility matrix](lichess_keyboard_compatibility.md) for supported and unsupported shortcuts and typed commands.

Watch Live lists current Arena tournaments from Lichess and the currently started games in a selected tournament, then opens standard chess games in the public read-only spectator viewer. Other variants remain listed but cannot be opened in this standard-board viewer. History navigation, Home/End return positions, and engine analysis of other users' games are available while the user's own account has no active competitive game. Installed NVDA acceptance confirmed tournament/game discovery, a connected public spectator stream, PGN history, previous-move review, and Home return on 2026-11-29. Engine search results still need a configured UCI executable for manual acceptance.

Not implemented in this phase: matchmaking, abort/claim-victory controls, and public puzzles.

## M2 — live broadcast reader

Official broadcasts have a separate browser with public event discovery, local filtering and status/sort options, paged authenticated search, full event and round detail reads, round/player filters, completed-round PGN loading, a cancellable live PGN stream and read-only move history. Live positions update from complete validated PGNs off the UI thread; the round session owns event draining, generation fencing, correction reconciliation and cooldown scheduling. Retry preserves confirmed games, account changes retire authenticated streams, and search results retain server pagination metadata. Native list adapters preserve stable row identities and selection; previous/next game buttons follow the visible filtered order. Direct Lichess URLs, bounded recently watched identities, typed broadcast commands and on-demand tournament details are available. The composition root injects network/session dependencies; the dialog timer projects session snapshots and forwards user actions. Installed NVDA acceptance is recorded separately in the manual checklist.

## M3 — local engine analysis

Implemented: optional external UCI engine configuration, asynchronous local analysis, three-line MultiPV by default, search controls, cancellation, PV navigation on a temporary board, and controller-level fair-play checks. Analysis is available for offline positions, completed-game review, and read-only public spectator positions. The account-wide competitive-game guard applies in every context. See [engine integration](engine_integration.md).

## M4 — interaction and presentation consolidation

Implemented on the interaction audit branch: pure presentation projections for offline, online, challenge, history, engine-line, engine-analysis and game-clock controls; shared board-grid, clock, focus, engine-line and command-help components; activity-specific settings isolation; command input retention, arbitrary branch/line selection, contextual help and friendly errors; operation-coordinator save state; and one displayed-position precedence rule for both board workspaces. The manual checklist records the remaining installed-build NVDA acceptance scenarios; those checks have not been claimed from automated tests alone.

## Later

Puzzle/training mode, opening explorer, cloud evaluations, and an optional MCP adapter may follow. Active competitive play must continue to deny engine/AI/external evaluations at the controller/service boundary. Engine analysis is not exposed to an online game context.
