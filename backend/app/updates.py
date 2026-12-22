"""Keeping the boards up to date without a cable: their firmware, and the model of the camera.

The files wait on this server (web/firmware, made for exactly this version; a model of your own is in the database). An update travels like every
other command, in the answer to the scale's next report: what it is, its size, its SHA-256 and a ticket. The board downloads the file with the
ticket, compares the checksum before it uses anything, and goes back to the old firmware by itself if the new one cannot reach the server."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import struct
import time

from fastapi import APIRouter, Depends, Request, Response

from . import config, live, logbus
from .auth import fail, owner
from .db import db, get_setting, one, put_setting, rows

router = APIRouter(prefix="/api")
Owner = Depends(owner)
FIRST = (2, 2, 0)                   # older firmware cannot fetch updates: one last time with the cable
TICKET_SECONDS, UPDATE_SECONDS = 900, 420
HEADER, MODEL_MOST = 1024, 2 * 1024 * 1024
_tickets: dict[str, tuple[str, float]] = {}
_firmware: dict[str, bytes] = {}


# ================================================================ the model
def unpack_model(data: bytes) -> dict:
    """Reads a .mvmodel file (made by model/train.py). Layout: magic, number of names, bytes, input size, SHA-256, accuracy in thousandths,
    names from byte 64 on, and the .tflite from byte 1024 on. The camera board stores and reads the very same file."""
    if len(data) < HEADER + 1000 or data[:4] != b"MVM1":
        fail(422, "This is not a MassVision model. Choose the .mvmodel file that the training made.")
    count, length, size = struct.unpack_from("<III", data, 4)
    names, body = data[64:512].split(b"\0", 1)[0].decode("utf-8", "replace").split(","), data[HEADER:]
    if length != len(body) or len(data) > MODEL_MOST or hashlib.sha256(body).digest() != data[16:48]:
        fail(422, "The model file is damaged. Download it again.")
    if count != len(names) or not 2 <= count <= 24 or len(set(names)) != count or "other" not in names or not all(re.fullmatch(r"[\w-]{1,40}", n) for n in names):
        fail(422, "The names inside the model file are not valid")
    if body[4:8] != b"TFL3" or size not in (96, 128, 160):
        fail(422, "This model does not fit the camera board")
    return {"sha": hashlib.sha256(body).hexdigest(), "labels": names, "bytes": length, "accuracy": struct.unpack_from("<I", data, 48)[0] / 1000}


def model() -> dict:
    """The model the camera boards should run: your own, or the one inside the firmware."""
    own = get_setting("model")
    return {**json.loads(own), "own": True} if own else {"sha": config.MODEL_SHA256, "labels": config.LABELS, "own": False}


def trusted(sha: str) -> bool:
    """Results of these models are accepted. The built-in one stays valid: a board keeps selling with it until its update has arrived."""
    return sha.lower() in (config.MODEL_SHA256, model()["sha"])


@router.get("/model")
def model_info(_: dict = Owner):
    return {**model(), "missing": [n for n in model()["labels"] if n != "other" and n not in live.catalog()]}


@router.post("/model", status_code=201)
async def model_upload(request: Request, user: dict = Owner):
    if int(request.headers.get("content-length") or 0) > MODEL_MOST:
        fail(413, "The model is too large for the camera board")
    data = await request.body()
    info = {**unpack_model(data), "added": time.time()}
    with db() as c:
        c.execute("INSERT INTO files(name,created,data) VALUES('model',?,?) ON CONFLICT(name) DO UPDATE SET created=excluded.created,data=excluded.data", (time.time(), data))
    put_setting("model", json.dumps(info))
    logbus.add("server", "info", f"{user['username']} added a new model: {', '.join(info['labels'])}")
    return model_info(user)


@router.delete("/model")
def model_remove(user: dict = Owner):
    """Back to the model that is inside the firmware."""
    with db() as c:
        c.execute("DELETE FROM files WHERE name='model'")
        c.execute("DELETE FROM settings WHERE key='model'")
    return model_info(user)


# ================================================================ the files
def content(what: str) -> bytes:
    """scale / camera: firmware. model: your own model; an empty file means "use the built-in one"."""
    if what == "model":
        found = one("SELECT data FROM files WHERE name='model'")
        return bytes(found["data"]) if found else b"MVM0" + bytes(HEADER - 4)
    if what not in _firmware:
        path = config.WEB_DIR / "firmware" / f"{what}-app.bin"
        if not path.exists():
            fail(404, "This server has no firmware files")
        _firmware[what] = path.read_bytes()
    return _firmware[what]


def order(what: str) -> str:
    """The argument of the command: kind:size:sha256:ticket"""
    now = time.time()
    for old in [t for t, (_, until) in _tickets.items() if until < now]:
        del _tickets[old]
    ticket, data = secrets.token_hex(16), content(what)
    _tickets[ticket] = what, now + TICKET_SECONDS
    return f"{what}:{len(data)}:{hashlib.sha256(data).hexdigest()}:{ticket}"


@router.get("/device/update/{ticket}")
def download(ticket: str):
    what, until = _tickets.get(ticket, ("", 0))
    if until < time.time():
        fail(404, "This ticket is not valid any more")
    return Response(content(what), media_type="application/octet-stream")


# ================================================================ what is installed, and the one button
def number(text: str | None) -> tuple:
    found = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(map(int, found.groups())) if found else (0, 0, 0)


def state_of(scale: live.Scale, version: str) -> dict:
    """For each part: ok, old (one button updates it), cable (needs USB once), or unknown."""
    s, newest, on = scale.status, number(version), scale.online()
    fw, cam = number(s.get("fw")), number(s.get("cam_fw"))
    parts = {"scale": "unknown" if not s.get("fw") else "cable" if fw < FIRST else "old" if fw < newest else "ok"}
    parts["camera"] = "unknown" if not s.get("link") else ("cable" if fw >= FIRST else "unknown") if not s.get("cam_fw") else "old" if cam < newest else "ok"
    sha = s.get("cam_model")
    parts["model"] = "unknown" if not sha or parts["camera"] in ("unknown", "cable") else "ok" if model()["sha"].startswith(sha) else "old"
    busy = [q for q in ([scale.inflight] if scale.inflight else []) + list(scale.queue) if q["op"] == "update"]
    last = next((r for r in reversed(list(scale.results.values())) if r["op"] == "update" and r["done"]), None)
    return {"id": scale.id, "name": scale.name, "online": on, "parts": parts, "installed": {"scale": s.get("fw"), "camera": s.get("cam_fw"), "model": sha},
            "busy": [q["arg"].split(":")[0] for q in busy], "problem": last["error"] if last and not last["ok"] and not busy else None}


@router.get("/updates")
def updates(request: Request, _: dict = Owner):
    scales = [live.scale(d["id"]) for d in rows("SELECT id FROM devices WHERE type='scale' AND gateway IS NULL ORDER BY name")]
    for s in scales:
        s.watched = time.time()
    with live.LOCK:
        return {"version": request.app.version, "model": model(), "scales": [state_of(s, request.app.version) for s in scales]}


@router.post("/scales/{scale_id}/update", status_code=202)
def update(scale_id: str, request: Request, user: dict = Owner):
    """Everything on this scale that is old, one after the other: scale board, camera board, model."""
    if not one("SELECT 1 AS x FROM devices WHERE id=? AND type='scale' AND gateway IS NULL", (scale_id,)):
        fail(404, "No such scale")
    scale = live.scale(scale_id)
    with live.LOCK:
        now = state_of(scale, request.app.version)
        if now["busy"]:
            fail(409, "This scale is already being updated")
        if scale.session:
            fail(409, "Take the item off the scale first")
        todo = [what for what, state in now["parts"].items() if state == "old"]
        if "scale" in todo and get_setting("model") and "model" not in todo:
            todo.append("model")                                              # the camera reports its model only after the scale board is new
        if not todo:
            fail(409, "This scale is up to date")
        try:
            for what in todo:
                scale.command("update", order(what), UPDATE_SECONDS)
        except ValueError as e:
            fail(409, str(e))
    logbus.add("server", "info", f"{user['username']} updates {scale.name}: {', '.join(todo)}")
    return {"updating": todo}
