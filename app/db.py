"""SQLite local library: users, favorites, playlists, history — per user."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import time
from pathlib import Path

# library + secret live here; containers point YTM_DATA_DIR at a volume
DATA_DIR = Path(os.environ.get("YTM_DATA_DIR") or Path(__file__).resolve().parent.parent)
DB_PATH = DATA_DIR / "data.db"
TRACK_COLS = ("video_id", "title", "artist", "album", "image", "duration")


@contextlib.contextmanager
def _con():
    """Connection that commits on success, rolls back on failure and ALWAYS
    closes (plain `with conn` commits but never closes)."""
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        with con:
            yield con
    finally:
        con.close()


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _con() as con:
        con.execute("PRAGMA journal_mode=WAL")  # reads and a writer can overlap
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                display_name TEXT DEFAULT '',
                pass_hash TEXT NOT NULL,
                is_admin INTEGER NOT NULL DEFAULT 0,
                session_epoch INTEGER NOT NULL DEFAULT 0,
                created_at REAL);
            CREATE TABLE IF NOT EXISTS favorites (
                video_id TEXT NOT NULL,
                user_id INTEGER NOT NULL DEFAULT 1 REFERENCES users(id) ON DELETE CASCADE,
                title TEXT DEFAULT '', artist TEXT DEFAULT '', album TEXT DEFAULT '',
                image TEXT, duration INTEGER, added_at REAL,
                PRIMARY KEY (user_id, video_id));
            CREATE TABLE IF NOT EXISTS playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL DEFAULT 1 REFERENCES users(id) ON DELETE CASCADE,
                name TEXT NOT NULL, created_at REAL);
            CREATE TABLE IF NOT EXISTS playlist_items (
                playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL DEFAULT 1,
                video_id TEXT NOT NULL,
                title TEXT DEFAULT '', artist TEXT DEFAULT '', album TEXT DEFAULT '',
                image TEXT, duration INTEGER, added_at REAL, position REAL,
                PRIMARY KEY (playlist_id, video_id));
            CREATE TABLE IF NOT EXISTS history (
                video_id TEXT NOT NULL,
                user_id INTEGER NOT NULL DEFAULT 1 REFERENCES users(id) ON DELETE CASCADE,
                title TEXT DEFAULT '', artist TEXT DEFAULT '', album TEXT DEFAULT '',
                image TEXT, duration INTEGER, played_at REAL, play_count INTEGER DEFAULT 1,
                PRIMARY KEY (user_id, video_id));
            """
        )
        _migrate(con)
        con.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_fav_user ON favorites(user_id, added_at);
            CREATE INDEX IF NOT EXISTS idx_hist_user ON history(user_id, played_at);
            CREATE INDEX IF NOT EXISTS idx_pl_user ON playlists(user_id, created_at);
            """
        )


def _migrate(con: sqlite3.Connection) -> None:
    """Migrate legacy single-user tables. Old rows become user 1, which is
    exactly the account created first. favorites/history need a full rebuild
    because their old PRIMARY KEY (video_id alone) must become (user_id, video_id)."""
    rebuilds = {
        "favorites": """
            CREATE TABLE {t}_new (
                video_id TEXT NOT NULL, user_id INTEGER NOT NULL DEFAULT 1 REFERENCES users(id) ON DELETE CASCADE,
                title TEXT DEFAULT '', artist TEXT DEFAULT '', album TEXT DEFAULT '',
                image TEXT, duration INTEGER, added_at REAL,
                PRIMARY KEY (user_id, video_id));
            INSERT INTO {t}_new (video_id, user_id, title, artist, album, image, duration, added_at)
                SELECT video_id, 1, title, artist, album, image, duration, added_at FROM {t};
        """,
        "history": """
            CREATE TABLE {t}_new (
                video_id TEXT NOT NULL, user_id INTEGER NOT NULL DEFAULT 1 REFERENCES users(id) ON DELETE CASCADE,
                title TEXT DEFAULT '', artist TEXT DEFAULT '', album TEXT DEFAULT '',
                image TEXT, duration INTEGER, played_at REAL, play_count INTEGER DEFAULT 1,
                PRIMARY KEY (user_id, video_id));
            INSERT INTO {t}_new (video_id, user_id, title, artist, album, image, duration, played_at, play_count)
                SELECT video_id, 1, title, artist, album, image, duration, played_at, play_count FROM {t};
        """,
    }
    for table, new_sql in rebuilds.items():
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if cols and "user_id" not in cols:
            con.executescript(
                "PRAGMA foreign_keys = OFF; "
                f"BEGIN IMMEDIATE; {new_sql.format(t=table)} "
                f"DROP TABLE {table}; ALTER TABLE {table}_new RENAME TO {table}; COMMIT; "
                "PRAGMA foreign_keys = ON;")
    for table in ("playlists", "playlist_items"):
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if cols and "user_id" not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN user_id INTEGER NOT NULL DEFAULT 1")
    # admin flag: add column, and guarantee at least one admin (oldest user)
    cols = {r[1] for r in con.execute("PRAGMA table_info(users)")}
    if cols and "is_admin" not in cols:
        con.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
    # bumped on every password change so old session cookies stop working
    if cols and "session_epoch" not in cols:
        con.execute("ALTER TABLE users ADD COLUMN session_epoch INTEGER NOT NULL DEFAULT 0")
    if con.execute("SELECT COUNT(*) FROM users").fetchone()[0] and \
            not con.execute("SELECT 1 FROM users WHERE is_admin = 1").fetchone():
        con.execute("UPDATE users SET is_admin = 1 WHERE id = (SELECT MIN(id) FROM users)")
    # manual track order in own playlists: explicit position, seeded from add order
    cols = {r[1] for r in con.execute("PRAGMA table_info(playlist_items)")}
    if cols and "position" not in cols:
        con.execute("ALTER TABLE playlist_items ADD COLUMN position REAL")
        con.execute(
            """UPDATE playlist_items SET position = (
                   SELECT rn - 1 FROM (
                       SELECT rowid AS rid,
                              ROW_NUMBER() OVER (PARTITION BY playlist_id ORDER BY added_at) AS rn
                   FROM playlist_items) s WHERE s.rid = playlist_items.rowid)""")
    # legacy playlists table: user_id was added by ALTER, so it never got the FK
    # clause — rebuild it once so deleting a user cascades their playlists too
    prow = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='playlists'").fetchone()
    if prow and "user_id" in (prow[0] or "") and "REFERENCES" not in (prow[0] or "").upper():
        # *_bak tables may linger from a run that died mid-migration — drop
        # them first so this migration is re-runnable
        con.execute("DROP TABLE IF EXISTS playlists_bak")
        con.execute("DROP TABLE IF EXISTS playlist_items_bak")
        con.execute("CREATE TABLE playlists_bak AS SELECT * FROM playlists")
        con.execute("CREATE TABLE playlist_items_bak AS SELECT * FROM playlist_items")
        con.execute("""CREATE TABLE playlists_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL DEFAULT 1 REFERENCES users(id) ON DELETE CASCADE,
                name TEXT NOT NULL, created_at REAL)""")
        con.execute("""INSERT INTO playlists_new (id, user_id, name, created_at)
                       SELECT id, user_id, name, created_at FROM playlists_bak
                       WHERE user_id IN (SELECT id FROM users)""")
        con.execute("DROP TABLE playlists")  # implicit cascade empties playlist_items
        con.execute("ALTER TABLE playlists_new RENAME TO playlists")
        con.execute("""INSERT INTO playlist_items
                       SELECT * FROM playlist_items_bak
                       WHERE playlist_id IN (SELECT id FROM playlists)""")
        con.execute("DROP TABLE playlists_bak")
        con.execute("DROP TABLE playlist_items_bak")


def _params(t: dict) -> tuple:
    img = t.get("image")
    if not img or str(img).startswith("data:"):
        img = None  # never store the inline placeholder as if it were real art
    try:
        duration = int(t.get("duration")) if t.get("duration") else None
    except (TypeError, ValueError):
        duration = None
    # clip client-supplied strings: this data comes from the browser
    return (t.get("videoId"), (t.get("title") or "")[:300],
            (t.get("artist") or "")[:300], (t.get("album") or "")[:300],
            img, duration)


def _row_track(r: sqlite3.Row) -> dict:
    return dict(zip(("videoId", "title", "artist", "album", "image", "duration"), tuple(r)))


# ------------------------------------------------------------------ users

def create_user(username: str, pass_hash: str, display_name: str = "",
                is_admin: bool = False) -> dict | None:
    try:
        with _con() as con:
            cur = con.execute(
                "INSERT INTO users (username, display_name, pass_hash, is_admin, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (username.lower(), display_name or username, pass_hash,
                 1 if is_admin else 0, time.time()),
            )
            return {"id": cur.lastrowid, "username": username.lower(),
                    "display_name": display_name or username, "is_admin": is_admin,
                    "session_epoch": 0}
    except sqlite3.IntegrityError:
        return None


def get_user(uid: int) -> dict | None:
    with _con() as con:
        r = con.execute(
            "SELECT id, username, display_name, is_admin, session_epoch FROM users WHERE id = ?",
            (uid,)).fetchone()
    return dict(r) if r else None


def get_user_by_name(username: str) -> dict | None:
    with _con() as con:
        r = con.execute(
            "SELECT id, username, display_name, pass_hash, is_admin, session_epoch FROM users "
            "WHERE username = ?", (username.lower(),)).fetchone()
    return dict(r) if r else None


def list_users() -> list[dict]:
    with _con() as con:
        rows = con.execute(
            """SELECT u.id, u.username, u.display_name, u.is_admin, u.created_at,
                      (SELECT COUNT(*) FROM favorites f WHERE f.user_id = u.id) AS favs,
                      (SELECT COUNT(*) FROM playlists p WHERE p.user_id = u.id) AS pls
               FROM users u ORDER BY u.id""").fetchall()
    return [dict(r) for r in rows]


def delete_user(uid: int) -> bool:
    with _con() as con:  # foreign_keys=ON cascades their whole library
        return con.execute("DELETE FROM users WHERE id = ?", (uid,)).rowcount > 0


def count_users() -> int:
    with _con() as con:
        return con.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def count_admins() -> int:
    with _con() as con:
        return con.execute("SELECT COUNT(*) FROM users WHERE is_admin = 1").fetchone()[0]


def set_admin(uid: int, flag: bool) -> None:
    with _con() as con:
        con.execute("UPDATE users SET is_admin = ? WHERE id = ?", (1 if flag else 0, uid))


def set_password(uid: int, pass_hash: str) -> int:
    """Store a new hash and bump session_epoch: password changes revoke
    every previously issued cookie (the current device re-logs in)."""
    with _con() as con:
        con.execute("UPDATE users SET pass_hash = ?, session_epoch = session_epoch + 1 "
                    "WHERE id = ?", (pass_hash, uid))
        return con.execute("SELECT session_epoch FROM users WHERE id = ?",
                           (uid,)).fetchone()[0]


def set_display_name(uid: int, name: str) -> None:
    with _con() as con:
        con.execute("UPDATE users SET display_name = ? WHERE id = ?", (name, uid))


# ------------------------------------------------------------- favorites

def toggle_favorite(uid: int, t: dict) -> bool:
    vid = t["videoId"]
    with _con() as con:
        if con.execute("DELETE FROM favorites WHERE user_id = ? AND video_id = ?",
                       (uid, vid)).rowcount:
            return False
        con.execute(
            f"INSERT INTO favorites (user_id, {', '.join(TRACK_COLS)}, added_at) "
            f"VALUES (?, {', '.join('?' * len(TRACK_COLS))}, ?)",
            (uid, *_params(t), time.time()),
        )
        return True


def list_favorites(uid: int, limit: int = 500) -> list[dict]:
    with _con() as con:
        rows = con.execute(
            f"SELECT {', '.join(TRACK_COLS)} FROM favorites WHERE user_id = ? "
            "ORDER BY added_at DESC LIMIT ?", (uid, limit)).fetchall()
    return [_row_track(r) for r in rows]


def favorite_ids(uid: int) -> set[str]:
    with _con() as con:
        return {r[0] for r in con.execute(
            "SELECT video_id FROM favorites WHERE user_id = ?", (uid,))}


# --------------------------------------------------------------- history

def record_history(uid: int, t: dict) -> None:
    vid = t["videoId"]
    now = time.time()
    with _con() as con:
        cur = con.execute(
            "UPDATE history SET played_at = ?, play_count = play_count + 1 "
            "WHERE user_id = ? AND video_id = ?", (now, uid, vid))
        if not cur.rowcount:
            con.execute(
                f"INSERT INTO history (user_id, {', '.join(TRACK_COLS)}, played_at) "
                f"VALUES (?, {', '.join('?' * len(TRACK_COLS))}, ?)",
                (uid, *_params(t), now),
            )


def list_history(uid: int, limit: int = 24) -> list[dict]:
    with _con() as con:
        rows = con.execute(
            f"SELECT {', '.join(TRACK_COLS)} FROM history WHERE user_id = ? "
            "ORDER BY played_at DESC LIMIT ?", (uid, limit)).fetchall()
    return [_row_track(r) for r in rows]


def list_history_full(uid: int, limit: int = 200) -> list[dict]:
    """History rows including played_at / play_count for the history page."""
    with _con() as con:
        rows = con.execute(
            f"SELECT {', '.join(TRACK_COLS)}, played_at, play_count FROM history "
            "WHERE user_id = ? ORDER BY played_at DESC LIMIT ?", (uid, limit)).fetchall()
    out = []
    for r in rows:
        t = _row_track(r)
        t["played_at"] = r["played_at"]
        t["play_count"] = r["play_count"]
        out.append(t)
    return out


# ------------------------------------------------------------- playlists

def create_playlist(uid: int, name: str) -> dict:
    with _con() as con:
        cur = con.execute(
            "INSERT INTO playlists (user_id, name, created_at) VALUES (?, ?, ?)",
            (uid, name, time.time()))
        return {"id": cur.lastrowid, "name": name, "items": 0}


def list_playlists(uid: int) -> list[dict]:
    with _con() as con:
        rows = con.execute(
            """SELECT p.id, p.name, p.created_at,
                      (SELECT COUNT(*) FROM playlist_items i WHERE i.playlist_id = p.id) AS n,
                      (SELECT i.image FROM playlist_items i
                        WHERE i.playlist_id = p.id AND i.image IS NOT NULL
                        ORDER BY COALESCE(i.position, i.added_at) LIMIT 1) AS image
               FROM playlists p WHERE p.user_id = ? ORDER BY p.created_at DESC""",
            (uid,)).fetchall()
    return [{"id": r["id"], "name": r["name"], "items": r["n"], "image": r["image"]}
            for r in rows]


def get_playlist_local(uid: int, pid: int) -> dict | None:
    with _con() as con:
        p = con.execute("SELECT id, name, created_at FROM playlists WHERE id = ? AND user_id = ?",
                        (pid, uid)).fetchone()
        if not p:
            return None
        rows = con.execute(
            f"SELECT {', '.join(TRACK_COLS)} FROM playlist_items WHERE playlist_id = ? "
            "ORDER BY COALESCE(position, added_at), added_at", (pid,)).fetchall()
    return {"id": p["id"], "name": p["name"], "tracks": [_row_track(r) for r in rows]}


def delete_playlist(uid: int, pid: int) -> bool:
    with _con() as con:
        return con.execute("DELETE FROM playlists WHERE id = ? AND user_id = ?",
                           (pid, uid)).rowcount > 0


def add_playlist_item(uid: int, pid: int, t: dict) -> bool:
    with _con() as con:
        if not con.execute("SELECT 1 FROM playlists WHERE id = ? AND user_id = ?",
                           (pid, uid)).fetchone():
            return False
        cur = con.execute(
            "INSERT OR IGNORE INTO playlist_items (playlist_id, user_id, "
            f"{', '.join(TRACK_COLS)}, added_at, position) "
            f"VALUES (?, ?, {', '.join('?' * len(TRACK_COLS))}, ?, "
            "(SELECT COALESCE(MAX(position), 0) + 1 FROM playlist_items WHERE playlist_id = ?))",
            (pid, uid, *_params(t), time.time(), pid),
        )
        return cur.rowcount > 0


def reorder_playlist_items(uid: int, pid: int, vids: list[str]) -> bool:
    """Persist a manual track order; vids must be exactly the playlist's tracks."""
    with _con() as con:
        if not con.execute("SELECT 1 FROM playlists WHERE id = ? AND user_id = ?",
                           (pid, uid)).fetchone():
            return False
        have = {r[0] for r in con.execute(
            "SELECT video_id FROM playlist_items WHERE playlist_id = ?", (pid,))}
        if len(vids) != len(set(vids)) or set(vids) != have:
            return False
        for n, vid in enumerate(vids):
            con.execute(
                "UPDATE playlist_items SET position = ? "
                "WHERE playlist_id = ? AND video_id = ?", (n, pid, vid))
        return True


def remove_playlist_item(uid: int, pid: int, vid: str) -> bool:
    with _con() as con:
        return con.execute(
            """DELETE FROM playlist_items WHERE playlist_id = ? AND video_id = ?
               AND playlist_id IN (SELECT id FROM playlists WHERE user_id = ?)""",
            (pid, vid, uid)).rowcount > 0
