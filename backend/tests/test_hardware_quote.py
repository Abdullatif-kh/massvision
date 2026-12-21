"""Price data consumed by the physical TFT: API-only, not a firmware test."""
import app.main as main
from fastapi.testclient import TestClient


def test_hardware_display_receives_current_price_and_immutable_receipts(tmp_path, monkeypatch):
    monkeypatch.setattr(main,"DB_PATH",tmp_path/"hardware-display.db")
    monkeypatch.setenv("MASSVISION_MODEL_SHA256","f"*64)
    main.initialize()
    with main.LOCK:
        main.STATION.update(session=None,weight_g=0,stable=False,product_id=None,
                            confidence=None,source=None,updated=0,recognitions=[],last_checkout=None)
    with TestClient(main.app) as client:
        assert client.post("/api/setup/initialize",json={
            "username":"seller","password":"very-long-seller-password"}).status_code==201
        token=client.post("/api/auth/login",json={
            "username":"seller","password":"very-long-seller-password"}).json()["token"]
        seller={"Authorization":"Bearer "+token}
        def issue(kind, device_id):
            return client.post("/api/admin/devices",json={
                "id":device_id,"type":kind},headers=seller).json()["token"]
        scale={"Authorization":"Bearer "+issue("scale","scale-screen-01")}
        camera={"Authorization":"Bearer "+issue("camera","camera-screen-01")}
        sid=client.post("/api/device/scale",json={"grams":500,"stable":True},headers=scale).json()["session"]
        result={"session":sid,"label":"apple","confidence":.98,"margin":.8,"model_sha256":"f"*64}
        assert client.post("/api/device/camera/result",json=result,headers=camera).status_code==200
        assert client.post("/api/device/camera/result",json=result,headers=camera).json()["accepted"]
        first=client.get("/api/device/display",headers=scale).json()
        assert first["price_kg"]=="9.00" and first["total"]=="4.50"
        apple=next(x for x in client.get("/api/products").json() if x["id"]=="apple")
        assert client.put("/api/products/apple",json={
            "price_kg":"12.00","version":apple["version"]},headers=seller).status_code==200
        updated=client.get("/api/device/display",headers=scale).json()
        assert updated["price_kg"]=="12.00"
        assert updated["total"]=="6.00"
        assert updated["name"]=="Apple" and updated["weight_g"]==500
        receipt=client.post("/api/checkout",json={
            "session":sid,"idempotency_key":"display-transaction-0001"},headers=seller)
        # the sale was recorded automatically when the camera identified the item (at 9.00/kg): later price changes never rewrite it
        assert receipt.status_code==200 and receipt.json()["total"]=="4.50"
        apple=next(x for x in client.get("/api/products").json() if x["id"]=="apple")
        client.put("/api/products/apple",json={
            "price_kg":"15.00","version":apple["version"]},headers=seller)
        history=client.get("/api/sales",headers=seller).json()
        assert len(history)==1 and history[0]["price_kg"]=="9.00" and history[0]["total"]=="4.50"
