"""The shop's sales program: prices come in, sales go out, nothing is lost and nothing is told twice in a different way."""
import base64
import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest


class Pos:
    """A pretend sales program that listens for sales."""
    def __init__(self):
        pos, self.got, self.answer = self, [], 200

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                pos.got.append(({k.lower(): v for k, v in self.headers.items()}, body))
                self.send_response(pos.answer); self.send_header("Location", "/other"); self.end_headers()

            def log_message(self, *_): pass
        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}/massvision"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def messages(self): return [json.loads(body) for _, body in self.got]


@pytest.fixture
def pos():
    p = Pos()
    yield p
    p.http.shutdown()


@pytest.fixture
def link(shop, monkeypatch):
    from app import integration
    monkeypatch.setattr(integration, "SETTLE", -1)
    monkeypatch.setattr(integration, "deliver", lambda stop: None)

    class Link:
        def __init__(self):
            made = shop.call("POST", "connections", {"name": "Our till"})
            self.id, self.headers = made["id"], {"Authorization": "Bearer " + made["key"]}

        def call(self, method, path="", body=None, code=None, headers=None):
            return shop.call(method, "v1" + path, body, code, headers or self.headers)

        def deliver(self):
            integration._pause.clear()
            return integration.deliver_once()

        def state(self): return shop.get("connections")[0]
    return Link()


def test_a_price_from_the_till_is_on_the_scale_at_once(shop, scale, link):
    link.call("PUT", "/products", {"products": [{"code": "101", "name": "Banana", "price_per_kg": "6.50"}, {"code": "102", "name": "apple", "price_per_kg": 9.25}]})
    before = scale.report(0)["cfg"]["prices"]
    assert link.call("PUT", "/products/101", {"price_per_kg": 6})["price_per_kg"] == "6.00"
    assert scale.report(0)["cfg"]["prices"] != before                                            # the scale fetches its offline prices again
    assert scale.weigh("banana", 500)["display"]["total"] == "3.00"
    found = {p["id"]: p for p in shop.get("products")}
    assert (found["banana"]["code"], found["apple"]["code"], found["apple"]["price_kg"]) == ("101", "102", "9.25")


def test_an_item_that_is_lying_on_the_scale_keeps_its_price(shop, scale, link):
    scale.weigh("banana", 1000)
    link.call("PUT", "/products", [{"id": "banana", "price_per_kg": "1.00"}])
    assert scale.report(1000)["display"]["total"] == "7.00" == shop.get("sales")[0]["total"]
    assert scale.weigh("banana", 1000)["display"]["total"] == "1.00"


def test_one_wrong_line_does_not_stop_the_others(shop, link):
    out = link.call("PUT", "/products", [{"code": "1", "name": "Banana", "price_per_kg": "6"}, {"code": "2", "price_per_kg": "5"}, {"code": "3", "name": "Red pepper", "price_per_kg": "12.5", "stock_kg": 20},
                                         {"code": "4", "name": "Apple", "price_per_kg": "1.234"}, {"code": "3", "for_sale": False}, {"code": "1", "price_per_kg": "6.00"}])
    assert [p["result"] for p in out["products"]] == ["changed", "refused", "added", "refused", "changed", "same"]
    assert "name and a price" in out["products"][1]["problem"] and out["refused"] == 2
    pepper = next(p for p in link.call("GET", "/products")["products"] if p["code"] == "3")
    assert pepper == {"id": "red-pepper", "code": "3", "name": "Red pepper", "price_per_kg": "12.50", "normal_price_per_kg": "12.50", "for_sale": False, "stock_kg": 20.0}
    assert next(p for p in shop.get("products") if p["id"] == "apple")["code"] is None           # a refused line changes nothing


def test_a_code_belongs_to_one_product(shop, link):
    link.call("PUT", "/products", [{"code": "1", "name": "Banana"}])
    apple = next(p for p in shop.get("products") if p["id"] == "apple")
    shop.call("PATCH", "products/apple", {"version": apple["version"], "code": "1"}, 409)
    shop.call("POST", "products", {"name": "Dates", "price_kg": "20", "code": "1"}, 409)
    assert shop.call("PATCH", "products/apple", {"version": apple["version"], "code": "2"})["code"] == "2"
    assert link.call("PUT", "/products", [{"id": "apple", "code": "3"}])["products"][0]["result"] == "refused"


def test_keys(shop, link):
    assert link.call("GET")["connection"] == "Our till"
    assert shop.call("GET", "v1", headers={"X-API-Key": link.headers["Authorization"][7:]})["ok"]
    link.call("GET", "", None, 401, {"Authorization": "Bearer mv_wrong"})
    shop.call("GET", "v1/products", None, 401)                                                   # a person's session is not a key
    shop.call("GET", "products", None, 401, link.headers)                                        # and a key opens nothing else
    shop.call("PATCH", "connections/" + link.id, {"prices": False})
    link.call("PUT", "/products/101", {"price_per_kg": "1"}, 403)
    fresh = shop.call("POST", f"connections/{link.id}/key")["key"]
    link.call("GET", "", None, 401)
    assert link.call("GET", headers={"Authorization": "Bearer " + fresh})["ok"]
    shop.call("DELETE", "connections/" + link.id)
    link.call("GET", "", None, 401, {"Authorization": "Bearer " + fresh})


