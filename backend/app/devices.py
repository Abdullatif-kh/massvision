"""What the scales send, and everything on the Developer page: pairing, calibration, test photos, teaching photos, health and logs."""
from __future__ import annotations

import csv
import io
import json
import re
import secrets
import time
import zipfile
from collections import deque

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import auth, diag, live, logbus, updates
from .auth import fail, owner, scale_device, seller
from .db import db, get_setting, one, put_setting, rows

router = APIRouter(prefix="/api")
Seller, Owner, Device = Depends(seller), Depends(owner), Depends(scale_device)
SHOTS_KEPT, PHOTOS_KEPT = 80, 4000


# ================================================================ sent by a scale
class Report(BaseModel):
    grams: int = Field(ge=0, le=100_000)
    stable: bool
    cal: bool = True                          # calibrated: grams are real grams
    link: bool | None = None                  # the camera board answers
    sec: bool | None = None                   # messages between the two boards are encrypted
    ch: int | None = None
    rssi: int | None = None
    bot_temp: float | None = None
    cam_temp: float | None = None
    raw: int | None = None
    delta: int | None = None
    range8: int | None = None
    thr: int | None = None
    stab: int | None = None
    present: bool | None = None
    state: str | None = Field(default=None, max_length=24)
    up: int | None = None
    heap: int | None = None
    fw: str | None = Field(default=None, max_length=40)
    ip: str | None = Field(default=None, max_length=40)
    ssid: str | None = Field(default=None, max_length=40)
    nets: list[str] | None = Field(default=None, max_length=8)
    tries: int | None = None
    factor: float | None = None
    cam: dict[str, int | None] | None = None
    cam_fw: str | None = Field(default=None, max_length=40)            # version of the camera board and the start of its model's SHA-256
    cam_model: str | None = Field(default=None, max_length=64)
    log: list[str] | None = Field(default=None, max_length=40)


class Guess(BaseModel):
    label: str = Field(max_length=40)
    conf: float = Field(ge=0, le=1)


class Picture(BaseModel):
    top: list[Guess] | None = Field(default=None, max_length=3)
    mean: int | None = Field(default=None, ge=0, le=255)
    std: int | None = Field(default=None, ge=0, le=255)
    sharp: int | None = Field(default=None, ge=0, le=100_000)
    cam_ms: int | None = None
    infer_ms: int | None = None


class Result(Picture):
    session: str
    label: str = Field(max_length=40)
    confidence: float = Field(ge=0, le=1)
    margin: float = Field(ge=0, le=1)
    model_sha256: str = Field(min_length=64, max_length=64)


class Shot(Picture):
    kind: str = Field(pattern="^(failure|test)$")
    ok: bool
    session: str | None = None
    err: str | None = Field(default=None, max_length=40)
    label: str | None = Field(default=None, max_length=40)
    confidence: float | None = Field(default=None, ge=0, le=1)
    margin: float | None = Field(default=None, ge=0, le=1)


class CommandResult(BaseModel):
    id: int
    ok: bool
    data: dict | None = None
    error: str | None = Field(default=None, max_length=200)


class OfflineSale(BaseModel):
    k: str = Field(min_length=6, max_length=40)                # key made by the scale: a repeat is recognised by it
    t: int = Field(ge=0, le=4_102_444_800)
    fix: int = Field(default=0, ge=0, le=1)                    # 1 = the scale knew the time
    p: str = Field(min_length=1, max_length=40)
    g: int = Field(ge=0, le=100_000)
    pr: str = Field(pattern=r"^\d{1,6}(\.\d{1,2})?$")
    tot: str = Field(pattern=r"^\d{1,8}(\.\d{1,2})?$")


class OfflineBatch(BaseModel):
    sales: list[OfflineSale] = Field(max_length=50)


