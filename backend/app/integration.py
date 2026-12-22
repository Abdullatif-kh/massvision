"""Connecting the shop's own sales program (POS, ERP, accounting).

Two directions, both simple on purpose:

    sales program -> scales     PUT /api/v1/products           names, codes and prices. A scale shows a new price with its next report.
    scales -> sales program     a webhook for every sale       sent within seconds, signed, repeated until the program has it
                                GET /api/v1/changes            the same list, for programs that prefer to ask

Every change is described by the latest state of one thing (sale, receipt, product) with an id that never changes. A program that stores by id
can receive a change twice, or a correction later, without doing anything special. docs/integration.md explains it with examples."""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field

from . import auth, live, logbus
from .auth import fail, owner
from .db import db, get_setting, one, rows
from .shop import price, prices_are_local

router = APIRouter(prefix="/api")
Owner = Depends(owner)
MOST = 10                     # connected programs
SETTLE = 3                    # seconds a change rests first: an item that is corrected at once is reported once
GIVE_UP = 8                   # a program that answers "this message is wrong" this often loses that one message, so the rest can pass
KEEP = 90 * 86400


# ================================================================ products by code, used by the API and by the spreadsheet import
class Item(BaseModel):
    code: str = Field(default="", max_length=30, description="The product's number in your program")
    id: str = Field(default="", max_length=60, description="Or: the MassVision id")
    name: str = Field(default="", max_length=40, description="Needed only to add a product")
    price_per_kg: str | int | float | None = Field(default=None, description="The normal price with VAT, at most 2 decimals")
    for_sale: bool | None = None
    stock_kg: float | None = Field(default=None, ge=0, le=100_000)


class Items(BaseModel):
    products: list[Item] = Field(min_length=1, max_length=500)


def product_id(name: str, code: str, taken) -> str:
    slug = "-".join("".join(x if x.isalnum() else " " for x in name.lower()).split())[:34].strip("-") or "product"
    return slug if slug not in taken else f"{slug}-{''.join(x for x in code.lower() if x.isalnum()) or secrets.token_hex(2)}"[:40]


def upsert(items: list[Item], origin: str | None = None, dry: bool = False) -> dict:
    """Finds every product by its code, then by id, then by name; updates it, or adds it when it is new. One wrong line does not stop the others."""
    prices_are_local()
    results = []
    with live.LOCK, db() as c:
        known = {p["id"]: dict(p) for p in c.execute("SELECT * FROM products").fetchall()}
        for item in items:
            code, name = item.code.strip(), item.name.strip()
            line = {"code": code or None, "name": name or None}
            results.append(line)
            try:
                found = next((p for p in known.values() if code and p["code"] == code), None) or known.get(item.id)
                if not found and name:
                    found = next((p for p in known.values() if name.casefold() in (p["name"].casefold(), p["id"].casefold()) and (not code or not p["code"])), None)
                cost = None if item.price_per_kg in (None, "") else price(str(item.price_per_kg))
                if not found:
                    if not name or not cost:
                        fail(422, "This product is new: send a name and a price to add it")
                    new = {"id": product_id(name, code, known), "name": name, "price_kg": cost, "was_kg": None, "code": code or None, "stock_g": None,
                           "active": int(item.for_sale is not False)}
                    if item.stock_kg is not None: new["stock_g"] = round(item.stock_kg * 1000)
                    known[new["id"]] = new
                    line.update(result="added", id=new["id"])
                    if not dry:
                        c.execute(f"INSERT INTO products({','.join(new)}) VALUES({','.join('?' * len(new))})", tuple(new.values()))
                        live.note_event(c, "product", new["id"], origin)
                    continue
                change = {}
                if code and found["code"] != code:
                    if found["code"]: fail(409, f"{found['name']} already has the code {found['code']}")
                    change["code"] = code
                if name and name != found["name"]: change["name"] = name
                if cost and cost != (found["was_kg"] or found["price_kg"]): change.update(price_kg=cost, was_kg=None)       # a new normal price ends an offer
                if item.for_sale is not None and int(item.for_sale) != found["active"]: change["active"] = int(item.for_sale)
                if item.stock_kg is not None and round(item.stock_kg * 1000) != found["stock_g"]: change["stock_g"] = round(item.stock_kg * 1000)
                line.update(id=found["id"], name=change.get("name", found["name"]), result="changed" if change else "same")
                if "price_kg" in change:
                    line.update(old_price=found["price_kg"], new_price=change["price_kg"])
                found.update(change)
                if change and not dry:
                    c.execute(f"UPDATE products SET {','.join(k + '=?' for k in change)},version=version+1 WHERE id=?", (*change.values(), found["id"]))
                    live.note_event(c, "product", found["id"], origin)
            except auth.HTTPException as e:
                line.update(result="refused", problem=e.detail)
    if not dry:
        live.catalog_changed()
    return {**{k: sum(r["result"] == k for r in results) for k in ("changed", "added", "same", "refused")}, "products": results}


