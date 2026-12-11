# YT Music — ad-free, Spotify-style web player

A self-hosted music app that streams from **YouTube Music** with **no ads**:
Spotify-style dark UI, search, artists/albums/playlists, a local library
(liked songs + playlists + history), queue, shuffle/repeat, sleep timer and
keyboard shortcuts.

No ads because it never touches the YouTube *player* — the backend resolves the
direct **audio-only stream URL** (Opus/AAC) with [yt-dlp] and proxies it to the
browser with HTTP Range support, so seeking works instantly.

![YT Music home: Recently played grid with album art, sidebar with playlists, persistent player bar playing a track](docs/screenshot.png)

## Stack

- **Python**: FastAPI + Jinja2 + htmx (pages swap without losing the player),
  [ytmusicapi] for the YouTube Music data, [yt-dlp] for ad-free stream URLs,
  SQLite for the local library, Tailwind CSS v4 (standalone CLI — no npm),
  account auth with stdlib `hashlib.scrypt` + signed session cookies.

## Users

Everyone gets their own **liked songs, playlists and history** — search
results and stream URLs are shared caches, so YouTube is only hit once.

- First start shows a setup screen: **the first account created becomes the
  admin**, inherits the existing library, and gets user id 1.
- **No open sign-up** — the admin creates accounts (username + starting
  password) under Settings → User management, can reset anyone's password,
  grant/revoke admin, and delete users (their whole library cascades away).
- Passwords are scrypt-hashed, sessions are HMAC-signed cookies (30 days),
  secret in `secret.key` (gitignored). A deleted user's session dies instantly,
  and a **password change revokes all older logins** (the device that changed
  it stays signed in).
- Login attempts are throttled per IP (15 failures → 5-minute pause), and
  unknown usernames cannot be recognised from response timing.
- Changing your own password or display name: sidebar → gear icon (`/settings`).
- Protections: no self-delete, and the last admin cannot be demoted or deleted.
- If you expose the app beyond your LAN, put HTTPS in front (Caddy/Tailscale)
  so the session cookie travels encrypted.

## Run

```bash
uv sync                          # install deps
uv run serve                     # http://127.0.0.1:8090
                                 # host/port: YTM_HOST=0.0.0.0 YTM_PORT=9000 uv run serve
uv run --group dev pytest        # backend smoke tests (no network needed)
```

The compiled Tailwind CSS (`app/static/tailwind.css`) is committed, so a
clone just runs. Only after editing `input.css`/templates/`app.js`, rebuild
it with the Tailwind standalone CLI ([releases], no npm) and commit the
result: `tailwindcss -i app/static/input.css -o app/static/tailwind.css --minify`

The data lives in `data.db` next to `pyproject.toml` (created automatically);
`YTM_DATA_DIR=<dir>` moves `data.db` + `secret.key` there (the image uses that).

### Docker

```bash
docker compose up -d --build     # http://127.0.0.1:8090
```

The image needs nothing but Python — the Tailwind CSS is pre-built and
committed — and keeps `data.db` + `secret.key` in the `/data` volume, so they
survive rebuilds. The port is bound to 127.0.0.1 only — put a TLS reverse
proxy (Caddy/nginx) in front for remote use. After a `git pull`, the same
command updates everything (`--build` re-builds the image).

## Features

- **Installable PWA** — in Chrome/Edge/Brave open http://127.0.0.1:8090 and click
  the *Install* icon in the address bar (or menu → *Install app*); on Android
  use Chrome's ⋮ menu. It launches as a standalone window with its own icon,
  taskbar entry and an offline fallback page. (On iOS Safari: *Share → Add to
  Home Screen*.)

| Area | What you get |
|---|---|
| Browse | Home with browse rows from YT Music, artist / album / playlist pages; a /browse page with YT Music's moods & genre catalog (playlist grids per category); the green play button on any card — album, playlist, artist **or your own playlist** — starts it right away |
| Search | Songs, videos, albums, artists, playlists — top result highlighted |
| Player | Persistent bottom bar, queue panel, shuffle, repeat (off/all/one), seek bar, volume, Media Session (OS media keys); full-screen *Now playing* view (tap the bar's artwork) with artist link and radio start |
| Radio | 🔘 per track (and in Now playing): builds a similar-tracks queue; autoplay keeps playing similar tracks when any queue runs out |
| Library | Per-account liked songs, your own playlists (create / add / remove / delete; reorder tracks by dragging on desktop or with the ↑↓ buttons on phones), recently played + full history page with last-played times and play counts |
| Accounts | First-run setup (becomes admin), sign in/out, admin-managed users, password + display name settings |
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
| `f` | Reveal the playing track in the list on screen |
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
  Junk video ids are rejected before they ever reach YouTube or yt-dlp.
- TTL caches keep YouTube traffic low (search 15 min, detail pages 1 h,
  home rows 30 min, radio & mood catalog 6 h) with a bounded cache size, so
  a long-running server does not slowly fill memory.

## Layout

```
app/
  main.py       FastAPI app: pages + JSON APIs + auth middleware
  auth.py       scrypt password hashes, signed session cookies
  ytm.py        ytmusicapi wrapper: TTL cache, shape normalization, stream resolve
  stream.py     Range-aware audio proxy
  db.py         SQLite: users, favorites, playlists, history (all per user)
  templates/    Jinja2 + htmx templates (base holds the persistent player)
  static/       app.js (player/queue/shortcuts), sw.js (PWA shell + offline),
                Tailwind CSS
tests/          pytest smoke tests (auth, isolation, playlist APIs, guards)
Dockerfile      python:slim runtime with uv (Tailwind CSS ships pre-built)
compose.yaml    one-command deploy: port 127.0.0.1:8090 + named /data volume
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
[releases]: https://github.com/tailwindlabs/tailwindcss/releases
