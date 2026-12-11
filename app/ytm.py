"""Thin, defensive wrapper around ytmusicapi with TTL caching and
normalized shapes for templates/JS."""

from __future__ import annotations

import re
import time
from threading import Lock

from ytmusicapi import YTMusic

_mus: YTMusic | None = None
_lock = Lock()
_cache: dict[str, tuple[float, object]] = {}
_CACHE_MAX = 400  # hard ceiling: unique keys may come from user-driven traffic


def _store(key: str, expire: float, val) -> None:
    """Bound the TTL cache: drop expired entries first, then the ones that
    expire soonest."""
    if len(_cache) >= _CACHE_MAX:
        now = time.time()
        for k in [k for k, (exp, _) in _cache.items() if exp <= now]:
            _cache.pop(k, None)
        if len(_cache) >= _CACHE_MAX:
            victims = len(_cache) - _CACHE_MAX + 1
            for k, _ in sorted(_cache.items(), key=lambda kv: kv[1][0])[:victims]:
                _cache.pop(k, None)
    _cache[key] = (expire, val)


def mus() -> YTMusic:
    global _mus
    if _mus is None:
        with _lock:
            if _mus is None:
                _mus = YTMusic()
    return _mus


def cached(key: str, ttl: float, fn):
    now = time.time()
    hit = _cache.get(key)
    if hit and hit[0] > now:
        return hit[1]
    val = fn()
    _store(key, now + ttl, val)
    return val


# ---------------------------------------------------------------- helpers

def _text(x) -> str:
    """Best-effort extraction of display text from ytmusicapi blobs."""
    if x is None:
        return ""
    if isinstance(x, str):
        return x
    if isinstance(x, (int, float)):
        return str(x)
    if isinstance(x, dict):
        if "text" in x:
            return str(x["text"])
        if "runs" in x and isinstance(x["runs"], list):
            return "".join(_text(r) for r in x["runs"])
        if "name" in x:
            return _text(x["name"])
        if "simpleText" in x:
            return str(x["simpleText"])
    if isinstance(x, list):
        return ", ".join(filter(None, (_text(i) for i in x)))
    return str(x)


def _img(th) -> str | None:
    if isinstance(th, dict):
        th = th.get("thumbnails") or th.get("items") or th.get("url")
    if isinstance(th, str):
        return th
    if isinstance(th, list) and th:
        last = th[-1]
        if isinstance(last, dict):
            return last.get("url")
        return None
    return None


def pick_image(it: dict) -> str | None:
    """Thumbnail for any YT Music item: real thumbnails live under different
    keys per response shape; AI/auto items only carry musicFallbackThumbnails,
    and plain tracks can derive the art from their videoId."""
    for key in ("thumbnail", "thumbnails", "musicFallbackThumbnails", "items"):
        if (img := _img(it.get(key))):
            return img
    for key in ("musicThumbnail", "musicResponsiveThumbnailData", "musicResponsiveThumbnail"):
        data = it.get(key)
        if isinstance(data, dict):
            data = data.get("data") or data
            for sub in ("thumbnail", "thumbnails", "musicFallbackThumbnails",
                        "musicResponsiveThumbnailData", "image"):
                if (img := _img(data.get(sub))):
                    return img
    if it.get("videoId"):
        return f"https://i.ytimg.com/vi/{it['videoId']}/hqdefault.jpg"
    return None


def _seconds(item) -> int | None:
    for key in ("duration_seconds", "duration", "length"):
        d = item.get(key)
        if isinstance(d, bool):
            continue
        if isinstance(d, (int, float)):
            return int(d)
        if isinstance(d, str) and re.fullmatch(r"[\d:]+", d):
            secs = 0
            for part in d.split(":"):
                if part:
                    secs = secs * 60 + int(part)
            return secs
    return None


def strip_html(s) -> str:
    s = _text(s)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def strip_list_prefix(list_id: str) -> str:
    for pre in ("VL", "LA"):
        if list_id.startswith(pre):
            return list_id[len(pre):]
    return list_id


