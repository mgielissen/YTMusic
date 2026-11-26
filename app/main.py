"""FastAPI app: pages (Jinja + htmx) and JSON APIs for the player."""

from __future__ import annotations

from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db
from . import stream as stream_mod
from . import ytm

BASE = Path(__file__).resolve().parent
app = FastAPI(title="YT Music — ad-free")
templates = Jinja2Templates(directory=str(BASE / "templates"))
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")

db.init_db()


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


templates.env.filters["fmtdur"] = fmt_dur


def render(request: Request, name: str, code: int = 200, **ctx):
    ctx.setdefault("fav_ids", db.favorite_ids())
    ctx.setdefault("sidebar_playlists", db.list_playlists())
    ctx.setdefault("q", (request.query_params.get("q") or "").strip())
    return templates.TemplateResponse(name=name, context=ctx, request=request,
                                      status_code=code)


def track_cards(tracks: list[dict]) -> list[dict]:
    return [{"title": t["title"], "subtitle": t["artist"], "image": t["image"],
             "playable": t, "link": None} for t in tracks]


# ----------------------------------------------------------------- pages

@app.get("/")
def home(request: Request):
    history = db.list_history(12)
    favorites = db.list_favorites(12)
    seen: set[str] = set()
    quick = [t for t in history + favorites if t["videoId"] not in seen and not seen.add(t["videoId"])][:8]
    ytm_error = ""
    try:
        rows = ytm.home_rows()
    except Exception as exc:  # network hiccups shouldn't kill the page
        rows, ytm_error = [], f"YouTube Music unreachable: {exc}"
    pls = [{"title": p["name"], "subtitle": f"Playlist • {p['items']} tracks",
            "image": p["image"], "link": (f"/local/{p['id']}", ""), "playable": None}
           for p in db.list_playlists()]
    return render(request, "index.html", quick=track_cards(quick),
                  history=track_cards(history), rows=rows, local_pls=pls,
                  ytm_error=ytm_error)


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


@app.get("/library")
def library(request: Request):
    return render(request, "library.html", favorites=db.list_favorites(),
                  playlists=db.list_playlists(), history=db.list_history(30))


@app.get("/playlist/{list_id}")
def playlist_page(request: Request, list_id: str):
    try:
        header, tracks = ytm.playlist_detail(list_id)
    except Exception as exc:
        raise HTTPException(502, f"Could not load playlist: {exc}")
    return render(request, "detail.html", header=header, tracks=tracks,
                  back_link="/", extra_actions=[])


@app.get("/album/{browse_id}")
def album_page(request: Request, browse_id: str):
    try:
        header, tracks = ytm.album_detail(browse_id)
    except Exception as exc:
        raise HTTPException(502, f"Could not load album: {exc}")
    return render(request, "detail.html", header=header, tracks=tracks,
                  back_link="/", extra_actions=[])


@app.get("/artist/{browse_id}")
def artist_page(request: Request, browse_id: str):
    try:
        header, songs, shelves = ytm.artist_detail(browse_id)
    except Exception as exc:
        raise HTTPException(502, f"Could not load artist: {exc}")
    return render(request, "artist.html", header=header, songs=songs, shelves=shelves)


@app.get("/local/{pid:int}")
def local_playlist_page(request: Request, pid: int):
    pl = db.get_playlist_local(pid)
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
    return stream_mod.stream_audio(video_id, request)


@app.get("/api/favorites")
def api_favorites():
    return JSONResponse(db.list_favorites())


@app.post("/api/favorite")
def api_favorite(track: dict = Body(...)):
    if not track.get("videoId"):
        raise HTTPException(422, "videoId required")
    return {"favorited": db.toggle_favorite(track)}


@app.post("/api/history")
def api_history(track: dict = Body(...)):
    if track.get("videoId"):
        db.record_history(track)
    return {"ok": True}


@app.get("/api/playlists")
def api_playlists():
    return JSONResponse(db.list_playlists())


@app.post("/api/playlists")
def api_create_playlist(payload: dict = Body(...)):
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(422, "name required")
    return db.create_playlist(name[:100])


@app.delete("/api/playlists/{pid:int}")
def api_delete_playlist(pid: int):
    return {"deleted": db.delete_playlist(pid)}


@app.post("/api/playlists/{pid:int}/items")
def api_add_item(pid: int, track: dict = Body(...)):
    if not track.get("videoId"):
        raise HTTPException(422, "videoId required")
    if not db.add_playlist_item(pid, track):
        raise HTTPException(404, "playlist not found")
    return {"ok": True}


@app.delete("/api/playlists/{pid:int}/items/{video_id}")
def api_remove_item(pid: int, video_id: str):
    return {"removed": db.remove_playlist_item(pid, video_id)}


@app.get("/api/track/{video_id}")
def api_track(video_id: str):
    try:
        return ytm.song_meta(video_id)
    except Exception as exc:
        raise HTTPException(502, str(exc))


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
    uvicorn.run("app.main:app", host="127.0.0.1", port=8090, reload=False)


if __name__ == "__main__":
    run()
