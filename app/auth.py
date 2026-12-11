"""Accounts: scrypt password hashes (stdlib) + signed session cookies."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time

from fastapi import Request

from . import db

SECRET_FILE = db.DATA_DIR / "secret.key"
COOKIE = "ytm_session"
SESSION_TTL = 30 * 86400  # 30 days
USERNAME_RE = re.compile(r"^[a-z0-9_.-]{2,32}$")
MIN_PASSWORD = 6
_SCRYPT = dict(n=16384, r=8, p=1, dklen=32, maxmem=64 * 1024 * 1024)


def _secret() -> bytes:
    if SECRET_FILE.exists():
        return SECRET_FILE.read_bytes()
    key = secrets.token_bytes(32)
    SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    # create with 0600 from the start (write-then-chmod has a permission gap)
    try:
        fd = os.open(SECRET_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:  # another worker won the race
        return SECRET_FILE.read_bytes()
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


# ------------------------------------------------------------- passwords

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    n, r, p = _SCRYPT["n"], _SCRYPT["r"], _SCRYPT["p"]
    return f"scrypt${n}${r}${p}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_hex, hash_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = bytes.fromhex(hash_hex)
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex),
                                n=int(n), r=int(r), p=int(p), dklen=len(expected),
                                maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(digest, expected)
    except (ValueError, TypeError):
        return False


# -------------------------------------------------------------- sessions

# verified when a login name does not exist, so "unknown user" cannot answer
# faster than "wrong password" (no user enumeration via response timing)
DUMMY_HASH = hash_password(secrets.token_hex(16))


def _sign(uid: int, expires: float, epoch: int) -> str:
    payload = f"{uid}|{int(expires)}|{int(epoch)}"
    mac = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{payload}|{mac}"


def _unsign(value: str) -> tuple[int, int] | None:
    try:
        uid_s, exp_s, epoch_s, mac = value.split("|")
    except ValueError:
        return None
    payload = f"{uid_s}|{exp_s}|{epoch_s}"
    want = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(mac, want):
        return None
    try:
        if int(exp_s) < time.time():
            return None
        return int(uid_s), int(epoch_s)
    except ValueError:
        return None


def user_from_request(request: Request) -> dict | None:
    user = getattr(request.state, "user", None)
    if user:
        return user
    cookie = request.cookies.get(COOKIE)
    if not cookie:
        return None
    got = _unsign(cookie)
    if got is None:
        return None
    uid, epoch = got
    user = db.get_user(uid)
    # session_epoch mismatch => password was changed since this cookie was made
    if user and int(user.get("session_epoch") or 0) == epoch:
        request.state.user = user
        return user
    return None


def start_session(response, uid: int, epoch: int = 0) -> None:
    response.set_cookie(COOKIE, _sign(uid, time.time() + SESSION_TTL, epoch),
                        max_age=SESSION_TTL, path="/", httponly=True,
                        samesite="lax")


def end_session(response) -> None:
    response.delete_cookie(COOKIE, path="/")


# ----------------------------------------------------------- validation

def valid_credentials(username: str, password: str) -> tuple[str | None, str, str]:
    """Returns (error, normalized_username, password)."""
    username = (username or "").strip().lower()
    password = password or ""
    if not USERNAME_RE.match(username):
        return ("Username: 2-32 chars, only a-z 0-9 . _ -", username, password)
    if len(password) < MIN_PASSWORD:
        return (f"Password must be at least {MIN_PASSWORD} characters", username, password)
    return (None, username, password)