@router.post("/device/scale")
def report(body: Report, device: dict = Device):
    scale = live.scale(device["id"])
    for line in body.log or []:
        level, source, text = (line.split("|", 2) + ["", ""])[:3] if line.count("|") >= 2 else ("I", "scale", line)
        logbus.add("camera" if source == "cam" else "scale", {"E": "error", "W": "warn", "D": "debug"}.get(level, "info"), f"{scale.name}: {text}")
    with live.LOCK:
        back = not scale.online()
        scale.report(body)
        command, pace, display = scale.next_command(), scale.pace(), scale.display()
        history = time.time() - scale.log_time >= 30
        if history:
            scale.log_time = time.time()
        temp = scale.cam.get("temp") if time.time() - scale.cam_seen < 90 else None
    if back:
        logbus.add("scale", "info", f"{scale.name} is online ({body.fw}, Wi-Fi {body.rssi} dBm)")
    if history:
        with db() as c:
            c.execute("INSERT INTO telemetry(ts,scale_id,bot_temp,cam_temp,rssi,heap) VALUES(?,?,?,?,?,?)",
                      (time.time(), scale.id, body.bot_temp, temp, body.rssi, body.heap))
            c.execute("DELETE FROM telemetry WHERE ts<?", (time.time() - 7 * 86400,))
    return {"ok": True, "session": scale.session, "cmd": command, "next_ms": pace, "display": display,
            "cfg": {"roi": scale.config["roi"], "weigh": scale.config["weigh"], "auto": time.time() > scale.auto_from, "infer": "device", "now": int(time.time()),
                    "prices": live.prices_mark()}}


@router.get("/device/products")
def device_products(_: dict = Device):
    """The scale keeps these prices, so it can go on selling when the internet is down. Only what the camera can recognise: a shop with
    hundreds of products would not fit into the memory of the board."""
    return [{"id": p["id"], "name": p["name"], "price_kg": p["price_kg"], "active": p["active"]} for p in live.catalog().values() if p["id"] in updates.model()["labels"]]


@router.post("/device/scale/recognition")
def result(body: Result, device: dict = Device):
    if not updates.trusted(body.model_sha256):
        logbus.add("camera", "error", "The camera runs a different model than this server trusts: result refused. Open Developer > Updates.")
        fail(403, "Camera model checksum mismatch")
    scale = live.scale(device["id"])
    with live.LOCK:
        steady = scale.stable or time.time() - scale.stable_at < live.STABLE_GRACE
        if not steady or not scale.online() or body.session != scale.session:
            fail(409, "That item is no longer on the scale")
        accepted, problem = scale.accept(body)
        grams, needed, display = scale.grams, max(0, 2 - len(scale.votes)), scale.display()
    out = {"accepted": accepted, "display": display}
    if problem is None:
        out["needed"] = needed
        if get_setting("collect", "0") == "1":
            out.update(diag_id=save_shot(scale, "collect", {**body.model_dump(), "ok": True}, grams)["id"], want_image=True)
        return out
    shot = save_shot(scale, "recognition", {**problem, "ok": True}, grams)
    return {**out, "reason": shot["text"], "hint": shot["hint"], "code": shot["code"], "diag_id": shot["id"], "want_image": shot["want_image"]}


def save_shot(scale: live.Scale, kind: str, data: dict, grams: int | None) -> dict:
    """Remembers a photo's numbers and explains in plain words why it did not work."""
    why = diag.explain(data, {p["id"] for p in live.catalog().values() if p["active"]})
    ok, shot_id = why["code"] == "ok", secrets.token_hex(6)
    if ok and data.get("label"):
        why["text"] = f"Recognised {data['label']} at {diag.pct(data.get('confidence') or 0)}%."
    with db() as c:
        c.execute("INSERT INTO shots(id,created,scale_id,kind,ok,weight_g,label,confidence,margin,top,mean,std,sharp,cam_ms,infer_ms,code,reason,hint) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (shot_id, time.time(), scale.id, kind, int(ok), grams, data.get("label"), data.get("confidence"), data.get("margin"),
                   json.dumps(data.get("top") or []), data.get("mean"), data.get("std"), data.get("sharp"), data.get("cam_ms"), data.get("infer_ms"),
                   why["code"], why["text"], why["hint"]))
        c.execute("DELETE FROM shots WHERE id NOT IN (SELECT id FROM shots ORDER BY created DESC LIMIT ?)", (SHOTS_KEPT,))
        c.execute("DELETE FROM photos WHERE kind='shot' AND id NOT IN (SELECT id FROM shots)")
    logbus.add("camera", "info" if ok else "warn", f"{scale.name}: {why['text']}")
    if not ok and kind != "test":
        with live.LOCK:
            if data.get("session") == scale.session or kind == "failure":
                scale.problem = {"code": why["code"], "text": why["text"], "hint": why["hint"]}
    failed = data.get("err")
    return {"id": shot_id, "want_image": kind in ("test", "collect") or (not ok and (not failed or failed in ("decode", "infer"))), **why}


