# Unreleased

- Add server-synchronized remote clock snapshots, conservative broadcast estimates, fixed historical `%clk` readings, `clock live`, source freshness labels, and own-clock low-time warnings.
- Preserve online and spectator analysis targets across clock-only and metadata-only updates, and avoid unnecessary live board redraws.
- Add shared asynchronous chess sounds, original generated WAV cues, custom sound-pack manifests, and accessible settings controls.
- Preserve spectator variations and branches while the confirmed live source advances; deduplicate confirmed move sounds and limit reconnect catch-up playback.

## 0.1.0

- Initial M0 foundation: offline board, PGN review, accessible navigation and public API client.
- Refactored official broadcast browsing around typed event, round and game state, stable selection, paged discovery, accessible filters, and separate read-only game viewing.
- Added round-session ownership for live updates, retries, confirmed-history preservation, stale-correction rejection and cooldown scheduling.
- Added direct broadcast URLs, typed browser commands, bounded recently watched preferences, and on-demand event and game details.
- Kept authenticated broadcast operations behind the existing PKCE flow and Lichess `study:read` authorization.
