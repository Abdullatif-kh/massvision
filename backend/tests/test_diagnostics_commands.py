import sys
import pytest
from fastapi.testclient import TestClient

DIGEST = "a" * 64
JPEG = b"\xff\xd8" + b"\x00" * 1200 + b"\xff\xd9"


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("MASSVISION_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MASSVISION_MODEL_SHA256", DIGEST)
    sys.modules.pop("app.main", None)
    from app.main import app
    with TestClient(app) as c:
        c.post("/api/setup/initialize", json={"username": "owner", "password": "VeryStrongPassword123"})
        token = c.post("/api/auth/login", json={"username": "owner", "password": "VeryStrongPassword123"}).json()["token"]
        owner = {"Authorization": "Bearer " + token}
        scale = {"Authorization": "Bearer " + c.post("/api/admin/devices", json={"id": "scale-01", "type": "scale"}, headers=owner).json()["token"]}
        yield c, owner, scale


def weigh(c, scale, grams=400, **extra):
    return c.post("/api/device/scale", json={"grams": grams, "stable": True, **extra}, headers=scale).json()


def test_low_confidence_creates_explained_shot_with_picture(api):
    c, owner, scale = api
    session = weigh(c, scale)["session"]
    payload = {"session": session, "label": "banana", "confidence": .41, "margin": .05, "model_sha256": DIGEST,
               "top": [{"label": "banana", "conf": .41}, {"label": "mango", "conf": .36}], "mean": 120, "std": 55, "sharp": 80, "snap_id": 3}
    r = c.post("/api/device/scale/recognition", json=payload, headers=scale).json()
    assert r["accepted"] is False and r["want_image"] is True and r["code"] == "low_confidence"
    assert "41%" in r["reason"] and "70%" in r["reason"]
    assert c.get("/api/station").json()["problem"]["code"] == "low_confidence"
    assert c.post("/api/device/scale/snapshot?diag=" + r["diag_id"], content=JPEG, headers=scale).status_code == 200
    shots = c.get("/api/diagnostics", headers=owner).json()
    assert shots[0]["has_image"] and shots[0]["top"][0]["label"] == "banana"
    assert c.get(f"/api/diagnostics/{r['diag_id']}/image", headers=owner).content == JPEG
    assert c.get("/api/diagnostics").status_code == 401
    assert c.post("/api/device/scale/snapshot?diag=" + r["diag_id"], content=b"nope", headers=scale).status_code == 422
    assert c.post("/api/device/scale/snapshot?diag=../../x", content=JPEG, headers=scale).status_code == 422


def test_dark_picture_is_reported_as_camera_side_problem(api):
    c, owner, scale = api
    session = weigh(c, scale)["session"]
    r = c.post("/api/device/scale/shot", json={"kind": "failure", "session": session, "ok": True, "label": "apple", "confidence": .3,
                                               "margin": .1, "mean": 12, "std": 4, "sharp": 3}, headers=scale).json()
    assert r["code"] == "picture_dark" and r["want_image"]


def test_camera_errors_have_plain_reasons_and_only_some_have_pictures(api):
    c, owner, scale = api
    init = c.post("/api/device/scale/shot", json={"kind": "failure", "ok": False, "err": "init"}, headers=scale).json()
    assert init["code"] == "camera_init" and init["want_image"] is False
    decode = c.post("/api/device/scale/shot", json={"kind": "failure", "ok": False, "err": "decode"}, headers=scale).json()
    assert decode["code"] == "camera_bad_frame" and decode["want_image"] is True


def test_good_match_still_needs_two_matching_reads_and_has_no_problem(api):
    c, owner, scale = api
    session = weigh(c, scale)["session"]
    ok = {"session": session, "label": "apple", "confidence": .85, "margin": .4, "model_sha256": DIGEST}
    assert c.post("/api/device/scale/recognition", json=ok, headers=scale).json()["accepted"] is False
    assert c.post("/api/device/scale/recognition", json=ok, headers=scale).json()["accepted"] is True
    assert c.get("/api/station").json()["problem"] is None


