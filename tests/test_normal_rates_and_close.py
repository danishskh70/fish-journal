from app import models as m
from tests.conftest import db_count, row


def day_with_walkins(shop, day="2026-11-02", rohu=10):
    jid = shop.start(day)
    shop.opening(jid, Rohu=rohu)  # only Rohu is introduced
    return jid


def rate_of(shop, day, fish="Rohu"):
    return next(x for x in shop.get("/normal-rates", business_date=day).json()["rates"] if x["fish_id"] == shop.fish[fish])


def preview(shop, jid, cash=0, upi=0, **remaining):
    r = shop.post(f"/journals/{jid}/close-preview", shop.close_body(remaining, cash, upi))
    assert r.status_code == 200, r.text
    return r.json()


def set_default(shop, fish, rate, eff="2026-11-01"):
    r = shop.put(f"/normal-rates/{shop.fish[fish]}", {"rate": rate, "effective_from": eff})
    assert r.status_code == 200, r.text
    return r.json()


def test_default_rate_day_override_precedence_and_history(shop):
    set_default(shop, "Rohu", 200, "2026-11-01")
    set_default(shop, "Rohu", 220, "2026-11-05")
    f = shop.fish["Rohu"]
    assert rate_of(shop, "2026-11-03")["rate"] == 200
    assert rate_of(shop, "2026-11-06")["rate"] == 220
    shop.put(f"/normal-rates/{f}/day/2026-11-06", {"rate": 250, "note": "festival"})
    r = rate_of(shop, "2026-11-06")
    assert (r["rate"], r["source"], r["is_carried_over"]) == (250, "day_override", False)
    r = rate_of(shop, "2026-11-07")
    assert (r["rate"], r["source"], r["is_carried_over"]) == (220, "default", True)  # carried over, flagged
    h = shop.get(f"/normal-rates/{f}/history").json()["history"]
    assert [(x["kind"], x["rate"]) for x in h] == [("day_override", 250), ("default", 220), ("default", 200)]
    shop.put(f"/normal-rates/{f}/day/2026-11-06", {"rate": 255})  # day rate edited: old value kept in audit log
    assert shop.get("/audit-log", entity="normal_day_rate").json()[0]["before"]["rate"] == 250


def test_missing_and_carried_rates_need_confirmation(shop):
    d = shop.get("/normal-rates", business_date="2026-11-02").json()
    assert sorted(d["needs_confirmation"]) == sorted(shop.fish.values())  # nothing set yet
    shop.put("/normal-rates/day/2026-11-02", {"rates": [{"fish_id": shop.fish[n], "rate": 100} for n in shop.fish]})
    d = shop.get("/normal-rates", business_date="2026-11-02").json()
    assert d["needs_confirmation"] == []


def test_bulk_day_rates_all_or_nothing(shop, client):
    r = shop.put("/normal-rates/day/2026-11-02", {"rates": [{"fish_id": shop.fish["Rohu"], "rate": 100}, {"fish_id": 999, "rate": 5}]})
    assert r.status_code == 404 and db_count(client, m.NormalDayRate) == 0


def test_rate_must_be_positive_and_fish_must_exist(shop):
    assert shop.put(f"/normal-rates/{shop.fish['Rohu']}", {"rate": 0}).status_code == 422
    assert shop.put("/normal-rates/999", {"rate": 5}).status_code == 404


def test_close_preview_value_and_difference_signs(shop):
    set_default(shop, "Rohu", 200)
    jid = day_with_walkins(shop)  # 10 kg Rohu, all to walk-ins -> value 2000
    p = preview(shop, jid, cash=1500, upi=300, Rohu=0)
    rec = p["reconciliation"]
    assert (rec["sales_value"], rec["cash_plus_upi"], rec["difference"]) == (2000, 1800, 200)  # positive: less money than sales
    assert rec["is_informational"] and rec["sales_value_complete"] and "sales_value - (cash + upi)" in rec["sign_convention"]
    assert p["sales_normal_customer"][0]["value"] == 2000 and p["stock"]["totals"]["normal_customer_value"] == 2000
    assert preview(shop, jid, cash=2100, upi=0, Rohu=0)["reconciliation"]["difference"] == -100  # negative
    assert preview(shop, jid, cash=2000, upi=0, Rohu=0)["reconciliation"]["difference"] == 0


