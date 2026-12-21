import hashlib
from fastapi.testclient import TestClient


def test_usb_provisioning_endpoints(tmp_path, monkeypatch):
    import app.main as main
    from app import usb_setup
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "device-pairing.db")
    main.initialize()
    monkeypatch.setattr(usb_setup, "connected_ports", lambda: [
        {"port":"COM8","description":"USB serial","vid":"303a","pid":"1001","likely_esp32":True}
    ])
    monkeypatch.setattr(usb_setup, "available_lan_ip", lambda: "192.168.1.55")
    monkeypatch.setattr(usb_setup, "provision_usb",
        lambda port, kind, ssid, password, server_ip, device_id: {
            "device_id": device_id, "kind": kind,
            "token_hash": hashlib.sha256(b"test-device-token").hexdigest()
        })
    monkeypatch.setattr(usb_setup, "scale_calibration_command",
        lambda port, operation, known_grams=None: {"ok":True,"operation":operation})

    with TestClient(main.app) as client:
        assert client.get("/api/setup/usb/ports").status_code == 401
        assert client.post("/api/setup/initialize",json={
            "username":"owner","password":"StrongPassword-123"}).status_code == 201
        token=client.post("/api/auth/login",json={
            "username":"owner","password":"StrongPassword-123"}).json()["token"]
        headers={"Authorization":"Bearer "+token}
        ports=client.get("/api/setup/usb/ports",headers=headers)
        assert ports.status_code==200
        assert ports.json()["ports"][0]["port"]=="COM8"
        assert ports.json()["suggested_ip"]=="192.168.1.55"

        payload={"port":"COM8","type":"scale","id":"scale-01",
                 "ssid":"TestWiFi","password":"secretpassword123",
                 "server_ip":"192.168.1.55"}
        paired=client.post("/api/setup/usb/provision",json=payload,headers=headers)
        assert paired.status_code==200 and paired.json()["configured"]
        assert "secretpassword123" not in str(paired.json())
        devices=client.get("/api/admin/devices",headers=headers).json()
        assert len(devices)==1 and devices[0]["id"]=="scale-01"
        assert "token_hash" not in devices[0]
        tare=client.post("/api/setup/usb/calibrate",json={
            "port":"COM8","operation":"tare"},headers=headers)
        assert tare.status_code==200 and tare.json()["ok"]
        assert client.post("/api/setup/usb/calibrate",json={
            "port":"COM8","operation":"calibrate","known_grams":0},headers=headers).status_code==422