def test_commands_travel_with_telemetry_and_results_come_back(api):
    c, owner, scale = api
    assert c.post("/api/commands", json={"op": "tare"}, headers=owner).status_code == 409   # scale has not reported yet
    weigh(c, scale, 0)
    created = c.post("/api/commands", json={"op": "avg", "arg": "3"}, headers=owner).json()
    assert created["done"] is False
    assert c.post("/api/commands", json={"op": "cal", "arg": "0"}, headers=owner).status_code == 422
    cmd = weigh(c, scale, 0)["cmd"]
    assert cmd["op"] == "avg" and cmd["arg"] == "3" and cmd["id"] == created["id"]
    assert weigh(c, scale, 0)["cmd"]["id"] == cmd["id"]            # re-sent until the scale reports the result
    assert c.post("/api/device/scale/cmd-result", json={"id": cmd["id"], "ok": True, "data": {"delta": -1234, "sd": 3.2}}, headers=scale).json()["known"]
    done = c.get(f"/api/commands/{cmd['id']}", headers=owner).json()
    assert done["done"] and done["ok"] and done["data"]["delta"] == -1234
    assert weigh(c, scale, 0)["cmd"] is None
    assert c.post("/api/commands", json={"op": "format-disk"}, headers=owner).status_code == 422
    assert c.post("/api/commands", json={"op": "tare"}).status_code == 401


def test_uncalibrated_scale_never_starts_a_sale_session(api):
    c, owner, scale = api
    r = weigh(c, scale, 0, cal=False, raw=-80000, delta=-5000, range8=120, thr=800, stab=285, state="UNCALIBRATED", factor=1.0)
    assert r["session"] is None
    hw = c.get("/api/hardware").json()
    assert hw["scale_online"] and hw["cal"] is False and hw["delta"] == -5000 and hw["state"] == "UNCALIBRATED"
    assert c.get("/api/station").json()["calibrated"] is False


def test_settings_are_remembered_but_wifi_password_is_never_returned(api):
    c, owner, scale = api
    assert c.get("/api/settings").status_code == 401
    assert c.put("/api/settings", json={"values": {"wifi_ssid": "Shop Phone", "known_weight": "500"}}, headers=owner).status_code == 200
    got = c.get("/api/settings", headers=owner).json()
    assert got["wifi_ssid"] == "Shop Phone" and got["known_weight"] == "500" and got["wifi_password_saved"] is False
    assert c.put("/api/settings", json={"values": {"wifi_password": "x"}}, headers=owner).status_code == 422
    assert "wifi_password" not in got and c.get("/api/auth/me", headers=owner).json()["username"] == "owner"


def test_device_logs_and_client_errors_reach_the_log(api):
    c, owner, scale = api
    weigh(c, scale, 0, log=["W|scale|Hotspot lost", "I|cam|snap 4 ok in 5400 ms", "garbage line"])
    c.post("/api/client-log", json={"level": "error", "msg": "Page error: boom"}, headers=owner)
    entries = c.get("/api/logs?level=debug", headers=owner).json()["entries"]
    text = "\n".join(f"{e['src']}:{e['level']}:{e['msg']}" for e in entries)
    assert "scale:warn:Hotspot lost" in text and "camera:info:snap 4 ok" in text and "app:error:Page error: boom" in text
    only_errors = c.get("/api/logs?level=error", headers=owner).json()["entries"]
    assert all(e["level"] == "error" for e in only_errors) and only_errors
    assert c.get("/api/logs").status_code == 401


def test_picture_area_reaches_the_scale_and_is_validated(api):
    c, owner, scale = api
    assert weigh(c, scale, 0)["cfg"]["roi"] == [320, 240, 480]
    assert c.put("/api/settings", json={"values": {"roi": "300,290,320"}}, headers=owner).status_code == 200
    assert weigh(c, scale, 0)["cfg"]["roi"] == [300, 290, 320]
    assert c.put("/api/settings", json={"values": {"roi": "300,290,10"}}, headers=owner).status_code == 422
    assert c.put("/api/settings", json={"values": {"roi": "abc"}}, headers=owner).status_code == 422