class Import(Items):
    dry: bool = False


@router.post("/products/import")
def products_import(body: Import, user: dict = Owner):
    """The price list from a spreadsheet. With `dry` nothing is saved: the page shows first what would change."""
    out = upsert(body.products, dry=body.dry)
    if not body.dry:
        logbus.add("server", "info", f"{user['username']} imported a price list: {out['changed']} changed, {out['added']} added")
    return out


# ================================================================ what is told about a sale, a receipt and a product
def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def product_out(p: dict) -> dict:
    return {"id": p["id"], "code": p["code"], "name": p["name"], "price_per_kg": p["price_kg"], "normal_price_per_kg": p["was_kg"] or p["price_kg"],
            "for_sale": bool(p["active"]), "stock_kg": None if p["stock_g"] is None else round(p["stock_g"] / 1000, 3)}


def sale_out(s: dict) -> dict:
    p = live.catalog().get(s["product_id"]) or {}
    return {"id": s["id"], "product_code": p.get("code"), "product_id": s["product_id"], "product_name": s["product_name"], "weight_g": s["weight_g"],
            "weight_kg": f"{s['weight_g'] / 1000:.3f}", "price_per_kg": s["price_kg"], "total": s["total"], "currency": "SAR", "sold_at": iso(s["created"]),
            "chosen_by": {"camera": "camera", "manual": "cashier"}.get(s["source"], "scale"), "scale": s["scale_id"], "receipt_id": s["receipt_id"]}


def receipt_out(r: dict) -> dict:
    return {"id": r["id"], "number": r["number"], "paid_at": iso(r["created"]), "payment": r["payment"], "total": r["total"], "currency": "SAR",
            "scale": r["scale_id"], "seller": r["seller"],
            "sales": [sale_out(s) for s in rows("SELECT * FROM sales WHERE receipt_id=? ORDER BY created", (r["id"],))]}


def change_out(event: dict) -> dict:
    kind, key = event["kind"], event["object_id"]
    if kind == "sale":
        found = one("SELECT * FROM sales WHERE id=?", (key,))
        name, data = ("sale.saved", sale_out(found)) if found else ("sale.removed", {"id": key})
    elif kind == "receipt":
        name, data = "receipt.paid", receipt_out(one("SELECT * FROM receipts WHERE id=?", (key,)))
    else:
        name, data = "product.saved", product_out(live.catalog()[key])
    return {"type": name, "timestamp": iso(event["created"]), "data": data}


def waiting(connection: dict, limit: int, after: int | None = None) -> list[dict]:
    """Changes this program has not seen yet, oldest first. Its own changes are left out: it knows them."""
    start = connection["hook_seq"] if after is None else after
    return rows("SELECT * FROM events WHERE seq>? AND created<=? AND (origin IS NULL OR origin<>?) ORDER BY seq LIMIT ?",
                (start, time.time() - SETTLE, connection["id"], limit))


