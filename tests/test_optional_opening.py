from app import models as m
from tests.conftest import db_count, row, sug


def test_new_journal_creates_no_opening_rows(shop, client):
    shop.start("2026-11-02")
    assert db_count(client, m.OpeningStock) == 0


def test_partial_opening_and_explicit_zero_are_kept_omitted_stays_absent(shop, client):
    jid = shop.start("2026-11-02")
    d = shop.opening(jid, Rohu=0, Katla=4)
    names = [r["fish_name"] for r in d["stock"]["rows"]]
    assert names == ["Katla", "Rohu"]  # Pomfret omitted: absent, NOT zero
    assert row(d, "Rohu")["opening_quantity"] == 0 and row(d, "Rohu")["opening_confirmed"]
    assert db_count(client, m.OpeningStock) == 2


def test_skipping_opening_is_valid_and_needs_no_request(shop):
    jid = shop.start("2026-11-02")
    d = shop.close(jid, cash=0, upi=0).json()  # nothing introduced: stocks [] is fine
    assert d["status"] == "closed" and d["stock"]["rows"] == []


def test_purchase_only_fish_has_effective_opening_zero(shop):
    jid = shop.start("2026-11-02")
    assert shop.buy(jid, "Supplier A", "Rohu", 10, 100).status_code == 201
    r = row(shop.get(f"/journals/{jid}").json(), "Rohu")
    assert (r["opening_quantity"], r["available"], r["opening_source"], r["opening_confirmed"]) == (0, 10, "purchase_only", False)


def test_purchase_does_not_create_placeholder_opening_rows(shop, client):
    jid = shop.start("2026-11-02")
    shop.buy(jid, "Supplier A", "Rohu", 10, 100)
    assert db_count(client, m.OpeningStock) == 0


def test_legacy_unconfirmed_rows_are_kept_but_not_stock(shop, client):
    jid = shop.start("2026-11-02")
    with client.session_factory() as db:
        for fid in shop.fish.values():
            db.add(m.OpeningStock(journal_id=jid, fish_id=fid, quantity=None, confirmed=False))
        db.commit()
    d = shop.get(f"/journals/{jid}").json()
    assert d["stock"]["rows"] == []
    assert db_count(client, m.OpeningStock) == 3  # preserved, never deleted
    assert shop.sell(jid, "Hotel A", "Rohu", 1).status_code == 422  # legacy row is not stock


def test_suggestions_are_separate_and_can_be_accepted_without_typing(shop):
    shop.day("2026-11-01", dict(Rohu=8, Katla=6, Pomfret=0), dict(Rohu=8, Katla=6, Pomfret=0))
    jid = shop.start("2026-11-02")
    d = shop.get(f"/journals/{jid}").json()
    assert d["stock"]["rows"] == [] and sug(d, "Rohu") == 8
    assert shop.get(f"/journals/{jid}/opening-suggestions").json()["items"][0]["confirmed"] is False
    d = shop.put(f"/journals/{jid}/opening-stock", {"accept_all_suggestions": True}).json()
    assert [(r["fish_name"], r["opening_quantity"]) for r in d["stock"]["rows"]] == [("Katla", 6), ("Pomfret", 0), ("Rohu", 8)]
    # one fish typed, the rest accepted
    j3 = shop.close(jid, Rohu=8, Katla=6, Pomfret=0).json()["id"]
    j4 = shop.start("2026-11-03")
    d = shop.put(f"/journals/{j4}/opening-stock", {"accept_all_suggestions": True, "items": [{"fish_id": shop.fish["Rohu"], "quantity": 7}]}).json()
    assert row(d, "Rohu")["opening_quantity"] == 7 and row(d, "Katla")["opening_quantity"] == 6 and j3 == jid


def test_accept_all_without_any_suggestion_is_refused(shop):
    jid = shop.start("2026-11-02")
    assert shop.put(f"/journals/{jid}/opening-stock", {"accept_all_suggestions": True}).status_code == 422


def test_opening_row_can_be_removed_but_not_below_sold(shop):
    jid = shop.start("2026-11-02")
    shop.opening(jid, Rohu=5, Katla=3)
    assert shop.sell(jid, "Hotel A", "Rohu", 4).status_code == 201
    r = shop.c.delete(f"/api/v1/journals/{jid}/opening-stock/{shop.fish['Rohu']}")
    assert r.status_code == 422 and r.json()["code"] == "insufficient_stock"
    r = shop.c.delete(f"/api/v1/journals/{jid}/opening-stock/{shop.fish['Katla']}")
    assert r.status_code == 200 and [x["fish_name"] for x in r.json()["stock"]["rows"]] == ["Rohu"]
    r = shop.put(f"/journals/{jid}/opening-stock", {"items": [{"fish_id": shop.fish["Rohu"], "quantity": 2}]})
    assert r.status_code == 422  # lowering opening below what hotels already took
