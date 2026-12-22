"""What is happening on every scale right now. Kept in memory because it changes many times a second and is worthless a minute later;
everything that must survive (sales, prices, settings) goes to the database. This is why the server runs as ONE process."""
from __future__ import annotations

import json
import secrets
import threading
import time
import zlib
from collections import deque
from decimal import ROUND_HALF_UP, Decimal

from . import config, diag, logbus
from .db import db, one, rows

LOCK = threading.RLock()
OFFLINE_AFTER = 15            # seconds without a report
SESSION_GRACE = 20            # a pause in the reports shorter than this does not start a new sale
STABLE_GRACE = 4              # a camera result still counts this long after the weight was last steady
FAST_CONF, FAST_MARGIN = .85, .50           # a very sure first answer is accepted at once, otherwise two equal answers are needed
PHOTO_PAUSE = 45              # automatic recognition waits this long after a test or teaching photo
DEFAULT_CONFIG = {"roi": [320, 240, 480], "weigh": "fast", "samples": []}   # the middle square of the 640x480 picture
STATUS = ("cal", "raw", "delta", "range8", "thr", "stab", "present", "state", "up", "heap", "fw", "ip", "ssid", "nets", "tries", "factor",
          "grams", "stable", "link", "ch", "rssi", "bot_temp", "cam_fw", "cam_model")


NO_CAMERA = {"code": "camera_link", "text": "The camera board does not answer.",
             "hint": "Choose the item by hand. Then check that the camera board has power."}


