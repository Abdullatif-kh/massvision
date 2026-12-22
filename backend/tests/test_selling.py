"""From an item on the platform to a receipt."""
import re

import pytest
from conftest import DIGEST


def test_a_sure_answer_sells_at_once(shop, scale):
    answer = scale.weigh("tomato", 300)
    assert answer["accepted"] and answer["display"]["total"] == "1.80"                      # the scale's own screen gets the price in the same answer
    sale, = shop.get("sales")
    assert (sale["product_id"], sale["weight_g"], sale["total"], sale["source"], sale["scale_id"]) == ("tomato", 300, "1.80", "camera", "scale-01")


def test_a_less_sure_answer_needs_a_second_equal_one(shop, scale):
    scale.grams = 400
    session = scale.report(400)["session"]
    first = scale.sees("apple", .80, .4, session).json()
    assert not first["accepted"] and first["needed"] == 1 and shop.get("sales") == []
    assert not scale.sees("orange", .80, .4, session).json()["accepted"]                    # two different answers do not add up
    assert scale.sees("orange", .80, .4, session).json()["accepted"]


def test_an_unsure_answer_is_refused_and_explained(shop, scale):
    answer = scale.weigh("banana", 200, confidence=.41, margin=.05, mean=120, std=55, sharp=80, top=[{"label": "banana", "conf": .41}, {"label": "apple", "conf": .36}])
    assert not answer["accepted"] and answer["code"] == "low_confidence" and answer["want_image"]
    station = shop.get("scales/scale-01/station")
    assert "41%" in station["problem"]["text"] and station["top"][0]["label"] == "banana" and shop.get("sales") == []


def test_other_models_and_old_items_are_refused(shop, scale):
    old = scale.report(400)["session"]
    assert scale.sees("apple", session=old, digest="b" * 64).status_code == 403
    scale.report(0)
    assert scale.sees("apple", session=old).status_code == 409


def test_a_short_wobble_keeps_the_same_item(scale):
    session = scale.report(400)["session"]
    scale.report(401, stable=False)
    assert scale.sees("banana", .85, .4, session).status_code == 200
    assert scale.report(399)["session"] == session
    assert scale.report(900)["session"] != session                                          # a real change is a new item


def test_an_uncalibrated_scale_never_sells(shop, scale):
    assert scale.report(500, cal=False)["session"] is None
    assert shop.get("scales/scale-01/station")["calibrated"] is False


def test_correcting_and_cancelling(shop, scale):
    scale.weigh("tomato", 300)
    session = shop.get("scales/scale-01/station")["session"]
    shop.call("POST", "scales/scale-01/item", {"session": session, "product_id": "apple"})
    sale, = shop.get("sales")
    assert sale["product_id"] == "apple" and sale["source"] == "manual" and sale["total"] == "2.70"
    shop.call("DELETE", "scales/scale-01/item")
    assert shop.get("sales") == []
    assert scale.sees("tomato", session=session).status_code == 200 and shop.get("sales") == []      # the camera does not sell it again
    shop.call("DELETE", "scales/scale-01/item", None, 409)


def test_lifting_and_putting_back_is_one_sale(shop, scale):
    scale.weigh("tomato", 300)
    scale.weigh("tomato", 302)
    assert [s["weight_g"] for s in shop.get("sales")] == [302]
    scale.weigh("banana", 302)
    assert len(shop.get("sales")) == 2


def test_a_new_price_counts_from_the_next_item(shop, scale):
    scale.weigh("apple", 500)
    apple = next(p for p in shop.get("products") if p["id"] == "apple")
    shop.call("PATCH", "products/apple", {"version": apple["version"], "price_kg": "12.00"})
    assert scale.report(500)["display"]["price_kg"] == "9.00"                                 # the item on the scale is already sold: screen and books agree
    assert scale.weigh("apple", 800)["display"]["price_kg"] == "12.00"
    assert shop.get("sales")[-1]["price_kg"] == "9.00"


def test_a_basket_becomes_one_receipt(shop, scale):
    shop.call("PUT", "shop", {"name": "Green Corner", "vat_number": "300000000000003", "note": "Thank you"})
    scale.weigh("banana", 1000)
    scale.weigh("apple", 500)
    basket = shop.get("scales/scale-01/basket")
    assert [i["product_id"] for i in basket["items"]] == ["banana", "apple"] and basket["total"] == "11.50"
    receipt = shop.call("POST", "scales/scale-01/basket/pay", {"payment": "card"})
    assert receipt["number"] == 1001 and receipt["total"] == "11.50" and receipt["vat"] == "1.50" and receipt["shop"]["name"] == "Green Corner"
    assert shop.get("scales/scale-01/basket")["items"] == []
    shop.call("POST", "scales/scale-01/basket/pay", {"payment": "cash"}, 409)
    shop.call("DELETE", "sales/" + receipt["items"][0]["id"], None, 409)                    # paid sales stay as they are
    session = shop.get("scales/scale-01/station")["session"]
    shop.call("POST", "scales/scale-01/item", {"session": session, "product_id": "tomato"}, 409)
    scale.weigh("orange", 250)
    shop.call("DELETE", "scales/scale-01/basket")                                           # next customer, no receipt
    assert shop.get("scales/scale-01/basket")["items"] == [] and len(shop.get("sales")) == 3
    assert shop.get("receipts")[0]["number"] == 1001


