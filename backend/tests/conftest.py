"""A server with an empty shop for every test, and a pretend scale that speaks the same protocol as the firmware.

SQLite by default. Set TEST_DATABASE_URL to run the very same tests against Postgres (every table there is emptied)."""
import importlib
import os
import sys

import pytest
from fastapi.testclient import TestClient

DIGEST = "a" * 64
JPEG = b"\xff\xd8" + b"\x00" * 1200 + b"\xff\xd9"
PASSWORD = "a-long-test-password"


def start_server(monkeypatch, folder, **env):
    monkeypatch.setenv("MASSVISION_DATA_DIR", str(folder))
    monkeypatch.setenv("MASSVISION_MODEL_SHA256", DIGEST)
    for key in ("DATABASE_URL", "MASSVISION_SETUP_CODE", "MASSVISION_UPSTREAM_URL"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    for name in [n for n in sys.modules if n == "app" or n.startswith("app.")]:
        del sys.modules[name]
    main = importlib.import_module("app.main")
    importlib.import_module("app.auth").HASH_ROUNDS = 1000          # the real number is slow on purpose
    monkeypatch.setattr(importlib.import_module("app.integration"), "deliver", lambda stop: None)       # the tests send by themselves, not a second sender
    return main


class Scale:
    def __init__(self, client, token):
        self.client, self.headers = client, {"Authorization": "Bearer " + token}

    def report(self, grams=0, stable=True, **more):
        answer = self.client.post("/api/device/scale", json={"grams": grams, "stable": stable, **more}, headers=self.headers)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def sees(self, label, confidence=.97, margin=.9, session=None, digest=DIGEST, **more):
        session = session or self.report(self.grams)["session"]
        return self.client.post("/api/device/scale/recognition", headers=self.headers, json={
            "session": session, "label": label, "confidence": confidence, "margin": margin, "model_sha256": digest, **more})

    def weigh(self, label, grams, **more):
        """Lifts whatever was there, puts an item down and recognises it."""
        self.report(0)
        self.grams = grams
        return self.sees(label, **more).json()


class Shop:
    """The signed-in owner."""
    def __init__(self, client):
        self.client = client
        client.post("/api/setup", json={"username": "owner", "password": PASSWORD})
        self.headers = self.sign_in("owner")

    def sign_in(self, name):
        return {"Authorization": "Bearer " + self.client.post("/api/login", json={"username": name, "password": PASSWORD}).json()["token"]}

    def call(self, method, path, body=None, code=None, headers=None):
        answer = self.client.request(method, "/api/" + path, json=body, headers=headers or self.headers)
        if code:
            assert answer.status_code == code, f"{answer.status_code}: {answer.text}"
            return answer.json()
        assert answer.status_code < 300, f"{answer.status_code}: {answer.text}"
        return answer.json()

    def get(self, path): return self.call("GET", path)

    def scale(self, scale_id="scale-01", kind="scale"):
        return Scale(self.client, self.call("POST", "scales", {"id": scale_id, "name": scale_id.title(), "type": kind})["token"])


@pytest.fixture
def server(tmp_path, monkeypatch):
    url = os.getenv("TEST_DATABASE_URL")
    main = start_server(monkeypatch, tmp_path, **({"DATABASE_URL": url} if url else {}))
    if url:
        from app import db
        with db.db() as c:
            for table in ("users", "sessions", "settings", "devices", "products", "sales", "receipts", "shots", "photos", "telemetry", "outbox", "connections", "events", "files"):
                c.execute(f"DROP TABLE IF EXISTS {table}")
    with TestClient(main.app) as client:
        yield client


@pytest.fixture
def shop(server): return Shop(server)


@pytest.fixture
def scale(shop): return shop.scale()
