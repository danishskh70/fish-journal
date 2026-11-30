from tests.conftest import row


def _day(shop, **opening):
    jid = shop.start("2026-11-02")
    shop.opening(jid, **opening)
    return jid


def test_sale_cannot_exceed_available_and_cumulative_sales_cannot_either(shop):
    jid = _day(shop, Rohu=5, Katla=0)
    shop.buy(jid, "Supplier A", "Rohu", 5, 100)
    assert shop.sell(jid, "Hotel A", "Rohu", 6).status_code == 201
    r = shop.sell(jid, "Hotel B", "Rohu", 5)
    assert r.status_code == 422 and r.json()["code"] == "insufficient_stock"
    assert r.json()["errors"][0]["available"] == 4
    assert shop.sell(jid, "Hotel B", "Rohu", 4).status_code == 201
    assert row(shop.get(f"/journals/{jid}").json(), "Rohu")["hotel_sold"] == 10


def test_sale_of_fish_not_in_stock_is_rejected(shop):
    jid = _day(shop, Rohu=5)
    assert shop.sell(jid, "Hotel A", "Katla", 1).status_code == 422


def test_sale_update_excludes_itself_and_checks_target_fish(shop):
    jid = _day(shop, Rohu=10, Katla=2)
    sid = shop.sell(jid, "Hotel A", "Rohu", 9).json()["id"]
    assert shop.c.put(f"/api/v1/hotel-sales/{sid}", json={"quantity": 10}).status_code == 200  # 9 -> 10 ok
    assert shop.c.put(f"/api/v1/hotel-sales/{sid}", json={"quantity": 11}).status_code == 422
    r = shop.c.put(f"/api/v1/hotel-sales/{sid}", json={"fish_id": shop.fish["Katla"]})  # 10 kg of a fish with 2
    assert r.status_code == 422 and "Katla" in r.json()["message"]


def test_sale_delete_restores_stock(shop):
    jid = _day(shop, Rohu=5)
    sid = shop.sell(jid, "Hotel A", "Rohu", 5).json()["id"]
    assert shop.sell(jid, "Hotel B", "Rohu", 1).status_code == 422
    assert shop.c.delete(f"/api/v1/hotel-sales/{sid}").status_code == 204
    assert shop.sell(jid, "Hotel B", "Rohu", 5).status_code == 201


def test_purchase_delete_or_reduction_cannot_strand_hotel_sales(shop):
    jid = _day(shop, Rohu=0)
    pid = shop.buy(jid, "Supplier A", "Rohu", 10, 100).json()["id"]
    shop.sell(jid, "Hotel A", "Rohu", 8)
    assert shop.c.put(f"/api/v1/purchases/{pid}", json={"quantity": 7}).status_code == 422
    assert shop.c.put(f"/api/v1/purchases/{pid}", json={"quantity": 8}).status_code == 200
    assert shop.c.delete(f"/api/v1/purchases/{pid}").status_code == 422


def test_hotel_sales_use_agreed_rate_then_keep_it_when_only_quantity_changes(shop):
    jid = _day(shop, Rohu=20)
    sid = shop.sell(jid, "Hotel A", "Rohu", 2, rate=300).json()["id"]
    r = shop.c.put(f"/api/v1/hotel-sales/{sid}", json={"quantity": 3}).json()
    assert r["rate"] == 300 and r["rate_overridden"] and r["amount"] == 900
    r = shop.c.put(f"/api/v1/hotel-sales/{sid}", json={"rate": None}).json()  # back to agreed rate
    assert r["rate"] == 240 and not r["rate_overridden"]
