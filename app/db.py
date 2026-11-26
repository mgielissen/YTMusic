"""SQLite local library: favorites, playlists, history."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data.db"
TRACK_COLS = ("video_id", "title", "artist", "album", "image", "duration")


def _con() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init_db() -> None:
    with _con() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS favorites (
                video_id TEXT PRIMARY KEY,
                title TEXT DEFAULT '', artist TEXT DEFAULT '', album TEXT DEFAULT '',
                image TEXT, duration INTEGER, added_at REAL);
            CREATE TABLE IF NOT EXISTS playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL, created_at REAL);
            CREATE TABLE IF NOT EXISTS playlist_items (
                playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
                video_id TEXT NOT NULL,
                title TEXT DEFAULT '', artist TEXT DEFAULT '', album TEXT DEFAULT '',
                image TEXT, duration INTEGER, added_at REAL,
                PRIMARY KEY (playlist_id, video_id));
            CREATE TABLE IF NOT EXISTS history (
                video_id TEXT PRIMARY KEY,
                title TEXT DEFAULT '', artist TEXT DEFAULT '', album TEXT DEFAULT '',
                image TEXT, duration INTEGER, played_at REAL, play_count INTEGER DEFAULT 1);
            """
        )


def _params(t: dict) -> tuple:
    return (t.get("videoId"), t.get("title") or "", t.get("artist") or "",
            t.get("album") or "", t.get("image"), t.get("duration"))


def _row_track(r: sqlite3.Row) -> dict:
    return dict(zip(("videoId", "title", "artist", "album", "image", "duration"), tuple(r)))


# ------------------------------------------------------------- favorites

def toggle_favorite(t: dict) -> bool:
    vid = t["videoId"]
    with _con() as con:
        if con.execute("DELETE FROM favorites WHERE video_id = ?", (vid,)).rowcount:
            return False
        con.execute(
            f"INSERT INTO favorites ({', '.join(TRACK_COLS)}, added_at) "
            f"VALUES ({', '.join('?' * len(TRACK_COLS))}, ?)",
            (*_params(t), time.time()),
        )
        return True


def list_favorites(limit: int = 500) -> list[dict]:
    with _con() as con:
        rows = con.execute(
            f"SELECT {', '.join(TRACK_COLS)} FROM favorites ORDER BY added_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [_row_track(r) for r in rows]


def favorite_ids() -> set[str]:
    with _con() as con:
        return {r[0] for r in con.execute("SELECT video_id FROM favorites")}


# -------------------------------------------------------------- history

def record_history(t: dict) -> None:
    vid = t["videoId"]
    now = time.time()
    with _con() as con:
        cur = con.execute(
            "UPDATE history SET played_at = ?, play_count = play_count + 1 WHERE video_id = ?",
            (now, vid),
        )
        if not cur.rowcount:
            con.execute(
                f"INSERT INTO history ({', '.join(TRACK_COLS)}, played_at) "
                f"VALUES ({', '.join('?' * len(TRACK_COLS))}, ?)",
                (*_params(t), now),
            )


def list_history(limit: int = 24) -> list[dict]:
    with _con() as con:
        rows = con.execute(
            f"SELECT {', '.join(TRACK_COLS)} FROM history ORDER BY played_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [_row_track(r) for r in rows]


# ------------------------------------------------------------- playlists

def create_playlist(name: str) -> dict:
    with _con() as con:
        cur = con.execute(
            "INSERT INTO playlists (name, created_at) VALUES (?, ?)", (name, time.time()))
        return {"id": cur.lastrowid, "name": name, "items": 0}


def list_playlists() -> list[dict]:
    with _con() as con:
        rows = con.execute(
            """SELECT p.id, p.name, p.created_at,
                      (SELECT COUNT(*) FROM playlist_items i WHERE i.playlist_id = p.id) AS n,
                      (SELECT i.image FROM playlist_items i
                        WHERE i.playlist_id = p.id ORDER BY i.added_at DESC LIMIT 1) AS image
               FROM playlists p ORDER BY p.created_at DESC"""
        ).fetchall()
    return [{"id": r["id"], "name": r["name"], "items": r["n"], "image": r["image"]} for r in rows]


def get_playlist_local(pid: int) -> dict | None:
    with _con() as con:
        p = con.execute("SELECT id, name, created_at FROM playlists WHERE id = ?", (pid,)).fetchone()
        if not p:
            return None
        rows = con.execute(
            f"SELECT {', '.join(TRACK_COLS)} FROM playlist_items WHERE playlist_id = ? ORDER BY added_at",
            (pid,),
        ).fetchall()
    return {"id": p["id"], "name": p["name"], "tracks": [_row_track(r) for r in rows]}


def delete_playlist(pid: int) -> bool:
    with _con() as con:
        return con.execute("DELETE FROM playlists WHERE id = ?", (pid,)).rowcount > 0


def add_playlist_item(pid: int, t: dict) -> bool:
    with _con() as con:
        if not con.execute("SELECT 1 FROM playlists WHERE id = ?", (pid,)).fetchone():
            return False
        cur = con.execute(
            "INSERT OR IGNORE INTO playlist_items (playlist_id, "
            f"{', '.join(TRACK_COLS)}, added_at) "
            f"VALUES (?, {', '.join('?' * len(TRACK_COLS))}, ?)",
            (pid, *_params(t), time.time()),
        )
        return cur.rowcount > 0


def remove_playlist_item(pid: int, vid: str) -> bool:
    with _con() as con:
        return con.execute(
            "DELETE FROM playlist_items WHERE playlist_id = ? AND video_id = ?", (pid, vid)
        ).rowcount > 0


def playlists_containing(vid: str) -> list[int]:
    with _con() as con:
        return [r[0] for r in con.execute(
            "SELECT playlist_id FROM playlist_items WHERE video_id = ?", (vid,))]