def norm_track(t: dict) -> dict | None:
    """Normalize any item that has a videoId into a playable track dict."""
    if not isinstance(t, dict):
        return None
    vid = t.get("videoId")
    if not vid:
        return None
    artists = ", ".join(filter(None, (_text(a) for a in t.get("artists") or [])))
    if not artists:
        artists = _text(t.get("author")) or _text(t.get("podcast"))
    aid = next((a.get("id") for a in t.get("artists") or []
                if isinstance(a, dict) and a.get("id")), None)
    return {
        "videoId": vid,
        "title": _text(t.get("title")) or "Unknown title",
        "artist": artists or "Unknown artist",
        "artistId": aid,
        "album": _text(t.get("album")),
        "image": pick_image(t),
        "duration": _seconds(t),
    }


def norm_card(it: dict) -> dict | None:
    """Normalize a search/home/artist item into a clickable card."""
    if not isinstance(it, dict):
        return None
    kind = (it.get("resultType") or it.get("type") or "").lower()
    title = _text(it.get("title")) or _text(it.get("name"))
    if not title and kind == "artist":
        title = _text(it.get("artists"))
    if not title:
        return None
    playable = norm_track(it)
    bid = _text(it.get("browseId"))
    if kind == "artist" and not bid:  # some search shapes hide the id here
        arts = it.get("artists") or []
        if arts and isinstance(arts[0], dict):
            bid = _text(arts[0].get("id"))
    if kind == "artist" and not bid:
        bid = _text(it.get("id"))
    pid = _text(it.get("playlistId") or it.get("audioPlaylistId"))
    link = None
    if playable and it.get("videoType", "").startswith("MUSIC_VIDEO_TYPE_ATV"):
        link = None  # playable song tile
    elif kind == "artist" or (bid.startswith("UC") and not pid):
        link = ("/artist/", bid)
    elif bid.startswith("MPRE") or kind in ("album", "single", "ep"):
        link = ("/album/", bid.removeprefix("MPRE") if not bid.startswith("MPRE") else bid)
    elif pid:
        link = ("/playlist/", strip_list_prefix(pid))
    elif bid.startswith(("VL", "PL", "RD", "LA")):
        link = ("/playlist/", strip_list_prefix(bid))
    elif bid.startswith("MPSP"):
        link = ("/playlist/", bid)
    elif bid.startswith("UC"):
        link = ("/artist/", bid)
    sub = _text(it.get("subtitle")) or _text(it.get("description"))
    if not sub:
        bits = []
        artists = _text(it.get("artists"))
        if kind in ("album", "single", "ep") and artists:
            bits.append(artists)
        if it.get("year"):
            bits.append(_text(it["year"]))
        if it.get("itemCount"):
            bits.append(f"{it['itemCount']} tracks")
        if it.get("author"):
            bits.append(_text(it["author"]))
        if it.get("subscribers"):
            bits.append(f"{_text(it['subscribers'])} subscribers")
        if playable:
            bits.append(playable["artist"])
        sub = " • ".join(filter(None, bits))
    return {
        "title": title,
        "subtitle": sub,
        "image": pick_image(it),
        "link": link,
        "playable": playable,
    }


# ------------------------------------------------------------------ APIs

def search(q: str) -> list[dict]:
    return cached(f"search:{q.lower()}", 900, lambda: mus().search(q, limit=40) or [])


def radio_tracks(video_id: str, limit: int = 50) -> list[dict]:
    """Similar tracks seeded by a track — the radio / autoplay queue."""
    def fetch():
        try:
            res = mus().get_watch_playlist(videoId=video_id, radio=True, limit=limit)
        except Exception:
            return []
        out, seen = [], {video_id}
        for it in (res or {}).get("tracks") or []:
            t = norm_track(it)
            if t and t["videoId"] not in seen:
                seen.add(t["videoId"])
                out.append(t)
        return out[:limit]
    return cached(f"radio:{video_id}", 6 * 3600, fetch)


