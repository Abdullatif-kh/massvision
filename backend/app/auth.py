"""People sign in with a password and get a session token; boards and gateways carry a token of their own.
Only hashes of tokens are stored, so a stolen database does not open anything."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

from fastapi import Depends, Header, HTTPException, Request

from . import config, logbus
from .db import db, one

HASH_ROUNDS = 250_000
SESSION_SECONDS = 30 * 24 * 3600          # 30 days, renewed while in use
MAX_FAILURES, FAILURE_WINDOW = 8, 600     # wrong passwords per name and address in ten minutes
_failures: dict[tuple, deque] = defaultdict(deque)
_devices: dict[str, dict] = {}            # token digest -> device, so a report every second does not read the database
_lock = threading.Lock()


def fail(code: int, message: str):
    raise HTTPException(code, message)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), HASH_ROUNDS).hex()


def create_user(username: str, password: str, role: str):
    salt = secrets.token_hex(16)
    with db() as c:
        if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            fail(409, "That username is taken")
        c.execute("INSERT INTO users(username,password_hash,salt,role) VALUES(?,?,?,?)", (username, hash_password(password, salt), salt, role))


def is_local(request: Request) -> bool:
    """On this computer, and not passed on by a proxy that only looks local."""
    return bool(request.client and request.client.host in ("127.0.0.1", "::1", "testclient") and "x-forwarded-for" not in request.headers)


def check_setup(request: Request, code: str):
    if config.SETUP_CODE:
        if not hmac.compare_digest(code, config.SETUP_CODE):
            fail(403, "Wrong setup code")
    elif not is_local(request):
        fail(403, "Set MASSVISION_SETUP_CODE on the server first, then enter that code here")


def login(username: str, password: str, address: str) -> dict:
    now, key = time.time(), (username, address)
    with _lock:
        tries = _failures[key]
        while tries and now - tries[0] > FAILURE_WINDOW:
            tries.popleft()
        if len(tries) >= MAX_FAILURES:
            fail(429, "Too many wrong passwords. Wait ten minutes.")
    row = one("SELECT password_hash,salt,role FROM users WHERE username=?", (username,))
    check = hash_password(password, row["salt"] if row else "00" * 16)               # the same work for a name that does not exist
    if not row or not hmac.compare_digest(row["password_hash"], check):
        with _lock:
            _failures[key].append(now)
        fail(401, "Wrong username or password")
    with _lock:
        _failures.pop(key, None)
    token = secrets.token_urlsafe(40)
    with db() as c:
        c.execute("DELETE FROM sessions WHERE expires<?", (now,))
        c.execute("INSERT INTO sessions(digest,username,expires) VALUES(?,?,?)", (digest(token), username, now + SESSION_SECONDS))
    logbus.add("server", "info", f"{username} signed in")
    return {"token": token, "username": username, "role": row["role"]}


def bearer(authorization: str | None = Header(default=None)) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        fail(401, "Sign in first")
    return digest(authorization[7:])


def seller(token: str = Depends(bearer)) -> dict:
    """Anyone who may sell: the owner or a cashier."""
    now = time.time()
    row = one("SELECT u.username, u.role, s.expires FROM sessions s JOIN users u ON u.username=s.username WHERE s.digest=? AND s.expires>?", (token, now))
    if row is None:
        fail(401, "Sign in again")
    if row["expires"] - now < SESSION_SECONDS - 86400:
        with db() as c:
            c.execute("UPDATE sessions SET expires=? WHERE digest=?", (now + SESSION_SECONDS, token))
    return {"username": row["username"], "role": row["role"], "session": token}


def owner(user: dict = Depends(seller)) -> dict:
    if user["role"] != "owner":
        fail(403, "Only the owner can do this")
    return user


def _device(token: str, kind: str) -> dict:
    known = _devices.get(token)
    if known is None:
        known = one("SELECT id,type,name FROM devices WHERE token_hash=?", (token,))
        if known is None:
            fail(401, "Unknown device. Pair it again.")
        known["written"] = 0.0
        _devices[token] = known
    if known["type"] != kind:
        fail(403, f"This token does not belong to a {kind}")
    now = time.time()
    if now - known["written"] > 60:
        known["written"] = now
        with db() as c:
            c.execute("UPDATE devices SET last_seen=? WHERE id=?", (now, known["id"]))
    return known


def scale_device(token: str = Depends(bearer)) -> dict:
    return _device(token, "scale")


def gateway_device(token: str = Depends(bearer)) -> dict:
    return _device(token, "gateway")


def forget_devices():
    """Call after a device is paired again or removed: its old token stops working at once."""
    _devices.clear()