class Scale:
    def __init__(self, device_id: str):
        row = one("SELECT name,config FROM devices WHERE id=?", (device_id,)) or {"name": device_id, "config": "{}"}
        self.id, self.name = device_id, row["name"]
        self.config = {**DEFAULT_CONFIG, **json.loads(row["config"])}
        self.seen = 0.0                      # last report
        self.status: dict = {}               # last report's readings
        self.cam: dict = {}
        self.cam_seen = 0.0
        self.session = None                  # changes with every item put on the platform
        self.grams, self.stable, self.stable_at, self.updated = 0, False, 0.0, 0.0
        self.product = self.confidence = self.source = self.problem = None
        self.top: list = []
        self.votes: list = []
        self.sale = None                     # {"id", "session", "total", "product", "grams", "t"}
        self.cancelled = None
        self.basket_since = 0.0
        self.queue: deque = deque()
        self.inflight = None
        self.results: dict = {}
        self.auto_from = 0.0
        self.watched = 0.0                   # someone is looking at this scale: ask it to report faster
        self.log_time = 0.0

    # ---- state
    def online(self) -> bool:
        return time.time() - self.seen < OFFLINE_AFTER + (0 if not self.inflight else 240 if self.inflight["op"] == "update" else 10)

    def clear(self):
        self.product = self.confidence = self.source = self.problem = None
        self.votes, self.top = [], []

    def report(self, r):
        now = time.time()
        self.status = {k: getattr(r, k) for k in STATUS}
        self.seen = now
        if r.cam is not None or r.cam_temp is not None:
            self.cam, self.cam_seen = {**(r.cam or {}), "temp": r.cam_temp}, now
        grams = r.grams if r.cal else 0
        if grams < 5:
            self.session, self.grams, self.stable = None, 0, False
            self.clear()
        else:
            moved = abs(grams - self.grams) > max(35, .08 * self.grams)
            if self.session is None or moved or now - self.updated > SESSION_GRACE:
                self.session = secrets.token_hex(12)
                self.clear()
            self.grams, self.stable = grams, r.stable
            if r.stable:
                self.stable_at = now
        self.updated = now

    def pace(self) -> int:
        """Milliseconds until the scale should report again when nothing changes. It always reports a change at once."""
        now = time.time()
        if self.queue or self.inflight or now - self.watched < 5:
            return 500
        return 1500 if self.session else 5000

    def snapshot(self) -> dict:
        online = self.online()
        out = {"scale": self.id, "name": self.name, "online": online, "updated": self.updated, "session": self.session if online else None,
               "weight_g": self.grams if online else 0, "stable": self.stable and online, "calibrated": bool(self.status.get("cal", True)),
               "product": None, "top": self.top, "problem": (self.problem or (NO_CAMERA if self.status.get("link") is False else None)) if online else None,
               "sale": self.sale["id"] if self.sale and self.sale["session"] == self.session and self.session else None}
        item = catalog().get(self.product) if online and self.product else None
        if item and item["active"]:
            out["product"] = {"id": item["id"], "name": item["name"], "price_kg": item["price_kg"], "was_kg": item["was_kg"],
                              "total": amount(item["price_kg"], self.grams), "confidence": self.confidence, "source": self.source, "code": item["code"]}
            if out["sale"] and self.sale["price_kg"] != item["price_kg"]:              # the price changed while the item was lying here: this sale keeps its price
                out["product"].update(price_kg=self.sale["price_kg"], was_kg=None, total=amount(self.sale["price_kg"], self.grams))
        return out

    def display(self) -> dict:
        """The few values the scale's own screen shows. They travel in the answer to its report, so it never has to ask."""
        s = self.snapshot()
        p = s["product"] or {}
        return {"session": s["session"], "product_id": p.get("id"), "name": p.get("name"), "price_kg": p.get("price_kg"), "total": p.get("total"),
                "source": p.get("source"), "confidence": p.get("confidence"), "weight_g": s["weight_g"]}

    # ---- recognition
    def accept(self, r) -> tuple[bool, dict | None]:
        """Returns (accepted, problem shot or None). Call with LOCK held."""
        item = catalog().get(r.label.lower().strip().replace(" ", "-"))
        self.top = [t.model_dump() for t in r.top or []] or [{"label": r.label, "conf": r.confidence}]
        if not item or not item["active"] or r.confidence < diag.CONFIDENCE_MIN or r.margin < diag.MARGIN_MIN:
            top = self.top
            self.clear()
            self.top = top
            return False, r.model_dump()
        self.votes = [v for v in self.votes if v == item["id"]][-1:] + [item["id"]]
        if len(self.votes) == 2 or (r.confidence >= FAST_CONF and r.margin >= FAST_MARGIN):
            self.product, self.confidence, self.source, self.problem = item["id"], r.confidence, "camera", None
            self.sell()
            logbus.add("camera", "info", f"{self.name}: {item['id']} at {round(r.confidence * 100)}%, {self.grams} g")
        return self.product is not None, None

    def sell(self):
        """Recognising an item, or choosing it by hand, IS the sale: nobody presses a button. Choosing another item corrects the same sale,
        and an item lifted and put back within ten seconds is not sold twice."""
        if not self.session or not self.product or self.cancelled == self.session or self.paid():
            return
        now, item = time.time(), catalog()[self.product]
        total, old, last = amount(item["price_kg"], self.grams), None, self.sale
        if last and last["session"] == self.session:
            old = last["id"]
        elif last and not last.get("paid") and last["product"] == item["id"] and now - last["t"] < 10 and abs(last["grams"] - self.grams) <= max(10, .06 * self.grams):
            old = last["id"]
        sale_id = save_sale({"id": old or "sale-" + secrets.token_hex(8), "product_id": item["id"], "product_name": item["name"], "weight_g": self.grams,
                             "price_kg": item["price_kg"], "total": total, "created": last["created"] if old else now, "source": self.source, "scale_id": self.id})
        self.sale = {"id": sale_id, "session": self.session, "product": item["id"], "price_kg": item["price_kg"], "grams": self.grams, "t": now, "created": last["created"] if old else now}

    def paid(self) -> bool:
        return bool(self.sale and self.sale.get("paid") and self.sale["session"] == self.session)

    # ---- commands (tare, calibrate, test photo …): they travel in the answer to the scale's next report
    def next_command(self) -> dict | None:
        now = time.time()
        if self.inflight and now - self.inflight["sent"] > self.inflight["timeout"]:
            self.finish(self.inflight["id"], False, None, "The scale did not finish in time")
        if self.inflight is None and self.queue:
            self.inflight = {**self.queue.popleft(), "sent": now}
        return {k: self.inflight[k] for k in ("id", "op", "arg")} if self.inflight else None

    def command(self, op: str, arg: str, timeout: int) -> int:
        if not self.online():
            raise ValueError("The scale is offline. Check its power and Wi-Fi.")
        if len(self.queue) + bool(self.inflight) >= 6:
            raise ValueError("The scale is still busy with earlier requests")
        if op in ("snap", "warm"):
            self.auto_from = time.time() + PHOTO_PAUSE
        cid = max(int(time.time() * 1000) % 2_000_000_000, max(self.results, default=0) + 1)
        self.results[cid] = {"id": cid, "op": op, "done": False}
        for old in sorted(self.results)[:-40]:
            del self.results[old]
        self.queue.append({"id": cid, "op": op, "arg": arg, "timeout": timeout})
        return cid

    def finish(self, cid: int, ok: bool, data, error) -> bool:
        if self.inflight and self.inflight["id"] == cid:
            self.inflight = None
        entry = self.results.get(cid)
        if entry is None:
            return False
        entry.update(done=True, ok=ok, data=data, error=error)
        logbus.add("scale", "info" if ok else "warn", f"{self.name}: {entry['op']} " + ("done" if ok else f"failed: {error}"))
        return True


