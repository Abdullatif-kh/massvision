import importlib
import os
import sys
from fastapi.testclient import TestClient
import pytest

@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("MASSVISION_DATA_DIR",str(tmp_path))
    monkeypatch.setenv("MASSVISION_MODEL_SHA256", "a"*64)
    for name in ["app.main"]:
        sys.modules.pop(name,None)
    from app.main import app
    with TestClient(app) as c:
        yield c

def test_login_checkout_and_idempotency(api):
    assert api.get("/api/setup/state").json()["needs_setup"]
    assert api.post("/api/setup/initialize",json={"username":"owner","password":"aVeryStrongPassword123"}).status_code==201
    assert api.post("/api/setup/initialize",json={"username":"owner","password":"aVeryStrongPassword123"}).status_code==409
    owner=api.post("/api/auth/login",json={"username":"owner","password":"aVeryStrongPassword123"}).json()["token"]
    h={"Authorization":"Bearer "+owner}
    a=api.post("/api/admin/devices",json={"id":"scale-01","type":"scale"},headers=h).json()["token"]
    b=api.post("/api/admin/devices",json={"id":"camera-01","type":"camera"},headers=h).json()["token"]
    products=api.get("/api/products").json()
    apple=next(x for x in products if x["id"]=="apple")
    assert api.put("/api/products/apple",json={"price_kg":"12.00","version":apple["version"]},headers=h).status_code==200
    assert api.put("/api/products/apple",json={"price_kg":"12.00","version":apple["version"]},headers=h).status_code==409
    assert api.post("/api/checkout",json={"session":"bad","idempotency_key":"checkout-attempt-0"},headers=h).status_code==409
    scale=api.post("/api/device/scale",json={"grams":500,"stable":True},headers={"Authorization":"Bearer "+a}).json()
    session=scale["session"]
    assert api.get("/api/device/camera/job",headers={"Authorization":"Bearer "+b}).json()["capture"]
    payload={"session":session,"label":"apple","confidence":.93,"margin":.70,"model_sha256":"a"*64}
    for i in range(2):
        response=api.post("/api/device/camera/result",json=payload,headers={"Authorization":"Bearer "+b})
        assert response.status_code==200
    assert api.get("/api/station").json()["total"]=="6.00"
    sale={"session":session,"idempotency_key":"idempotent-sale-0001"}
    first=api.post("/api/checkout",json=sale,headers=h)
    assert first.status_code==200
    assert first.json()["total"]=="6.00"
    second=api.post("/api/checkout",json=sale,headers=h)
    assert second.status_code==200 and second.json()["replayed"]
    assert len(api.get("/api/sales",headers=h).json())==1
    assert api.get("/api/analytics",headers=h).json()["revenue"]==6.0
    assert "id,product_id" in api.get("/api/sales.csv",headers=h).text

def test_security_and_stale_sessions(api):
    assert api.post("/api/device/scale",json={"grams":500,"stable":True}).status_code==401
    assert api.get("/api/sales").status_code==401
    assert api.post("/api/setup/initialize",json={"username":"owner","password":"VeryStrongPassword123"}).status_code==201
    token=api.post("/api/auth/login",json={"username":"owner","password":"VeryStrongPassword123"}).json()["token"]
    h={"Authorization":"Bearer "+token}
    scale=api.post("/api/admin/devices",json={"id":"scale-01","type":"scale"},headers=h).json()["token"]
    camera=api.post("/api/admin/devices",json={"id":"cam-01","type":"camera"},headers=h).json()["token"]
    a=api.post("/api/device/scale",json={"grams":400,"stable":True},headers={"Authorization":"Bearer "+scale}).json()["session"]
    api.post("/api/device/scale",json={"grams":0,"stable":True},headers={"Authorization":"Bearer "+scale})
    response=api.post("/api/device/camera/result",json={"session":a,"label":"apple","confidence":.99,"margin":.9,"model_sha256":"b"*64},headers={"Authorization":"Bearer "+camera})
    assert response.status_code==403
    assert api.post("/api/auth/logout",headers=h).status_code==200
    assert api.get("/api/sales",headers=h).status_code==401