# ================================================================ the API for the sales program
def partner(authorization: str | None = Header(default=None), x_api_key: str | None = Header(default=None)) -> dict:
    key = x_api_key or (authorization[7:] if authorization and authorization.startswith("Bearer ") else "")
    found = one("SELECT * FROM connections WHERE key_hash=?", (auth.digest(key),)) if key else None
    if not found:
        fail(401, "Unknown key. Copy it again from Shop > Connect a sales program.")
    if time.time() - (found["last_used"] or 0) > 30:
        with db() as c:
            c.execute("UPDATE connections SET last_used=? WHERE id=?", (time.time(), found["id"]))
    return found


Partner = Depends(partner)
api = APIRouter(prefix="/api/v1", tags=["For your sales program"])


def may_change(connection: dict):
    if not connection["prices"]:
        fail(403, "This connection may read but not change products. The owner can allow it under Shop > Connect a sales program.")


@api.get("")
def hello(who: dict = Partner):
    """A first call to test the key."""
    return {"ok": True, "shop": get_setting("shop_name") or "MassVision", "connection": who["name"], "may_change_prices": bool(who["prices"])}


@api.get("/products")
def v1_products(_: dict = Partner):
    return {"products": [product_out(p) for p in sorted(live.catalog().values(), key=lambda p: p["name"])]}


@api.put("/products")
def v1_products_save(body: Items | list[Item], who: dict = Partner):
    """Changes many products at once, up to 500 in one call. Products are found by `code`; new ones (with a name and a price) are added."""
    may_change(who)
    items = body.products if isinstance(body, Items) else body
    if not 0 < len(items) <= 500:
        fail(422, "Send 1 to 500 products in one call")
    out = upsert(items, who["id"])
    if out["changed"] or out["added"]:
        logbus.add("server", "info", f"{who['name']}: {out['changed']} product(s) changed, {out['added']} added")
    return out


class OneItem(BaseModel):
    name: str = Field(default="", max_length=40)
    price_per_kg: str | int | float | None = None
    for_sale: bool | None = None
    stock_kg: float | None = Field(default=None, ge=0, le=100_000)


@api.put("/products/{code}")
def v1_product_save(code: str, body: OneItem, who: dict = Partner):
    """Changes one product, for example its price: PUT /api/v1/products/101 {"price_per_kg": "6.50"}"""
    may_change(who)
    if not 0 < len(code.strip()) <= 30:
        fail(422, "A code has 1 to 30 characters")
    line = upsert([Item(code=code, **body.model_dump())], who["id"])["products"][0]
    if line["result"] == "refused":
        fail(422, line["problem"])
    return {"result": line["result"], **product_out(live.catalog()[line["id"]])}


@api.get("/changes")
def v1_changes(after: int = 0, limit: int = 200, who: dict = Partner):
    """New and corrected sales, receipts and products since the last call. Remember `next` and send it as `after` the next time.
    Changes are kept for 90 days, from the moment the connection was made."""
    limit = min(max(limit, 1), 500)
    found = waiting(who, limit, after)
    return {"changes": [change_out(e) for e in found], "next": found[-1]["seq"] if found else after, "more": len(found) == limit}