def search_groups(q: str) -> dict:
    """Group search results into buckets for the results page."""
    res = search(q)
    if isinstance(res, dict):  # defensive: legacy shape
        res = res.get("results") or []
    groups: dict[str, list] = {"top": [], "songs": [], "videos": [], "albums": [],
                               "artists": [], "playlists": [], "podcasts": [], "episodes": [], "other": []}
    for it in res:
        if not isinstance(it, dict):
            continue
        if it.get("category") == "Top result":
            groups["top"].append(it)
            continue
        rt = (it.get("resultType") or "").lower()
        groups.setdefault(rt if rt in groups else "other", []).append(it)
    return groups


def mood_categories() -> dict[str, list[dict]]:
    """YT Music mood/genre catalog: {category: [{title, params}, ...]}."""
    def fetch():
        try:
            res = mus().get_mood_categories() or {}
        except Exception:
            return {}
        out = {}
        for cat, lst in res.items():
            entries = [{"title": _text(i.get("title")), "params": i["params"]}
                       for i in lst or []
                       if isinstance(i, dict) and i.get("params") and _text(i.get("title"))]
            if entries:
                out[str(cat)] = entries
        return out
    return cached("moods", 6 * 3600, fetch)


def mood_playlists(params: str, limit: int = 40) -> list[dict]:
    def fetch():
        try:
            res = mus().get_mood_playlists(params) or []
        except Exception:
            return []
        return [c for c in (norm_card(i) for i in res) if c][:limit]
    return cached(f"moodp:{params}", 6 * 3600, fetch)


def home_rows(limit: int = 6) -> list[dict]:
    def fetch():
        rows = mus().get_home(limit=limit) or []
        out = []
        for row in rows:
            contents = [c for c in map(norm_card, row.get("contents") or []) if c]
            if len(contents) >= 4:
                out.append({"title": _text(row.get("title")) or "Browse", "cards": contents})
        return out
    return cached(f"home:{limit}", 1800, fetch)


def get_album(browse_id: str) -> dict:
    return cached(f"album:{browse_id}", 3600, lambda: mus().get_album(browse_id))


def album_detail(browse_id: str) -> tuple[dict, list[dict]]:
    data = get_album(browse_id)
    tracks = [t for t in map(norm_track, data.get("tracks") or []) if t]
    apid = data.get("audioPlaylistId")
    if not tracks and apid:
        try:
            pl = get_playlist(apid)
            tracks = [t for t in map(norm_track, pl.get("tracks") or []) if t]
        except Exception:
            pass
    art = _img(data.get("thumbnails") or data.get("thumbnail"))
    # album tracks rarely carry their own thumbnail: fall back to the album art
    for t in tracks:
        t["image"] = t["image"] or art
    header = {
        "title": _text(data.get("title")),
        "subtitle": _text(data.get("description")) and strip_html(data.get("description")),
        "kind": _text(data.get("type")) or "Album",
        "image": art,
        "meta": " • ".join(filter(None, [
            _text(data.get("artists")),
            _text(data.get("year")),
            f"{len(tracks)} tracks" if tracks else "",
        ])),
    }
    return header, tracks


def get_playlist(playlist_id: str) -> dict:
    pid = strip_list_prefix(playlist_id)
    return cached(f"playlist:{pid}", 3600, lambda: mus().get_playlist(pid))


def playlist_detail(playlist_id: str) -> tuple[dict, list[dict]]:
    data = get_playlist(playlist_id)
    tracks = [t for t in map(norm_track, data.get("tracks") or []) if t]
    header = {
        "title": _text(data.get("name") or data.get("title")) or "Playlist",
        "subtitle": strip_html(data.get("description")),
        "kind": "Playlist",
        "image": _img(data.get("thumbnails") or data.get("thumbnail")),
        "meta": " • ".join(filter(None, [
            _text(data.get("author") or (data.get("owner") or {}).get("name")),
            f"{data.get('trackCount') or len(tracks)} tracks",
            _text(data.get("duration")),
        ])),
    }
    return header, tracks


def get_artist(browse_id: str) -> dict:
    return cached(f"artist:{browse_id}", 3600, lambda: mus().get_artist(browse_id))


