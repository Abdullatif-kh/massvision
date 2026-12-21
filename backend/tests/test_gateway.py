"""Edge -> fog -> cloud: two real servers, the gateway's messages handed to the cloud by the test."""
import json
import subprocess
import sys

from conftest import DIGEST, PASSWORD, Shop, start_server
from fastapi.testclient import TestClient

GATEWAY = r"""
import json, sys, os
sys.path[:0] = [os.getcwd(), os.path.join(os.getcwd(), "tests")]
from conftest import Shop
from fastapi.testclient import TestClient
import app.main as main
from app import gateway
gateway.uplink = lambda stop: None                     # this test delivers the messages itself
with TestClient(main.app) as client:
    shop = Shop(client); scale = shop.scale()
    shop.call("POST", "products", {"name": "Dates", "price_kg": "9"}, 409)       # prices belong to the cloud
    for line in sys.stdin:
        order = json.loads(line)
        if order["do"] == "weigh": scale.weigh(order["label"], order["grams"]); out = {}
        if order["do"] == "cancel": shop.call("DELETE", "scales/scale-01/item"); out = {}
        if order["do"] == "collect": payload, waiting = gateway.collect(); out = payload
        if order["do"] == "delivered": gateway.delivered(waiting, order["products"]); out = {"waiting": len(gateway.collect()[1]), "products": shop.get("products")}
        print(json.dumps(out), flush=True)
"""


def test_sales_reach_the_cloud_once_and_prices_come_back(tmp_path, monkeypatch):
    main = start_server(monkeypatch, tmp_path / "cloud")
    import os
    env = {**os.environ, "MASSVISION_DATA_DIR": str(tmp_path / "shop"), "MASSVISION_UPSTREAM_URL": "http://cloud.invalid", "MASSVISION_MODEL_SHA256": DIGEST}
    env.pop("DATABASE_URL", None)
    child = subprocess.Popen([sys.executable, "-c", GATEWAY], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)

    def fog(**order):
        child.stdin.write(json.dumps(order) + "\n"); child.stdin.flush()
        return json.loads(child.stdout.readline())
    try:
        with TestClient(main.app) as client:
            cloud = Shop(client)
            token = cloud.scale("riyadh", "gateway").headers
            send = lambda message: cloud.call("POST", "gateway/sync", message, headers=token)

            fog(do="weigh", label="banana", grams=500)
            message = fog(do="collect")
            assert len(message["sales"]) == 1 and message["scales"][0]["online"]
            send(message); answer = send(message)                                           # the answer got lost, so it was sent again
            sale, = cloud.get("sales")
            assert sale["scale_id"] == "riyadh.scale-01" and sale["total"] == "3.50"

            banana = next(p for p in cloud.get("products") if p["id"] == "banana")
            cloud.call("PATCH", "products/banana", {"version": banana["version"], "price_kg": "8.00"})
            done = fog(do="delivered", products=send({"scales": [], "sales": [], "removed": []})["products"])
            assert done["waiting"] == 0 and next(p for p in done["products"] if p["id"] == "banana")["price_kg"] == "8.00"

            fog(do="weigh", label="apple", grams=300); fog(do="cancel")
            message = fog(do="collect")
            assert message["sales"] == [] and len(message["removed"]) == 1
            send(message)
            assert len(cloud.get("sales")) == 1
            listed = {s["id"]: s for s in cloud.get("scales")}
            assert listed["riyadh.scale-01"]["online"] and listed["riyadh.scale-01"]["gateway"] == "riyadh" and listed["riyadh"]["type"] == "gateway"
            assert answer["ok"] and PASSWORD not in json.dumps(listed)
    finally:
        child.stdin.close(); child.wait(timeout=20)
