from app import models as m
from tests.conftest import db_count, row


def pbatch(shop, jid, items, paid=0, mode=None, supplier="Supplier A", **extra):
    body = {"journal_id": jid, "supplier_id": shop.sup[supplier], "paid_now": paid, "payment_mode": mode,
            "items": [{"fish_id": shop.fish[n], "quantity": q, "rate": r} for n, q, r in items], **extra}
    return shop.post("/purchases/batch", body)


def sbatch(shop, jid, items, hotel="Hotel A"):
    body = {"journal_id": jid, "hotel_id": shop.hotel[hotel],
            "items": [dict(fish_id=shop.fish[i[0]], quantity=i[1], **({"rate": i[2]} if len(i) > 2 else {})) for i in items]}
    return shop.post("/hotel-sales/batch", body)


def sup_balance(shop, name="Supplier A"):
    return next(b["outstanding"] for b in shop.get("/accounts/suppliers").json() if b["name"] == name)


def test_valid_purchase_batch_creates_lines_stock_and_one_payment(shop, client):
    jid = shop.start("2026-11-02")
    r = pbatch(shop, jid, [("Rohu", 10, 100), ("Katla", 5, 200)], paid=1500, mode="cash", note="morning bill")
    assert r.status_code == 201, r.text
    b = r.json()
    assert (b["amount"], b["paid_now"], b["due_created"], len(b["lines"])) == (2000, 1500, 500, 2)
    assert all(l["paid_now"] == 0 and l["bill_id"] == b["id"] for l in b["lines"])
    assert db_count(client, m.SupplierPayment) == 1  # recorded exactly once, not per line
    assert sup_balance(shop) == 500
    d = shop.get(f"/journals/{jid}").json()
    assert row(d, "Rohu")["available"] == 10 and row(d, "Katla")["opening_source"] == "purchase_only"
    t = d["purchases"]["totals"]
    assert (t["total_amount"], t["total_paid_now"], t["total_due_created"]) == (2000, 1500, 500)
    assert d["supplier_info"]["paid_immediately_total"] == 1500 and d["supplier_info"]["dues_created_total"] == 500
    assert d["money_summary"]["supplier_payments_total"] == 1500
    led = shop.get(f"/accounts/suppliers/{shop.sup['Supplier A']}/ledger").json()
    assert led["closing_balance"] == 500 and [e["entry_type"] for e in led["entries"]].count("immediate_payment") == 1


def test_invalid_purchase_line_rolls_back_everything(shop, client):
    jid = shop.start("2026-11-02")
    body = {"journal_id": jid, "supplier_id": shop.sup["Supplier A"], "paid_now": 100, "payment_mode": "cash",
            "items": [{"fish_id": shop.fish["Rohu"], "quantity": 1, "rate": 100}, {"fish_id": 9999, "quantity": 1, "rate": 5}]}
    r = shop.post("/purchases/batch", body)
    assert r.status_code == 422 and r.json()["code"] == "batch_invalid" and r.json()["errors"][0]["index"] == 1
    assert (db_count(client, m.Purchase), db_count(client, m.PurchaseBill), db_count(client, m.SupplierPayment)) == (0, 0, 0)


def test_paid_now_above_bill_total_or_without_mode_is_rejected(shop, client):
    jid = shop.start("2026-11-02")
    assert pbatch(shop, jid, [("Rohu", 1, 100)], paid=101, mode="cash").status_code == 422
    assert pbatch(shop, jid, [("Rohu", 1, 100)], paid=50).status_code == 422
    assert pbatch(shop, jid, [("Rohu", 1, 100)], paid=100, mode="upi").status_code == 201
    assert db_count(client, m.Purchase) == 1


def test_purchase_batch_on_closed_journal_is_refused(shop):
    jid = shop.day("2026-11-02", dict(Rohu=1), dict(Rohu=1))
    assert pbatch(shop, jid, [("Rohu", 1, 100)]).status_code == 409