def _results(v) -> list:
    """ytmusicapi section shapes differ: plain list or {'results': [...]}.

    """
    if isinstance(v, dict):
        return v.get("results") or []
    return v or []


def artist_detail(browse_id: str) -> tuple[dict, list[dict], list[dict]]:
    """Returns (header, top_songs, shelf_rows)."""
    data = get_artist(browse_id)
    header = {
        "title": _text(data.get("name") or data.get("title")) or "Artist",
        "subtitle": strip_html(data.get("description")),
        "kind": "Artist",
        "image": _img(data.get("thumbnails")),
        "meta": " • ".join(filter(None, [
            "Artist",
            _text(data.get("monthlyListeners")),
            _text(data.get("subscribers")),
            _text(data.get("views")),
        ])),
    }
    songs = [t for t in map(norm_track, _results(data.get("songs"))) if t][:10]
    shelves: list[dict] = []
    for key, label in (("albums", "Albums"), ("singles", "Singles"),
                       ("videos", "Videos"), ("related", "Fans also like"),
                       ("playlists", "Playlists")):
        cards = [c for c in map(norm_card, _results(data.get(key))) if c][:12]
        if cards:
            shelves.append({"title": label, "cards": cards})
    if not shelves and not songs:  # older shape fallback: generic sections list
        for sec in data.get("sections") or []:
            stype = (sec.get("type") or "").lower()
            if stype == "songs":
                songs = [t for t in map(norm_track, _results(sec.get("contents"))) if t][:10]
            else:
                cards = [c for c in map(norm_card, _results(sec.get("contents"))) if c][:12]
                if cards:
                    shelves.append({"title": stype.title() or "More", "cards": cards})
    return header, songs, shelves


# ---------------------------------------------------------------- stream

def get_stream(video_id: str) -> str:
    """Resolve (and cache) the direct ad-free audio stream URL.

    Unauthenticated YouTube Music responses ship signature-ciphered
    formats, so we let yt-dlp resolve the best audio-only stream.
    """
    key = f"stream:{video_id}"
    hit = _cache.get(key)
    if hit and hit[0] > time.time():
        if hit[1]:
            return hit[1]  # type: ignore[return-value]
        raise LookupError(f"No audio stream for {video_id}")
    try:
        url = _resolve_stream(video_id)
    except LookupError:
        _store(key, time.time() + 300, None)
        raise
    ttl = 3 * 3600  # signed URLs stay valid for ~6 h; refresh well before
    _store(key, time.time() + ttl, url)
    return url


def _resolve_stream(video_id: str) -> str:
    import yt_dlp

    opts = {
        "format": "bestaudio[ext=webm] / bestaudio[acodec^=opus] / bestaudio / best",
        "noprogress": True,
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "playlist_items": None,
        "extractor_args": {"youtubemusic": {"skip_premium_check": True}},
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"https://music.youtube.com/watch?v={video_id}",
                                download=False)
    if info.get("_type") == "playlist":  # defensive
        info = (info.get("entries") or [{}])[0]
    url = info.get("url")
    if not url:
        fmts = info.get("formats") or []
        audio = [f for f in fmts if str(f.get("vcodec", "none")) == "none" and f.get("url")]
        pool = [f for f in audio if "opus" in str(f.get("acodec", ""))] or audio or fmts
        best = max(pool, key=lambda f: f.get("tbr") or 0) if pool else None
        url = (best or {}).get("url")
    if not url:
        raise LookupError(f"No audio stream available for {video_id}")
    return url


def song_meta(video_id: str) -> dict:
    def fetch():
        song = mus().get_song(video_id)
        vd = song.get("videoDetails") or {}
        return {
            "videoId": video_id,
            "title": _text(vd.get("title")) or video_id,
            "artist": _text(vd.get("author")),
            "album": "",
            "image": _img(vd.get("thumbnail")),
            "duration": int(vd.get("lengthSeconds") or 0) or None,
        }
    return cached(f"meta:{video_id}", 86400, fetch)  # type: ignore[return-value]