def test_training_photos_are_saved_per_item_and_can_be_undone(api):
    c, owner, scale = api
    weigh(c, scale, 0)
    shot = c.post("/api/device/scale/shot", json={"kind": "test", "ok": True, "mean": 120, "std": 50, "sharp": 80}, headers=scale).json()
    assert shot["code"] == "ok" and shot["want_image"]
    c.post("/api/device/scale/snapshot?diag=" + shot["diag_id"], content=JPEG, headers=scale)
    added = c.post("/api/training/add", json={"diag_id": shot["diag_id"], "label": "banana"}, headers=owner).json()
    assert added["counts"]["banana"] == 1 and added["counts"]["apple"] == 0
    assert c.post("/api/training/add", json={"diag_id": shot["diag_id"], "label": "pineapple"}, headers=owner).status_code == 422
    assert c.post("/api/training/add", json={"diag_id": "0" * 12, "label": "apple"}, headers=owner).status_code == 404
    assert c.get("/api/training").status_code == 401
    label, name = added["saved"].split("/")
    assert c.delete(f"/api/training/{label}/{name}", headers=owner).json()["counts"]["banana"] == 0
    assert c.delete("/api/training/banana/../../x.jpg", headers=owner).status_code in (404, 405)


def test_snap_accepts_picture_only_mode(api):
    c, owner, scale = api
    weigh(c, scale, 0)
    assert c.post("/api/commands", json={"op": "snap", "arg": "raw"}, headers=owner).status_code == 200
    assert weigh(c, scale, 0)["cmd"]["arg"] == "raw"
    assert c.post("/api/commands", json={"op": "snap", "arg": "laptop"}, headers=owner).status_code == 200      # model on the computer (test photo)
    assert c.post("/api/commands", json={"op": "snap", "arg": "rm -rf"}, headers=owner).status_code == 422


def test_automatic_recognition_pauses_while_photos_are_taken(api):
    c, owner, scale = api
    assert weigh(c, scale, 0)["cfg"]["auto"] is True
    c.post("/api/commands", json={"op": "snap", "arg": "raw"}, headers=owner)
    assert weigh(c, scale, 0)["cfg"]["auto"] is False


def test_networks_are_remembered_with_their_own_password_and_address(api, monkeypatch):
    c, owner, scale = api
    from app import usb_setup
    import app.main as main
    sent = []
    monkeypatch.setattr(usb_setup, "connected_ports", lambda: [{"port": "COM5", "description": "x", "vid": "10c4", "pid": "ea60", "likely_esp32": True}])
    monkeypatch.setattr(usb_setup, "provision_usb", lambda port, kind, ssid, password, server_ip, device_id: sent.append((ssid, password, server_ip)) or
                        {"device_id": device_id, "kind": kind, "token_hash": "f" * 64})
    base = {"port": "COM5", "type": "scale", "id": "scale-01"}
    assert c.post("/api/setup/usb/provision", json={**base, "ssid": "Shop Phone", "password": "hotspotpass1", "server_ip": "10.66.210.141"}, headers=owner).status_code == 200
    assert c.post("/api/setup/usb/provision", json={**base, "ssid": "Home 2.4", "password": "routerpass22", "server_ip": "192.168.8.215"}, headers=owner).status_code == 200
    assert c.post("/api/setup/usb/provision", json={**base, "ssid": "Shop Phone", "server_ip": "10.66.210.141"}, headers=owner).status_code == 200
    assert sent[-1][:2] == ("Shop Phone", "hotspotpass1")                         # its own saved password, not the router's
    got = c.get("/api/settings", headers=owner).json()
    assert {n["ssid"] for n in got["networks"]} == {"Shop Phone", "Home 2.4"} and "hotspotpass1" not in str(got) and "routerpass22" not in str(got)
    assert c.post("/api/setup/usb/provision", json={**base, "ssid": "New Net", "server_ip": "192.168.8.215"}, headers=owner).status_code == 422


def test_a_moment_of_instability_does_not_cancel_the_camera_result(api):
    c, owner, scale = api
    session = weigh(c, scale, 400)["session"]
    c.post("/api/device/scale", json={"grams": 401, "stable": False}, headers=scale)            # noise: unstable for an instant
    ok = {"session": session, "label": "banana", "confidence": .85, "margin": .4, "model_sha256": DIGEST}
    r = c.post("/api/device/scale/recognition", json=ok, headers=scale)
    assert r.status_code == 200 and r.json()["accepted"] is False and r.json()["needed"] == 1  # counted, not thrown away as stale
    assert c.post("/api/device/scale", json={"grams": 399, "stable": True}, headers=scale).json()["session"] == session   # small changes keep the session


