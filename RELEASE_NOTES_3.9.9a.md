# Ripster 3.9.9a

## Security & Hardening
- Added WebSocket `Origin` validation on `/ws` connections (`ws_origin_allowed`).
- Restricted `/api/setup/*` and `/api/tools/*` routes to authenticated owner sessions.
- Added audio file extension allowlist and path-traversal checks in `/api/audio/play`.
- Removed `gamdl-cookies-path` from config-writable prefixes.
- Escaped quality strings in history lightbox rendering (`lightbox.js`).
- Configured Ed25519 public key (`PUBLIC_KEY_HEX`) for self-update signature verification.
- Updated dependencies (`fastapi<0.137`, `cryptography==50.0.2`) and `.dockerignore` exclusions.

## Apple Music, Qobuz & Reliability
- Added `my` storefront and arbitrary target storefront support in `apple_album_by_storefront`.
- Resolved per-storefront `?i=<track_id>` parameters when rewriting Apple Music single-track URLs across storefronts.
- Fixed Qobuz pool stream candidate resolution to log in email/password slots and skip 30-second sample streams.
- Fixed Qobuz subscription tier/expiry overview when an active pool slot exists alongside an expired primary slot.
- Added iTunes Search API fallback for Apple lyrics lookup when AMP search is rate-limited (429), and passed track IDs/ISRC from the player to `/api/lyrics`.
- Fixed `orpheus_spotify` settings sync (`codec_conversions`) so switching between OGG and MP3 does not trigger an OrpheusDL settings reset.
- Added POSIX process-tree cleanup support in headless reaper utilities.

## UI & Player
- Added Classic Glass theme render, cover-reactive full-screen geyser backdrop, square rounded player controls, and unified launch splash animation.
- Fixed release card context-menu "Copy link" on iOS Safari with a `textarea` + `execCommand` fallback.
