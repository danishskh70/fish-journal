from app import models as m
from tests.conftest import P, db_count


def test_expense_lifecycle_and_audit(shop):
    e = shop.post("/expenses", {"expense_date": "2026-11-02", "amount": 100, "category": "ice", "note": "block ice"}).json()
    assert e["amount"] == 100 and e["created_at"].endswith("Z")
    assert shop.c.put(f"{P}/expenses/{e['id']}", json={"amount": 120, "reason": "typo"}).json()["amount"] == 120
    assert shop.c.patch(f"{P}/expenses/{e['id']}", json={"category": None}).json()["category"] is None
    assert shop.get("/expenses", from_date="2026-11-02", to_date="2026-11-02").json()["total"] == 120
    assert shop.c.delete(f"{P}/expenses/{e['id']}", params={"reason": "duplicate"}).status_code == 204
    log = shop.get("/audit-log", entity="expense", entity_id=e["id"]).json()
    assert [(a["action"], a["reason"]) for a in log] == [("delete", "duplicate"), ("update", None), ("update", "typo")]
    assert log[-1]["before"]["amount"] == 100
    assert shop.get(f"/expenses/{e['id']}").status_code == 404


def test_expense_validation(shop):
    assert shop.post("/expenses", {"amount": 0}).status_code == 422
    assert shop.post("/expenses", {"amount": -5}).status_code == 422


def test_savings_are_separate_from_expenses_and_sales_and_work_without_a_journal(shop):
    shop.post("/savings", {"entry_date": "2026-11-02", "amount": 500, "payment_mode": "cash", "note": "daily"})
    s = shop.post("/savings", {"entry_date": "2026-11-03", "amount": 200, "entry_type": "withdrawal"}).json()
    lst = shop.get("/savings").json()  # no journal exists at all
    assert (lst["deposits_total"], lst["withdrawals_total"], lst["balance"]) == (500, 200, 300)
    assert shop.get("/expenses").json()["total"] == 0
    shop.c.put(f"{P}/savings/{s['id']}", json={"amount": 100, "reason": "wrong amount"})
    assert shop.get("/savings").json()["balance"] == 400
    shop.c.delete(f"{P}/savings/{s['id']}")
    assert shop.get("/savings").json()["balance"] == 500
    jid = shop.start("2026-11-02")
    d = shop.get(f"/journals/{jid}").json()
    assert d["money_summary"]["savings_deposits_total"] == 500 and d["money_summary"]["expenses_total"] == 0
    assert d["savings"]["entries"][0]["note"] == "daily"
    assert shop.get("/dashboard", business_date="2026-11-02").json()["savings_balance"] == 500


def test_day_money_summary_separates_the_streams(shop):
    jid = shop.start("2026-11-02")
    shop.opening(jid, Rohu=10)
    shop.sell(jid, "Hotel A", "Rohu", 2)
    shop.buy(jid, "Supplier A", "Katla", 5, 100, 200, "cash")
    shop.post("/hotel-payments", {"hotel_id": shop.hotel["Hotel A"], "amount": 100, "payment_mode": "upi", "payment_date": "2026-11-02"})
    shop.post("/supplier-payments", {"supplier_id": shop.sup["Supplier A"], "amount": 50, "payment_mode": "cash", "payment_date": "2026-11-02"})
    shop.post("/expenses", {"expense_date": "2026-11-02", "amount": 30})
    ms = shop.get(f"/journals/{jid}").json()["money_summary"]
    assert (ms["hotel_payments_received_total"], ms["supplier_payments_total"], ms["expenses_total"]) == (100, 250, 30)


def test_reopen_needs_reason_and_is_logged(shop):
    jid = shop.day("2026-11-02", dict(Rohu=1), dict(Rohu=1))
    assert shop.post(f"/journals/{jid}/reopen", {"confirm": True}).json()["code"] == "reason_required"
    d = shop.post(f"/journals/{jid}/reopen", {"confirm": True, "reason": "forgot a sale"}).json()
    assert [(e["event"], e["reason"]) for e in d["events"]] == [("opened", None), ("closed", None), ("reopened", "forgot a sale")]


