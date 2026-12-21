"""The Developer page and the messages of the boards."""
import io
import re
import zipfile

import pytest
from conftest import JPEG


def test_commands_travel_with_the_reports(shop, scale, server):
    shop.call("POST", "scales/scale-01/commands", {"op": "tare"}, 409)                      # it has not reported yet
    assert scale.report(0)["cmd"] is None
    made = shop.call("POST", "scales/scale-01/commands", {"op": "avg", "arg": "3"})
    answer = scale.report(0)
    assert answer["cmd"] == {"id": made["id"], "op": "avg", "arg": "3"} and answer["next_ms"] == 500
    assert scale.report(0)["cmd"]["id"] == made["id"]                                       # sent again until the scale answers
    server.post("/api/device/scale/cmd-result", json={"id": made["id"], "ok": True, "data": {"delta": -1234}}, headers=scale.headers)
    assert shop.get(f"scales/scale-01/commands/{made['id']}")["data"] == {"delta": -1234}
    assert scale.report(0)["cmd"] is None


@pytest.mark.parametrize("op,arg", [("format", ""), ("cal", "0"), ("cal", "99999"), ("noise", "2"), ("snap", "rm -rf"), ("tft", "x"), ("usenet", ""), ("usenet", "x" * 33)])
def test_bad_commands_are_refused(shop, scale, op, arg):
    scale.report(0)
    shop.call("POST", "scales/scale-01/commands", {"op": op, "arg": arg}, 422)


def test_the_server_sets_the_pace(shop, scale, server):
    from app import live
    assert scale.report(0)["next_ms"] == 5000                                               # nothing on it, nobody watching
    assert scale.report(300)["next_ms"] == 1500
    shop.get("scales/scale-01/station")
    assert scale.report(0)["next_ms"] == 500                                                # somebody is looking
    live.SCALES["scale-01"].watched = 0
    assert scale.report(0)["next_ms"] == 5000


def test_settings_reach_the_scale(shop, scale):
    assert scale.report(0)["cfg"]["roi"] == [320, 240, 480] and scale.report(0)["cfg"]["weigh"] == "fast"
    shop.call("PATCH", "scales/scale-01", {"roi": [300, 250, 320], "weigh": "accurate", "name": "Front counter"})
    cfg = scale.report(0)["cfg"]
    assert cfg["roi"] == [300, 250, 320] and cfg["weigh"] == "accurate" and shop.get("scales")[0]["name"] == "Front counter"
    shop.call("PATCH", "scales/scale-01", {"roi": [10, 240, 480]}, 422)
    shop.call("PATCH", "scales/scale-01", {"weigh": "turbo"}, 422)


def shot(server, scale, **more):
    return server.post("/api/device/scale/shot", json={"kind": "test", "ok": True, "mean": 120, "std": 50, "sharp": 80, **more}, headers=scale.headers).json()


def test_camera_problems_have_plain_reasons(shop, scale, server):
    dark = shot(server, scale, kind="failure", label="apple", confidence=.3, margin=.1, mean=12, std=4, sharp=3)
    assert dark["code"] == "picture_dark" and dark["want_image"]
    broken = shot(server, scale, kind="failure", ok=False, err="init")
    assert broken["code"] == "camera_init" and not broken["want_image"]


def test_a_photo_can_be_seen_taught_undone_and_downloaded(shop, scale, server):
    made = shot(server, scale)
    url = "/api/device/scale/snapshot?diag="
    assert server.post(url + made["diag_id"], content=b"nope", headers=scale.headers).status_code == 422
    assert server.post(url + "0" * 12, content=JPEG, headers=scale.headers).status_code == 404
    assert server.post(url + made["diag_id"], content=JPEG, headers=scale.headers).status_code == 200
    assert server.get(f"/api/photos/{made['diag_id']}.jpg", headers=shop.headers).content == JPEG
    assert shop.get("scales/scale-01/shots")[0]["photo"]
    shop.call("POST", "photos", {"shot": made["diag_id"], "label": "pineapple"}, 422)
    taught = shop.call("POST", "photos", {"shot": made["diag_id"], "label": "banana"})
    assert taught["labels"]["banana"] == 1 and set(taught["labels"]) == {"banana", "apple", "orange", "tomato", "cucumber", "other"}
    z = zipfile.ZipFile(io.BytesIO(server.get("/api/photos.zip", headers=shop.headers).content))
    assert len(z.namelist()) == 2 and "banana" in z.read("labels.csv").decode()
    assert shop.call("DELETE", "photos/" + taught["id"])["labels"]["banana"] == 0


def test_recognition_pauses_while_photos_are_taken(shop, scale):
    assert scale.report(0)["cfg"]["auto"]
    shop.call("POST", "scales/scale-01/commands", {"op": "snap", "arg": "raw"})
    assert not scale.report(0)["cfg"]["auto"]


def test_collecting_keeps_a_photo_of_every_item(shop, scale, server):
    assert "diag_id" not in scale.weigh("tomato", 300)
    shop.call("PUT", "photos/collect", {"on": True})
    for answer in (scale.weigh("tomato", 260), scale.weigh("apple", 180, confidence=.41, margin=.05)):
        assert answer["want_image"] and re.fullmatch("[0-9a-f]{12}", answer["diag_id"])
        server.post("/api/device/scale/snapshot?diag=" + answer["diag_id"], content=JPEG, headers=scale.headers)
    test = shot(server, scale)
    server.post("/api/device/scale/snapshot?diag=" + test["diag_id"], content=JPEG, headers=scale.headers)
    assert shop.get("photos")["collected"] == 2                                             # a test photo is not part of the collection


def test_hardware_telemetry_and_logs(shop, scale):
    scale.report(0, rssi=-61, bot_temp=48.5, cam_temp=55.0, cam={"up": 90}, state="EMPTY", nets=["Shop"], log=["W|scale|Hotspot lost", "I|cam|snap 4 ok", "odd line"])
    hardware = shop.get("scales/scale-01/hardware")
    assert hardware["online"] and hardware["rssi"] == -61 and hardware["cam"]["temp"] == 55.0 and hardware["nets"] == ["Shop"]
    assert shop.get("scales/scale-01/telemetry")[0]["cam_temp"] == 55.0
    text = "\n".join(f"{e['src']}:{e['level']}:{e['msg']}" for e in shop.get("logs?level=debug")["entries"])
    assert "scale:warn:Scale-01: Hotspot lost" in text and "camera:info:Scale-01: snap 4 ok" in text


def test_a_quiet_scale_counts_as_offline(shop, scale):
    from app import live
    scale.weigh("banana", 300)
    live.SCALES["scale-01"].seen -= 60
    station = shop.get("scales/scale-01/station")
    assert not station["online"] and station["weight_g"] == 0 and station["product"] is None


def test_the_page_and_every_file_it_names_are_served(server):
    html = server.get("/").text
    assert "<title>MassVision" in html
    for path in set(re.findall(r'(?:src|href)="((?:assets|css|js)/[\w./-]+)"', html)):
        assert server.get("/" + path).status_code == 200, path
