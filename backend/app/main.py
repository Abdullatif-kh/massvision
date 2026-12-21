"""MassVision local application.

By default the ESP32-S3 camera board runs the model and this server only receives its answer. "Laptop mode" (Setup > Advanced)
runs the very same model file here instead. Products chosen by hand are marked as manual and need a signed-in seller.
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import hmac
import io
import json
import re
import secrets
import sqlite3
import subprocess
import threading
import time
import traceback
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
import os

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from . import usb_setup, logbus, diag, inference

ROOT = Path(__file__).resolve().parents[2]
WEB_DIR = ROOT / "web"
DATA = Path(os.environ.get("MASSVISION_DATA_DIR", str(ROOT / "data")))          # database, logs and photos; never committed
DATA.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA / "massvision.sqlite3"
LOCK = threading.RLock()
LOG_PATH = logbus.setup(DATA)
DIAG_DIR = DATA / "diagnostics"
COLLECT_DIR = DATA / "collected"                # photos saved by "Collect photos while selling" (kept; the diagnostics folder keeps only the last 80)
COLLECT_INDEX = COLLECT_DIR / "index.csv"
COLLECT_LOCK = threading.Lock()
DIAG_DIR.mkdir(parents=True, exist_ok=True)
SESSION_SECONDS = 30 * 24 * 3600          # stay signed in for 30 days (renews while in use)


@asynccontextmanager
async def lifespan(_app):
    stop = threading.Event()
    worker = threading.Thread(target=monitor_loop, args=(stop,), name="massvision-monitor", daemon=True)
    worker.start()
    logbus.add("server", "info", f"MassVision server started (data folder: {DATA})")
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=3)
        logbus.add("server", "info", "MassVision server stopped")


app = FastAPI(title="MassVision", version="1.1.0", lifespan=lifespan)
# One entry per class of the on-camera model (same order as firmware classes.h). Prices are SAR/kg starting
# values - edit them in the seller dashboard.
_PRICES = {"apple":"9.00","banana":"7.00","beetroot":"6.00","bell pepper":"12.00","cabbage":"4.00","capsicum":"12.00",
    "carrot":"4.00","cauliflower":"8.00","chilli pepper":"14.00","corn":"6.00","cucumber":"5.00","eggplant":"6.00",
    "garlic":"20.00","ginger":"22.00","grapes":"15.00","jalepeno":"15.00","kiwi":"18.00","lemon":"8.00","lettuce":"7.00",
    "mango":"14.00","onion":"4.00","orange":"8.00","paprika":"12.00","pear":"12.00","peas":"14.00","pineapple":"10.00",
    "pomegranate":"14.00","potato":"5.00","raddish":"6.00","soy beans":"12.00","spinach":"8.00","sweetcorn":"7.00",
    "sweetpotato":"7.00","tomato":"6.00","turnip":"5.00","watermelon":"3.00"}
DEFAULTS = tuple((k.replace(" ", "-"), ("Jalapeno" if k == "jalepeno" else k.title()), v) for k, v in _PRICES.items())
HW = {"scale_seen": 0.0, "link": None, "ch": None, "rssi": None, "bot_temp": None, "cam_temp": None, "cam_seen": 0.0,
      "cal": True, "raw": None, "delta": None, "range8": None, "thr": None, "stab": None, "present": None, "state": None,
      "up": None, "heap": None, "fw": None, "ip": None, "tries": None, "cam": None, "grams": 0, "stable": False, "factor": None, "ssid": None}
STATION = {"session": None, "weight_g": 0, "stable": False, "product_id": None,
           "confidence": None, "source": None, "updated": 0.0, "recognitions": [],
           "last_checkout": None, "problem": None, "stable_at": 0.0,
           "sale_for": None, "sale_id": None, "sale_total": None, "sale_cancelled": None, "last_sale": None}
CMD = {"queue": deque(), "inflight": None, "results": {}, "last_id": 0}
AUTO_HOLD = {"until": 0.0}                 # automatic recognition is paused until this time (set while taking test / teaching photos)
AUTO_HOLD_SECONDS = 45
CLIENT_LOG_TIMES: deque = deque(maxlen=60)
WEIGHT_TIMEOUT = 12
SESSION_GRACE = 20            # a pause in the scale's reports shorter than this does not start a new sale session
STABLE_GRACE = 4              # a camera result is still accepted this many seconds after the weight was last stable
CONFIDENCE_MIN = diag.CONFIDENCE_MIN
MARGIN_MIN = diag.MARGIN_MIN

MODEL_DIR = ROOT / "firmware" / "camera" / "main"
LAPTOP = inference.LaptopModel(MODEL_DIR / "model.tflite", MODEL_DIR / "model_manifest.json")
FAST_CONF, FAST_MARGIN = .85, .50     # a very confident first result is accepted at once (otherwise two matching results are needed)

def model_product_ids() -> list[str]:
    try:
        labels = json.loads((MODEL_DIR / "model_manifest.json").read_text(encoding="utf-8"))["labels"]
    except (ValueError, KeyError, OSError):
        return []
    return [l.lower().replace(" ", "-") for l in labels if l.lower() != "other"]

def authorized_model_digest() -> str | None:
    explicit = os.getenv("MASSVISION_MODEL_SHA256")
    if explicit:
        return explicit.lower()
    manifest = MODEL_DIR / "model_manifest.json"
    if manifest.is_file():
        try:
            return json.loads(manifest.read_text(encoding="utf-8"))["model_sha256"].lower()
        except (ValueError, KeyError, OSError):
            return None
    return None

@contextmanager
def db():
    connection = sqlite3.connect(DB_PATH, timeout=8)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA busy_timeout=8000")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

def initialize():
    with db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS products(
            id TEXT PRIMARY KEY, name TEXT NOT NULL, price_kg TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1, version INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL, salt TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(
            digest TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
            expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS devices(
            id TEXT PRIMARY KEY, type TEXT NOT NULL CHECK(type IN ('camera','scale')),
            token_hash TEXT NOT NULL, last_seen REAL);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS diagnostics(
            id TEXT PRIMARY KEY, created REAL NOT NULL, kind TEXT NOT NULL, ok INTEGER NOT NULL,
            session TEXT, snap_id INTEGER, weight_g INTEGER, label TEXT, confidence REAL, margin REAL,
            top TEXT, mean INTEGER, std INTEGER, sharp INTEGER, cam_ms INTEGER, infer_ms INTEGER, jpeg_len INTEGER,
            err TEXT, code TEXT, reason TEXT, hint TEXT, detail TEXT, has_image INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS telemetry(
            ts REAL NOT NULL, bot_temp REAL, cam_temp REAL, rssi INTEGER, ch INTEGER, up INTEGER, heap INTEGER,
            cam_up INTEGER, cam_heap INTEGER, cam_psram INTEGER, cam_cpu INTEGER);
        CREATE INDEX IF NOT EXISTS telemetry_ts ON telemetry(ts);
        CREATE TABLE IF NOT EXISTS sales(
            id TEXT PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(id),
            product_name TEXT NOT NULL, weight_g INTEGER NOT NULL, price_kg TEXT NOT NULL,
            total TEXT NOT NULL, created REAL NOT NULL, source TEXT NOT NULL);
        """)
        for row in DEFAULTS:
            c.execute("INSERT OR IGNORE INTO products(id,name,price_kg) VALUES(?,?,?)", row)
        if c.execute("SELECT 1 FROM settings WHERE key='catalog_trimmed'").fetchone() is None:
            keep = model_product_ids()
            if keep:                                                   # hide (not delete) the fruit this model cannot identify
                c.execute("UPDATE products SET active=0, version=version+1 WHERE active=1 AND id NOT IN (%s)" % ",".join("?" * len(keep)), tuple(keep))
                c.execute("INSERT INTO settings(key,value) VALUES('catalog_trimmed','1')")
initialize()

def fail(code: int, message: str):
    raise HTTPException(status_code=code, detail=message)

