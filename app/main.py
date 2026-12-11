"""FastAPI app: pages (Jinja + htmx), JSON APIs for the player, accounts."""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

from urllib.parse import urlencode

from fastapi import Body, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, db
from . import stream as stream_mod
from . import ytm

BASE = Path(__file__).resolve().parent
app = FastAPI(title="YT Music — ad-free")
templates = Jinja2Templates(directory=str(BASE / "templates"))
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")

db.init_db()

PUBLIC_PATHS = {"/login", "/logout", "/offline.html", "/sw.js", "/favicon.ico"}

log = logging.getLogger("app")

# real YouTube ids are exactly these characters, 11 chars long; rejecting junk
# up front protects yt-dlp calls and the shared cache from arbitrary strings
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
# browse/playlist ids (MPRE.., UC.., RDCLAK5uy_..) as found in links
_IDENT = re.compile(r"[A-Za-z0-9_-]{1,150}")

# crude per-IP login throttle: enough for honest fumbles, annoying for bots
_LOGIN_FAILS: dict[str, list[float]] = {}
LOGIN_MAX_FAILS = 15
LOGIN_BLOCK = 300  # seconds a blocked IP must wait after the last failure


def _login_blocked(ip: str) -> bool:
    now = time.time()
    fails = [t for t in _LOGIN_FAILS.get(ip, []) if now - t < LOGIN_BLOCK]
    if fails:
        _LOGIN_FAILS[ip] = fails
    return len(fails) >= LOGIN_MAX_FAILS


def _login_failed(ip: str) -> None:
    _LOGIN_FAILS.setdefault(ip, []).append(time.time())