@api.get("/sales")
def v1_sales(since: datetime | None = None, until: datetime | None = None, limit: int = 1000, _: dict = Partner):
    """Sales between two moments, newest first. Example: ?since=2027-01-31T00:00:00Z"""
    seconds = lambda t, other: (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp() if t else other
    found = rows("SELECT * FROM sales WHERE created>=? AND created<? ORDER BY created DESC LIMIT ?", (seconds(since, 0), seconds(until, 4e9), min(max(limit, 1), 5000)))
    return {"sales": [sale_out(s) for s in found]}


@api.get("/receipts/{receipt_id}")
def v1_receipt(receipt_id: str, _: dict = Partner):
    return receipt_out(one("SELECT * FROM receipts WHERE id=?", (receipt_id,)) or fail(404, "No such receipt"))


# ================================================================ connections, managed by the owner on the Shop page
class NewConnection(BaseModel):
    name: str = Field(min_length=1, max_length=40)


class ConnectionChange(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    prices: bool | None = None
    hook_url: str | None = Field(default=None, max_length=300)


def shown(c: dict) -> dict:
    left = one("SELECT count(*) AS n FROM events WHERE seq>? AND (origin IS NULL OR origin<>?)", (c["hook_seq"], c["id"]))["n"] if c["hook_url"] else 0
    return {**{k: c[k] for k in ("id", "name", "hook_url", "created", "last_used", "last_sent", "last_error")}, "prices": bool(c["prices"]), "waiting": left}


def connection(key: str) -> dict:
    return one("SELECT * FROM connections WHERE id=?", (key,)) or fail(404, "No such connection")


def new_key() -> str:
    return "mv_" + secrets.token_urlsafe(32)


@router.get("/connections")
def connections(_: dict = Owner):
    return [shown(c) for c in rows("SELECT * FROM connections ORDER BY created")]


@router.post("/connections", status_code=201)
def connection_add(body: NewConnection, _: dict = Owner):
    """The key is shown once; only its hash is stored."""
    prices_are_local()
    if one("SELECT count(*) AS n FROM connections")["n"] >= MOST:
        fail(409, f"At most {MOST} programs can be connected")
    key, uid = new_key(), secrets.token_hex(6)
    with db() as c:
        c.execute("INSERT INTO connections(id,name,key_hash,hook_secret,hook_seq,created) VALUES(?,?,?,?,?,?)",
                  (uid, body.name.strip(), auth.digest(key), "whsec_" + base64.b64encode(secrets.token_bytes(24)).decode(), int(get_setting("event_seq", "0")), time.time()))
    return {**shown(connection(uid)), "key": key}


@router.post("/connections/{uid}/key")
def connection_key(uid: str, _: dict = Owner):
    """A new key; the old one stops working at once."""
    connection(uid)
    key = new_key()
    with db() as c:
        c.execute("UPDATE connections SET key_hash=? WHERE id=?", (auth.digest(key), uid))
    return {"key": key}


@router.get("/connections/{uid}/secret")
def connection_secret(uid: str, _: dict = Owner):
    return {"secret": connection(uid)["hook_secret"]}


@router.patch("/connections/{uid}")
def connection_change(uid: str, body: ConnectionChange, _: dict = Owner):
    old, new = connection(uid), {}
    if body.name: new["name"] = body.name.strip()
    if body.prices is not None: new["prices"] = int(body.prices)
    if body.hook_url is not None and body.hook_url.strip() != old["hook_url"]:
        new.update(hook_url=body.hook_url.strip(), last_error="")
        if new["hook_url"]:
            check_url(new["hook_url"])
        if not old["hook_url"]:
            new["hook_seq"] = int(get_setting("event_seq", "0"))                  # from now on, not everything since the connection was made
        _pause.pop(uid, None)
    if new:
        with db() as c:
            c.execute(f"UPDATE connections SET {','.join(k + '=?' for k in new)} WHERE id=?", (*new.values(), uid))
    return shown(connection(uid))


@router.delete("/connections/{uid}")
def connection_remove(uid: str, _: dict = Owner):
    with db() as c:
        c.execute("DELETE FROM connections WHERE id=?", (uid,))
    return {"ok": True}


@router.post("/connections/{uid}/test")
def connection_test(uid: str, _: dict = Owner):
    """Sends one example sale, marked as a test, and tells in plain words what the program answered."""
    c = connection(uid)
    if not c["hook_url"]:
        fail(409, "Enter the address of your sales program first")
    example = {"id": "sale-example", "product_code": "101", "product_id": "banana", "product_name": "Banana", "weight_g": 348, "weight_kg": "0.348", "price_per_kg": "7.00",
               "total": "2.44", "currency": "SAR", "sold_at": iso(time.time()), "chosen_by": "camera", "scale": "scale-01", "receipt_id": None}
    started = time.time()
    problem = post(c, "test-" + secrets.token_hex(6), {"type": "test", "timestamp": iso(started), "data": example})[1]
    _pause.pop(uid, None)
    return {"ok": not problem, "problem": problem, "ms": round((time.time() - started) * 1000)}


# ================================================================ sending
def check_url(url: str):
    """https to anywhere, plain http only inside the shop's own network. Never to the addresses cloud providers keep their secrets on."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        fail(422, "Enter a full address, for example https://pos.example.com/massvision")
    try:
        found = {ipaddress.ip_address(a[4][0].split("%")[0]) for a in socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)}
    except (OSError, ValueError):
        fail(422, f"The address {parts.hostname} was not found")
    if any(a.is_link_local or a.is_multicast or a.is_unspecified for a in found):
        fail(422, "This address cannot be used")
    if parts.scheme == "http" and not all(a.is_private for a in found):
        fail(422, "Use an https address. Plain http is only allowed inside your own network.")


def signature(secret: str, message_id: str, stamp: str, body: bytes) -> str:
    """As described on standardwebhooks.com, so ready-made libraries in every language can check it."""
    return "v1," + base64.b64encode(hmac.new(base64.b64decode(secret.removeprefix("whsec_")), f"{message_id}.{stamp}.".encode() + body, hashlib.sha256).digest()).decode()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_): return None


def post(c: dict, message_id: str, message: dict) -> tuple[int, str]:
    """(answer code or 0, problem in plain words or "")"""
    try:
        check_url(c["hook_url"])
        body, stamp = json.dumps(message, ensure_ascii=False).encode(), str(int(time.time()))
        request = urllib.request.Request(c["hook_url"], body, {
            "Content-Type": "application/json", "User-Agent": "MassVision", "webhook-id": message_id, "webhook-timestamp": stamp,
            "webhook-signature": signature(c["hook_secret"], message_id, stamp, body)})
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=10) as answer:
            return answer.status, ""
    except auth.HTTPException as e:
        return 0, e.detail
    except urllib.error.HTTPError as e:
        return e.code, f"Your program answered with error {e.code}"
    except Exception as e:
        slow = isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError)
        return 0, "Your program did not answer within 10 seconds" if slow else "Your program cannot be reached at this address"


_pause: dict[str, tuple[float, int]] = {}            # connection -> (try again at, failures in a row)


def deliver_once() -> int:
    """Sends what is waiting, in order. Returns how many messages arrived."""
    sent = 0
    for c in rows("SELECT * FROM connections WHERE hook_url<>''"):
        again, failures = _pause.get(c["id"], (0, 0))
        if time.time() < again:
            continue
        for event in waiting(c, 50):
            code, problem = post(c, f"{event['kind']}-{event['object_id']}-{event['seq']}", change_out(event))
            if problem:
                failures += 1
                refused = 400 <= code < 500 and code not in (401, 403, 404, 408, 410, 425, 429)
                if not (refused and failures >= GIVE_UP):
                    _pause[c["id"]] = time.time() + min(5 * 2 ** (failures - 1), 600), failures
                    if failures == 1:
                        logbus.add("server", "warn", f"{c['name']}: {problem}. Sales wait here and are sent again.")
                    with db() as d:
                        d.execute("UPDATE connections SET last_error=? WHERE id=?", (problem, c["id"]))
                    break
                logbus.add("server", "error", f"{c['name']} refused {event['kind']} {event['object_id']} {failures} times: skipped")
            failures = 0
            _pause.pop(c["id"], None)
            sent += not problem
            with db() as d:
                d.execute("UPDATE connections SET hook_seq=?,last_sent=?,last_error='' WHERE id=? AND hook_seq<?", (event["seq"], time.time(), c["id"], event["seq"]))
    return sent


def deliver(stop: threading.Event):
    cleaned = 0.0
    while not stop.wait(1):
        try:
            deliver_once()
            if time.time() - cleaned > 3600:
                cleaned = time.time()
                with db() as c:
                    c.execute("DELETE FROM events WHERE created<?", (time.time() - KEEP,))
        except Exception as e:
            logbus.add("server", "error", f"Sending sales to the connected program failed: {e!r}")
            stop.wait(10)