@router.post("/device/scale/shot")
def shot(body: Shot, device: dict = Device):
    scale = live.scale(device["id"])
    saved = save_shot(scale, body.kind, body.model_dump(), scale.grams if body.session == scale.session else None)
    return {"diag_id": saved["id"], "want_image": saved["want_image"], "reason": saved["text"], "code": saved["code"]}


@router.post("/device/scale/snapshot")
async def snapshot(request: Request, diag: str, _: dict = Device):
    """The photo itself, sent only when somebody needs to see it: a refused item, a test photo, or photo collection."""
    if int(request.headers.get("content-length") or 0) > 300_000:
        fail(413, "Picture too large")
    data = await request.body()
    if not 500 < len(data) <= 300_000 or data[:2] != b"\xff\xd8":
        fail(422, "Not a JPEG picture")
    known = one("SELECT kind,label,weight_g FROM shots WHERE id=?", (diag,)) or fail(404, "Unknown shot")
    save_photo(diag, "shot", known["label"], known["weight_g"], data)
    if known["kind"] in ("collect", "recognition") and get_setting("collect", "0") == "1":
        save_photo("c" + diag, "collected", known["label"], known["weight_g"], data)
    return {"ok": True}


def save_photo(photo_id: str, kind: str, label: str | None, grams: int | None, data: bytes, situation: str | None = None):
    with db() as c:
        c.execute("INSERT INTO photos(id,created,kind,label,weight_g,jpeg,situation) VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET jpeg=excluded.jpeg,"
                  "label=excluded.label,situation=excluded.situation", (photo_id, time.time(), kind, label, grams, data, situation))
        if kind != "shot" and c.execute("SELECT count(*) AS n FROM photos WHERE kind<>'shot'").fetchone()["n"] >= PHOTOS_KEPT:
            put = "INSERT INTO settings(key,value) VALUES('collect','0') ON CONFLICT(key) DO UPDATE SET value='0'"
            c.execute(put)                                                     # full: stop collecting rather than delete somebody's photos


@router.post("/device/scale/cmd-result")
def command_result(body: CommandResult, device: dict = Device):
    with live.LOCK:
        return {"ok": True, "known": live.scale(device["id"]).finish(body.id, body.ok, body.data, body.error)}


@router.post("/device/scale/offline")
def offline(body: OfflineBatch, device: dict = Device):
    """Sales made while the internet was down, with the prices used then. Every key is answered, so the scale never sends one forever."""
    added = 0
    for s in body.sales:
        sale_id, item = f"scale-{s.k}", live.catalog().get(s.p)
        if item and not one("SELECT 1 AS x FROM sales WHERE id=?", (sale_id,)):
            live.save_sale({"id": sale_id, "product_id": item["id"], "product_name": item["name"], "weight_g": s.g, "price_kg": s.pr, "total": s.tot,
                            "created": float(s.t) if s.fix and s.t > 1_700_000_000 else time.time(), "source": "offline", "scale_id": device["id"]})
            added += 1
    if added:
        logbus.add("server", "info", f"{device['name']}: {added} sale(s) made offline were added")
    return {"ok": True, "done": [s.k for s in body.sales]}


# ================================================================ scales, as people see them
class NewScale(BaseModel):
    id: str = Field(pattern="^[a-z0-9-]{3,40}$")
    name: str = Field(min_length=1, max_length=40)
    type: str = Field(default="scale", pattern="^(scale|gateway)$")