def test_bill_edit_lines_payment_and_delete(shop, client):
    jid = shop.start("2026-11-02")
    b = pbatch(shop, jid, [("Rohu", 10, 100), ("Katla", 5, 200)], paid=500, mode="cash").json()
    l1, l2 = b["lines"]
    r = shop.c.put(f"/api/v1/purchase-bills/{b['id']}", json={"items": [
        {"id": l1["id"], "fish_id": l1["fish_id"], "quantity": 12, "rate": 100},
        {"fish_id": shop.fish["Pomfret"], "quantity": 1, "rate": 50}], "paid_now": 600})
    assert r.status_code == 200, r.text
    nb = r.json()
    assert nb["amount"] == 1250 and nb["paid_now"] == 600 and len(nb["lines"]) == 3 - 1  # Katla line dropped
    assert db_count(client, m.SupplierPayment) == 1 and sup_balance(shop) == 650
    assert shop.c.put(f"/api/v1/purchase-bills/{b['id']}", json={"paid_now": 1251}).status_code == 422
    assert shop.c.delete(f"/api/v1/purchase-bills/{b['id']}").status_code == 204
    assert (db_count(client, m.Purchase), db_count(client, m.SupplierPayment), sup_balance(shop)) == (0, 0, 0)


def test_bill_line_can_be_edited_alone_but_payment_stays_on_the_bill(shop):
    jid = shop.start("2026-11-02")
    b = pbatch(shop, jid, [("Rohu", 10, 100), ("Katla", 5, 200)], paid=2000, mode="cash").json()
    lid = b["lines"][0]["id"]
    assert shop.c.put(f"/api/v1/purchases/{lid}", json={"paid_now": 5}).status_code == 422
    assert shop.c.put(f"/api/v1/purchases/{lid}", json={"rate": 90}).status_code == 422  # bill would be worth 1900 < paid 2000
    assert shop.c.put(f"/api/v1/purchases/{lid}", json={"rate": 110}).status_code == 200
    assert shop.get(f"/purchase-bills/{b['id']}").json()["amount"] == 2100


def test_valid_hotel_batch_all_lines_and_ledger(shop):
    jid = shop.start("2026-11-02")
    shop.opening(jid, Rohu=10, Katla=10)
    r = sbatch(shop, jid, [("Rohu", 4), ("Katla", 3, 300)])
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["total_amount"] == 4 * 240 + 3 * 300 and len({l["batch_ref"] for l in b["lines"]}) == 1
    assert [l["rate_overridden"] for l in b["lines"]] == [False, True]
    assert shop.get(f"/accounts/hotels/{shop.hotel['Hotel A']}/ledger").json()["closing_balance"] == b["total_amount"]
    assert shop.get(f"/hotel-sales/batches/{b['batch_ref']}").json()["total_quantity"] == 7


def test_hotel_batch_oversell_rejects_everything_and_names_the_lines(shop, client):
    jid = shop.start("2026-11-02")
    shop.opening(jid, Rohu=5, Katla=5)
    r = sbatch(shop, jid, [("Rohu", 3), ("Katla", 1), ("Rohu", 3)])  # cumulative Rohu 6 > 5
    assert r.status_code == 422 and r.json()["code"] == "batch_invalid"
    assert [e["index"] for e in r.json()["errors"]] == [2]
    assert db_count(client, m.HotelSale) == 0


def test_hotel_batch_missing_rate_unknown_fish_reported_together(shop, client):
    shop.post("/fish", {"name": "Surmai"})
    sid = next(f["id"] for f in shop.get("/fish").json() if f["name"] == "Surmai")
    jid = shop.start("2026-11-02")
    shop.put(f"/journals/{jid}/opening-stock", {"items": [{"fish_id": sid, "quantity": 5}]})
    body = {"journal_id": jid, "hotel_id": shop.hotel["Hotel A"],
            "items": [{"fish_id": sid, "quantity": 1}, {"fish_id": 9999, "quantity": 1}]}
    r = shop.post("/hotel-sales/batch", body)
    assert r.status_code == 422 and [e["index"] for e in r.json()["errors"]] == [0, 1]
    assert db_count(client, m.HotelSale) == 0


def test_hotel_batch_delete_whole_bill(shop, client):
    jid = shop.start("2026-11-02")
    shop.opening(jid, Rohu=10, Katla=10)
    ref = sbatch(shop, jid, [("Rohu", 1), ("Katla", 1)]).json()["batch_ref"]
    assert shop.c.delete(f"/api/v1/hotel-sales/batches/{ref}", params={"reason": "typo"}).status_code == 204
    assert db_count(client, m.HotelSale) == 0 and shop.c.delete(f"/api/v1/hotel-sales/batches/{ref}").status_code == 404
