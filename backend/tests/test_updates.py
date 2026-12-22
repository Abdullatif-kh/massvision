"""Firmware and models reach the boards without a cable, and only undamaged ones."""
import hashlib
import struct

import pytest
from conftest import DIGEST

NEW = {"fw": "massvision-scale 2.2.0", "link": True, "cam_fw": "2.2.0", "cam_model": DIGEST[:16]}


def model_file(labels=("banana", "mango", "other"), body=b"\x1c\0\0\0TFL3" + bytes(4000), **wrong):
    head = struct.pack("<4sIII32sI", b"MVM1", len(labels), len(body), 128, wrong.get("sha", hashlib.sha256(body).digest()), 985)
    return (head.ljust(64, b"\0") + ",".join(labels).encode()).ljust(1024, b"\0") + body


@pytest.fixture
def version(shop, monkeypatch):
    shop.client.app.version = "2.2.1"
    return "2.2.1"


def send(shop, data, code=201):
    answer = shop.client.post("/api/model", content=data, headers={**shop.headers, "Content-Type": "application/octet-stream"})
    assert answer.status_code == code, answer.text
    return answer.json()


def parts(shop): return shop.get("updates")["scales"][0]["parts"]


def test_one_button_updates_what_is_old(shop, scale, version):
    scale.report(0, **NEW)
    assert parts(shop) == {"scale": "old", "camera": "old", "model": "ok"}
    assert shop.call("POST", "scales/scale-01/update")["updating"] == ["scale", "camera"]
    shop.call("POST", "scales/scale-01/update", None, 409)
    order = scale.report(0, **NEW)["cmd"]
    what, size, sha, ticket = order["arg"].split(":")
    data = shop.client.get("/api/device/update/" + ticket).content                               # the ticket is enough, for the camera board too
    assert (order["op"], what, int(size), sha) == ("update", "scale", len(data), hashlib.sha256(data).hexdigest())
    assert b"massvision-scale" in data
    scale.client.post("/api/device/scale/cmd-result", json={"id": order["id"], "ok": True}, headers=scale.headers)
    assert scale.report(0, **{**NEW, "fw": "massvision-scale 2.2.1"})["cmd"]["arg"].startswith("camera:")
    assert shop.client.get("/api/device/update/" + "0" * 32).status_code == 404


def test_old_boards_need_the_cable_once(shop, scale, version):
    scale.report(0, fw="massvision-scale 2.1.0", link=True)
    assert parts(shop) == {"scale": "cable", "camera": "unknown", "model": "unknown"}
    shop.call("POST", "scales/scale-01/update", None, 409)
    scale.report(0, fw="massvision-scale 2.2.1", link=True)
    assert parts(shop)["camera"] == "cable"


def test_no_update_while_something_is_weighed(shop, scale, version):
    scale.report(500, **NEW)
    assert "Take the item off" in shop.call("POST", "scales/scale-01/update", None, 409)["detail"]


def test_your_own_model(shop, scale, version):
    scale.report(0, **{**NEW, "fw": "massvision-scale 2.2.1", "cam_fw": "2.2.1"})
    shop.call("POST", "scales/scale-01/update", None, 409)                                       # nothing to do
    data = model_file()
    info = send(shop, data)
    assert info["labels"] == ["banana", "mango", "other"] and info["accuracy"] == .985 and info["missing"] == ["mango"]
    shop.call("POST", "products", {"name": "Mango", "price_kg": "14"})
    assert parts(shop)["model"] == "old"
    scale.grams = 400
    assert scale.sees("mango", digest=info["sha"]).json()["accepted"]
    assert scale.sees("mango", digest="b" * 64).status_code == 403
    assert scale.weigh("banana", 300)["accepted"]                                                # the old model still sells until the new one is there
    scale.report(0, **{**NEW, "fw": "massvision-scale 2.2.1", "cam_fw": "2.2.1"})
    assert shop.call("POST", "scales/scale-01/update")["updating"] == ["model"]
    ticket = scale.report(0)["cmd"]["arg"].split(":")[3]
    assert shop.client.get("/api/device/update/" + ticket).content == data
    assert [p["id"] for p in scale.client.get("/api/device/products", headers=scale.headers).json()] == ["banana", "mango"]
    assert shop.call("DELETE", "model")["own"] is False


def test_damaged_and_foreign_models_are_refused(shop):
    good = model_file()
    for bad in (b"x" * 5000, good[:-1], good[:-1] + b"x", model_file(labels=("banana", "mango")), model_file(labels=("a b", "other")), model_file(labels=("other", "other")), model_file(body=bytes(4000))):
        send(shop, bad, 422)
    assert shop.get("model")["own"] is False


def test_the_guide_counts_photos_per_situation(shop, scale):
    shop.call("POST", "products", {"name": "Mango", "price_kg": "14"})
    photos = shop.get("photos")
    assert list(photos["labels"]) == ["banana", "apple", "orange", "tomato", "cucumber", "mango", "other"] and "mango" not in photos["known"]


def test_what_was_sold_when(shop, scale):
    scale.weigh("tomato", 300); scale.weigh("tomato", 700)
    out = shop.get("sales/summary?days=7&offset=180")
    (ago, hour, product, grams, value, n), = out["lines"]
    assert (ago, product, grams, value, n) == (0, "tomato", 1000, 6.0, 2) and out["first"]


def test_the_file_the_training_writes_is_the_file_the_server_reads(server):
    """model/model_file.py and app/updates.py describe the same format in two places."""
    import importlib.util
    from pathlib import Path
    from app import updates
    spec = importlib.util.spec_from_file_location("model_file", Path(__file__).parents[2] / "model" / "model_file.py")
    writer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(writer)
    body = b"\0\0\0\0TFL3" + bytes(5000)
    found = updates.unpack_model(writer.pack(body, ["banana", "dragon-fruit", "other"], 128, .973))
    assert found["labels"] == ["banana", "dragon-fruit", "other"] and found["accuracy"] == .973 and found["sha"] == hashlib.sha256(body).hexdigest()