def test_notes_on_transactions_and_journal(shop):
    jid = shop.start("2026-11-02")
    shop.c.patch(f"{P}/journals/{jid}", json={"note": "rainy day"})
    p = shop.post("/purchases", {"journal_id": jid, "supplier_id": shop.sup["Supplier A"], "fish_id": shop.fish["Rohu"], "quantity": 1, "rate": 10, "note": "bad lot"}).json()
    assert p["note"] == "bad lot" and shop.get(f"/journals/{jid}").json()["note"] == "rainy day"
    led = shop.get(f"/accounts/suppliers/{shop.sup['Supplier A']}/ledger").json()
    assert led["entries"][0]["note"] == "bad lot"


def test_edits_and_deletes_of_purchases_leave_audit_rows(shop):
    jid = shop.start("2026-11-02")
    p = shop.buy(jid, "Supplier A", "Rohu", 5, 100).json()
    shop.c.put(f"{P}/purchases/{p['id']}", json={"quantity": 6, "reason": "recount"})
    shop.c.delete(f"{P}/purchases/{p['id']}", params={"reason": "wrong supplier"})
    log = shop.get("/audit-log", entity="purchase").json()
    assert [(a["action"], a["reason"]) for a in log] == [("delete", "wrong supplier"), ("update", "recount")]


def test_partial_purchase_update_keeps_payment(shop, client):
    jid = shop.start("2026-11-02")
    p = shop.buy(jid, "Supplier A", "Rohu", 10, 100, 400, "cash").json()
    r = shop.c.put(f"{P}/purchases/{p['id']}", json={"rate": 110}).json()
    assert (r["amount"], r["paid_now"], r["due_created"], r["payment_mode"]) == (1100, 400, 700, "cash")
    assert db_count(client, m.SupplierPayment) == 1


def test_meta_bootstrap_update_notice_and_health(shop, client, monkeypatch):
    from app.config import settings
    m_ = client.get(P + "/meta").json()
    assert m_["api_version"].startswith("2.") and "purchase_batches" in m_["features"]
    monkeypatch.setattr(settings, "latest_app_version", "1.4.0")
    monkeypatch.setattr(settings, "min_app_version", "1.2.0")
    monkeypatch.setattr(settings, "app_download_url", "https://x/y.apk")
    u = client.get(P + "/app-update", params={"current_version": "1.3.9"}).json()
    assert (u["update_available"], u["update_required"], u["download_url"]) == (True, False, "https://x/y.apk")
    assert client.get(P + "/app-update", params={"current_version": "1.1.0"}).json()["update_required"] is True
    assert client.get(P + "/app-update", params={"current_version": "1.4.0"}).json()["update_available"] is False
    shop.start("2026-11-02")
    b = shop.get("/bootstrap").json()
    assert {x["name"] for x in b["fish"]} == set(shop.fish) and len(b["hotels"]) == 3 and b["open_journals"][0]["business_date"] == "2026-11-02"
    assert client.get("/health/ready").json() == {"status": "ok"}


def test_error_shape_is_consistent(shop, client):
    for r in (shop.get("/journals/999"), shop.post("/expenses", {"amount": 0}), shop.post("/journals", {"business_date": "2026-11-02"}) and shop.post("/journals", {"business_date": "2026-11-02"})):
        body = r.json()
        assert {"detail", "code", "message", "errors"} <= set(body), body
    assert shop.post("/expenses", {"amount": 0}).json()["code"] == "validation_error"
    assert shop.post("/expenses", {"amount": 0}).json()["errors"][0]["field"] == "amount"


def test_business_date_follows_business_timezone_not_server_clock(monkeypatch):
    import datetime as dt

    from app import timeutil

    class FakeDT(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return dt.datetime(2026, 11, 26, 20, 0, tzinfo=dt.timezone.utc).astimezone(tz)  # 01:30 AM on the 27th in India

    monkeypatch.setattr(timeutil.dt, "datetime", FakeDT)
    assert timeutil.today() == dt.date(2026, 11, 27)