def test_every_sale_arrives_once_signed_and_corrected(shop, scale, link, pos):
    shop.call("PATCH", "connections/" + link.id, {"hook_url": pos.url})
    link.call("PUT", "/products/77", {"name": "Tomato"})
    scale.weigh("tomato", 300)
    assert link.deliver() == 1                                                                   # its own change of the product is not sent back
    headers, body = pos.got[0]
    secret = base64.b64decode(shop.get(f"connections/{link.id}/secret")["secret"].removeprefix("whsec_"))
    signed = hmac.new(secret, f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + body, hashlib.sha256).digest()
    assert headers["webhook-signature"] == "v1," + base64.b64encode(signed).decode()
    first = json.loads(body)
    assert first["type"] == "sale.saved"
    assert {k: first["data"][k] for k in ("product_code", "weight_kg", "price_per_kg", "total", "chosen_by")} == {
        "product_code": "77", "weight_kg": "0.300", "price_per_kg": "6.00", "total": "1.80", "chosen_by": "camera"}
    assert link.deliver() == 0
    shop.call("POST", "scales/scale-01/item", {"session": shop.get("scales/scale-01/station")["session"], "product_id": "apple"})
    link.deliver()
    assert pos.messages()[1]["data"]["id"] == first["data"]["id"] and pos.messages()[1]["data"]["product_name"] == "Apple"
    shop.call("DELETE", "scales/scale-01/item"); link.deliver()
    assert pos.messages()[2] == {**pos.messages()[2], "type": "sale.removed", "data": {"id": first["data"]["id"]}}


def test_a_receipt_brings_its_sales(shop, scale, link, pos):
    shop.call("PATCH", "connections/" + link.id, {"hook_url": pos.url})
    scale.weigh("tomato", 300); scale.weigh("apple", 1000)
    shop.call("POST", "scales/scale-01/basket/pay", {"payment": "card"}); link.deliver()
    receipt = pos.messages()[-1]
    assert receipt["type"] == "receipt.paid" and receipt["data"]["total"] == "10.80" and [s["product_id"] for s in receipt["data"]["sales"]] == ["tomato", "apple"]


def test_sales_wait_while_the_program_is_off(shop, scale, link, pos):
    shop.call("PATCH", "connections/" + link.id, {"hook_url": pos.url})
    pos.answer = 500
    scale.weigh("tomato", 300); scale.weigh("apple", 200)
    assert link.deliver() == 0 and len(pos.got) == 1                                             # in order: the second waits for the first
    assert link.state()["waiting"] == 2 and "500" in link.state()["last_error"]
    pos.answer = 200
    assert link.deliver() == 2 and link.state()["waiting"] == 0 and link.state()["last_error"] == ""
    assert pos.got[0][0]["webhook-id"] == pos.got[1][0]["webhook-id"]                            # a repeat can be recognised


def test_a_message_the_program_never_accepts_does_not_block_the_rest(shop, scale, link, pos):
    from app import integration
    shop.call("PATCH", "connections/" + link.id, {"hook_url": pos.url})
    pos.answer = 422
    scale.weigh("tomato", 300)
    for _ in range(integration.GIVE_UP):
        integration._pause = {k: (0, n) for k, (_, n) in integration._pause.items()}
        integration.deliver_once()
    assert len(pos.got) == integration.GIVE_UP and link.state()["waiting"] == 0
    pos.answer = 302                                                                             # a redirect is not followed
    scale.weigh("apple", 200)
    assert link.deliver() == 0 and link.state()["waiting"] == 1


def test_a_program_can_also_ask(shop, scale, link):
    scale.weigh("tomato", 300); scale.weigh("apple", 200)
    first = link.call("GET", "/changes?limit=1")
    assert first["more"] and first["changes"][0]["data"]["product_id"] == "tomato"
    second = link.call("GET", f"/changes?after={first['next']}")
    assert [c["data"]["product_id"] for c in second["changes"]] == ["apple"] and not second["more"]
    assert link.call("GET", f"/changes?after={second['next']}") == {"changes": [], "next": second["next"], "more": False}
    assert len(link.call("GET", "/sales?since=2020-01-01T00:00:00Z")["sales"]) == 2
    assert link.call("GET", "/sales?until=2020-01-01T00:00:00Z")["sales"] == []


def test_addresses(shop, link, pos):
    for bad in ("ftp://x", "pos.example", "http://8.8.8.8/x", "http://169.254.169.254/latest", "https://user:pw@8.8.8.8/"):
        shop.call("PATCH", "connections/" + link.id, {"hook_url": bad}, 422)
    shop.call("POST", f"connections/{link.id}/test", None, 409)
    shop.call("PATCH", "connections/" + link.id, {"hook_url": pos.url})
    assert shop.call("POST", f"connections/{link.id}/test")["ok"] and pos.messages()[0]["type"] == "test"
    pos.answer = 404
    assert "404" in shop.call("POST", f"connections/{link.id}/test")["problem"]


def test_a_price_list_shows_first_what_would_change(shop):
    body = {"products": [{"name": "Banana", "price_per_kg": "6"}, {"name": "Mango", "price_per_kg": "14"}], "dry": True}
    out = shop.call("POST", "products/import", body)
    assert (out["changed"], out["added"]) == (1, 1) and out["products"][0]["old_price"] == "7.00"
    assert len(shop.get("products")) == 5
    shop.call("POST", "products/import", {**body, "dry": False})
    assert {p["id"]: p["price_kg"] for p in shop.get("products")}["mango"] == "14.00"


def test_only_the_owner_connects(shop):
    shop.call("POST", "staff", {"username": "sara", "password": "a-long-test-password"})
    sara = shop.sign_in("sara")
    for method, path in (("GET", "connections"), ("POST", "products/import"), ("GET", "backup"), ("POST", "restore"), ("GET", "backups"), ("GET", "updates"), ("POST", "model")):
        shop.call(method, path, {"name": "x", "products": [{"name": "x"}]} if method == "POST" else None, 403, sara)
