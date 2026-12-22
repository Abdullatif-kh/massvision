"""Edge -> fog -> cloud, for a shop with several scales.

The gateway is this same server on a small computer in the shop (a Raspberry Pi is enough). The scales talk to it over the local network, so
labels appear without waiting for the internet. Every few seconds `uplink` sends the cloud only what changed: new, corrected and removed sales
and a one-line summary per scale. Prices come back in the same answer, because the cloud owns them.

Nothing is lost when the internet is down: changed sales wait in the `outbox` table, and a sale that is sent twice is stored once (same id)."""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from . import config, live, logbus
from .auth import gateway_device
from .db import db, one, rows

router = APIRouter(prefix="/api")
BATCH = 200


class GatewaySale(BaseModel):
    id: str = Field(max_length=60)
    product_id: str = Field(max_length=40)
    product_name: str = Field(max_length=40)
    weight_g: int = Field(ge=0, le=100_000)
    price_kg: str = Field(pattern=r"^\d{1,6}(\.\d{1,2})?$")
    total: str = Field(pattern=r"^\d{1,8}(\.\d{1,2})?$")
    created: float
    source: str = Field(max_length=20)
    scale_id: str | None = Field(default=None, max_length=60)


class ScaleSummary(BaseModel):
    id: str = Field(pattern="^[a-z0-9-]{3,40}$")
    name: str = Field(max_length=40)
    online: bool
    cal: bool = True
    link: bool | None = None
    rssi: int | None = None
    cam_temp: float | None = None


class Sync(BaseModel):
    scales: list[ScaleSummary] = Field(max_length=50)
    sales: list[GatewaySale] = Field(max_length=BATCH)
    removed: list[str] = Field(max_length=BATCH)


@router.post("/gateway/sync")
def sync(body: Sync, gateway: dict = Depends(gateway_device)):
    """Cloud side. Ids get the gateway's name in front, so two shops can both have a scale-01."""
    mine = gateway["id"] + "."
    with db() as c:
        for s in body.scales:
            c.execute("INSERT INTO devices(id,type,name,token_hash,last_seen,config,gateway) VALUES(?,'scale',?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                      "name=excluded.name,last_seen=excluded.last_seen,config=excluded.config",
                      (mine + s.id, s.name, "via " + mine + s.id, time.time(), json.dumps({"summary": s.model_dump(exclude={"id", "name"})}), gateway["id"]))
    for s in body.sales:
        live.save_sale({**s.model_dump(), "id": mine + s.id, "scale_id": mine + s.scale_id if s.scale_id else None})
    for sale_id in body.removed:
        live.delete_sale(mine + sale_id)
    return {"ok": True, "products": [{k: p[k] for k in ("id", "name", "price_kg", "was_kg", "active", "code")} for p in live.catalog().values()]}


# ---------------------------------------------------------------- shop side
def collect() -> tuple[dict, list[dict]]:
    waiting = rows("SELECT sale_id,change FROM outbox LIMIT ?", (BATCH,))
    sales, removed = [], []
    for w in waiting:
        sale = one(f"SELECT {','.join(live.SALE_FIELDS)} FROM sales WHERE id=?", (w["sale_id"],))
        sales.append(sale) if sale else removed.append(w["sale_id"])
    with live.LOCK:
        summaries = [{"id": s.id, "name": s.name, "online": s.online(), "cal": bool(s.status.get("cal", True)), "link": s.status.get("link"),
                      "rssi": s.status.get("rssi"), "cam_temp": s.cam.get("temp")} for s in live.SCALES.values()]
    return {"scales": summaries, "sales": sales, "removed": removed}, waiting


def delivered(waiting: list[dict], products: list[dict]):
    with db() as c:
        for w in waiting:                                                     # a sale corrected while it was on its way stays in the outbox
            c.execute("DELETE FROM outbox WHERE sale_id=? AND change=?", (w["sale_id"], w["change"]))
        for p in products:
            c.execute("INSERT INTO products(id,name,price_kg,was_kg,active,code) VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,"
                      "price_kg=excluded.price_kg,was_kg=excluded.was_kg,active=excluded.active,code=excluded.code",
                      tuple(p.get(k) for k in ("id", "name", "price_kg", "was_kg", "active", "code")))
    live.catalog_changed()


def post(payload: dict) -> dict:
    request = urllib.request.Request(config.UPSTREAM_URL + "/api/gateway/sync", json.dumps(payload).encode(),
                                     {"Content-Type": "application/json", "Authorization": "Bearer " + config.UPSTREAM_TOKEN})
    with urllib.request.urlopen(request, timeout=15) as answer:
        return json.load(answer)


def uplink(stop: threading.Event):
    working, wait = None, 1.0
    while not stop.wait(wait):
        try:
            payload, waiting = collect()
            delivered(waiting, post(payload)["products"])
            if working is not True:
                logbus.add("gateway", "info", f"Connected to the cloud at {config.UPSTREAM_URL}")
            working, wait = True, 0.2 if len(waiting) == BATCH else config.UPSTREAM_SECONDS
        except Exception as e:                                                # keep trying: the shop goes on selling meanwhile
            if working is not False:
                logbus.add("gateway", "warn", f"The cloud cannot be reached, sales are kept here: {e}")
            working, wait = False, min(max(wait, 2) * 2, 60)