def fmt_dur(secs) -> str:
    try:
        secs = int(secs or 0)
    except (TypeError, ValueError):
        return ""
    if not secs:
        return ""
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_ago(ts) -> str:
    """Human relative time, e.g. '3 hours ago'."""
    try:
        secs = max(0.0, time.time() - float(ts))
    except (TypeError, ValueError):
        return ""
    if secs < 90:
        return "just now"
    sizes = (("minute", 60), ("hour", 3600), ("day", 86400),
             ("week", 604800), ("month", 2592000), ("year", 31536000))
    for i, (unit, span) in enumerate(sizes):
        limit = sizes[i + 1][1] if i + 1 < len(sizes) else float("inf")
        if secs < limit:
            n = max(1, int(secs // span))
            return f"{n} {unit}{'s' if n != 1 else ''} ago"
    return "just now"


templates.env.filters["fmtdur"] = fmt_dur
templates.env.filters["ago"] = fmt_ago


def render(request: Request, name: str, code: int = 200, **ctx):
    user = auth.user_from_request(request)
    uid = user["id"] if user else None
    ctx.setdefault("user", user)
    ctx.setdefault("fav_ids", db.favorite_ids(uid) if uid else set())
    ctx.setdefault("sidebar_playlists", db.list_playlists(uid) if uid else [])
    ctx.setdefault("q", (request.query_params.get("q") or "").strip())
    return templates.TemplateResponse(name=name, context=ctx, request=request,
                                      status_code=code)


def uid_of(request: Request) -> int:
    return auth.user_from_request(request)["id"]


# --------------------------------------------------------------- auth mw

@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if path in PUBLIC_PATHS or path.startswith("/static/"):
        return await call_next(request)
    user = auth.user_from_request(request)
    if user is None:
        if path.startswith("/api/"):
            return JSONResponse({"detail": "login required"}, status_code=401)
        return RedirectResponse("/login", status_code=307)
    request.state.user = user
    return await call_next(request)


# ---------------------------------------------------------- auth routes

@app.get("/login")
def login_page(request: Request):
    if auth.user_from_request(request):
        return RedirectResponse("/", status_code=307)
    setup = db.count_users() == 0
    return templates.TemplateResponse(
        name="login.html", status_code=200, request=request,
        context={"setup": setup, "error": request.query_params.get("err") or "",
                 "suggest_user": os.environ.get("USER") or "admin"})


@app.post("/login")
def login_submit(request: Request, username: str = Form(""), password: str = Form(""),
                 password2: str = Form("")):
    ip = request.client.host if request.client else "?"
    if _login_blocked(ip):
        return RedirectResponse("/login?err=Too+many+failed+attempts%2C+wait+a+bit",
                                status_code=303)
    if db.count_users() == 0:  # first run doubles as setup
        err, uname, password = auth.valid_credentials(username, password)
        if not err and password != password2:
            err = "Passwords do not match"
        user = None if err else db.create_user(uname, auth.hash_password(password),
                                               is_admin=True)
        if err or user is None:
            err = err or "That username is already taken"
            return RedirectResponse(f"/login?err={err.replace(' ', '+')}", status_code=303)
    else:
        user = db.get_user_by_name((username or "").strip())
        # always run scrypt (dummy hash for unknown users) so response time
        # does not reveal which usernames exist
        check = user["pass_hash"] if user else auth.DUMMY_HASH
        if not user or not auth.verify_password(password, check):
            _login_failed(ip)
            return RedirectResponse("/login?err=Wrong+username+or+password", status_code=303)
    _LOGIN_FAILS.pop(ip, None)
    res = RedirectResponse("/", status_code=303)
    auth.start_session(res, user["id"], user.get("session_epoch", 0))
    return res


@app.get("/register", include_in_schema=False)
def register_gone(request: Request):
    """Open sign-up was replaced by admin-managed accounts."""
    return RedirectResponse("/settings" if auth.user_from_request(request) else "/login",
                            status_code=307)


@app.post("/logout")
def logout():
    res = RedirectResponse("/login", status_code=303)
    auth.end_session(res)
    return res


@app.get("/settings")
def settings_page(request: Request):
    user = auth.user_from_request(request)
    return render(request, "settings.html",
                  users=db.list_users() if user["is_admin"] else [],
                  msg=request.query_params.get("ok") or "",
                  err=request.query_params.get("err") or "")


def back(msg: str, kind: str = "err") -> RedirectResponse:
    return RedirectResponse(f"/settings?{urlencode({kind: msg})}", status_code=303)


def admin_of(request: Request) -> dict:
    user = auth.user_from_request(request)
    if not user["is_admin"]:
        raise HTTPException(403, "Only admins can manage users")
    return user


@app.post("/settings/users")
def admin_create_user(request: Request, username: str = Form(""),
                      display_name: str = Form(""), password: str = Form("")):
    admin_of(request)
    err, uname, password = auth.valid_credentials(username, password)
    if err:
        return back(err)
    user = db.create_user(uname, auth.hash_password(password),
                          (display_name or "").strip()[:40])
    if user is None:
        return back(f"Username '{uname}' is already taken")
    return back(f"User '{uname}' created — tell them their password", "ok")


@app.post("/settings/users/{uid:int}/password")
def admin_reset_password(request: Request, uid: int, new: str = Form("")):
    admin_of(request)
    target = db.get_user(uid)
    if not target:
        return back("That user no longer exists")
    if len(new) < auth.MIN_PASSWORD:
        return back(f"Password needs at least {auth.MIN_PASSWORD} characters")
    db.set_password(uid, auth.hash_password(new))
    return back(f"Password reset for {target['username']}", "ok")


@app.post("/settings/users/{uid:int}/admin")
def admin_toggle_admin(request: Request, uid: int):
    admin_of(request)
    target = db.get_user(uid)
    if not target:
        return back("That user no longer exists")
    if target["is_admin"] and db.count_admins() <= 1:
        return back("Cannot remove admin: at least one admin must remain")
    db.set_admin(uid, not target["is_admin"])
    verb = "promoted to admin" if not target["is_admin"] else "no longer admin"
    return back(f"{target['username']} is now {verb}", "ok")


@app.post("/settings/users/{uid:int}/delete")
def admin_delete_user(request: Request, uid: int):
    admin = admin_of(request)
    target = db.get_user(uid)
    if not target:
        return back("That user no longer exists")
    if uid == admin["id"]:
        return back("You cannot delete your own account")
    if target["is_admin"] and db.count_admins() <= 1:
        return back("Cannot delete the last admin")
    db.delete_user(uid)
    return back(f"Deleted {target['username']} and their library", "ok")


@app.post("/settings/profile")
def settings_profile(request: Request, display_name: str = Form("")):
    # empty means "no display name" -> templates fall back to the username
    db.set_display_name(uid_of(request), (display_name or "").strip()[:40])
    return RedirectResponse("/settings?ok=Profile+updated", status_code=303)


@app.post("/settings/password")
def settings_password(request: Request, old: str = Form(""), new: str = Form(""),
                      confirm: str = Form("")):
    user = auth.user_from_request(request)
    row = db.get_user_by_name(user["username"])
    if not auth.verify_password(old, row["pass_hash"]):
        return RedirectResponse("/settings?err=Current+password+is+wrong", status_code=303)
    if len(new) < auth.MIN_PASSWORD:
        return RedirectResponse(
            f"/settings?err=New+password+needs+{auth.MIN_PASSWORD}+%2B+chars", status_code=303)
    if new != confirm:
        return RedirectResponse("/settings?err=New+passwords+do+not+match", status_code=303)
    epoch = db.set_password(user["id"], auth.hash_password(new))
    res = RedirectResponse("/settings?ok=Password+changed", status_code=303)
    auth.start_session(res, user["id"], epoch)  # keep this device signed in
    return res


# ----------------------------------------------------------------- pages

@app.get("/")
def home(request: Request):
    uid = uid_of(request)
    history = db.list_history(uid, 12)
    favorites = db.list_favorites(uid, 12)
    seen: set[str] = set()
    quick = [t for t in history + favorites if t["videoId"] not in seen and not seen.add(t["videoId"])][:8]
    ytm_error = ""
    try:
        rows = ytm.home_rows()
    except Exception as exc:  # network hiccups shouldn't kill the page
        rows, ytm_error = [], f"YouTube Music unreachable: {exc}"
    pls = [{"title": p["name"], "subtitle": f"Playlist • {p['items']} tracks",
            "image": p["image"], "link": ("/local/", str(p["id"])), "playable": None}
           for p in db.list_playlists(uid)]
    return render(request, "index.html", quick=track_cards(quick),
                  history=track_cards(history), rows=rows, local_pls=pls,
                  ytm_error=ytm_error)


def track_cards(tracks: list[dict]) -> list[dict]:
    return [{"title": t["title"], "subtitle": t["artist"], "image": t["image"],
             "playable": t, "link": None} for t in tracks]


@app.get("/search")
def search(request: Request, q: str = ""):
    q = q.strip()
    if not q:
        return render(request, "search.html", query="", songs=[], videos=[],
                      top=None, grids=[], ytm_error="")
    try:
        groups = ytm.search_groups(q)
    except Exception as exc:
        return render(request, "search.html", query=q, songs=[], videos=[], top=None,
                      grids=[], ytm_error=f"YouTube Music unreachable: {exc}")
    top = None
    if groups["top"]:
        t0 = groups["top"][0]
        top = ytm.norm_track(t0) or ytm.norm_card(t0)
    seen: set[str] = set()
    if top and top.get("videoId"):
        seen.add(top["videoId"])
    songs = [t for t in map(ytm.norm_track, groups["songs"]) if t and t["videoId"] not in seen and not seen.add(t["videoId"])]
    videos = [t for t in map(ytm.norm_track, groups["videos"]) if t and t["videoId"] not in seen and not seen.add(t["videoId"])]
    grids = []
    for label, key in (("Albums", "albums"), ("Artists", "artists"),
                       ("Playlists", "playlists"), ("Podcasts", "podcasts"),
                       ("Episodes", "episodes"), ("More", "other")):
        cards = [c for c in map(ytm.norm_card, groups.get(key) or []) if c]
        if cards:
            grids.append((label, cards))
    return render(request, "search.html", query=q, songs=songs, videos=videos,
                  top=top, grids=grids, ytm_error="")


@app.get("/browse")
def browse(request: Request, params: str = "", label: str = ""):
    cats = ytm.mood_categories()
    if params:
        # only serve params that really come from the mood catalog, so the
        # 6 h cache cannot be polluted with arbitrary query strings
        hit = next((e for entries in cats.values() for e in entries
                    if e["params"] == params), None)
        if hit:
            label = label or hit["title"]
        else:
            params = ""
    try:
        cards = ytm.mood_playlists(params) if params else []
        rows = [] if cards else ytm.home_rows(8)
    except Exception as exc:
        log.warning("browse failed: %r", exc)
        cards, rows = [], []
    return render(request, "browse.html", cats=cats, params=params,
                  label=label or "Pick a mood or genre", cards=cards, rows=rows)


@app.get("/library")
def library(request: Request):
    uid = uid_of(request)
    return render(request, "library.html", favorites=db.list_favorites(uid),
                  playlists=db.list_playlists(uid), history=db.list_history(uid, 30))


@app.get("/history")
def history_page(request: Request):
    uid = uid_of(request)
    return render(request, "history.html", hist=db.list_history_full(uid))


@app.get("/playlist/{list_id}")
def playlist_page(request: Request, list_id: str):
    try:
        header, tracks = ytm.playlist_detail(list_id)
    except Exception as exc:
        log.warning("playlist %s failed: %r", list_id, exc)
        raise HTTPException(502, "Could not load this playlist from YouTube Music")
    return render(request, "detail.html", header=header, tracks=tracks,
                  back_link="/", extra_actions=[])


@app.get("/album/{browse_id}")
def album_page(request: Request, browse_id: str):
    try:
        header, tracks = ytm.album_detail(browse_id)
    except Exception as exc:
        log.warning("album %s failed: %r", browse_id, exc)
        raise HTTPException(502, "Could not load this album from YouTube Music")
    return render(request, "detail.html", header=header, tracks=tracks,
                  back_link="/", extra_actions=[])


@app.get("/artist/{browse_id}")
def artist_page(request: Request, browse_id: str):
    try:
        header, songs, shelves = ytm.artist_detail(browse_id)
    except Exception as exc:
        log.warning("artist %s failed: %r", browse_id, exc)
        raise HTTPException(502, "Could not load this artist from YouTube Music")
    return render(request, "artist.html", header=header, songs=songs, shelves=shelves)


@app.get("/local/{pid:int}")
def local_playlist_page(request: Request, pid: int):
    pl = db.get_playlist_local(uid_of(request), pid)
    if not pl:
        raise HTTPException(404, "Playlist not found")
    return render(request, "detail.html",
                  header={"title": pl["name"], "subtitle": "", "kind": "Playlist",
                          "image": (pl["tracks"] or [{}])[0].get("image"),
                          "meta": f"Playlist • {len(pl['tracks'])} tracks",
                          "local_id": pl["id"]},
                  tracks=pl["tracks"], back_link="/library", extra_actions=[])


# ------------------------------------------------------------------ api

@app.get("/api/stream/{video_id}")
def api_stream(video_id: str, request: Request):
    if not _VIDEO_ID.fullmatch(video_id):
        raise HTTPException(422, "invalid video id")
    return stream_mod.stream_audio(video_id, request)


@app.get("/api/favorites")
def api_favorites(request: Request):
    return JSONResponse(db.list_favorites(uid_of(request)))


def _require_video_id(track: dict) -> None:
    if not _VIDEO_ID.fullmatch(str(track.get("videoId") or "")):
        raise HTTPException(422, "valid videoId required")


@app.post("/api/favorite")
def api_favorite(request: Request, track: dict = Body(...)):
    _require_video_id(track)
    return {"favorited": db.toggle_favorite(uid_of(request), track)}


@app.post("/api/history")
def api_history(request: Request, track: dict = Body(...)):
    _require_video_id(track)
    db.record_history(uid_of(request), track)
    return {"ok": True}


@app.get("/api/radio/{video_id}")
def api_radio(request: Request, video_id: str):
    if not _VIDEO_ID.fullmatch(video_id):
        raise HTTPException(422, "invalid video id")
    tracks = ytm.radio_tracks(video_id)
    if not tracks:
        raise HTTPException(502, "Radio unavailable for this track")
    return JSONResponse(tracks)


@app.get("/api/tracks/{kind}/{ident}")
def api_context_tracks(request: Request, kind: str, ident: str):
    """Track list behind a card's play button (album / playlist / artist / own)."""
    uid = uid_of(request)  # auth is enforced by the middleware
    if kind == "local":  # own playlist card on the home page
        pl = db.get_playlist_local(uid, int(ident)) if ident.isdigit() else None
        if not pl:
            raise HTTPException(404, "playlist not found")
        tracks = pl["tracks"]
        if not tracks:
            raise HTTPException(502, "Playlist is still empty")
        return JSONResponse(tracks)
    if kind not in ("album", "playlist", "artist") or not _IDENT.fullmatch(ident):
        raise HTTPException(404, "unknown kind")
    try:
        if kind == "album":
            _, tracks = ytm.album_detail(ident)
        elif kind == "playlist":
            _, tracks = ytm.playlist_detail(ident)
        else:
            _, tracks, _ = ytm.artist_detail(ident)
    except Exception as exc:
        log.warning("context %s %s failed: %r", kind, ident, exc)
        raise HTTPException(502, f"Could not load {kind} from YouTube Music")
    if not tracks:
        raise HTTPException(502, "No playable tracks found")
    return JSONResponse(tracks)


@app.get("/api/playlists")
def api_playlists(request: Request):
    return JSONResponse(db.list_playlists(uid_of(request)))


@app.post("/api/playlists")
def api_create_playlist(request: Request, payload: dict = Body(...)):
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(422, "name required")
    return db.create_playlist(uid_of(request), name[:100])


@app.delete("/api/playlists/{pid:int}")
def api_delete_playlist(request: Request, pid: int):
    return {"deleted": db.delete_playlist(uid_of(request), pid)}


@app.post("/api/playlists/{pid:int}/items")
def api_add_item(request: Request, pid: int, track: dict = Body(...)):
    _require_video_id(track)
    if not db.add_playlist_item(uid_of(request), pid, track):
        raise HTTPException(404, "playlist not found")
    return {"ok": True}


@app.post("/api/playlists/{pid:int}/reorder")
def api_reorder(request: Request, pid: int, payload: dict = Body(...)):
    order = payload.get("order") or []
    if not db.reorder_playlist_items(uid_of(request), pid, order):
        raise HTTPException(422, "order must list every track exactly once")
    return {"ok": True}


@app.delete("/api/playlists/{pid:int}/items/{video_id}")
def api_remove_item(request: Request, pid: int, video_id: str):
    return {"removed": db.remove_playlist_item(uid_of(request), pid, video_id)}


@app.get("/api/track/{video_id}")
def api_track(video_id: str):
    if not _VIDEO_ID.fullmatch(video_id):
        raise HTTPException(422, "invalid video id")
    try:
        return ytm.song_meta(video_id)
    except Exception as exc:
        log.warning("track meta %s failed: %r", video_id, exc)
        raise HTTPException(502, "Could not load track info")


# --------------------------------------------------------------- PWA bits
# sw.js must be served from the site root to control the whole scope.

@app.get("/sw.js", include_in_schema=False)
def service_worker():
    return FileResponse(BASE / "static" / "sw.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.get("/offline.html", include_in_schema=False)
def offline_page():
    return FileResponse(BASE / "static" / "offline.html", media_type="text/html")


# Render the error page for HTTPExceptions raised in pages too
@app.exception_handler(HTTPException)
async def http_exc_handler(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    return render(request, "error.html", code=exc.status_code,
                  error=str(exc.detail))


def run() -> None:
    import uvicorn
    uvicorn.run("app.main:app",
                host=os.environ.get("YTM_HOST", "127.0.0.1"),
                port=int(os.environ.get("YTM_PORT", "8090")),
                reload=False)


if __name__ == "__main__":
    run()
