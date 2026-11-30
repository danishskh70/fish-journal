from app import models as m
from tests.conftest import P, db_count


def give(shop, name="Ramesh", amount=500, day="2026-11-02", **kw):
    r = shop.post("/udhar", {"person_name": name, "amount": amount, "entry_date": day, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_give_udhar_and_clear_with_settle(shop):
    u = give(shop, note="fish for function", phone="9999999999")
    assert (u["outstanding"], u["status"], u["paid"], u["cleared_on"]) == (500, "open", 0, None)
    r = shop.post(f"/udhar/{u['id']}/settle", {"payment_mode": "cash", "payment_date": "2026-11-05"})
    assert r.status_code == 200
    c = r.json()
    assert (c["outstanding"], c["status"], c["paid"], c["cleared_on"]) == (0, "cleared", 500, "2026-11-05")
    assert shop.post(f"/udhar/{u['id']}/settle", {"payment_mode": "cash"}).json()["code"] == "already_cleared"
    assert shop.get("/udhar", status="open").json()["entries"] == []
    assert len(shop.get("/udhar", status="cleared").json()["entries"]) == 1


def test_part_payments_then_clear_and_overpayment_refused(shop):
    u = give(shop)
    r = shop.post(f"/udhar/{u['id']}/payments", {"amount": 200, "payment_mode": "upi", "payment_date": "2026-11-03"})
    assert r.status_code == 201 and (r.json()["outstanding"], r.json()["status"]) == (300, "open")
    over = shop.post(f"/udhar/{u['id']}/payments", {"amount": 301, "payment_mode": "cash"})
    assert over.status_code == 422 and over.json()["code"] == "overpayment" and over.json()["errors"][0]["outstanding"] == 300
    r = shop.post(f"/udhar/{u['id']}/payments", {"amount": 300, "payment_mode": "cash", "payment_date": "2026-11-04"})
    assert r.json()["status"] == "cleared" and r.json()["cleared_on"] == "2026-11-04" and len(r.json()["payments"]) == 2


def test_undo_payment_reopens_and_edit_cannot_go_below_paid(shop):
    u = give(shop)
    shop.post(f"/udhar/{u['id']}/settle", {"payment_mode": "cash"})
    pid = shop.get(f"/udhar/{u['id']}").json()["payments"][0]["id"]
    assert shop.c.put(f"{P}/udhar/{u['id']}", json={"amount": 400}).status_code == 422  # 500 already paid
    assert shop.c.delete(f"{P}/udhar-payments/{pid}", params={"reason": "wrong entry"}).status_code == 204
    d = shop.get(f"/udhar/{u['id']}").json()
    assert (d["status"], d["outstanding"]) == ("open", 500)
    assert shop.c.put(f"{P}/udhar/{u['id']}", json={"amount": 400, "reason": "agreed less"}).json()["outstanding"] == 400
    log = shop.get("/audit-log", entity="udhar_payment").json()
    assert log[0]["action"] == "delete" and log[0]["reason"] == "wrong entry"


def test_people_summary_groups_names_without_case(shop):
    give(shop, "Ramesh", 500)
    give(shop, "ramesh", 300, day="2026-11-03")
    g = give(shop, "Suresh", 1000)
    shop.post(f"/udhar/{g['id']}/settle", {"payment_mode": "cash"})
    p = shop.get("/udhar/people").json()
    assert [(x["person_name"].lower(), x["outstanding"], x["open_count"]) for x in p] == [("ramesh", 800, 2)]
    assert len(shop.get("/udhar/people", only_open="false").json()) == 2
    assert shop.get("/udhar", person="RAMESH").json()["total_outstanding"] == 800
    assert shop.get("/dashboard", business_date="2026-11-02").json()["udhar_outstanding_total"] == 800


def test_udhar_shows_in_the_money_of_its_day_and_in_reconciliation(shop):
    shop.put(f"/normal-rates/{shop.fish['Rohu']}", {"rate": 200, "effective_from": "2026-11-01"})
    jid = shop.start("2026-11-02")
    shop.opening(jid, Rohu=10)  # 10 kg to walk-ins -> sales value 2000
    give(shop, "Ramesh", 500, day="2026-11-02")  # credit given today: that money was not received
    old = give(shop, "Suresh", 300, day="2026-10-20")
    shop.post(f"/udhar/{old['id']}/payments", {"amount": 100, "payment_mode": "cash", "payment_date": "2026-11-02"})  # old udhar paid back today
    shop.post("/expenses", {"expense_date": "2026-11-02", "amount": 150})
    # expected cash+upi = 2000 - 150 expenses - 500 given + 100 received = 1450
    p = shop.post(f"/journals/{jid}/close-preview", shop.close_body(dict(Rohu=0), 1450, 0)).json()
    rec = p["reconciliation"]
    assert (rec["udhar_given_total"], rec["udhar_received_total"], rec["difference"]) == (500, 100, 550)
    assert rec["difference_adjusted"] == 0
    d = shop.close(jid, cash=1450, upi=0, Rohu=0).json()
    assert d["money_summary"]["udhar_given_total"] == 500 and d["money_summary"]["udhar_received_total"] == 100
    assert d["money_summary"]["reconciliation"]["difference_adjusted"] == 0
    assert [g["person_name"] for g in d["udhar"]["given"]] == ["Ramesh"] and d["udhar"]["outstanding_total"] == 700
    assert d["udhar"]["received"][0]["person_name"] == "Suresh"


def test_udhar_validation_retry_and_delete(shop, client):
    assert shop.post("/udhar", {"person_name": "  ", "amount": 5}).status_code == 422
    assert shop.post("/udhar", {"person_name": "A", "amount": 0}).status_code == 422
    h = {"Idempotency-Key": "udhar-key-0001"}
    a = client.post(P + "/udhar", json={"person_name": "Ramesh", "amount": 50}, headers=h)
    b = client.post(P + "/udhar", json={"person_name": "Ramesh", "amount": 50}, headers=h)
    assert a.json() == b.json() and db_count(client, m.UdharEntry) == 1
    uid = a.json()["id"]
    shop.post(f"/udhar/{uid}/payments", {"amount": 10, "payment_mode": "cash"})
    assert shop.c.delete(f"{P}/udhar/{uid}", params={"reason": "mistake"}).status_code == 204
    assert (db_count(client, m.UdharEntry), db_count(client, m.UdharPayment)) == (0, 0)
    assert shop.get("/audit-log", entity="udhar").json()[0]["reason"] == "mistake"