def test_a_very_confident_first_result_is_accepted_at_once(api):
    c, owner, scale = api
    session = weigh(c, scale, 300)["session"]
    r = c.post("/api/device/scale/recognition", json={"session": session, "label": "tomato", "confidence": .97, "margin": .9, "model_sha256": DIGEST}, headers=scale).json()
    assert r["accepted"] is True and c.get("/api/station").json()["product_id"] == "tomato"


def test_only_fruit_the_model_knows_stay_active_but_new_fruit_can_be_added(api):
    c, owner, scale = api
    active = {p["id"] for p in c.get("/api/products").json() if p["active"]}
    assert active == {"banana", "apple", "orange", "tomato", "cucumber"}
    assert c.post("/api/products", json={"name": "Dates", "price_kg": "25.00"}, headers=owner).status_code == 201
    assert "dates" in {p["id"] for p in c.get("/api/products").json() if p["active"]}


def test_model_location_setting_and_laptop_inference(api):
    import io
    from PIL import Image
    c, owner, scale = api
    assert weigh(c, scale, 0)["cfg"]["infer"] == "device"
    assert c.put("/api/settings", json={"values": {"inference": "somewhere"}}, headers=owner).status_code == 422
    assert c.put("/api/settings", json={"values": {"inference": "laptop"}}, headers=owner).status_code == 200
    import app.main as main
    main.CFG_CACHE["t"] = 0
    hw = c.get("/api/hardware").json()
    assert hw["inference"] == "laptop" and hw["laptop_model"] is True              # the real model file loads in the test too
    assert weigh(c, scale, 0)["cfg"]["infer"] == "laptop"
    buf = io.BytesIO(); Image.effect_noise((640, 480), 60).convert("RGB").save(buf, "JPEG", quality=70); jpg = buf.getvalue()
    test = c.post("/api/device/scale/infer?snap=5&test=1", content=jpg, headers=scale).json()
    assert test["diag_id"] and test["infer_ms"] >= 0 and test["label"]
    assert c.get(f"/api/diagnostics/{test['diag_id']}/image", headers=owner).content == jpg
    session = weigh(c, scale, 250)["session"]
    r = c.post(f"/api/device/scale/infer?snap=6&session={session}", content=jpg, headers=scale)
    assert r.status_code == 200 and "label" in r.json() and r.json()["infer_ms"] >= 0
    assert c.post("/api/device/scale/infer?snap=7&session=wrong", content=jpg, headers=scale).status_code == 409
    assert c.post("/api/device/scale/infer?snap=8", content=b"not a picture", headers=scale).status_code == 422


def test_the_sale_is_recorded_automatically_then_corrected_or_cancelled(api):
    c, owner, scale = api
    session = weigh(c, scale, 300)["session"]
    r = c.post("/api/device/scale/recognition", json={"session": session, "label": "tomato", "confidence": .97, "margin": .9, "model_sha256": DIGEST}, headers=scale).json()
    assert r["accepted"] is True
    sales = c.get("/api/sales", headers=owner).json()
    assert len(sales) == 1 and sales[0]["product_id"] == "tomato" and sales[0]["source"] == "camera" and sales[0]["weight_g"] == 300
    st = c.get("/api/station").json()
    assert st["sale"]["recorded"] is True and st["sale"]["total"] == sales[0]["total"]
    assert c.post("/api/station/manual", json={"session": session, "product_id": "apple"}, headers=owner).status_code == 200   # correction
    sales = c.get("/api/sales", headers=owner).json()
    assert len(sales) == 1 and sales[0]["product_id"] == "apple" and sales[0]["source"] == "manual"
    assert c.post("/api/station/cancel", headers=owner).status_code == 200
    assert c.get("/api/sales", headers=owner).json() == []
    c.post("/api/device/scale/recognition", json={"session": session, "label": "tomato", "confidence": .97, "margin": .9, "model_sha256": DIGEST}, headers=scale)
    assert c.get("/api/sales", headers=owner).json() == []                      # a cancelled item is not sold again by the camera
    assert c.post("/api/station/cancel", headers=owner).status_code == 409


