"""Backend smoke tests: auth, per-user isolation, playlist APIs, guards.

Every network call into YouTube Music is monkeypatched away; these tests
only exercise our own code plus SQLite.
"""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import auth, db, main, ytm


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """Fresh app on a throwaway database + secret key."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "data.db")
    monkeypatch.setattr(auth, "SECRET_FILE", tmp_path / "secret.key")
    main._LOGIN_FAILS.clear()
    db.init_db()
    return TestClient(main.app)


def login(client, u, p):
    # password2 is only consumed by the first-run setup branch, harmless after
    return client.post("/login", data={"username": u, "password": p, "password2": p},
                       follow_redirects=False)


def track(vid="abcdefghijk", **kw):
    t = {"videoId": vid, "title": f"Track {vid}", "artist": "Artist",
         "album": "", "image": None, "duration": 100}
    t.update(kw)
    return t


# ---------------------------------------------------------------- auth

def test_requires_login(client):
    assert client.get("/", follow_redirects=False).status_code == 307
    assert client.get("/api/favorites").status_code == 401


def test_first_login_creates_admin(client):
    r = login(client, "boss", "hunter2")
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert client.get("/api/favorites").status_code == 200
    # second user can no longer self-register through the setup branch
    assert login(client, "ander", "wachtwoord").headers["location"].startswith("/login?err")


def test_login_throttle(client):
    login(client, "boss", "hunter2")
    for _ in range(main.LOGIN_MAX_FAILS):
        assert login(client, "boss", "verkeerd-wachtwoord").status_code == 303
    r = login(client, "boss", "hunter2")  # now even the right password waits
    assert "Too+many" in r.headers["location"]


def test_self_password_change_keeps_current_session(client):
    login(client, "boss", "hunter2")
    r = client.post("/settings/password",
                    data={"old": "hunter2", "new": "jacht123", "confirm": "jacht123"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/api/favorites").status_code == 200  # device stays signed in
    assert login(client, "boss", "jacht123").status_code == 303


def test_admin_password_reset_revokes_sessions(client):
    login(client, "boss", "hunter2")
    client.post("/settings/users",
                data={"username": "pief", "display_name": "", "password": "pwpwpw"},
                follow_redirects=False)
    victim = TestClient(main.app)
    login(victim, "pief", "pwpwpw")
    assert victim.get("/api/favorites").status_code == 200
    pid = sqlite3.connect(db.DB_PATH).execute(
        "SELECT id FROM users WHERE username = 'pief'").fetchone()[0]
    client.post(f"/settings/users/{pid}/password", data={"new": "nieuw123"},
                follow_redirects=False)
    assert victim.get("/api/favorites").status_code == 401  # old cookie is dead


def test_profile_empty_display_name_stays_empty(client):
    login(client, "boss", "hunter2")
    client.post("/settings/profile", data={"display_name": "   "},
                follow_redirects=False)
    name = sqlite3.connect(db.DB_PATH).execute(
        "SELECT display_name FROM users").fetchone()[0]
    assert (name or "") == ""  # never the numeric user id


def test_non_admin_cannot_manage_users(client):
    login(client, "boss", "hunter2")
    client.post("/settings/users",
                data={"username": "pief", "display_name": "", "password": "pwpwpw"},
                follow_redirects=False)
    c2 = TestClient(main.app)
    login(c2, "pief", "pwpwpw")
    r = c2.post("/settings/users",
                data={"username": "kwaad", "display_name": "", "password": "pwpwpw"},
                follow_redirects=False)
    assert r.status_code == 403


# ------------------------------------------------------------ library

def test_favorite_toggle_and_sanitize(client):
    login(client, "boss", "hunter2")
    t = track(image="data:image/svg+xml;utf8,<svg/>", title="x" * 400)
    assert client.post("/api/favorite", json=t).json() == {"favorited": True}
    favs = client.get("/api/favorites").json()
    assert favs[0]["videoId"] == "abcdefghijk"
    client.post("/api/history", json=t)
    con = sqlite3.connect(db.DB_PATH)
    assert con.execute("SELECT image FROM history").fetchone()[0] is None
    assert con.execute("SELECT image FROM favorites").fetchone()[0] is None
    assert len(con.execute("SELECT title FROM favorites").fetchone()[0]) == 300
    assert client.post("/api/favorite", json=t).json() == {"favorited": False}
    assert client.get("/api/favorites").json() == []


def test_bad_video_ids_rejected_everywhere(client):
    login(client, "boss", "hunter2")
    for url in ("/api/stream/kort", "/api/radio/bad.id", "/api/track/!!"):
        assert client.get(url).status_code == 422, url
    for bad in ("", "x" * 200):
        assert client.post("/api/favorite", json={"videoId": bad}).status_code == 422
    assert client.get("/api/tracks/evil/MPREb_x").status_code == 404
    assert client.get("/api/tracks/album/bad.id!").status_code == 404


# ----------------------------------------------------------- playlists

def test_playlist_order_flow(client):
    login(client, "boss", "hunter2")
    pid = client.post("/api/playlists", json={"name": "Mix"}).json()["id"]
    vids = ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"]
    for v in vids:
        assert client.post(f"/api/playlists/{pid}/items", json=track(v)).json() == {"ok": True}
    assert [t["videoId"] for t in client.get(f"/api/tracks/local/{pid}").json()] == vids
    assert client.post(f"/api/playlists/{pid}/reorder",
                       json={"order": vids[1:] + vids[:1]}).json() == {"ok": True}
    assert [t["videoId"] for t in client.get(f"/api/tracks/local/{pid}").json()] \
        == vids[1:] + vids[:1]
    # reorder must list every track exactly once
    assert client.post(f"/api/playlists/{pid}/reorder",
                       json={"order": vids[1:]}).status_code == 422
    assert client.delete(f"/api/playlists/{pid}/items/bbbbbbbbbbb").json() == {"removed": True}


def test_local_playlist_isolation_between_users(client):
    login(client, "boss", "hunter2")
    client.post("/settings/users",
                data={"username": "pief", "display_name": "", "password": "pwpwpw"},
                follow_redirects=False)
    pid = client.post("/api/playlists", json={"name": "Geheim"}).json()["id"]
    c2 = TestClient(main.app)
    login(c2, "pief", "pwpwpw")
    assert c2.get("/api/playlists").json() == []
    assert c2.get(f"/local/{pid}").status_code == 404
    assert c2.get(f"/api/tracks/local/{pid}").status_code == 404
    assert c2.post(f"/api/playlists/{pid}/items", json=track()).status_code == 404


def test_home_playlist_card_fab_targets_local_kind(client, monkeypatch):
    # regression: the fab used to point at a nonexistent kind and toast an error
    login(client, "boss", "hunter2")
    monkeypatch.setattr(ytm, "home_rows", lambda limit=6: [])
    pid = client.post("/api/playlists", json={"name": "Mix"}).json()["id"]
    html = client.get("/").text
    assert 'data-kind="local"' in html and f'data-id="{pid}"' in html
    assert f'href="/local/{pid}"' in html


# -------------------------------------------------------------- browse

def test_browse_params_must_exist_in_catalog(client, monkeypatch):
    login(client, "boss", "hunter2")
    monkeypatch.setattr(ytm, "mood_categories",
                        lambda: {"Moods": [{"title": "Chill", "params": "vLmDEg"}]})
    monkeypatch.setattr(ytm, "home_rows", lambda limit=6: [])
    asked = []
    monkeypatch.setattr(ytm, "mood_playlists",
                        lambda params, limit=40: asked.append(params) or [])
    assert client.get("/browse?params=zooi%20van%20mij").status_code == 200
    assert asked == []  # junk params never reach the 6 h cache/YouTube call
    assert client.get("/browse?params=vLmDEg").status_code == 200
    assert asked == ["vLmDEg"]


def test_ytm_cache_stays_bounded(monkeypatch):
    monkeypatch.setattr(ytm, "_CACHE_MAX", 10)
    ytm._cache.clear()
    try:
        for n in range(25):
            ytm.cached(f"k{n}", 3600, lambda: n)
        assert len(ytm._cache) <= 10
    finally:
        ytm._cache.clear()


# --------------------------------------------------------------- deploy

def test_ytm_data_dir_env_moves_db_and_secret(monkeypatch):
    # the Docker image relies on YTM_DATA_DIR=/data for its volume
    import importlib
    from app import db as dbmod
    monkeypatch.setenv("YTM_DATA_DIR", "/tmp/opencode/ytm-data-test")
    importlib.reload(dbmod)
    try:
        assert dbmod.DB_PATH.as_posix() == "/tmp/opencode/ytm-data-test/data.db"
    finally:
        monkeypatch.delenv("YTM_DATA_DIR")
        importlib.reload(dbmod)  # restore default for the other tests
    assert dbmod.DB_PATH.name == "data.db"
    assert dbmod.DB_PATH.parent.name != "ytm-data-test"