SCALES: dict[str, Scale] = {}


def scale(device_id: str) -> Scale:
    with LOCK:
        if device_id not in SCALES:
            SCALES[device_id] = Scale(device_id)
        return SCALES[device_id]


# ---------------------------------------------------------------- products and sales
_catalog: dict | None = None
_prices_mark = 0


def catalog() -> dict[str, dict]:
    global _catalog, _prices_mark
    if _catalog is None:
        found = {p["id"]: p for p in rows("SELECT * FROM products")}
        _prices_mark = zlib.crc32("".join(f"{p['id']}={p['price_kg']}{p['active']};" for p in sorted(found.values(), key=lambda p: p["id"])).encode())
        _catalog = found
    return _catalog


def prices_mark() -> int:
    """Changes when a price changes. The scale compares it with every report and fetches its offline price list again at once."""
    catalog()
    return _prices_mark


def catalog_changed():
    global _catalog
    _catalog = None


def amount(price_kg: str, grams: int) -> str:
    return str((Decimal(price_kg) * grams / 1000).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


def _stock(c, product_id: str, grams: int):
    c.execute("UPDATE products SET stock_g=stock_g+? WHERE id=? AND stock_g IS NOT NULL", (grams, product_id))


def _queue_upstream(c, sale_id: str):
    c.execute("INSERT INTO outbox(sale_id,change) VALUES(?,1) ON CONFLICT(sale_id) DO UPDATE SET change=outbox.change+1", (sale_id,))


def note_event(c, kind: str, object_id: str, origin: str | None = None):
    """Notes that a sale, receipt or product changed, for the sales programs that are connected (integration.py). One line per object: when it
    changes again the line moves to the end, so a program always gets the latest state, once."""
    if config.UPSTREAM_URL or not c.execute("SELECT 1 FROM connections LIMIT 1").fetchone():
        return
    c.execute("INSERT INTO settings(key,value) VALUES('event_seq','1') ON CONFLICT(key) DO UPDATE SET value=CAST(CAST(settings.value AS BIGINT)+1 AS TEXT)")
    seq = int(c.execute("SELECT value FROM settings WHERE key='event_seq'").fetchone()["value"])        # the line above holds the row, so numbers never overtake
    c.execute("INSERT INTO events(kind,object_id,seq,created,origin) VALUES(?,?,?,?,?) ON CONFLICT(kind,object_id) DO UPDATE SET "
              "seq=excluded.seq,created=excluded.created,origin=excluded.origin", (kind, object_id, seq, time.time(), origin))


SALE_FIELDS = ("id", "product_id", "product_name", "weight_g", "price_kg", "total", "created", "source", "scale_id")


def save_sale(sale: dict) -> str:
    """Adds a sale or corrects it, moves the stock, and marks it for the cloud when this server is a gateway."""
    with db() as c:
        old = c.execute("SELECT product_id,weight_g FROM sales WHERE id=?", (sale["id"],)).fetchone()
        if old:
            _stock(c, old["product_id"], old["weight_g"])
        c.execute(f"INSERT INTO sales({','.join(SALE_FIELDS)}) VALUES({','.join('?' * len(SALE_FIELDS))}) ON CONFLICT(id) DO UPDATE SET "
                  + ",".join(f"{f}=excluded.{f}" for f in SALE_FIELDS[1:]), tuple(sale[f] for f in SALE_FIELDS))
        _stock(c, sale["product_id"], -sale["weight_g"])
        _queue_upstream(c, sale["id"])
        note_event(c, "sale", sale["id"])
    catalog_changed()
    return sale["id"]


def delete_sale(sale_id: str) -> bool:
    with db() as c:
        old = c.execute("SELECT product_id,weight_g FROM sales WHERE id=?", (sale_id,)).fetchone()
        if not old:
            return False
        _stock(c, old["product_id"], old["weight_g"])
        c.execute("DELETE FROM sales WHERE id=?", (sale_id,))
        _queue_upstream(c, sale_id)
        note_event(c, "sale", sale_id)
    catalog_changed()
    return True
