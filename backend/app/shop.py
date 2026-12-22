"""The shop: sign-in, products, stock, sales, baskets, receipts and staff. Everything a phone or a till needs."""
from __future__ import annotations

import csv
import io
import secrets
import time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from . import auth, config, live, logbus
from .auth import fail, owner, seller
from .db import db, get_setting, one, put_setting, rows

router = APIRouter(prefix="/api")
Seller, Owner = Depends(seller), Depends(owner)


# ---------------------------------------------------------------- accounts
class Login(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    password: str = Field(min_length=6, max_length=128)


class Setup(Login):
    code: str = Field(default="", max_length=128)


class Staff(Login):
    role: str = Field(default="cashier", pattern="^(owner|cashier)$")


@router.get("/setup")
def setup_state():
    return {"needed": one("SELECT 1 AS x FROM users LIMIT 1") is None, "code": bool(config.SETUP_CODE)}


@router.post("/setup", status_code=201)
def setup(body: Setup, request: Request):
    if one("SELECT 1 AS x FROM users LIMIT 1"):
        fail(409, "The owner account already exists")
    auth.check_setup(request, body.code)
    auth.create_user(body.username, body.password, "owner")
    return {"ok": True}


@router.post("/login")
def login(body: Login, request: Request):
    return auth.login(body.username, body.password, request.client.host if request.client else "")


@router.post("/logout")
def logout(user: dict = Seller):
    with db() as c:
        c.execute("DELETE FROM sessions WHERE digest=?", (user["session"],))
    return {"ok": True}


@router.get("/me")
def me(user: dict = Seller):
    return {"username": user["username"], "role": user["role"], "gateway": bool(config.UPSTREAM_URL)}


@router.get("/staff")
def staff(_: dict = Owner):
    return rows("SELECT username,role FROM users ORDER BY role DESC, username")


@router.post("/staff", status_code=201)
def staff_add(body: Staff, _: dict = Owner):
    auth.create_user(body.username, body.password, body.role)
    return {"ok": True}


@router.delete("/staff/{username}")
def staff_remove(username: str, user: dict = Owner):
    if username == user["username"]:
        fail(409, "You cannot remove yourself")
    with db() as c:
        c.execute("DELETE FROM sessions WHERE username=?", (username,))
        c.execute("DELETE FROM users WHERE username=?", (username,))
    return {"ok": True}


# ---------------------------------------------------------------- shop details, printed on receipts
SHOP = {"name": 60, "vat_number": 15, "note": 120}


class Shop(BaseModel):
    name: str = Field(max_length=60)
    vat_number: str = Field(default="", pattern=r"^(3\d{13}3)?$")             # Saudi VAT numbers: 15 digits, first and last are 3
    note: str = Field(default="", max_length=120)


@router.get("/shop")
def shop(_: dict = Seller):
    return {k: get_setting("shop_" + k) for k in SHOP}


@router.put("/shop")
def shop_save(body: Shop, _: dict = Owner):
    for key, value in body.model_dump().items():
        put_setting("shop_" + key, value.strip())
    return {"ok": True}


# ---------------------------------------------------------------- products
class NewProduct(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    price_kg: str
    code: str = Field(default="", max_length=30)               # the product's number in the shop's sales program


class ProductChange(BaseModel):
    version: int
    name: str | None = Field(default=None, min_length=1, max_length=40)
    price_kg: str | None = None
    offer_kg: str | None = None               # a lower price for now; "" ends the offer
    active: bool | None = None
    code: str | None = Field(default=None, max_length=30)
    stock_g: int | None = Field(default=None, ge=-1, le=100_000_000)         # -1 = stop counting stock
    low_g: int | None = Field(default=None, ge=0, le=100_000_000)


def price(text: str) -> str:
    try:
        value = Decimal(text)
        if value.is_finite() and 0 < value <= 100_000 and value == value.quantize(Decimal("0.01")):
            return str(value.quantize(Decimal("0.01")))
    except InvalidOperation:
        pass
    fail(422, "A price is a positive number with at most 2 decimals")


def clean_code(c, code: str, key: str = "") -> str | None:
    code = code.strip()
    if not code:
        return None
    other = c.execute("SELECT name FROM products WHERE code=? AND id<>?", (code, key)).fetchone()
    if other:
        fail(409, f"{other['name']} already has the code {code}")
    return code


def prices_are_local():
    if config.UPSTREAM_URL:
        fail(409, "This is a gateway: change products and prices on the cloud server")


@router.get("/products")
def products(_: dict = Seller):
    return sorted(live.catalog().values(), key=lambda p: p["name"])


@router.post("/products", status_code=201)
def product_add(body: NewProduct, _: dict = Owner):
    prices_are_local()
    key = "-".join(body.name.lower().split())
    if not all(x.isalnum() or x == "-" for x in key):
        fail(422, "Use letters and digits in a product name")
    with db() as c:
        if c.execute("SELECT 1 FROM products WHERE id=?", (key,)).fetchone():
            fail(409, "That product already exists")
        code = clean_code(c, body.code)
        c.execute("INSERT INTO products(id,name,price_kg,code) VALUES(?,?,?,?)", (key, body.name.strip(), price(body.price_kg), code))
        live.note_event(c, "product", key)
    live.catalog_changed()
    return {"id": key}


@router.patch("/products/{key}")
def product_change(key: str, body: ProductChange, _: dict = Owner):
    prices_are_local()
    old = live.catalog().get(key) or fail(404, "No such product")
    new = {}
    if body.name is not None: new["name"] = body.name.strip()
    if body.active is not None: new["active"] = int(body.active)
    if body.code is not None: new["code"] = body.code
    if body.low_g is not None: new["low_g"] = body.low_g
    if body.stock_g is not None: new["stock_g"] = None if body.stock_g < 0 else body.stock_g
    if body.price_kg is not None: new.update(price_kg=price(body.price_kg), was_kg=None)
    if body.offer_kg == "" and old["was_kg"]: new.update(price_kg=old["was_kg"], was_kg=None)
    elif body.offer_kg:
        normal, offer = old["was_kg"] or old["price_kg"], price(body.offer_kg)
        if Decimal(offer) >= Decimal(normal): fail(422, f"An offer must be lower than the normal price, {normal}")
        new.update(price_kg=offer, was_kg=normal)
    if new:
        with db() as c:
            if "code" in new:
                new["code"] = clean_code(c, body.code, key)
            if body.name or body.price_kg or body.offer_kg is not None or body.active is not None:
                live.note_event(c, "product", key)
            done = c.execute(f"UPDATE products SET {','.join(k + '=?' for k in new)},version=version+1 WHERE id=? AND version=?",
                             (*new.values(), key, body.version))
            if done.rowcount != 1:
                fail(409, "Someone else changed this product. Reload and try again.")
        live.catalog_changed()
    return live.catalog()[key]


# ---------------------------------------------------------------- sales
@router.get("/sales")
def sales(since: float = 0, until: float = 4e9, limit: int = 1000, _: dict = Seller):
    return rows("SELECT * FROM sales WHERE created>=? AND created<? ORDER BY created DESC LIMIT ?", (since, until, min(max(limit, 1), 10_000)))


@router.get("/sales/summary")
def sales_summary(days: int = 56, offset: int = 0, _: dict = Seller):
    """Sold per day, hour and product, for the Insights page. `offset`: minutes between UTC and the shop's clock.
    Each line: [days ago (0 = today), hour, product id, grams, SAR, number of sales]."""
    offset = min(max(offset, -840), 840) * 60
    today = int((time.time() + offset) // 86400)
    sums: dict[tuple, list] = {}
    for s in rows("SELECT created,product_id,weight_g,total FROM sales WHERE created>=?", ((today - min(max(days, 1), 400) + 1) * 86400 - offset,)):
        day, second = divmod(int(s["created"] + offset), 86400)
        line = sums.setdefault((today - day, second // 3600, s["product_id"]), [0, Decimal(0), 0])
        line[0] += s["weight_g"]; line[1] += Decimal(s["total"]); line[2] += 1
    return {"lines": [[*key, grams, float(value), n] for key, (grams, value, n) in sums.items()],
            "first": (one("SELECT min(created) AS t FROM sales") or {}).get("t")}


@router.delete("/sales/{sale_id}")
def sale_void(sale_id: str, user: dict = Owner):
    if (one("SELECT receipt_id FROM sales WHERE id=?", (sale_id,)) or {}).get("receipt_id"):
        fail(409, "This sale is on a receipt that was already paid")
    with live.LOCK:
        for scale in live.SCALES.values():
            if scale.sale and scale.sale["id"] == sale_id:
                scale.cancelled, scale.sale = scale.session, None
                scale.clear()
        if not live.delete_sale(sale_id):
            fail(404, "No such sale")
    logbus.add("server", "info", f"{user['username']} removed sale {sale_id}")
    return {"ok": True}


@router.get("/sales.csv")
def sales_csv(since: float = 0, until: float = 4e9, user: dict = Seller):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["time_utc", "item", "weight_g", "price_kg", "total_sar", "source", "scale", "sale"])
    for s in sales(since, until, 10_000, user):
        writer.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(s["created"])), _plain(s["product_name"]), s["weight_g"], s["price_kg"],
                         s["total"], s["source"], s["scale_id"], s["id"]])
    return Response(out.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=massvision-sales.csv"})


def _plain(text: str) -> str:
    return "'" + text if text[:1] in "=+-@" else text                         # a name can never run as a spreadsheet formula


# ---------------------------------------------------------------- basket: the sales of one customer become one receipt
class Payment(BaseModel):
    payment: str = Field(pattern="^(cash|card)$")


def basket_rows(scale: live.Scale) -> list[dict]:
    since = scale.basket_since or float(get_setting("basket_" + scale.id, "0"))
    scale.basket_since = since
    return rows("SELECT * FROM sales WHERE scale_id=? AND receipt_id IS NULL AND created>? AND source IN ('camera','manual') ORDER BY created", (scale.id, since))


def close_basket(scale: live.Scale):
    scale.basket_since = time.time()
    put_setting("basket_" + scale.id, str(scale.basket_since))


def total_of(items) -> str:
    return str(sum((Decimal(i["total"]) for i in items), Decimal("0.00")))


def vat_in(total: str) -> str:
    return str((Decimal(total) * 15 / 115).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))         # shelf prices include the 15% VAT


@router.get("/scales/{scale_id}/basket")
def basket(scale_id: str, _: dict = Seller):
    items = basket_rows(live.scale(scale_id))
    return {"items": items, "total": total_of(items)}


@router.delete("/scales/{scale_id}/basket")
def basket_new(scale_id: str, _: dict = Seller):
    """Next customer, no receipt: the sales stay in the books, each with its own label."""
    close_basket(live.scale(scale_id))
    return {"ok": True}


@router.post("/scales/{scale_id}/basket/pay", status_code=201)
def basket_pay(scale_id: str, body: Payment, user: dict = Seller):
    scale = live.scale(scale_id)
    with live.LOCK:
        items = basket_rows(scale)
        if not items:
            fail(409, "The basket is empty")
        receipt = {"id": secrets.token_hex(8), "created": time.time(), "payment": body.payment, "total": total_of(items)}
        with db() as c:
            number = (c.execute("SELECT max(number) AS n FROM receipts").fetchone()["n"] or 1000) + 1
            c.execute("INSERT INTO receipts(id,number,created,payment,total,scale_id,seller) VALUES(?,?,?,?,?,?,?)",
                      (receipt["id"], number, receipt["created"], body.payment, receipt["total"], scale_id, user["username"]))
            for item in items:
                c.execute("UPDATE sales SET receipt_id=? WHERE id=?", (receipt["id"], item["id"]))
            live.note_event(c, "receipt", receipt["id"])
        close_basket(scale)
        if scale.sale:
            scale.sale["paid"] = True                                         # still on the platform, but no longer open to corrections
    return receipt_get(receipt["id"], user)


@router.get("/receipts")
def receipts(limit: int = 50, _: dict = Seller):
    return rows("SELECT * FROM receipts ORDER BY created DESC LIMIT ?", (min(max(limit, 1), 500),))


@router.get("/receipts/{receipt_id}")
def receipt_get(receipt_id: str, user: dict = Seller):
    receipt = one("SELECT * FROM receipts WHERE id=?", (receipt_id,)) or fail(404, "No such receipt")
    details = shop(user)
    return {**receipt, "items": rows("SELECT * FROM sales WHERE receipt_id=? ORDER BY created", (receipt_id,)), "shop": details,
            "vat": vat_in(receipt["total"]) if details["vat_number"] else None}
