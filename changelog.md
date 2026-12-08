## 0.1.0

- Initial M0 foundation: offline board, PGN review, accessible navigation and public API client.
- Refactored official broadcast browsing around typed event, round and game state, stable selection, paged discovery, accessible filters, and separate read-only game viewing.
- Added round-session ownership for live updates, retries, confirmed-history preservation, stale-correction rejection and cooldown scheduling.
- Added direct broadcast URLs, typed browser commands, bounded recently watched preferences, and on-demand event and game details.
- Kept authenticated broadcast operations behind the existing PKCE flow and Lichess `study:read` authorization.
