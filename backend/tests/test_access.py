"""Who may do what."""
from conftest import PASSWORD, start_server
from fastapi.testclient import TestClient


def test_only_the_first_visitor_becomes_owner(server):
    assert server.get("/api/setup").json() == {"needed": True, "code": False}
    account = {"username": "owner", "password": PASSWORD}
    assert server.post("/api/setup", json=account).status_code == 201
    assert server.post("/api/setup", json={**account, "username": "other"}).status_code == 409
    assert not server.get("/api/setup").json()["needed"]


def test_a_public_server_needs_the_setup_code(tmp_path, monkeypatch):
    main = start_server(monkeypatch, tmp_path, MASSVISION_SETUP_CODE="lime-1234")
    account = {"username": "owner", "password": PASSWORD}
    with TestClient(main.app) as c:
        assert c.post("/api/setup", json=account).status_code == 403
        assert c.post("/api/setup", json={**account, "code": "lime-1234"}).status_code == 201


def test_without_a_code_a_visitor_behind_a_proxy_is_refused(server):
    answer = server.post("/api/setup", json={"username": "owner", "password": PASSWORD}, headers={"X-Forwarded-For": "203.0.113.9"})
    assert answer.status_code == 403


def test_nothing_is_readable_without_signing_in(shop, server):
    for path in ("products", "sales", "sales.csv", "receipts", "shop", "staff", "scales", "scales/scale-01/station", "scales/scale-01/hardware", "logs",
                 "photos", "photos.zip", "device/products"):
        assert server.get("/api/" + path).status_code == 401, path
    for path in ("device/scale", "device/scale/recognition", "device/scale/offline", "gateway/sync"):
        assert server.post("/api/" + path, json={}).status_code == 401, path


def test_a_cashier_sells_but_cannot_change_the_shop(shop, scale):
    shop.call("POST", "staff", {"username": "sara", "password": PASSWORD})
    sara = shop.sign_in("sara")
    assert shop.call("GET", "me", headers=sara)["role"] == "cashier"
    scale.weigh("banana", 500)
    assert shop.call("GET", "scales/scale-01/station", headers=sara)["product"]["id"] == "banana"
    shop.call("POST", "scales/scale-01/basket/pay", {"payment": "cash"}, headers=sara)
    version = shop.get("products")[0]["version"]
    shop.call("PATCH", "products/apple", {"version": version, "price_kg": "1.00"}, 403, sara)
    shop.call("GET", "staff", None, 403, sara)
    shop.call("POST", "scales/scale-01/commands", {"op": "tare"}, 403, sara)
    shop.call("DELETE", "staff/owner", None, 409)
    shop.call("DELETE", "staff/sara")
    shop.call("GET", "me", None, 401, sara)                                    # removed: signed out at once


def test_guessing_passwords_is_stopped(shop, server):
    wrong = {"username": "owner", "password": "not-the-password"}
    codes = [server.post("/api/login", json=wrong).status_code for _ in range(9)]
    assert codes[:8] == [401] * 8 and codes[8] == 429
    assert server.post("/api/login", json={"username": "owner", "password": PASSWORD}).status_code == 429


def test_signing_out_ends_the_session(shop):
    shop.call("POST", "logout")
    shop.call("GET", "me", None, 401)


def test_pairing_again_stops_the_old_token(shop, scale, server):
    scale.report(0)
    new = shop.scale()
    assert server.post("/api/device/scale", json={"grams": 0, "stable": True}, headers=scale.headers).status_code == 401
    new.report(0)
    assert "token" not in str(shop.get("scales"))


def test_a_scale_token_is_not_a_person_and_not_a_gateway(shop, scale, server):
    assert server.get("/api/sales", headers=scale.headers).status_code == 401
    assert server.post("/api/gateway/sync", json={"scales": [], "sales": [], "removed": []}, headers=scale.headers).status_code == 403