def test_two_scales_do_not_mix(shop, scale):
    second = shop.scale("scale-02")
    scale.weigh("banana", 500)
    second.weigh("apple", 300)
    assert shop.get("scales/scale-01/station")["product"]["id"] == "banana"
    assert shop.get("scales/scale-02/station")["product"]["id"] == "apple"
    assert [i["product_id"] for i in shop.get("scales/scale-02/basket")["items"]] == ["apple"]
    assert len(shop.get("sales")) == 2


def test_offline_sales_arrive_once_with_the_scales_own_prices(shop, scale, server):
    batch = {"sales": [{"k": "ab12cd34-1", "t": 1_793_800_000, "fix": 1, "p": "banana", "g": 500, "pr": "6.00", "tot": "3.00"},
                       {"k": "ab12cd34-2", "t": 0, "fix": 0, "p": "nothing-here", "g": 300, "pr": "5.00", "tot": "1.50"}]}
    for _ in range(2):
        answer = server.post("/api/device/scale/offline", json=batch, headers=scale.headers)
        assert sorted(answer.json()["done"]) == ["ab12cd34-1", "ab12cd34-2"]
    sale, = shop.get("sales")
    assert sale["total"] == "3.00" and sale["created"] == 1_793_800_000 and sale["source"] == "offline"


@pytest.mark.parametrize("text", ["0", "-1", "abc", "1.234", "NaN", "1e9", ""])
def test_bad_prices_are_refused(shop, text):
    shop.call("PATCH", "products/apple", {"version": 1, "price_kg": text}, 422)


def test_products_offers_and_stock(shop, scale):
    def change(**what):
        p = next(p for p in shop.get("products") if p["id"] == "banana")
        return shop.call("PATCH", "products/banana", {"version": p["version"], **what})
    change(stock_g=10_000, low_g=9_800)
    assert change(offer_kg="5.00")["was_kg"] == "7.00"
    assert scale.weigh("banana", 1000)["display"]["total"] == "5.00"
    banana = next(p for p in shop.get("products") if p["id"] == "banana")
    assert banana["stock_g"] == 9000
    shop.call("PATCH", "products/banana", {"version": banana["version"], "offer_kg": "7.00"}, 422)   # not lower than the normal price
    after = change(offer_kg="")
    assert after["price_kg"] == "7.00" and after["was_kg"] is None
    shop.call("DELETE", "scales/scale-01/item")
    assert next(p for p in shop.get("products") if p["id"] == "banana")["stock_g"] == 10_000         # a cancelled sale goes back on the shelf
    shop.call("PATCH", "products/banana", {"version": 1, "active": False}, 409)                      # somebody else changed it meanwhile
    change(active=False)
    assert not scale.weigh("banana", 500)["accepted"]
    shop.call("POST", "products", {"name": "Fresh Dates", "price_kg": "25"})
    shop.call("POST", "products", {"name": "fresh  dates", "price_kg": "25"}, 409)
    assert {"fresh-dates"} <= {p["id"] for p in shop.get("products")}


def test_sales_can_be_filtered_exported_and_removed(shop, scale, server):
    scale.weigh("banana", 500)
    sale = shop.get("sales")[0]
    assert shop.get(f"sales?since={sale['created'] + 1}") == [] and len(shop.get(f"sales?until={sale['created'] + 1}")) == 1
    sheet = server.get("/api/sales.csv", headers=shop.headers).text
    assert re.search(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,Banana,500,7\.00,3\.50,camera,scale-01", sheet)
    shop.call("DELETE", "sales/" + sale["id"])
    shop.call("DELETE", "sales/" + sale["id"], None, 404)
    assert shop.get("sales") == [] and DIGEST not in sheet


def test_a_silent_camera_board_is_reported(shop, scale):
    scale.report(0)
    scale.report(200, link=False)
    station = shop.get("scales/scale-01/station")
    assert station["problem"]["code"] == "camera_link"
    scale.report(200, link=True)
    assert shop.get("scales/scale-01/station")["problem"] is None
