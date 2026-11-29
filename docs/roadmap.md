# Roadmap

## M0 — offline foundation

Implemented scope: standard chess position, square inspection/navigation, legal move listing, orientation, FEN, PGN review, accessible NVDA dialog, fair-play capability policy boundary and mocked public Lichess user lookup.

## M1 — live broadcast reader

Implement a read-only broadcast discovery and PGN stream workflow. The public official-broadcast index is unauthenticated NDJSON, but the current OpenAPI marks individual round PGN export and live PGN streaming as requiring OAuth `study:read`. Keep offline chess and the public metadata index account-free; explain that live PGN access needs authorization unless Lichess changes the endpoint contract or another public source is verified. Parse streaming PGN updates without blocking NVDA's main thread, and support cancellation/reconnect without duplicate move announcements. Add stream lifecycle integration tests before exposing broadcast mode in the dialog.

## Later

OAuth/account support, online play, puzzle/training mode, opening explorer, cloud evaluations, engine analysis for allowed contexts, and an optional MCP adapter may follow. Active competitive play must continue to deny engine/AI/external evaluations at the controller/service boundary.