def test_difference_never_blocks_closing_and_creates_no_receivable(shop):
    set_default(shop, "Rohu", 200)
    jid = day_with_walkins(shop)
    before = shop.get("/dashboard", business_date="2026-11-02").json()
    d = shop.close(jid, cash=1, upi=0, Rohu=0).json()  # huge difference, still closes
    assert d["status"] == "closed" and d["money_summary"]["reconciliation"]["difference"] == 1999
    after = shop.get("/dashboard", business_date="2026-11-02").json()
    assert (before["hotel_outstanding_total"], before["supplier_outstanding_total"]) == (after["hotel_outstanding_total"], after["supplier_outstanding_total"])


def test_missing_rate_is_flagged_not_guessed(shop):
    jid = day_with_walkins(shop)
    rec = preview(shop, jid, cash=0, Rohu=0)["reconciliation"]
    assert rec["sales_value_complete"] is False and rec["missing_rate_fish"][0]["fish_name"] == "Rohu"


def test_expenses_shown_separately_in_difference_after_expenses(shop):
    set_default(shop, "Rohu", 200)
    jid = day_with_walkins(shop)
    shop.post("/expenses", {"expense_date": "2026-11-02", "amount": 150, "category": "ice"})
    rec = preview(shop, jid, cash=1850, upi=0, Rohu=0)["reconciliation"]
    assert (rec["difference"], rec["expenses_total"], rec["difference_after_expenses"]) == (150, 150, 0)


def test_rates_are_frozen_when_the_day_closes(shop):
    set_default(shop, "Rohu", 200, "2026-11-01")
    jid = day_with_walkins(shop)
    shop.close(jid, cash=2000, upi=0, Rohu=0)
    set_default(shop, "Rohu", 999, "2026-11-01")  # even a back-dated change
    shop.put(f"/normal-rates/{shop.fish['Rohu']}/day/2026-11-02", {"rate": 5})
    d = shop.get(f"/journals/{jid}").json()
    assert row(d, "Rohu")["normal_rate"] == 200 and d["money_summary"]["reconciliation"]["sales_value"] == 2000


def test_reopen_and_reclose_takes_current_rates(shop):
    set_default(shop, "Rohu", 200, "2026-11-01")
    jid = day_with_walkins(shop)
    shop.close(jid, Rohu=0)
    set_default(shop, "Rohu", 300, "2026-11-02")
    shop.post(f"/journals/{jid}/reopen", {"confirm": True, "reason": "wrong remaining"})
    assert shop.close(jid, Rohu=0).json()["stock"]["rows"][0]["normal_rate"] == 300


def test_preview_is_read_only(shop, client):
    set_default(shop, "Rohu", 200)
    jid = day_with_walkins(shop)
    counts = lambda: [db_count(client, x) for x in (m.ClosingStock, m.AuditLog, m.JournalEvent, m.OpeningStock)]
    before = counts()
    preview(shop, jid, cash=5, Rohu=3)
    assert counts() == before and shop.get(f"/journals/{jid}").json()["status"] == "open"
    assert shop.get(f"/journals/{jid}").json()["stock"]["rows"][0]["remaining"] is None


def test_close_only_needs_introduced_fish_and_rejects_others(shop):
    jid = day_with_walkins(shop, rohu=5)
    r = shop.close(jid, Rohu=1, Katla=0)  # Katla was never introduced
    assert r.status_code == 422 and r.json()["code"] == "close_invalid"
    assert r.json()["errors"][0]["code"] == "fish_not_in_journal"
    r = shop.post(f"/journals/{jid}/close", {"stocks": [{"fish_id": shop.fish["Rohu"], "quantity": 1}] * 2, "cash_amount": 0, "upi_amount": 0})
    assert r.status_code == 422 and any("twice" in p for p in r.json()["detail"])
    assert shop.close(jid, Rohu=1).status_code == 200


def test_final_close_revalidates_even_after_a_good_preview(shop):
    jid = day_with_walkins(shop, rohu=5)
    assert preview(shop, jid, Rohu=5)["can_close"]
    shop.sell(jid, "Hotel A", "Rohu", 2)  # stock changed after the preview
    assert shop.close(jid, Rohu=5).status_code == 422
    assert shop.close(jid, Rohu=3).status_code == 200


def test_purchase_only_fish_must_be_closed_too(shop):
    jid = shop.start("2026-11-02")
    shop.buy(jid, "Supplier A", "Katla", 5, 100)
    assert shop.close(jid).status_code == 422
    assert shop.close(jid, Katla=2).status_code == 200