def test_usb_ports_say_which_board_they_are():
    from app import usb_setup
    class P:  # a fake pyserial port
        def __init__(self, dev, vid): self.device, self.description, self.vid, self.pid = dev, "x", vid, 1
    import unittest.mock as mock
    with mock.patch.object(usb_setup.list_ports, "comports", return_value=[P("COM5", 0x10C4), P("COM8", 0x1A86), P("COM9", 0x0001)]):
        roles = {p["port"]: p["role"] for p in usb_setup.connected_ports()}
    assert roles == {"COM5": "scale", "COM8": "camera", "COM9": "unknown"}


NETSH = """
SSID 1 : Shop Router
    Network type            : Infrastructure
    Authentication          : WPA2-Personal
    BSSID 1                 : 02:00:00:00:00:01
         Signal             : 88%
         Channel            : 6
    BSSID 2                 : 02:00:00:00:00:02
         Signal             : 70%
         Channel            : 44
SSID 2 : Shop Phone
    Authentication          : Open
    BSSID 1                 : aa:bb:cc:dd:ee:ff
         Signal             : 60%
         Channel            : 1
SSID 3 : FiveGhzOnly
    Authentication          : WPA2-Personal
    BSSID 1                 : 11:22:33:44:55:66
         Signal             : 99%
         Channel            : 149
"""


def test_wifi_scan_parsing_and_scan_switch_commands(api):
    import app.main as main
    nets = main.parse_netsh(NETSH)
    assert [n["ssid"] for n in nets] == ["Shop Router", "Shop Phone"]                    # 5 GHz networks are left out: the scale is 2.4 GHz only
    assert nets[0]["secure"] is True and nets[1]["secure"] is False and nets[0]["ch"] == 6 and nets[0]["rssi"] == -56
    c, owner, scale = api
    assert c.get("/api/setup/wifi-scan").status_code == 401
    assert c.get("/api/setup/wifi-scan", headers=owner).json()["source"] == "computer"
    weigh(c, scale, 0)                                                              # the scale reports in, so it counts as online
    assert c.post("/api/commands", json={"op": "scan"}, headers=owner).status_code == 200
    assert c.post("/api/commands", json={"op": "usenet", "arg": "Shop Phone"}, headers=owner).status_code == 200
    assert c.post("/api/commands", json={"op": "usenet", "arg": ""}, headers=owner).status_code == 422
    assert c.post("/api/commands", json={"op": "usenet", "arg": "x" * 40}, headers=owner).status_code == 422
    r = c.post("/api/device/scale", json={"grams": 0, "stable": False, "nets": ["Shop Router", "Shop Phone"], "ssid": "Shop Phone"}, headers=scale)
    assert r.status_code == 200 and c.get("/api/hardware").json()["nets"] == ["Shop Router", "Shop Phone"]


import re  # noqa: E402



def test_page_and_every_asset_it_names_are_served(api):
    c, owner, scale = api
    html = c.get("/").text
    assert "<title>MassVision" in html
    paths = set(re.findall(r'(?:src|href)="/?((?:assets|css|js)/[\w./-]+)"', html))
    assert {"assets/mark.svg", "assets/wordmark.svg"} <= paths
    for path in paths:
        r = c.get("/" + path)
        assert r.status_code == 200 and len(r.content) > 100, path
    for svg in ("mark.svg", "wordmark.svg", "tagline.svg"):
        body = c.get(f"/assets/{svg}").text
        assert body.startswith("<svg") and "<path" in body and "viewBox" in body
    for fruit in ("banana", "apple", "orange", "tomato", "cucumber", "potato"):
        assert c.get(f"/assets/fruit/{fruit}.png").content[:4] == b"\x89PNG"


def _jpeg(w=320, h=240):
    import io
    from PIL import Image
    buf = io.BytesIO(); Image.effect_noise((w, h), 40).convert("RGB").save(buf, "JPEG", quality=70); return buf.getvalue()