class ScaleChange(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    weigh: str | None = Field(default=None, pattern="^(fast|accurate)$")
    roi: tuple[int, int, int] | None = None                    # centre x, centre y, size in the 640x480 picture
    samples: list[tuple[float, float]] | None = Field(default=None, max_length=40)       # calibration: grams, reading


class ItemChoice(BaseModel):
    session: str
    product_id: str


class Command(BaseModel):
    op: str
    arg: str = Field(default="", max_length=40)


def registered(scale_id: str) -> live.Scale:
    if scale_id not in live.SCALES and not one("SELECT 1 AS x FROM devices WHERE id=? AND type='scale'", (scale_id,)):
        fail(404, "No such scale")
    return live.scale(scale_id)


@router.get("/scales")
def scales(_: dict = Seller):
    out = []
    for d in rows("SELECT id,type,name,last_seen,config,gateway FROM devices ORDER BY type DESC, name"):
        entry = {"id": d["id"], "type": d["type"], "name": d["name"], "gateway": d["gateway"], "last_seen": d["last_seen"]}
        if d["gateway"]:
            told = json.loads(d["config"]).get("summary", {})
            entry.update(told, online=bool(told.get("online")) and time.time() - (d["last_seen"] or 0) < 60)
        elif d["type"] == "scale":
            s = live.scale(d["id"])
            entry.update(online=s.online(), last_seen=s.seen or d["last_seen"], link=s.status.get("link"), rssi=s.status.get("rssi"),
                         cal=s.status.get("cal", True), cam_temp=s.cam.get("temp") if time.time() - s.cam_seen < 90 else None)
        else:
            entry.update(online=time.time() - (d["last_seen"] or 0) < 90)
        out.append(entry)
    return out


@router.post("/scales", status_code=201)
def scale_add(body: NewScale, _: dict = Owner):
    """Makes a token for a scale or a gateway. It is shown once: the Install page writes it to the board over USB."""
    token = secrets.token_urlsafe(40)
    with db() as c:
        c.execute("INSERT INTO devices(id,type,name,token_hash) VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET type=excluded.type,name=excluded.name,"
                  "token_hash=excluded.token_hash,gateway=NULL", (body.id, body.type, body.name, auth.digest(token)))
    auth.forget_devices()
    if body.id in live.SCALES:
        live.SCALES[body.id].name = body.name
    return {"id": body.id, "token": token}


@router.patch("/scales/{scale_id}")
def scale_change(scale_id: str, body: ScaleChange, _: dict = Owner):
    scale = registered(scale_id)
    if body.roi:
        cx, cy, size = body.roi
        if not (64 <= size <= 480 and size // 2 <= cx <= 640 - size // 2 and size // 2 <= cy <= 480 - size // 2):
            fail(422, "The picture area must stay inside the picture")
    if body.name:
        scale.name = body.name
    scale.config.update({k: v for k, v in body.model_dump(exclude={"name"}).items() if v is not None})
    with db() as c:
        c.execute("UPDATE devices SET name=?,config=? WHERE id=?", (scale.name, json.dumps(scale.config), scale_id))
    return {"ok": True}


@router.delete("/scales/{scale_id}")
def scale_remove(scale_id: str, _: dict = Owner):
    with db() as c:
        c.execute("DELETE FROM devices WHERE id=? OR gateway=?", (scale_id, scale_id))
    auth.forget_devices()
    live.SCALES.pop(scale_id, None)
    return {"ok": True}


@router.get("/scales/{scale_id}/station")
def station(scale_id: str, _: dict = Seller):
    scale = registered(scale_id)
    scale.watched = time.time()
    with live.LOCK:
        return scale.snapshot()


@router.get("/scales/{scale_id}/hardware")
def hardware(scale_id: str, _: dict = Seller):
    scale = registered(scale_id)
    scale.watched = time.time()
    with live.LOCK:
        return {"online": scale.online(), "last_seen": scale.seen, "config": scale.config, **scale.status,
                "cam": scale.cam if time.time() - scale.cam_seen < 90 else None}


@router.post("/scales/{scale_id}/item")
def item_choose(scale_id: str, body: ItemChoice, _: dict = Seller):
    scale, item = registered(scale_id), live.catalog().get(body.product_id)
    if not item or not item["active"]:
        fail(404, "No such product")
    with live.LOCK:
        if not scale.stable or not scale.online() or scale.session != body.session:
            fail(409, "Wait until the weight is steady")
        if scale.paid():
            fail(409, "This item is already paid")
        scale.clear()
        scale.product, scale.source, scale.cancelled = item["id"], "manual", None
        scale.sell()
        return scale.snapshot()


@router.delete("/scales/{scale_id}/item")
def item_cancel(scale_id: str, _: dict = Seller):
    scale = registered(scale_id)
    with live.LOCK:
        if not scale.sale or scale.sale["session"] != scale.session:
            fail(409, "Nothing on the scale has been sold")
        if scale.paid():
            fail(409, "This item is already paid")
        live.delete_sale(scale.sale["id"])
        scale.cancelled, scale.sale = scale.session, None
        scale.clear()
    return {"ok": True}


# ---- commands: name -> (check, seconds allowed)
def _number(low, high, whole=False):
    def check(arg):
        value = float(arg)
        if not low <= value <= high or value == 0: raise ValueError
        return str(int(value)) if whole or value == int(value) else repr(value)
    return check


def _choice(*allowed):
    def check(arg):
        if arg not in allowed: raise ValueError
        return arg
    return check


def _network(arg):
    if not re.fullmatch(r"[^\x00-\x1f]{1,32}", arg): raise ValueError
    return arg


COMMANDS = {"tare": (_choice(""), 15), "cal": (_number(1, 10_000), 18), "setcal": (_number(-1e7, 1e7), 10), "calreset": (_choice(""), 10),
            "thr": (_number(1, 1e7), 10), "avg": (_number(1, 10, True), 22), "noise": (_number(5, 30, True), 45), "snap": (_choice("", "raw"), 50),
            "warm": (_choice(""), 8), "health": (_choice(""), 12), "inet": (_choice(""), 15), "sd": (_number(16, 1024, True), 50),
            "tft": (_choice("colors", "names", "clear", "demo", "inv0", "inv1", "rot0", "rot1", "rot2", "rot3"), 10), "reboot": (_choice(""), 10),
            "scan": (_choice(""), 25), "usenet": (_network, 12)}


@router.post("/scales/{scale_id}/commands", status_code=202)
def command(scale_id: str, body: Command, user: dict = Owner):
    scale = registered(scale_id)
    if body.op not in COMMANDS:
        fail(422, "Unknown command")
    check, seconds = COMMANDS[body.op]
    try:
        arg = check(body.arg.strip())
    except ValueError:
        fail(422, f"Invalid value for {body.op}")
    with live.LOCK:
        try:
            cid = scale.command(body.op, arg, seconds)
        except ValueError as e:
            fail(409, str(e))
    logbus.add("server", "info", f"{user['username']} sent '{body.op} {arg}'".strip() + f" to {scale.name}")
    return {"id": cid, "op": body.op, "done": False}


@router.get("/scales/{scale_id}/commands/{cid}")
def command_state(scale_id: str, cid: int, _: dict = Owner):
    scale = registered(scale_id)
    scale.watched = time.time()
    return scale.results.get(cid) or fail(404, "Unknown command")


@router.get("/scales/{scale_id}/telemetry")
def telemetry(scale_id: str, minutes: int = 60, _: dict = Owner):
    return rows("SELECT ts,bot_temp,cam_temp,rssi,heap FROM telemetry WHERE scale_id=? AND ts>? ORDER BY ts LIMIT 2000",
                (scale_id, time.time() - min(max(minutes, 1), 10_080) * 60))


@router.get("/scales/{scale_id}/shots")
def shots(scale_id: str, limit: int = 12, _: dict = Seller):
    found = rows("SELECT s.*, p.id AS photo FROM shots s LEFT JOIN photos p ON p.id=s.id WHERE s.scale_id=? ORDER BY s.created DESC LIMIT ?",
                 (scale_id, min(max(limit, 1), SHOTS_KEPT)))
    return [{**s, "top": json.loads(s["top"] or "[]"), "photo": bool(s["photo"])} for s in found]


@router.delete("/scales/{scale_id}/shots")
def shots_clear(scale_id: str, _: dict = Owner):
    with db() as c:
        c.execute("DELETE FROM photos WHERE kind='shot' AND id IN (SELECT id FROM shots WHERE scale_id=?)", (scale_id,))
        c.execute("DELETE FROM shots WHERE scale_id=?", (scale_id,))
    return {"ok": True}


# ================================================================ photos: teaching the model
class Teach(BaseModel):
    shot: str
    label: str
    situation: str = Field(default="", pattern="^[a-z]{0,12}$")          # which step of the guide: plain, turned, bag, dim …


class Collect(BaseModel):
    on: bool


def teachable() -> list[str]:
    """What the model knows, then every other product of the shop, then "other": things that are not for sale."""
    known = [x for x in updates.model()["labels"] if x != "other"]
    return known + sorted(p["id"] for p in live.catalog().values() if p["active"] and p["id"] not in known and p["id"] != "other") + ["other"]


def photo_counts() -> dict:
    found, steps = {}, {}
    for r in rows("SELECT kind,label,situation,count(*) AS n FROM photos WHERE kind<>'shot' GROUP BY kind,label,situation"):
        found[r["kind"], r["label"]] = found.get((r["kind"], r["label"]), 0) + r["n"]
        if r["kind"] == "taught" and r["situation"]:
            steps.setdefault(r["label"], {})[r["situation"]] = r["n"]
    return {"labels": {label: found.get(("taught", label), 0) for label in teachable()}, "steps": steps, "known": updates.model()["labels"], "collect": get_setting("collect", "0") == "1",
            "collected": sum(n for (kind, _), n in found.items() if kind == "collected"), "limit": PHOTOS_KEPT}


@router.get("/photos")
def photos(_: dict = Owner):
    return photo_counts()


@router.put("/photos/collect")
def photos_collect(body: Collect, _: dict = Owner):
    put_setting("collect", "1" if body.on else "0")
    return photo_counts()


@router.post("/photos", status_code=201)
def photo_teach(body: Teach, _: dict = Owner):
    if body.label not in teachable():
        fail(422, "Add this product on the Products page first")
    source = one("SELECT jpeg,weight_g FROM photos WHERE id=? AND kind='shot'", (body.shot,)) or fail(404, "That picture has not arrived yet")
    save_photo("t" + body.shot, "taught", body.label, source["weight_g"], bytes(source["jpeg"]), body.situation)
    seen = one("SELECT mean,std,sharp FROM shots WHERE id=?", (body.shot,)) or {}
    return {"id": "t" + body.shot, "seen": seen, **photo_counts()}


@router.delete("/photos/{photo_id}")
def photo_delete(photo_id: str, _: dict = Owner):
    with db() as c:
        c.execute("DELETE FROM photos WHERE id=? AND kind<>'shot'", (photo_id,))
    return photo_counts()


@router.get("/photos.zip")
def photos_zip(_: dict = Owner):
    """All teaching and collected photos with a labels.csv: the format model/train.py reads."""
    out, listing = io.BytesIO(), io.StringIO()
    sheet = csv.writer(listing)
    sheet.writerow(["file", "label", "situation", "weight_g", "checked", "area"])
    aims = {s["id"]: live.scale(s["id"]).config["roi"] for s in rows("SELECT id FROM devices WHERE type='scale'")}
    area = " ".join(map(str, next(iter(aims.values())))) if len(set(map(tuple, aims.values()))) == 1 else ""      # the part of the picture the model looks at
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
        for p in rows("SELECT * FROM photos WHERE kind<>'shot' ORDER BY created"):
            name = f"{p['kind']}/{p['label'] or 'unknown'}/{p['situation'] or 'free'}-{p['id']}.jpg"
            z.writestr(name, bytes(p["jpeg"]))
            sheet.writerow([name, p["label"], p["situation"], p["weight_g"], "yes" if p["kind"] == "taught" else "no", area])
        z.writestr("labels.csv", listing.getvalue())
    return Response(out.getvalue(), media_type="application/zip", headers={"Content-Disposition": "attachment; filename=massvision-photos.zip"})


@router.get("/photos/{photo_id}.jpg")
def photo(photo_id: str, _: dict = Seller):
    found = one("SELECT jpeg FROM photos WHERE id=?", (photo_id,)) or fail(404, "No picture was saved for this shot")
    return Response(bytes(found["jpeg"]), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


# ================================================================ logs
class PageError(BaseModel):
    msg: str = Field(max_length=500)


_page_errors: deque = deque(maxlen=60)


@router.post("/client-log")
def client_log(body: PageError, _: dict = Seller):
    now = time.time()
    if len(_page_errors) < 60 or now - _page_errors[0] > 60:
        _page_errors.append(now)
        logbus.add("app", "error", body.msg)
    return {"ok": True}


@router.get("/logs")
def logs(since: int = 0, limit: int = 400, level: str = "info", src: str | None = None, _: dict = Owner):
    return logbus.since(since, min(max(limit, 1), 1500), level, src)


@router.delete("/logs")
def logs_clear(_: dict = Owner):
    logbus.clear()
    return {"ok": True}
