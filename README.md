# YT Music — ad-free, Spotify-style web player

A self-hosted music app that streams from **YouTube Music** with **no ads**:
Spotify-style dark UI, search, artists/albums/playlists, a local library
(liked songs + playlists + history), queue, shuffle/repeat, sleep timer and
keyboard shortcuts.

No ads because it never touches the YouTube *player* — the backend resolves the
direct **audio-only stream URL** (Opus/AAC) with [yt-dlp] and proxies it to the
browser with HTTP Range support, so seeking works instantly.

## Stack

- **Python**: FastAPI + Jinja2 + htmx (pages swap without losing the player),
  [ytmusicapi] for the YouTube Music data, [yt-dlp] for ad-free stream URLs,
  SQLite for the local library, Tailwind CSS v4 (standalone CLI — no npm),
  account auth with stdlib `hashlib.scrypt` + signed session cookies.

## Users

Everyone gets their own **liked songs, playlists and history** — search
results and stream URLs are shared caches, so YouTube is only hit once.

- First start shows a setup screen: **the first account created inherits the
  existing library** (it becomes user id 1).
- New people sign up via `/register` (open on a trusted LAN); passwords are
  scrypt-hashed, sessions are HMAC-signed cookies (30 days), secret in
  `secret.key` (gitignored).
- Changing your password or display name: sidebar → gear icon (`/settings`).
- Deleting a user row in SQLite cascades their whole library away.
- If you expose the app beyond your LAN, put HTTPS in front (Caddy/Tailscale)
  so the session cookie travels encrypted.

## Run

```bash
uv sync                          # install deps
# build the CSS once (or add --watch while developing):
tailwindcss -i app/static/input.css -o app/static/tailwind.css --minify

uv run serve                     # http://127.0.0.1:8090
```

The data lives in `data.db` next to `pyproject.toml` (created automatically).

## Features

- **Installable PWA** — in Chrome/Edge/Brave open http://127.0.0.1:8090 and click
  the *Install* icon in the address bar (or menu → *Install app*); on Android
  use Chrome's ⋮ menu. It launches as a standalone window with its own icon,
  taskbar entry and an offline fallback page. (On iOS Safari: *Share → Add to
  Home Screen*.)

| Area | What you get |
|---|---|
| Browse | Home with browse rows from YT Music, artist / album / playlist pages |
| Search | Songs, videos, albums, artists, playlists — top result highlighted |
| Player | Persistent bottom bar, queue panel, shuffle, repeat (off/all/one), seek bar, volume, Media Session (OS media keys) |
| Library | Per-account liked songs, your own playlists (create / add / remove / delete), recently played |
| Accounts | First-run setup, sign in/out, open sign-up, password + display name settings |
| Extras | Sleep timer (15–120 min), toasts for unavailable tracks, auto-skip on failure |

### Keyboard shortcuts

| Key | Action |
|---|---|
| `Space` | Play / pause |
| `←` / `→` | Seek ∓5s |
| `↑` / `↓` | Volume |
| `n` / `p` (`j` / `b`) | Next / previous track |
| `s` / `r` | Shuffle / repeat mode |
| `q` | Toggle queue panel |
| `/` | Jump to search |
| `Esc` | Close dialog / blur input |

## How it works

```
Browser ── htmx ──> FastAPI pages ── ytmusicapi ──> YouTube Music (data)
   │                    │
   │  <audio src>       └── /api/stream/{videoId}
   └─────────────────────> yt-dlp resolves Opus URL (cached 3 h)
                           proxied with Range support (seeking)
```

- Stream URLs are IP-bound and expire, so they are resolved **server-side** and
  cached in memory for 3 h; the browser only ever talks to your server.
- Search results are cached ~15 min, browse data ~30–60 min to stay friendly
  to YouTube's rate limits.

## Layout

```
app/
  main.py       FastAPI app: pages + JSON APIs + auth middleware
  auth.py       scrypt password hashes, signed session cookies
  ytm.py        ytmusicapi wrapper: TTL cache, shape normalization, stream resolve
  stream.py     Range-aware audio proxy
  db.py         SQLite: users, favorites, playlists, history (all per user)
  templates/    Jinja2 + htmx templates (base holds the persistent player)
  static/       app.js (player/queue/shortcuts) + Tailwind CSS
```

## Notes & troubleshooting

- **A track won't play** → it may be age/region-locked; the app skips it with a
  toast. Try again later or search for another version.
- **Streams suddenly break everywhere** → YouTube rotated its player
  signatures; update the resolver: `uv lock --upgrade-package yt-dlp && uv sync`
  and restart.
- **After a code update the app looks stale** → the service worker caches the
  UI shell; bump `VERSION` at the top of `app/static/sw.js` (e.g. `ytm-v2`) and
  hard-reload once.
- Data source is unauthenticated YouTube Music; your Google account is not
  required. (Account sync of real YT Music libraries is a possible future add-on.)

[yt-dlp]: https://github.com/yt-dlp/yt-dlp
[ytmusicapi]: https://github.com/reconhub/ytmusicapi