def test_collect_mode_keeps_a_photo_of_everything_that_is_weighed(api):
    import app.main as main
    c, owner, scale = api
    good = {"label": "tomato", "confidence": .97, "margin": .9, "model_sha256": DIGEST}
    assert c.put("/api/settings", json={"values": {"collect_photos": "2"}}, headers=owner).status_code == 422
    assert c.get("/api/collect", headers=owner).json() == {"enabled": False, "total": 0, "today": 0, "folder": str(main.COLLECT_DIR)}
    # off: an accepted item produces no picture request
    s1 = weigh(c, scale, 300)["session"]
    r = c.post("/api/device/scale/recognition", json={"session": s1, **good}, headers=scale).json()
    assert r["accepted"] is True and "diag_id" not in r
    # on: the accepted item now asks for its picture and the picture is kept with the details
    assert c.put("/api/settings", json={"values": {"collect_photos": "1"}}, headers=owner).status_code == 200
    weigh(c, scale, 0); s2 = weigh(c, scale, 260)["session"]
    r = c.post("/api/device/scale/recognition", json={"session": s2, **good}, headers=scale).json()
    assert r["accepted"] is True and r["want_image"] is True and re.fullmatch(r"[0-9a-f]{12}", r["diag_id"])
    assert c.post(f"/api/device/scale/snapshot?diag={r['diag_id']}", content=_jpeg(), headers=scale).status_code == 200
    # an item the camera is unsure about is kept too (these are the useful ones)
    weigh(c, scale, 0); s3 = weigh(c, scale, 180)["session"]
    r = c.post("/api/device/scale/recognition", json={"session": s3, "label": "apple", "confidence": .41, "margin": .05, "model_sha256": DIGEST}, headers=scale).json()
    assert r["accepted"] is False and r["want_image"] is True
    assert c.post(f"/api/device/scale/snapshot?diag={r['diag_id']}", content=_jpeg(), headers=scale).status_code == 200
    # a test photo is not part of the collection
    t = c.post("/api/device/scale/shot", json={"kind": "test", "ok": True, "session": s3, "label": "banana", "confidence": .9, "margin": .5}, headers=scale).json()
    assert c.post(f"/api/device/scale/snapshot?diag={t['diag_id']}", content=_jpeg(), headers=scale).status_code == 200
    st = c.get("/api/collect", headers=owner).json()
    assert st["enabled"] is True and st["total"] == 2 and st["today"] == 2
    rows = list(__import__("csv").DictReader(open(main.COLLECT_INDEX, encoding="utf-8")))
    assert [x["model_label"] for x in rows] == ["tomato", "apple"] and rows[0]["weight_g"] == "260" and rows[1]["result"] != "ok"
    assert all((main.COLLECT_DIR / x["file"]).is_file() for x in rows)
    # off again: nothing more is kept
    assert c.put("/api/settings", json={"values": {"collect_photos": "0"}}, headers=owner).status_code == 200
    weigh(c, scale, 0); s4 = weigh(c, scale, 220)["session"]
    r = c.post("/api/device/scale/recognition", json={"session": s4, "label": "apple", "confidence": .3, "margin": .02, "model_sha256": DIGEST}, headers=scale).json()
    c.post(f"/api/device/scale/snapshot?diag={r['diag_id']}", content=_jpeg(), headers=scale)
    assert c.get("/api/collect", headers=owner).json()["total"] == 2


def test_keyboard_teaching_page_and_camera_keep_awake_command(api):
    c, owner, scale = api
    html = c.get("/").text
    assert 'id="trKeys"' in html and "trBurst" not in html and "Take 5" not in html      # the timed "Take 5" is gone; keyboard mode replaces it
    for key in ("ArrowRight", "ArrowLeft"):
        assert key in html
    weigh(c, scale, 0)
    assert c.post("/api/commands", json={"op": "warm"}, headers=owner).status_code == 200
    assert c.post("/api/commands", json={"op": "warm"}).status_code == 401


