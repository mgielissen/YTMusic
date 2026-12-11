"""Range-aware audio stream proxy.

Google stream URLs are IP-bound and expire, so we resolve them server-side
and proxy the bytes to the browser ourselves (keeps seeking working via
HTTP Range requests).
"""

from __future__ import annotations

import urllib.error
import urllib.request

from fastapi import Request
from fastapi.responses import Response, StreamingResponse

from . import ytm

UA = ("Mozilla/5.0 (X11; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0")
# the only upstream headers worth relaying; hop-by-hop headers (connection,
# transfer-encoding, ...) must never be copied
RELAY = ("content-length", "content-range", "accept-ranges", "content-type")


def _chunks(resp, size: int = 65536):
    try:
        while True:
            block = resp.read(size)
            if not block:
                break
            yield block
    finally:
        resp.close()


def stream_audio(video_id: str, request: Request) -> Response:
    try:
        url = ytm.get_stream(video_id)
    except LookupError as exc:
        return Response(content=str(exc).encode(), status_code=404, media_type="text/plain")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    rng = request.headers.get("range")
    if rng:
        req.add_header("Range", rng)
    try:
        resp = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as exc:
        headers = {k: v for k in RELAY
                   if k != "content-type" and (v := exc.headers.get(k))}
        return Response(status_code=exc.code, headers=headers)
    headers = {k: v for k in RELAY if (v := resp.headers.get(k))}
    headers["Cache-Control"] = "no-store"
    headers["Accept-Ranges"] = "bytes"
    media = resp.headers.get("content-type") or "audio/mp4"
    return StreamingResponse(_chunks(resp), status_code=resp.status or 200,
                             headers=headers, media_type=media)