def auth_header(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        fail(401, "Bearer token required")
    return authorization[7:]

def owner(authorization: str | None):
    token = auth_header(authorization)
    digest = hashlib.sha256(token.encode()).hexdigest()
    with db() as c:
        row = c.execute("SELECT u.username,s.expires FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.digest=? AND s.expires>?", (digest, time.time())).fetchone()
        if row is not None and row["expires"] - time.time() < SESSION_SECONDS - 3600:
            c.execute("UPDATE sessions SET expires=? WHERE digest=?", (time.time() + SESSION_SECONDS, digest))
    if row is None: fail(401, "Sign in again")
    return row["username"]

def device(authorization: str | None, kind: str):
    digest = hashlib.sha256(auth_header(authorization).encode()).hexdigest()
    with db() as c:
        row = c.execute("SELECT id,type FROM devices WHERE token_hash=?", (digest,)).fetchone()
        if not row or row["type"] != kind: fail(401, "Invalid " + kind + " token")
        c.execute("UPDATE devices SET last_seen=? WHERE id=?", (time.time(),row["id"]))
    return row["id"]

def price(value: str) -> Decimal:
    try:
        p = Decimal(value)
        if not p.is_finite() or p <= 0 or p > 100000 or -p.as_tuple().exponent > 2:
            fail(422, "Price must be positive SAR with at most 2 decimals")
        return p.quantize(Decimal("0.01"))
    except InvalidOperation:
        fail(422, "Invalid price")

def hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256",password.encode(),bytes.fromhex(salt),250000).hex()

def clear_product():
    STATION.update(product_id=None, confidence=None, source=None, recognitions=[], problem=None)

def snapshot():
    with LOCK:
        s = {k:v for k,v in STATION.items() if k not in ("recognitions", "problem", "sale_id", "sale_cancelled", "last_sale", "sale_for", "sale_total")}
        s["sale"] = {"recorded": bool(STATION.get("sale_id") and STATION.get("sale_for") == STATION["session"]), "total": STATION.get("sale_total")}
        if time.time() - s["updated"] > WEIGHT_TIMEOUT:
            s.update(stable=False, product_id=None, confidence=None, source=None)
        s["calibrated"] = bool(HW.get("cal", True))
        pr = STATION.get("problem")
        s["problem"] = pr if pr and s["session"] and pr.get("session") == s["session"] and time.time() - pr["at"] < 600 else None
    if s["product_id"]:
        with db() as c:
            p = c.execute("SELECT name,price_kg,active FROM products WHERE id=?",(s["product_id"],)).fetchone()
        if p and p["active"]:
            s.update(name=p["name"], price_kg=p["price_kg"],
                     total=str((Decimal(s["weight_g"])*Decimal(p["price_kg"])/1000).quantize(Decimal(".01"),rounding=ROUND_HALF_UP)))
        else: s.update(product_id=None,source=None)
    return s

class Credentials(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    password: str = Field(min_length=6, max_length=128)

class Item(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    price_kg: str
    active: bool = True

class PriceUpdate(BaseModel):
    price_kg: str
    version: int = Field(ge=1)

class CamHealth(BaseModel):
    up: int | None = None
    heap: int | None = None
    psram: int | None = None
    cpu: int | None = None
    ch: int | None = None

class WeightLog(BaseModel):                 # developer data only (never shown): the weight taken quickly vs the weight after the scale settled
    mode: str = Field(max_length=10)
    how: str = Field(default="", max_length=12)
    lock_g: int = Field(ge=0, le=100000)
    settled_g: int = Field(ge=0, le=100000)
    lock_ms: int = Field(ge=0, le=600000)
    settle_ms: int = Field(ge=0, le=600000)
    spread_g: float = 0

class WeightTrace(BaseModel):               # developer data only: every raw reading of one weighing, to learn when the weight can be trusted
    mode: str = Field(max_length=10)
    how: str = Field(default="", max_length=12)
    lock_g: int = Field(default=0, ge=0, le=100000)
    lock_ms: int = Field(default=0, ge=0, le=600000)
    dt: list[int] = Field(max_length=64)
    g10: list[int] = Field(max_length=64)

class Weight(BaseModel):
    wtrace: WeightTrace | None = None
    wlog: WeightLog | None = None
    grams: int = Field(ge=0, le=100000)
    stable: bool
    cal: bool = True                  # the scale has been calibrated (grams are real grams)
    link: bool | None = None          # wireless link to the camera board is up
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
    tries: int | None = None
    factor: float | None = None
    cam: CamHealth | None = None
    log: list[str] | None = Field(default=None, max_length=40)
    nets: list[str] | None = Field(default=None, max_length=8)      # Wi-Fi networks saved on the scale

class TopItem(BaseModel):
    label: str = Field(max_length=40)
    conf: float = Field(ge=0, le=1)

class PictureStats(BaseModel):
    snap_id: int | None = None
    top: list[TopItem] | None = Field(default=None, max_length=3)
    mean: int | None = Field(default=None, ge=0, le=255)
    std: int | None = Field(default=None, ge=0, le=255)
    sharp: int | None = Field(default=None, ge=0, le=100000)
    cam_ms: int | None = None
    infer_ms: int | None = None
    jpeg_len: int | None = None

class Recognition(PictureStats):
    session: str
    label: str
    confidence: float = Field(ge=0, le=1)
    margin: float = Field(ge=0, le=1)
    model_sha256: str = Field(min_length=64, max_length=64)

class Shot(PictureStats):
    kind: str = Field(pattern=r"^(recognition|failure|test)$")
    session: str | None = None
    ok: bool
    err: str | None = Field(default=None, max_length=40)
    label: str | None = Field(default=None, max_length=40)
    confidence: float | None = Field(default=None, ge=0, le=1)
    margin: float | None = Field(default=None, ge=0, le=1)

class Manual(BaseModel):
    session: str
    product_id: str

class Checkout(BaseModel):
    idempotency_key: str = Field(min_length=12,max_length=128)
    session: str

class USBProvision(BaseModel):
    port: str = Field(min_length=2,max_length=100)
    type: str = Field(pattern=r"^(camera|scale)$")
    id: str = Field(pattern=r"^[a-zA-Z0-9-]{3,40}$")
    ssid: str = Field(min_length=1,max_length=32)
    password: str = Field(default="",max_length=63)
    server_ip: str

class USBScaleCalibration(BaseModel):
    port: str = Field(min_length=2,max_length=100)
    operation: str = Field(pattern=r"^(tare|calibrate)$")
    known_grams: int | None = Field(default=None,ge=1,le=10000)

class DeviceProvision(BaseModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9-]{3,40}$")
    type: str = Field(pattern=r"^(camera|scale)$")

@app.get("/api/health")
def health():
    return {"status":"ok","inference":"esp32-s3","model_ready":bool(authorized_model_digest()),"version":"1.0.0"}

@app.get("/api/setup/state")
def setup_state():
    with db() as c:
        return {"needs_setup": c.execute("SELECT count(*) FROM users").fetchone()[0] == 0}

@app.post("/api/setup/initialize", status_code=201)
def setup(body: Credentials, request: Request):
    if request.client is None or request.client.host not in ("127.0.0.1","::1","testclient"):
        fail(403, "First owner must be created locally")
    salt = secrets.token_hex(16)
    with db() as c:
        if c.execute("SELECT count(*) FROM users").fetchone()[0]:
            fail(409, "Owner already exists")
        c.execute("INSERT INTO users(username,password_hash,salt) VALUES(?,?,?)",(body.username,hash_password(body.password,salt),salt))
    return {"created":True}

@app.post("/api/auth/login")
def login(body: Credentials):
    with db() as c:
        row = c.execute("SELECT id,password_hash,salt FROM users WHERE username=?",(body.username,)).fetchone()
        # constant-cost path for invalid usernames
        salt = row["salt"] if row else "00"*16
        check = hash_password(body.password,salt)
        if not row or not hmac.compare_digest(row["password_hash"], check): fail(401,"Incorrect username or password")
        token = secrets.token_urlsafe(40)
        c.execute("INSERT INTO sessions(digest,user_id,expires) VALUES(?,?,?)",(hashlib.sha256(token.encode()).hexdigest(),row["id"],time.time()+SESSION_SECONDS))
    logbus.add("server", "info", f"{body.username} signed in")
    return {"token":token,"username":body.username}

@app.post("/api/auth/logout")
def logout(authorization: str | None = Header(default=None)):
    owner(authorization)
    with db() as c:
        c.execute("DELETE FROM sessions WHERE digest=?",(hashlib.sha256(auth_header(authorization).encode()).hexdigest(),))
    return {"ok":True}

@app.get("/api/products")
def products():
    with db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM products ORDER BY name")]

@app.put("/api/products/{key}")
def update_product(key: str, body: PriceUpdate, authorization: str | None = Header(default=None)):
    owner(authorization)
    p = price(body.price_kg)
    with db() as c:
        cur = c.execute("UPDATE products SET price_kg=?,version=version+1 WHERE id=? AND version=?",(str(p),key,body.version))
        if cur.rowcount != 1: fail(409,"Product missing or edited elsewhere; refresh")
    return {"id":key,"price_kg":str(p)}

@app.post("/api/products",status_code=201)
def add_product(body: Item, authorization: str | None = Header(default=None)):
    owner(authorization)
    key = body.name.lower().strip().replace(" ","-")
    if not key or len(key)>40 or not all(x.isalnum() or x=="-" for x in key): fail(422,"Invalid product name")
    try:
        with db() as c:
            c.execute("INSERT INTO products(id,name,price_kg,active) VALUES(?,?,?,?)",(key,body.name.strip(),str(price(body.price_kg)),int(body.active)))
    except sqlite3.IntegrityError: fail(409,"Product exists")
    return {"id":key}


def require_local(request: Request):
    if request.client is None or request.client.host not in ("127.0.0.1", "::1", "testclient"):
        fail(403, "USB pairing is only available from this Windows computer")

@app.get("/api/setup/usb/ports")
def usb_ports(request: Request, authorization: str | None = Header(default=None)):
    owner(authorization)
    require_local(request)
    return {"ports": usb_setup.connected_ports(), "suggested_ip": usb_setup.available_lan_ip()}

class USBProbe(BaseModel):
    port: str = Field(min_length=2,max_length=100)

@app.post("/api/setup/usb/probe")
def usb_probe(body: USBProbe, request: Request, authorization: str | None = Header(default=None)):
    owner(authorization)
    require_local(request)
    try:
        return usb_setup.probe_port(body.port)
    except usb_setup.USBSetupError as exc:
        fail(422, str(exc))

@app.post("/api/setup/usb/provision")
def usb_provision(body: USBProvision, request: Request, authorization: str | None = Header(default=None)):
    owner(authorization)
    require_local(request)
    known = known_networks().get(body.ssid, {})
    password = body.password or known.get("password") or (get_setting("wifi_password") if body.ssid == get_setting("wifi_ssid") else "")
    if len(password.encode()) < 8:
        fail(422, "Enter the Wi-Fi password (it is remembered after the first time)")
    try:
        result=usb_setup.provision_usb(body.port,body.type,body.ssid,password,
                                       body.server_ip,body.id)
    except usb_setup.USBSetupError as exc:
        logbus.add("usb", "error", f"Pairing {body.id} on {body.port} failed: {exc}")
        fail(422, str(exc))
    remember_network(body.ssid, password, body.server_ip)
    put_setting("wifi_ssid", body.ssid); put_setting("wifi_password", password)
    put_setting("server_ip", body.server_ip); put_setting("device_id", body.id); put_setting("usb_port", body.port)
    logbus.add("usb", "info", f"Wi-Fi '{body.ssid}' sent to {body.id} on {body.port}")
    with db() as c:
        c.execute("INSERT INTO devices(id,type,token_hash,last_seen) VALUES(?,?,?,NULL) "
                  "ON CONFLICT(id) DO UPDATE SET type=excluded.type,token_hash=excluded.token_hash,last_seen=NULL",
                  (result["device_id"],result["kind"],result["token_hash"]))
    return {"configured":True,"id":body.id,"type":body.type,
            "message":"Device settings saved over USB; ESP32 reconnects to Wi-Fi. No secrets returned."}

@app.post("/api/setup/usb/calibrate")
def usb_calibrate(body: USBScaleCalibration, request: Request, authorization: str | None = Header(default=None)):
    owner(authorization)
    require_local(request)
    try:
        return usb_setup.scale_calibration_command(body.port,body.operation,body.known_grams)
    except usb_setup.USBSetupError as exc:
        fail(422,str(exc))

@app.get("/api/admin/devices")
def devices(authorization: str | None = Header(default=None)):
    owner(authorization)
    with db() as c:
        return [dict(r) for r in c.execute("SELECT id,type,last_seen FROM devices ORDER BY id")]

@app.post("/api/admin/devices",status_code=201)
def register(body: DeviceProvision, authorization: str | None = Header(default=None)):
    owner(authorization)
    token = secrets.token_urlsafe(40)
    digest = hashlib.sha256(token.encode()).hexdigest()
    with db() as c:
        c.execute("INSERT INTO devices(id,type,token_hash,last_seen) VALUES(?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET type=excluded.type,token_hash=excluded.token_hash,last_seen=NULL",(body.id,body.type,digest))
    return {"id":body.id,"type":body.type,"token":token,"notice":"Copy once; never publish this token"}

CFG_CACHE: dict = {"t": 0.0, "roi": list(DEFAULT_ROI) if "DEFAULT_ROI" in globals() else [320, 240, 480], "infer": "device", "collect": False, "weigh": "fast"}

def cfg_snapshot() -> dict:
    now = time.time()
    if now - CFG_CACHE["t"] > 2:
        CFG_CACHE.update(t=now, roi=list(get_roi()), collect=get_setting("collect_photos", "0") == "1",
                         infer="laptop" if get_setting("inference", "device") == "laptop" and LAPTOP.ready() else "device",
                         weigh="accurate" if get_setting("weigh_mode", "fast") == "accurate" else "fast")
    return CFG_CACHE

WLOG_FILE = DIAG_DIR / "weight_fast_vs_settled.csv"
def record_weight_pair(w: WeightLog):
    """Developer data: how far the quick weight is from the settled weight (used later to tune the Fast mode). Not shown anywhere in the app."""
    try:
        new = not WLOG_FILE.exists()
        with WLOG_FILE.open("a", encoding="utf-8", newline="") as f:
            if new: f.write("time,mode,how,lock_g,settled_g,error_g,error_pct,lock_ms,settle_ms,spread_g\n")
            err = w.lock_g - w.settled_g
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')},{w.mode},{w.how},{w.lock_g},{w.settled_g},{err},{(100*err/w.settled_g if w.settled_g else 0):.1f},{w.lock_ms},{w.settle_ms},{w.spread_g:.1f}\n")
    except Exception:
        pass

WTRACE_FILE = DIAG_DIR / "weight_timing.csv"
def record_weight_trace(w: WeightTrace):
    """Developer data (never shown): when do the readings settle? Measured only; the scale's timing is not changed by this."""
    try:
        n = min(len(w.dt), len(w.g10))
        if n < 8: return
        dt, g = w.dt[:n], w.g10[:n]
        final = sum(g[-6:]) / 6.0
        if final < 50: return                          # nothing real on the platform (zero drift / a tug on the cable), not a weighing
        def stay(b):                                   # first moment after which every reading stays within b grams of the final weight
            for i in range(n):
                if all(abs(x - final) <= b * 10 for x in g[i:]): return dt[i]
            return -1
        def agree(k, t):                               # first moment when the last k readings differ by at most t grams
            for i in range(k - 1, n):
                seg = g[i - k + 1:i + 1]
                if max(seg) - min(seg) <= t * 10: return dt[i]
            return -1
        B = (1, 2, 3, 5)
        st = [stay(b) for b in B]; a3 = [agree(3, t) for t in B]; a5 = [agree(5, t) for t in B]
        new = not WTRACE_FILE.exists()
        with WTRACE_FILE.open("a", encoding="utf-8", newline="") as f:
            if new:
                f.write("time,mode,how,final_g,lock_g,lock_ms,n," + ",".join(f"stay{b}g_ms" for b in B) + "," + ",".join(f"last3_within{b}g_ms" for b in B) + "," + ",".join(f"last5_within{b}g_ms" for b in B) + ",trace_ms:g\n")
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')},{w.mode},{w.how},{final/10:.1f},{w.lock_g},{w.lock_ms},{n}," + ",".join(map(str, st + a3 + a5)) + "," + ";".join(f"{d}:{x/10:.1f}" for d, x in zip(dt, g)) + "\n")
        logbus.add("scale", "info", f"Weight timing ({w.mode}): final {final/10:.1f} g, locked at {w.lock_g} g after {w.lock_ms} ms; readings stay within 1/2/3/5 g of the final after {st} ms; last 3 readings agree within 1/2/3/5 g after {a3} ms")
    except Exception:
        pass

@app.post("/api/device/scale")
def scale(body: Weight, authorization: str | None = Header(default=None)):
    device(authorization,"scale")
    now = time.time()
    if body.log:
        ingest_device_logs(body.log)
    if body.wlog:
        record_weight_pair(body.wlog)
    if body.wtrace:
        record_weight_trace(body.wtrace)
    with LOCK:
        HW.update(scale_seen=now, link=body.link, ch=body.ch, rssi=body.rssi, bot_temp=body.bot_temp, cal=body.cal,
                  raw=body.raw, delta=body.delta, range8=body.range8, thr=body.thr, stab=body.stab, present=body.present,
                  state=body.state, up=body.up, heap=body.heap, fw=body.fw, ip=body.ip, ssid=body.ssid, tries=body.tries, factor=body.factor,
                  grams=body.grams if body.cal else 0, stable=body.stable and body.cal, nets=body.nets)
        if body.cam_temp is not None: HW.update(cam_temp=body.cam_temp, cam_seen=now)
        if body.cam is not None: HW.update(cam=body.cam.model_dump(), cam_seen=now)
        grams = body.grams if body.cal else 0
        if grams < 5:
            STATION.update(session=None,weight_g=0,stable=False,updated=now,last_checkout=STATION["last_checkout"])
            clear_product()
        else:
            fresh = STATION["session"] is None or now-STATION["updated"]>SESSION_GRACE
            moved = abs(grams-STATION["weight_g"])>max(35, .08*STATION["weight_g"])      # a real change, in grams or percent
            if fresh or moved:
                STATION["session"]=secrets.token_hex(12)
                clear_product()
            STATION.update(weight_g=grams,stable=body.stable,updated=now)
            if body.stable: STATION["stable_at"] = now
        session = STATION["session"]
        cmd = next_command()
    cfg = cfg_snapshot()
    return {"ok":True,"session":session,"cmd":cmd,"cfg":{"roi":cfg["roi"],"auto":time.time() > AUTO_HOLD["until"],"infer":cfg["infer"],"weigh":cfg["weigh"],"now":int(time.time())}}

@app.get("/api/device/camera/job")
def camera_job(authorization: str | None = Header(default=None)):
    device(authorization,"camera")
    with LOCK:
        if not STATION["stable"] or time.time()-STATION["updated"]>WEIGHT_TIMEOUT or STATION["product_id"]:
            return {"capture":False}
        return {"capture":True,"session":STATION["session"]}

@app.post("/api/device/camera/result")
def recognition(body: Recognition, authorization: str | None = Header(default=None)):
    device(authorization,"camera")
    return accept_recognition(body)

@app.post("/api/device/scale/recognition")
def scale_recognition(body: Recognition, authorization: str | None = Header(default=None)):
    """The camera board talks to the scale over ESP-NOW; the scale forwards the on-camera result here."""
    device(authorization,"scale")
    return accept_recognition(body)

class OfflineSale(BaseModel):
    k: str = Field(min_length=6, max_length=40)
    t: int = Field(ge=0, le=4102444800)
    fix: int = Field(default=0, ge=0, le=1)
    p: str = Field(min_length=1, max_length=40)
    g: int = Field(ge=0, le=100000)
    pr: str = Field(min_length=1, max_length=20)
    tot: str = Field(min_length=1, max_length=20)

class OfflineBatch(BaseModel):
    sales: list[OfflineSale] = Field(max_length=50)

@app.post("/api/device/scale/offline")
def scale_offline(body: OfflineBatch, authorization: str | None = Header(default=None)):
    """Sales the scale made on its own (app not reachable) arrive here later. Repeats are ignored; prices are the ones the scale used then.
    Every key is answered in `done` (also unknown products), so the scale never retries the same record forever."""
    device(authorization, "scale")
    done, added = [], 0
    with db() as c:
        for s in body.sales:
            sid = "scale-" + s.k
            product = c.execute("SELECT id,name FROM products WHERE id=?", (s.p,)).fetchone()
            if product and not c.execute("SELECT 1 FROM sales WHERE id=?", (sid,)).fetchone():
                try:
                    amount = Decimal(s.tot).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
                    unit = str(Decimal(s.pr).quantize(Decimal(".01")))
                except InvalidOperation:
                    done.append(s.k); continue
                created = float(s.t) if s.t > 1_700_000_000 else time.time()
                c.execute("INSERT INTO sales(id,product_id,product_name,weight_g,price_kg,total,created,source) VALUES(?,?,?,?,?,?,?,?)",
                          (sid, product["id"], product["name"], s.g, unit, str(amount), created, "scale-offline" if s.fix else "scale-offline-est"))
                added += 1
            done.append(s.k)
    if added:
        logbus.add("server", "info", f"{added} sale(s) made on the scale while the app was away were added")
    return {"ok": True, "done": done}

def record_sale(source: str):
    """Called (under LOCK) the moment an item is identified, or chosen by hand: that IS the sale, no button to press.
    One sale per item on the platform; a correction (seller picks another item) updates it; the same item lifted and put back
    within 10 seconds is the same sale."""
    session, pid = STATION["session"], STATION["product_id"]
    if not session or not pid or STATION.get("sale_cancelled") == session:
        return None
    now = time.time(); grams = STATION["weight_g"]
    with db() as c:
        product = c.execute("SELECT * FROM products WHERE id=? AND active=1", (pid,)).fetchone()
        if not product:
            return None
        amount = (Decimal(product["price_kg"]) * Decimal(grams) / 1000).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        sale_id = STATION["sale_id"] if STATION.get("sale_for") == session else None
        last = STATION.get("last_sale")
        if not sale_id and last and last["product"] == pid and now - last["t"] < 10 and abs(last["grams"] - grams) <= max(10, .06 * grams):
            sale_id = last["id"]
        if sale_id:
            c.execute("UPDATE sales SET product_id=?,product_name=?,weight_g=?,price_kg=?,total=?,source=? WHERE id=?",
                      (product["id"], product["name"], grams, product["price_kg"], str(amount), source, sale_id))
        else:
            sale_id = "sale-" + secrets.token_hex(8)
            c.execute("INSERT INTO sales(id,product_id,product_name,weight_g,price_kg,total,created,source) VALUES(?,?,?,?,?,?,?,?)",
                      (sale_id, product["id"], product["name"], grams, product["price_kg"], str(amount), now, source))
    STATION.update(sale_for=session, sale_id=sale_id, sale_total=str(amount), last_sale={"id": sale_id, "product": pid, "grams": grams, "t": now},
                   last_checkout={"id": sale_id, "total": str(amount), "created": now})
    logbus.add("server", "info", f"Sale recorded: {product['name']} {grams} g = {amount} SAR ({source})")
    return sale_id

def accept_recognition(body: Recognition):
    expected = authorized_model_digest()
    if not expected:
        fail(503, "Camera model has not been installed and verified")
    if not hmac.compare_digest(body.model_sha256.lower(), expected):
        logbus.add("camera", "error", "Camera model checksum does not match the one this app trusts - result rejected")
        fail(403, "Camera model checksum mismatch")
    with db() as c:
        p = c.execute("SELECT id FROM products WHERE id=? AND active=1",(body.label.lower().strip().replace(" ","-"),)).fetchone()
    result = None
    with LOCK:
        recently_stable = STATION["stable"] or time.time() - STATION.get("stable_at", 0) < STABLE_GRACE
        tops = ", ".join(f"{t.label} {round(t.conf*100)}%" for t in (body.top or []))
        logbus.add("camera", "info", f"Result: {body.label} {round(body.confidence*100)}% (margin {round(body.margin*100)}%) at {STATION['weight_g']} g, session {body.session[:4]}; top: {tops or 'n/a'}")
        if not recently_stable or time.time()-STATION["updated"]>WEIGHT_TIMEOUT or body.session != STATION["session"]:
            logbus.add("camera", "info", f"Ignored that result: stable={STATION['stable']}, last stable {time.time()-STATION.get('stable_at',0):.1f}s ago, "
                       f"report age {time.time()-STATION['updated']:.1f}s, same session={body.session == STATION['session']}")
            fail(409,"Stale camera session or unstable weight")
        if not p or body.confidence<CONFIDENCE_MIN or body.margin<MARGIN_MIN:
            clear_product()
            weight = STATION["weight_g"]
        else:
            weight = None
            if STATION["recognitions"] and STATION["recognitions"][-1]!=p["id"]:
                STATION["recognitions"]=[]
            STATION["recognitions"].append(p["id"])
            STATION["recognitions"]=STATION["recognitions"][-2:]
            fast = body.confidence >= FAST_CONF and body.margin >= FAST_MARGIN
            if fast or (len(STATION["recognitions"])==2 and STATION["recognitions"][0]==STATION["recognitions"][1]):
                STATION["recognitions"] = [p["id"], p["id"]]
                STATION.update(product_id=p["id"],confidence=body.confidence,source="camera",problem=None)
                record_sale("camera")
                logbus.add("camera", "info", f"Identified {p['id']} at {round(body.confidence*100)}%" + (" (very confident: accepted at once)" if fast else ""))
            result = {"accepted":STATION["product_id"] is not None,"needed":max(0,2-len(STATION["recognitions"]))}
            collect_grams = STATION["weight_g"]
    if result is not None:
        if collect_enabled():                       # keep the picture of this item (the scale uploads it right after this answer)
            shot = record_shot("collect", {**body.model_dump(), "ok": True, "err": None}, collect_grams)
            result.update(diag_id=shot["id"], want_image=True)
        return result
    data = body.model_dump()
    data.update(ok=True, err=None)
    shot = record_shot("recognition", data, weight)
    return {"accepted":False,"reason":shot["text"],"hint":shot["hint"],"code":shot["code"],
            "diag_id":shot["id"],"want_image":shot["want_image"]}

@app.post("/api/station/manual")
def manual(body: Manual, authorization: str | None = Header(default=None)):
    owner(authorization)
    with db() as c:
        valid=c.execute("SELECT 1 FROM products WHERE id=? AND active=1",(body.product_id,)).fetchone()
    if not valid: fail(404,"Inactive or unknown product")
    with LOCK:
        if not STATION["stable"] or time.time()-STATION["updated"]>WEIGHT_TIMEOUT or STATION["session"]!=body.session:
            fail(409,"Fresh stable weight required")
        clear_product()
        STATION.update(product_id=body.product_id,source="manual")
        record_sale("manual")
    return {"ok":True,"source":"manual"}

@app.post("/api/station/cancel")
def cancel_sale(authorization: str | None = Header(default=None)):
    owner(authorization)
    with LOCK:
        sid = STATION.get("sale_id")
        if not sid or STATION.get("sale_for") != STATION["session"]:
            fail(409, "There is no sale for the item on the scale")
        with db() as c:
            c.execute("DELETE FROM sales WHERE id=?", (sid,))
        STATION.update(sale_id=None, sale_total=None, sale_cancelled=STATION["session"], last_sale=None, last_checkout=None)
        clear_product()
        logbus.add("server", "info", "Sale cancelled by the seller")
    return {"ok": True}

@app.get("/api/station")
def station(): return snapshot()

@app.get("/api/hardware")
def hardware():
    now = time.time()
    with LOCK:
        h = dict(HW)
        busy = CMD["inflight"] is not None
    online = now - h["scale_seen"] < (20 if busy else 8)
    out = {"scale_online": online, "link": h["link"] if online else None,
           "inference": get_setting("inference", "device"), "laptop_model": LAPTOP.ready(),
           "ch": h["ch"], "rssi": h["rssi"], "bot_temp": h["bot_temp"],
           "cam_temp": h["cam_temp"] if now - h["cam_seen"] < 90 else None,
           "model_ready": bool(authorized_model_digest()), "server_time": now}
    if online:
        out.update({k: h[k] for k in ("cal", "raw", "delta", "range8", "thr", "stab", "present", "state", "up", "heap", "fw", "ip",
                                      "tries", "grams", "stable", "factor", "ssid", "nets")})
        out["cam"] = h["cam"] if now - h["cam_seen"] < 90 else None
    return out

@app.get("/api/device/display")
def display(authorization: str | None = Header(default=None)):
    device(authorization,"scale")
    return snapshot()

@app.post("/api/checkout")
def checkout(body: Checkout, authorization: str | None = Header(default=None)):
    owner(authorization)
    with LOCK:
        with db() as c:
            old=c.execute("SELECT id,total FROM sales WHERE id=?",(body.idempotency_key,)).fetchone()
            if old: return {"id":old["id"],"total":old["total"],"replayed":True}
            if STATION.get("sale_for") == body.session and STATION.get("sale_id"):          # already recorded automatically
                return {"id": STATION["sale_id"], "total": STATION["sale_total"], "replayed": True}
            if body.session!=STATION["session"] or not STATION["stable"] or time.time()-STATION["updated"]>WEIGHT_TIMEOUT or not STATION["product_id"]:
                fail(409,"Fresh stable weight and product identification required")
            product=c.execute("SELECT * FROM products WHERE id=? AND active=1",(STATION["product_id"],)).fetchone()
            if not product: fail(409,"Product unavailable")
            amount=(Decimal(product["price_kg"])*Decimal(STATION["weight_g"])/1000).quantize(Decimal(".01"),rounding=ROUND_HALF_UP)
            c.execute("INSERT INTO sales(id,product_id,product_name,weight_g,price_kg,total,created,source) VALUES(?,?,?,?,?,?,?,?)",
                      (body.idempotency_key,product["id"],product["name"],STATION["weight_g"],product["price_kg"],str(amount),time.time(),STATION["source"]))
            STATION["last_checkout"]={"id":body.idempotency_key,"total":str(amount),"created":time.time()}
            clear_product()
            STATION.update(session=None,stable=False)
            return {"id":body.idempotency_key,"total":str(amount),"replayed":False}

@app.get("/api/sales")
def sales(authorization: str | None = Header(default=None), limit:int=200):
    owner(authorization)
    with db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM sales ORDER BY created DESC LIMIT ?",(min(max(limit,1),1000),))]

@app.get("/api/analytics")
def analytics(authorization: str | None = Header(default=None)):
    owner(authorization)
    with db() as c:
        r=c.execute("SELECT count(*) count,COALESCE(sum(CAST(total AS REAL)),0) revenue,COALESCE(sum(weight_g),0) weight_g FROM sales").fetchone()
        top=[dict(x) for x in c.execute("SELECT product_name, count(*) transactions, ROUND(sum(CAST(total AS REAL)),2) revenue FROM sales GROUP BY product_id ORDER BY revenue DESC LIMIT 10")]
        trend=[dict(x) for x in c.execute("SELECT date(created,'unixepoch','localtime') day, ROUND(sum(CAST(total AS REAL)),2) revenue FROM sales GROUP BY day ORDER BY day DESC LIMIT 14")]
    return {"count":r["count"],"revenue":round(r["revenue"],2),"weight_kg":round(r["weight_g"]/1000,3),"top":top,"trend":trend}

@app.get("/api/sales.csv")
def export_sales(authorization: str | None = Header(default=None)):
    owner(authorization)
    rows=sales(authorization,1000)
    output=io.StringIO()
    writer=csv.DictWriter(output,fieldnames=["id","product_id","product_name","weight_g","price_kg","total","created","source"])
    writer.writeheader()
    writer.writerows(rows)
    return StreamingResponse(iter([output.getvalue()]),media_type="text/csv",headers={"Content-Disposition":"attachment; filename=massvision-sales.csv"})


# ---------------------------------------------------------------- settings (remembered on this computer)
SETTING_KEYS = {"wifi_ssid": 64, "server_ip": 64, "known_weight": 12, "rotate_diag": 4, "usb_port": 40,
                "cal_samples": 20000, "device_id": 40, "roi": 24, "train_label": 20, "inference": 8, "collect_photos": 1, "weigh_mode": 8}
DEFAULT_ROI = (320, 240, 480)        # centre x, centre y, side (pixels in the 640x480 camera frame): the middle square

def get_roi() -> tuple[int, int, int]:
    try:
        cx, cy, sz = (int(v) for v in get_setting("roi", "").split(","))
        if 64 <= sz <= 480 and 0 <= cx <= 640 and 0 <= cy <= 480:
            return cx, cy, sz
    except ValueError:
        pass
    return DEFAULT_ROI

def known_networks() -> dict:
    try:
        data = json.loads(get_setting("wifi_networks", "{}"))
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}

def remember_network(ssid: str, password: str, server_ip: str):
    nets = known_networks()
    nets[ssid] = {"password": password, "server_ip": server_ip}
    put_setting("wifi_networks", json.dumps(nets))

def get_setting(key: str, default: str = "") -> str:
    with db() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default

def put_setting(key: str, value: str):
    with db() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

class SettingsUpdate(BaseModel):
    values: dict[str, str] = Field(default_factory=dict)

@app.get("/api/settings")
def settings_get(authorization: str | None = Header(default=None)):
    owner(authorization)
    out = {k: get_setting(k) for k in SETTING_KEYS}
    out["wifi_password_saved"] = bool(get_setting("wifi_password"))
    out["networks"] = [{"ssid": k, "server_ip": v.get("server_ip", ""), "password_saved": bool(v.get("password"))} for k, v in known_networks().items()]
    return out

@app.put("/api/settings")
def settings_put(body: SettingsUpdate, authorization: str | None = Header(default=None)):
    owner(authorization)
    for key, value in body.values.items():
        if key not in SETTING_KEYS:
            fail(422, "Unknown setting " + key)
        if len(value) > SETTING_KEYS[key]:
            fail(422, "Setting too long: " + key)
        if key == "collect_photos" and value not in ("0", "1"):
            fail(422, "collect_photos must be 0 or 1")
        if key == "collect_photos":
            logbus.add("server", "info", "Collect photos while selling: " + ("ON" if value == "1" else "off"))
        if key == "weigh_mode" and value not in ("fast", "accurate"):
            fail(422, "Weighing mode must be fast or accurate")
        if key == "weigh_mode":
            logbus.add("server", "info", "Weighing mode: " + value)
        if key == "inference" and value not in ("device", "laptop"):
            fail(422, "Model location must be 'device' or 'laptop'")
        if key == "roi":
            try:
                cx, cy, sz = (int(v) for v in value.split(","))
                if not (64 <= sz <= 480 and 0 <= cx <= 640 and 0 <= cy <= 480): raise ValueError
            except ValueError:
                fail(422, "Picture area must be 'x,y,size' with size 64-480")
            value = f"{cx},{cy},{sz}"
            logbus.add("server", "info", f"Camera picture area set to centre {cx},{cy} size {sz}")
        put_setting(key, value)
    CFG_CACHE["t"] = 0                                 # a changed picture area / model location reaches the scale at once
    return {"ok": True}

@app.get("/api/auth/me")
def whoami(authorization: str | None = Header(default=None)):
    return {"username": owner(authorization)}

# ---------------------------------------------------------------- logs
def ingest_device_logs(lines: list[str]):
    for raw in lines[:40]:
        parts = str(raw).split("|", 2)
        if len(parts) != 3:
            logbus.add("scale", "info", raw)
            continue
        lvl, src, text = parts
        logbus.add("camera" if src == "cam" else "scale", {"E": "error", "W": "warn", "D": "debug"}.get(lvl, "info"), text)

class ClientLog(BaseModel):
    level: str = Field(default="error", max_length=8)
    msg: str = Field(max_length=500)

def is_local(request: Request) -> bool:
    return request.client is not None and request.client.host in ("127.0.0.1", "::1", "testclient")

@app.post("/api/client-log")
def client_log(body: ClientLog, request: Request, authorization: str | None = Header(default=None)):
    if not is_local(request):
        owner(authorization)
    now = time.time()
    CLIENT_LOG_TIMES.append(now)
    if len(CLIENT_LOG_TIMES) == CLIENT_LOG_TIMES.maxlen and now - CLIENT_LOG_TIMES[0] < 60:
        return {"ok": False}
    logbus.add("app", body.level if body.level in logbus.LEVELS else "error", body.msg)
    return {"ok": True}

@app.get("/api/logs")
def logs_get(since: int = 0, limit: int = 400, level: str = "info", src: str | None = None,
             authorization: str | None = Header(default=None)):
    owner(authorization)
    return logbus.since(since, min(max(limit, 1), 1500), level, src)

@app.delete("/api/logs")
def logs_clear(authorization: str | None = Header(default=None)):
    owner(authorization)
    logbus.clear()
    logbus.add("server", "info", "Log view cleared (the log file on disk is kept)")
    return {"ok": True}

@app.get("/api/logs/download")
def logs_download(authorization: str | None = Header(default=None)):
    owner(authorization)
    return FileResponse(LOG_PATH, media_type="text/plain", filename="massvision.log")

# ---------------------------------------------------------------- commands to the scale (sent over Wi-Fi, no USB needed)
CMD_TIMEOUT = {"tare": 15, "cal": 18, "setcal": 10, "calreset": 10, "thr": 10, "snap": 50, "health": 12, "inet": 15, "sd": 50,
               "tft": 10, "reboot": 10, "scan": 25, "usenet": 12, "warm": 8}

class CommandRequest(BaseModel):
    op: str = Field(pattern=r"^(tare|cal|setcal|calreset|thr|avg|noise|snap|health|inet|sd|tft|reboot|scan|usenet|warm)$")
    arg: str = Field(default="", max_length=40)
    wait: float = Field(default=0, ge=0, le=60)

class CmdResult(BaseModel):
    id: int
    ok: bool
    data: dict | None = None
    error: str | None = Field(default=None, max_length=200)

def finish_command(cid: int, ok: bool, data, error):
    entry = CMD["results"].get(cid, {})
    entry.update(done=True, ok=ok, data=data, error=error, finished=time.time())
    CMD["results"][cid] = entry
    logbus.add("scale", "info" if ok else "warn", f"Command {entry.get('op')} {'done' if ok else 'failed: ' + str(error)}")

def next_command():
    """Called under LOCK on every scale telemetry post: returns the command the scale should run (or None)."""
    now = time.time()
    inflight = CMD["inflight"]
    if inflight and now - inflight["sent"] > inflight["timeout"]:
        finish_command(inflight["id"], False, None, "The scale did not finish in time")
        CMD["inflight"] = inflight = None
    if inflight is None and CMD["queue"]:
        inflight = CMD["queue"].popleft()
        inflight["sent"] = now
        CMD["inflight"] = inflight
    return {"id": inflight["id"], "op": inflight["op"], "arg": inflight["arg"]} if inflight else None

def normalise_command(body: CommandRequest) -> tuple[str, int]:
    op, arg = body.op, body.arg.strip()
    try:
        if op == "cal":
            g = float(arg)
            if not 1 <= g <= 10000: raise ValueError
            return str(int(g)) if g == int(g) else str(g), CMD_TIMEOUT[op]
        if op == "setcal":
            f = float(arg)
            if f == 0 or abs(f) > 1e7: raise ValueError
            return repr(f), CMD_TIMEOUT[op]
        if op == "thr":
            v = float(arg)
            if not 0 < v < 1e7: raise ValueError
            return repr(v), CMD_TIMEOUT[op]
        if op == "avg":
            n = int(arg or 3)
            if not 1 <= n <= 10: raise ValueError
            return str(n), n + 12
        if op == "noise":
            n = int(arg or 20)
            if not 5 <= n <= 30: raise ValueError
            return str(n), n + 15
        if op == "sd":
            n = int(arg or 128)
            if not 16 <= n <= 1024: raise ValueError
            return str(n), CMD_TIMEOUT[op]
        if op == "tft":
            if arg not in ("colors", "names", "clear", "demo", "inv0", "inv1", "rot0", "rot1", "rot2", "rot3"): raise ValueError
            return arg, CMD_TIMEOUT[op]
        if op == "usenet":                                   # switch the scale to one of the Wi-Fi networks it has saved (name only, never a password)
            if not 1 <= len(arg) <= 32 or any(ord(c) < 32 for c in arg): raise ValueError
            return arg, CMD_TIMEOUT[op]
        if op == "scan":
            return "", CMD_TIMEOUT[op]
        if op == "snap":
            if arg not in ("", "raw", "laptop"): raise ValueError   # raw = picture only (training photos); laptop = the model runs on the computer
            return arg, CMD_TIMEOUT[op]
    except ValueError:
        fail(422, f"Invalid value for {op}")
    return "", CMD_TIMEOUT[op]

def parse_netsh(text: str) -> list[dict]:
    """Nearby 2.4 GHz Wi-Fi networks from `netsh wlan show networks mode=bssid` (English Windows)."""
    best: dict[str, dict] = {}
    ssid = None; secure = True; signal = None
    for line in text.splitlines():
        if (m := re.match(r"\s*SSID\s+\d+\s*:\s*(.*)$", line)):
            ssid, secure, signal = m.group(1).strip(), True, None
        elif ssid is None:
            continue
        elif (m := re.match(r"\s*Authentication\s*:\s*(.*)$", line)):
            secure = m.group(1).strip().lower() != "open"
        elif (m := re.match(r"\s*Signal\s*:\s*(\d+)\s*%", line)):
            signal = int(m.group(1))
        elif (m := re.match(r"\s*Channel\s*:\s*(\d+)", line)):
            ch = int(m.group(1))
            if ssid and signal is not None and ch <= 14 and (ssid not in best or signal > best[ssid]["signal"]):
                best[ssid] = {"ssid": ssid, "signal": signal, "rssi": signal // 2 - 100, "ch": ch, "secure": secure}
    return sorted(best.values(), key=lambda n: -n["signal"])

def laptop_wifi_scan() -> list[dict]:
    if os.name != "nt":
        return []
    try:
        raw = subprocess.run("chcp 65001 >nul & netsh wlan show networks mode=bssid", shell=True, capture_output=True, timeout=12).stdout
        out = raw.decode("utf-8", errors="replace")                       # UTF-8, so Arabic or accented network names stay readable
    except Exception:
        return []
    return parse_netsh(out)

@app.get("/api/setup/wifi-scan")
def wifi_scan(authorization: str | None = Header(default=None)):
    owner(authorization)
    nets = laptop_wifi_scan()
    logbus.add("app", "info", f"Wi-Fi scan from the computer: {len(nets)} networks")
    return {"source": "computer", "nets": nets}

def command_view(cid: int):
    with LOCK:
        entry = dict(CMD["results"].get(cid) or {})
    if not entry:
        fail(404, "Unknown command")
    return {"id": cid, "op": entry.get("op"), "done": bool(entry.get("done")), "ok": entry.get("ok"),
            "data": entry.get("data"), "error": entry.get("error")}

@app.post("/api/commands")
async def command_create(body: CommandRequest, authorization: str | None = Header(default=None)):
    owner(authorization)
    now = time.time()
    with LOCK:
        online = now - HW["scale_seen"] < (20 if CMD["inflight"] else 8)
        queued = len(CMD["queue"]) + (1 if CMD["inflight"] else 0)
    if not online:
        fail(409, "The scale is offline. Check its power and Wi-Fi (see the Setup page).")
    if queued >= 6:
        fail(429, "The scale is still busy with earlier requests")
    arg, timeout = normalise_command(body)
    if body.op in ("snap", "warm"):
        AUTO_HOLD["until"] = time.time() + AUTO_HOLD_SECONDS
    with LOCK:
        cid = max(int(time.time() * 1000) % 2_000_000_000, CMD["last_id"] + 1)
        CMD["last_id"] = cid
        CMD["queue"].append({"id": cid, "op": body.op, "arg": arg, "timeout": timeout})
        CMD["results"][cid] = {"op": body.op, "done": False, "created": now}
        for old in sorted(CMD["results"])[:-60]:
            CMD["results"].pop(old, None)
    logbus.add("server", "info", f"Command {body.op}{' ' + arg if arg else ''} sent to the scale")
    deadline = time.time() + body.wait
    while body.wait and time.time() < deadline:
        with LOCK:
            if CMD["results"].get(cid, {}).get("done"):
                break
        await asyncio.sleep(0.15)
    return command_view(cid)

@app.get("/api/commands/{cid}")
def command_get(cid: int, authorization: str | None = Header(default=None)):
    owner(authorization)
    return command_view(cid)

@app.post("/api/device/scale/cmd-result")
def command_result(body: CmdResult, authorization: str | None = Header(default=None)):
    device(authorization, "scale")
    with LOCK:
        inflight = CMD["inflight"]
        if inflight and inflight["id"] == body.id:
            CMD["inflight"] = None
        known = body.id in CMD["results"]
        if known:
            finish_command(body.id, body.ok, body.data, body.error)
    return {"ok": True, "known": known}

# ---------------------------------------------------------------- camera diagnostics (why a shot failed + the picture)
def shot_view(row) -> dict:
    d = dict(row)
    try:
        d["top"] = json.loads(d.get("top") or "[]")
    except ValueError:
        d["top"] = []
    d["ok"] = bool(d["ok"]); d["has_image"] = bool(d["has_image"])
    return d

def collect_enabled() -> bool:
    return bool(cfg_snapshot()["collect"])

def collect_save(diag_id: str, jpeg: bytes):
    """Collect mode: copy this shot's picture into data/collected/<day>/ and describe it in index.csv (what the model said, the weight, the light)."""
    with db() as c:
        row = c.execute("SELECT * FROM diagnostics WHERE id=?", (diag_id,)).fetchone()
    if row is None or row["kind"] not in ("collect", "recognition"):       # test photos and training photos are not part of this
        return
    day = time.strftime("%Y-%m-%d"); (COLLECT_DIR / day).mkdir(parents=True, exist_ok=True)
    rel = f"{day}/{time.strftime('%H%M%S')}_{diag_id}.jpg"
    (COLLECT_DIR / rel).write_bytes(jpeg)
    try:
        top = " ".join(f"{t['label']}:{round(t['conf']*100)}" for t in json.loads(row["top"] or "[]"))
    except ValueError:
        top = ""
    with COLLECT_LOCK:
        new = not COLLECT_INDEX.exists()
        with open(COLLECT_INDEX, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["file", "time", "weight_g", "model_label", "confidence", "margin", "top", "brightness", "contrast", "sharpness", "result", "session", "roi", "jpeg_bytes"])
            w.writerow([rel, time.strftime("%Y-%m-%dT%H:%M:%S"), row["weight_g"], row["label"], row["confidence"], row["margin"], top,
                        row["mean"], row["std"], row["sharp"], row["code"], row["session"], get_setting("roi", ""), len(jpeg)])
    logbus.add("server", "info", f"Collected photo saved ({rel})")

@app.get("/api/collect")
def collect_status(authorization: str | None = Header(default=None)):
    owner(authorization)
    total = today = 0
    if COLLECT_INDEX.exists():
        day = time.strftime("%Y-%m-%d")
        with COLLECT_LOCK, open(COLLECT_INDEX, newline="", encoding="utf-8") as f:
            for i, line in enumerate(f):
                if i: total += 1; today += line.startswith(day)
    return {"enabled": collect_enabled(), "total": total, "today": today, "folder": str(COLLECT_DIR)}

def record_shot(kind: str, data: dict, weight_g: int | None) -> dict:
    with db() as c:
        catalog = {r[0] for r in c.execute("SELECT id FROM products WHERE active=1")}
    ex = diag.explain(data, catalog)
    ok = ex["code"] == "ok"
    if ok and data.get("label"):
        ex["text"] = f"Recognised “{data['label']}” at {diag.pct(data.get('confidence') or 0)}%."
    err = data.get("err")
    want_image = kind in ("test", "collect") or (not ok and (not err or err in ("decode", "infer")))
    did = secrets.token_hex(6)
    top = [{"label": t["label"], "conf": t["conf"]} for t in (data.get("top") or [])]
    with db() as c:
        c.execute("""INSERT INTO diagnostics(id,created,kind,ok,session,snap_id,weight_g,label,confidence,margin,top,mean,std,sharp,
                     cam_ms,infer_ms,jpeg_len,err,code,reason,hint,detail,has_image) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
                  (did, time.time(), kind, int(ok), data.get("session"), data.get("snap_id"), weight_g, data.get("label"),
                   data.get("confidence"), data.get("margin"), json.dumps(top), data.get("mean"), data.get("std"), data.get("sharp"),
                   data.get("cam_ms"), data.get("infer_ms"), data.get("jpeg_len"), err, ex["code"], ex["text"], ex["hint"], ex["detail"]))
        for old in c.execute("SELECT id FROM diagnostics ORDER BY created DESC LIMIT -1 OFFSET 80").fetchall():
            c.execute("DELETE FROM diagnostics WHERE id=?", (old["id"],))
            try: (DIAG_DIR / f"{old['id']}.jpg").unlink()
            except OSError: pass
    stats = ""
    if data.get("mean") is not None:
        stats = f" [brightness {data.get('mean')}, contrast {data.get('std')}, sharpness {data.get('sharp')}]"
    logbus.add("camera", "info" if ok else "warn", f"{kind}: {ex['text']}{stats}")
    if not ok:
        with LOCK:
            STATION["problem"] = {"id": did, "code": ex["code"], "text": ex["text"], "hint": ex["hint"],
                                  "at": time.time(), "session": data.get("session")}
    return {"id": did, "want_image": want_image, **ex}

@app.post("/api/device/scale/shot")
def scale_shot(body: Shot, authorization: str | None = Header(default=None)):
    """The scale reports a camera shot that failed (or a test shot) with the picture statistics from the camera chip."""
    device(authorization, "scale")
    data = body.model_dump()
    with LOCK:
        weight = STATION["weight_g"] if body.session and body.session == STATION["session"] else None
    shot = record_shot(body.kind, data, weight)
    return {"diag_id": shot["id"], "want_image": shot["want_image"], "reason": shot["text"], "code": shot["code"]}

@app.post("/api/device/scale/snapshot")
async def snapshot_upload(request: Request, diag_id: str = Query(alias="diag"), authorization: str | None = Header(default=None)):
    device(authorization, "scale")
    if not re.fullmatch(r"[0-9a-f]{12}", diag_id):
        fail(422, "Bad picture id")
    data = await request.body()
    if not 500 < len(data) <= 300_000 or data[:2] != b"\xff\xd8":
        logbus.add("camera", "warn", f"Picture upload rejected ({len(data)} bytes, not a valid JPEG)")
        fail(422, "Not a JPEG picture")
    with db() as c:
        if c.execute("SELECT 1 FROM diagnostics WHERE id=?", (diag_id,)).fetchone() is None:
            fail(404, "Unknown diagnostic")
        c.execute("UPDATE diagnostics SET has_image=1 WHERE id=?", (diag_id,))
    (DIAG_DIR / f"{diag_id}.jpg").write_bytes(data)
    logbus.add("camera", "info", f"Picture received from the camera ({len(data)//1024} KB)")
    if collect_enabled():
        collect_save(diag_id, data)
    return {"ok": True}

def store_diag_image(diag_id: str, data: bytes):
    (DIAG_DIR / f"{diag_id}.jpg").write_bytes(data)
    with db() as c:
        c.execute("UPDATE diagnostics SET has_image=1 WHERE id=?", (diag_id,))

@app.post("/api/device/scale/infer")
async def scale_infer(request: Request, snap: int = 0, session: str = "", cam_ms: int = 0, test: int = 0,
                      authorization: str | None = Header(default=None)):
    """Laptop mode: the camera sent only the picture; the model runs here (same model file, same preprocessing)."""
    device(authorization, "scale")
    data = await request.body()
    if not 500 < len(data) <= 300_000 or data[:2] != b"\xff\xd8":
        fail(422, "Not a JPEG picture")
    try:
        res = await asyncio.to_thread(LAPTOP.classify, data, get_roi())
    except Exception as exc:
        logbus.add("server", "error", f"The model could not run on the computer: {exc}")
        fail(503, "The model could not run on the computer")
    logbus.add("camera", "info", f"Laptop model: {res['label']} {round(res['conf']*100)}% in {res['ms']} ms (picture {len(data)//1024} KB, snap {snap})")
    base = dict(snap_id=snap, top=res["top"], mean=res["mean"], std=res["std"], sharp=res["sharp"], cam_ms=cam_ms, infer_ms=res["ms"], jpeg_len=len(data))
    if test:
        shot = record_shot("test", {"kind": "test", "ok": True, "session": session or None, "label": res["label"],
                                    "confidence": res["conf"], "margin": res["margin"], **base}, None)
        store_diag_image(shot["id"], data)
        return {"diag_id": shot["id"], "label": res["label"], "conf": round(res["conf"], 3), "infer_ms": res["ms"], "mean": res["mean"]}
    body = Recognition(session=session, label=res["label"], confidence=res["conf"], margin=res["margin"],
                       model_sha256=authorized_model_digest() or "0" * 64, **base)
    result = accept_recognition(body)
    result.update(label=res["label"], conf=round(res["conf"], 3), infer_ms=res["ms"])
    if result.get("diag_id"):
        store_diag_image(result["diag_id"], data)
        if collect_enabled():
            collect_save(result["diag_id"], data)
        result["short"] = diag.short(result.get("code"), res["conf"])
    return result

@app.get("/api/diagnostics")
def diagnostics_list(limit: int = 30, authorization: str | None = Header(default=None)):
    owner(authorization)
    with db() as c:
        return [shot_view(r) for r in c.execute("SELECT * FROM diagnostics ORDER BY created DESC LIMIT ?", (min(max(limit, 1), 80),))]

@app.get("/api/diagnostics/{did}/image")
def diagnostics_image(did: str, authorization: str | None = Header(default=None)):
    owner(authorization)
    if not re.fullmatch(r"[0-9a-f]{12}", did):
        fail(404, "No picture")
    path = DIAG_DIR / f"{did}.jpg"
    if not path.is_file():
        fail(404, "No picture saved for this shot")
    return Response(path.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

@app.delete("/api/diagnostics")
def diagnostics_clear(authorization: str | None = Header(default=None)):
    owner(authorization)
    with db() as c:
        c.execute("DELETE FROM diagnostics")
    for f in DIAG_DIR.glob("*.jpg"):
        try: f.unlink()
        except OSError: pass
    logbus.add("server", "info", "Camera diagnostics cleared")
    return {"ok": True}


# ---------------------------------------------------------------- "teach the camera": the owner's own photos for the 5-item model
TRAIN_DIR = DATA / "training"
TRAIN_LABELS = ("banana", "apple", "orange", "tomato", "cucumber", "other")     # other = empty platform, hand, any unsupported item
TRAIN_TARGET = 30

class TrainAdd(BaseModel):
    diag_id: str = Field(pattern=r"^[0-9a-f]{12}$")
    label: str

def training_counts() -> dict:
    out = {}
    for lab in TRAIN_LABELS:
        folder = TRAIN_DIR / lab
        out[lab] = len(list(folder.glob("*.jpg"))) if folder.is_dir() else 0
    return out

@app.get("/api/training")
def training_list(authorization: str | None = Header(default=None)):
    owner(authorization)
    return {"labels": list(TRAIN_LABELS), "counts": training_counts(), "target": TRAIN_TARGET, "roi": list(get_roi())}

@app.post("/api/training/add")
def training_add(body: TrainAdd, authorization: str | None = Header(default=None)):
    owner(authorization)
    if body.label not in TRAIN_LABELS:
        fail(422, "Unknown item for training")
    src = DIAG_DIR / f"{body.diag_id}.jpg"
    if not src.is_file():
        fail(404, "That picture was not received from the camera")
    folder = TRAIN_DIR / body.label
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{int(time.time()*1000)}_{body.diag_id}.jpg"
    (folder / name).write_bytes(src.read_bytes())
    AUTO_HOLD["until"] = time.time() + AUTO_HOLD_SECONDS
    counts = training_counts()
    logbus.add("server", "info", f"Training photo saved: {body.label} ({counts[body.label]} so far)")
    return {"saved": f"{body.label}/{name}", "counts": counts}

@app.delete("/api/training/{label}/{name}")
def training_delete(label: str, name: str, authorization: str | None = Header(default=None)):
    owner(authorization)
    if label not in TRAIN_LABELS or not re.fullmatch(r"[0-9]+_[0-9a-f]{12}\.jpg", name):
        fail(404, "No such photo")
    path = TRAIN_DIR / label / name
    if path.is_file():
        path.unlink()
    return {"counts": training_counts()}

@app.get("/api/training/{label}/last")
def training_last(label: str, authorization: str | None = Header(default=None)):
    owner(authorization)
    if label not in TRAIN_LABELS:
        fail(404, "No such item")
    files = sorted((TRAIN_DIR / label).glob("*.jpg")) if (TRAIN_DIR / label).is_dir() else []
    return {"name": files[-1].name if files else None}

# ---------------------------------------------------------------- telemetry history + background monitor
@app.get("/api/telemetry/history")
def telemetry_history(minutes: int = 60, authorization: str | None = Header(default=None)):
    owner(authorization)
    since = time.time() - min(max(minutes, 1), 7 * 24 * 60) * 60
    with db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM telemetry WHERE ts>=? ORDER BY ts LIMIT 2000", (since,))]

@app.delete("/api/telemetry")
def telemetry_clear(authorization: str | None = Header(default=None)):
    owner(authorization)
    with db() as c:
        c.execute("DELETE FROM telemetry")
    return {"ok": True}

def monitor_loop(stop: threading.Event):
    seen = {"online": None, "link": None, "cal": None, "hot": False, "model": None}
    last_hist = 0.0
    while not stop.wait(1.0):
        try:
            now = time.time()
            with LOCK:
                h = dict(HW)
                busy = CMD["inflight"] is not None
                if CMD["inflight"] and now - CMD["inflight"]["sent"] > CMD["inflight"]["timeout"]:
                    finish_command(CMD["inflight"]["id"], False, None, "The scale did not finish in time")
                    CMD["inflight"] = None
            online = bool(h["scale_seen"]) and now - h["scale_seen"] < (20 if busy else 8)
            if online != seen["online"] and (online or seen["online"] is not None):
                seen["online"] = online
                logbus.add("scale", "info" if online else "warn",
                           f"Scale online ({h.get('fw')}, {h.get('ip')}, Wi-Fi {h.get('rssi')} dBm)" if online else
                           "Scale went offline (no data for 8 s): check its power, the Wi-Fi hotspot and the Windows firewall")
            elif seen["online"] is None:
                seen["online"] = online
            if online:
                if h["link"] != seen["link"]:
                    seen["link"] = h["link"]
                    logbus.add("camera", "info" if h["link"] else "warn",
                               "Camera board linked (wireless)" if h["link"] else "Camera link is down: check the camera board has power")
                if h["cal"] != seen["cal"]:
                    seen["cal"] = h["cal"]
                    if not h["cal"]:
                        logbus.add("scale", "warn", "The scale is not calibrated yet: use Devices > Calibrate")
                hot = h["cam_temp"] is not None and h["cam_temp"] >= 65 and now - h["cam_seen"] < 90
                if hot != seen["hot"]:
                    seen["hot"] = hot
                    if hot: logbus.add("camera", "warn", f"Camera board is hot ({h['cam_temp']:.0f} C)")
                if now - last_hist >= 15:
                    last_hist = now
                    cam = h["cam"] if now - h["cam_seen"] < 90 else None
                    with db() as c:
                        c.execute("INSERT INTO telemetry VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                  (now, h["bot_temp"], h["cam_temp"] if now - h["cam_seen"] < 90 else None, h["rssi"], h["ch"], h["up"], h["heap"],
                                   (cam or {}).get("up"), (cam or {}).get("heap"), (cam or {}).get("psram"), (cam or {}).get("cpu")))
                        c.execute("DELETE FROM telemetry WHERE ts<?", (now - 7 * 86400,))
            model = bool(authorized_model_digest())
            if model != seen["model"]:
                seen["model"] = model
                if not model: logbus.add("server", "error", "No camera model checksum found: recognitions will be refused")
        except Exception as exc:  # the monitor must never die
            logbus.add("server", "error", f"Monitor error: {exc}")

# ---------------------------------------------------------------- request logging + error capture
QUIET = ("/api/station", "/api/hardware", "/api/logs", "/api/device/display", "/api/device/scale", "/api/health", "/api/commands/",
         "/api/telemetry", "/api/diagnostics", "/api/auth/me")

@app.middleware("http")
async def request_log(request: Request, call_next):
    began = time.time()
    path = request.url.path
    try:
        response = await call_next(request)
    except Exception as exc:
        logbus.add("server", "error", f"{request.method} {path} crashed: {exc!r} | {traceback.format_exc().splitlines()[-3:]}")
        return JSONResponse({"detail": "Internal error (see the Logs page)"}, status_code=500)
    quiet = path.startswith(QUIET) and request.method == "GET" or path == "/api/device/scale" or path == "/api/device/display"
    if path.startswith("/api/") and not quiet and response.status_code < 400 and request.method != "GET":
        logbus.add("server", "info", f"{request.method} {path} -> {response.status_code} ({int((time.time()-began)*1000)} ms)")
    return response

@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    path = request.url.path
    noisy = (exc.status_code == 401 and path in ("/api/auth/me", "/api/setup/usb/ports") or path.startswith("/api/device/") and exc.status_code == 409
             or exc.status_code == 404 and path.startswith("/api/diagnostics/"))
    if not noisy and path.startswith("/api/"):
        who = "scale" if path.startswith("/api/device/") else "server"
        logbus.add(who, "warn" if exc.status_code < 500 else "error", f"{request.method} {path} -> {exc.status_code}: {exc.detail}")
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))

app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")          # the interface; must stay last, after every /api route