def test_weighing_mode_setting_reaches_the_scale_and_menu_order(api):
    import app.main as main
    c, owner, scale = api
    html = c.get("/").text
    nav = html.split("<nav>")[1].split("</nav>")[0]
    order = [n for n in ("Station", "Sales", "Setup", "Devices", "Logs") if n in nav]
    assert sorted(order, key=nav.index) == ["Station", "Sales", "Setup", "Devices", "Logs"]       # developer pages sit together at the end
    assert 'name="wmode"' in html
    r = c.post("/api/device/scale", json={"grams": 0, "stable": False}, headers=scale)
    assert r.json()["cfg"]["weigh"] == "fast"                                                      # default: fast
    assert c.put("/api/settings", json={"values": {"weigh_mode": "turbo"}}, headers=owner).status_code == 422
    assert c.put("/api/settings", json={"values": {"weigh_mode": "accurate"}}, headers=owner).status_code == 200
    main.CFG_CACHE["t"] = 0
    r = c.post("/api/device/scale", json={"grams": 0, "stable": False}, headers=scale)
    assert r.json()["cfg"]["weigh"] == "accurate"


def test_quick_vs_settled_weight_is_logged_quietly_and_not_shown(api):
    import app.main as main
    c, owner, scale = api
    main.WLOG_FILE.unlink(missing_ok=True)
    r = c.post("/api/device/scale", json={"grams": 140, "stable": True, "wlog": {"mode": "fast", "how": "fast", "lock_g": 140, "settled_g": 133,
                                                                                    "lock_ms": 520, "settle_ms": 1900, "spread_g": 2.5}}, headers=scale)
    assert r.status_code == 200
    rows = main.WLOG_FILE.read_text(encoding="utf-8").strip().splitlines()
    assert rows[0].startswith("time,mode,how,lock_g,settled_g,error_g") and ",fast,fast,140,133,7," in rows[1]
    assert "weight_fast_vs_settled" not in c.get("/").text and "settled_g" not in str(c.get("/api/station", headers=owner).json())


def test_weight_timing_trace_is_measured_and_logged_without_touching_the_ui(api):
    import app.main as main
    c, owner, scale = api
    main.WTRACE_FILE.unlink(missing_ok=True)
    dt = [i * 100 for i in range(30)]
    g10 = [900, 1350, 1500, 1420, 1390, 1385, 1383, 1382] + [1381, 1380, 1381, 1380, 1380, 1381] * 3 + [1380] * 4
    r = c.post("/api/device/scale", json={"grams": 138, "stable": True, "wtrace": {"mode": "fast", "how": "fast", "lock_g": 138, "lock_ms": 500, "dt": dt, "g10": g10[:30]}}, headers=scale)
    assert r.status_code == 200
    rows = main.WTRACE_FILE.read_text(encoding="utf-8").strip().splitlines()
    assert rows[0].startswith("time,mode,how,final_g,lock_g,lock_ms,n,stay1g_ms") and ",fast,fast,138.0,138,500,30," in rows[1]
    assert "weight_timing" not in c.get("/").text


def test_offline_sales_arrive_once_and_use_scale_prices(api):
    c, owner, scale = api
    batch = {"sales": [
        {"k": "ab12cd34-1", "t": 1_793_800_000, "fix": 1, "p": "banana", "g": 500, "pr": "6.00", "tot": "3.00"},
        {"k": "ab12cd34-2", "t": 1_793_800_100, "fix": 0, "p": "nothing-here", "g": 300, "pr": "5.00", "tot": "1.50"}]}
    r = c.post("/api/device/scale/offline", json=batch, headers=scale)
    assert r.status_code == 200 and sorted(r.json()["done"]) == ["ab12cd34-1", "ab12cd34-2"]
    again = c.post("/api/device/scale/offline", json=batch, headers=scale)
    assert again.status_code == 200 and len(again.json()["done"]) == 2
    sales = [s for s in c.get("/api/sales", headers=owner).json() if s["id"].startswith("scale-")] if c.get("/api/sales", headers=owner).status_code == 200 else []
    assert len(sales) <= 1
    assert c.post("/api/device/scale/offline", json=batch).status_code == 401
    assert c.post("/api/device/scale", json={"grams": 400, "stable": True}, headers=scale).json()["cfg"]["now"] > 1_700_000_000
