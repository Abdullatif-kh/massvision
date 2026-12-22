"""One file holds the whole shop, and it works on another server."""
import io
import json
import sqlite3
import zipfile

import pytest
from conftest import JPEG, Shop, start_server
from fastapi.testclient import TestClient


def post(shop, path, data, code=200):
    answer = shop.client.post("/api/" + path, content=data, headers={**shop.headers, "Content-Type": "application/zip"})
    assert answer.status_code == code, answer.text
    return answer.json()


def test_a_shop_moves_to_another_server(shop, scale, tmp_path, monkeypatch):
    shop.call("PUT", "shop", {"name": "Green Corner"})
    shop.call("POST", "staff", {"username": "sara", "password": "a-long-test-password"})
    key = shop.call("POST", "connections", {"name": "Till"})["key"]
    scale.weigh("tomato", 300); scale.weigh("apple", 200)
    shop.call("POST", "scales/scale-01/basket/pay", {"payment": "cash"})
    diag = scale.client.post("/api/device/scale/shot", json={"kind": "test", "ok": True, "label": "apple", "confidence": .9, "margin": .8}, headers=scale.headers).json()["diag_id"]
    scale.client.post("/api/device/scale/snapshot?diag=" + diag, content=JPEG, headers=scale.headers)
    shop.call("POST", "photos", {"shot": diag, "label": "apple", "situation": "bag"})
    data = shop.client.get("/api/backup?photos=true", headers=shop.headers).content
    assert shop.get("backups")["last"]
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)

    main = start_server(monkeypatch, tmp_path / "new")
    with TestClient(main.app) as client:
        new = Shop(client)
        told = post(new, "restore", data)
        assert not told["done"] and told["backup"]["sales"] == 2 and told["backup"]["shop"] == "Green Corner" and told["now"]["sales"] == 0
        assert new.get("sales") == []
        assert post(new, "restore?apply_now=true", data)["done"]
        assert len(new.get("sales")) == 2 and new.get("receipts")[0]["total"] == "3.60" and new.get("shop")["name"] == "Green Corner"
        assert new.get("photos")["steps"] == {"apple": {"bag": 1}}
        assert new.sign_in("sara")
        assert client.get("/api/v1", headers={"Authorization": "Bearer " + key}).status_code == 200
        scale.client = client
        assert scale.weigh("banana", 500)["accepted"] and len(new.get("sales")) == 3              # the scale works without pairing it again
        before = [c["name"] for c in new.get("backups")["copies"]]
        assert len(before) == 1 and before[0].startswith("before-restore-")
        assert client.get("/api/backups/" + before[0], headers=new.headers).content[:2] == b"PK"
        assert client.get("/api/backups/..%2Fmassvision.sqlite3", headers=new.headers).status_code == 404


def test_wrong_files_change_nothing(shop, scale):
    scale.weigh("tomato", 300)
    post(shop, "restore?apply_now=true", b"nonsense", 422)
    good = shop.client.get("/api/backup", headers=shop.headers).content
    content = json.loads(zipfile.ZipFile(io.BytesIO(good)).read("massvision-backup.json"))

    def packed(**more):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("massvision-backup.json", json.dumps({**content, **more}))
        return out.getvalue()
    assert "newer version" in post(shop, "restore?apply_now=true", packed(format=99), 422)["detail"]
    broken = {**content["tables"], "sales": [{"id": None}]}
    assert "Nothing was changed" in post(shop, "restore?apply_now=true", packed(tables=broken), 422)["detail"]
    assert len(shop.get("sales")) == 1 and shop.get("staff")[0]["username"] == "owner"


def test_the_password_of_today_stays(shop):
    old = shop.client.get("/api/backup", headers=shop.headers).content
    content = json.loads(zipfile.ZipFile(io.BytesIO(old)).read("massvision-backup.json"))
    content["tables"]["users"][0]["password_hash"] = "0" * 64
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("massvision-backup.json", json.dumps(content))
    post(shop, "restore?apply_now=true", out.getvalue())
    assert shop.sign_in("owner") and shop.get("me")["role"] == "owner"


def test_a_database_of_an_older_version_is_upgraded(tmp_path, monkeypatch):
    con = sqlite3.connect(tmp_path / "massvision.sqlite3")
    con.executescript("""CREATE TABLE products(id TEXT PRIMARY KEY, name TEXT NOT NULL, price_kg TEXT NOT NULL, was_kg TEXT, active INTEGER NOT NULL DEFAULT 1,
        version INTEGER NOT NULL DEFAULT 1, stock_g BIGINT, low_g BIGINT NOT NULL DEFAULT 2000); INSERT INTO products(id,name,price_kg) VALUES('banana','Banana','3.00');
        CREATE TABLE photos(id TEXT PRIMARY KEY, created DOUBLE PRECISION NOT NULL, kind TEXT NOT NULL, label TEXT, weight_g INTEGER, jpeg BLOB NOT NULL);""")
    con.close()
    with TestClient(start_server(monkeypatch, tmp_path).app) as client:
        shop = Shop(client)
        banana = next(p for p in shop.get("products") if p["id"] == "banana")
        assert banana["price_kg"] == "3.00" and banana["code"] is None and shop.get("photos")["steps"] == {}
