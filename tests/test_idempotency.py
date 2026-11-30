import threading
import uuid

import pytest
from fastapi.testclient import TestClient

from app import models as m
from app.main import app
from tests.conftest import P, db_count


def key():
    return {"Idempotency-Key": uuid.uuid4().hex}


def _purchase(shop, jid):
    return {"journal_id": jid, "supplier_id": shop.sup["Supplier A"], "fish_id": shop.fish["Rohu"], "quantity": 2, "rate": 100}


def test_same_key_same_request_returns_original_and_creates_one_record(shop, client):
    jid = shop.start("2026-11-02")
    h = key()
    r1 = client.post(P + "/purchases", json=_purchase(shop, jid), headers=h)
    r2 = client.post(P + "/purchases", json=_purchase(shop, jid), headers=h)
    assert r1.status_code == r2.status_code == 201 and r1.json() == r2.json()
    assert r2.headers["idempotent-replay"] == "true" and "idempotent-replay" not in r1.headers
    assert db_count(client, m.Purchase) == 1


def test_same_key_different_payload_is_a_conflict(shop, client):
    jid = shop.start("2026-11-02")
    h = key()
    client.post(P + "/purchases", json=_purchase(shop, jid), headers=h)
    r = client.post(P + "/purchases", json={**_purchase(shop, jid), "quantity": 3}, headers=h)
    assert r.status_code == 409 and r.json()["code"] == "idempotency_key_reused"
    assert db_count(client, m.Purchase) == 1


def test_key_reused_on_another_endpoint_is_a_conflict(shop, client):
    jid = shop.start("2026-11-02")
    h = key()
    client.post(P + "/purchases", json=_purchase(shop, jid), headers=h)
    assert client.post(P + "/expenses", json={"amount": 5}, headers=h).status_code == 409


def test_without_key_identical_purchases_are_two_purchases(shop, client):
    jid = shop.start("2026-11-02")
    client.post(P + "/purchases", json=_purchase(shop, jid))
    client.post(P + "/purchases", json=_purchase(shop, jid))
    assert db_count(client, m.Purchase) == 2


def test_failed_request_does_not_burn_the_key(shop, client):
    jid = shop.start("2026-11-02")
    h = key()
    bad = {**_purchase(shop, jid), "paid_now": 500, "payment_mode": "cash"}
    assert client.post(P + "/purchases", json=bad, headers=h).status_code == 422
    # the failed attempt stored nothing, so the same key may be used for the corrected request
    assert client.post(P + "/purchases", json=_purchase(shop, jid), headers=h).status_code == 201
    assert db_count(client, m.Purchase) == 1


def test_batches_payments_expenses_savings_close_are_all_retry_safe(shop, client):
    jid = shop.start("2026-11-02")
    shop.opening(jid, Rohu=10)
    calls = [
        ("/purchases/batch", {"journal_id": jid, "supplier_id": shop.sup["Supplier A"], "paid_now": 0,
                              "items": [{"fish_id": shop.fish["Rohu"], "quantity": 1, "rate": 100}]}, m.PurchaseBill),
        ("/hotel-sales/batch", {"journal_id": jid, "hotel_id": shop.hotel["Hotel A"],
                                "items": [{"fish_id": shop.fish["Rohu"], "quantity": 1}]}, m.HotelSale),
        ("/hotel-payments", {"hotel_id": shop.hotel["Hotel A"], "amount": 10, "payment_mode": "cash"}, m.HotelPayment),
        ("/supplier-payments", {"supplier_id": shop.sup["Supplier A"], "amount": 10, "payment_mode": "cash"}, m.SupplierPayment),
        ("/expenses", {"amount": 25, "category": "ice"}, m.Expense),
        ("/savings", {"amount": 100}, m.SavingsEntry),
    ]
    for path, body, model in calls:
        h = key()
        a = client.post(P + path, json=body, headers=h)
        b = client.post(P + path, json=body, headers=h)
        assert a.status_code == 201 and b.status_code == 201 and a.json() == b.json(), path
        assert db_count(client, model) == 1, path
    h = key()
    body = shop.close_body(dict(Rohu=8), 10, 5)
    a = client.post(f"{P}/journals/{jid}/close", json=body, headers=h)
    b = client.post(f"{P}/journals/{jid}/close", json=body, headers=h)  # a plain retry would be 409 "closed"
    assert a.status_code == b.status_code == 200 and b.headers["idempotent-replay"] == "true"
    assert db_count(client, m.JournalEvent) == 2  # opened + closed, not closed twice


def test_opening_stock_and_journal_creation_replay(shop, client):
    h = key()
    a = client.post(P + "/journals", json={"business_date": "2026-11-02"}, headers=h)
    b = client.post(P + "/journals", json={"business_date": "2026-11-02"}, headers=h)
    assert a.status_code == b.status_code == 201 and a.json()["id"] == b.json()["id"]
    assert client.post(P + "/journals", json={"business_date": "2026-11-02"}).status_code == 409  # no key: real duplicate


def test_bad_key_format_is_rejected(shop, client):
    r = client.post(P + "/expenses", json={"amount": 5}, headers={"Idempotency-Key": "x"})
    assert r.status_code == 422 and r.json()["code"] == "invalid_idempotency_key"


def test_delete_with_key_replays_204(shop, client):
    e = client.post(P + "/expenses", json={"amount": 5}).json()["id"]
    h = key()
    assert client.delete(f"{P}/expenses/{e}", headers=h).status_code == 204
    assert client.delete(f"{P}/expenses/{e}", headers=h).status_code == 204  # replay, not 404
    assert client.delete(f"{P}/expenses/{e}").status_code == 404


@pytest.mark.filedb
def test_concurrent_identical_requests_create_exactly_one_record(shop, client):
    """Two phones (or a retry racing the original) send the same key at the same moment."""
    jid = shop.start("2026-11-02")
    h, body, results = key(), _purchase(shop, jid), []

    def go():
        c = TestClient(app)  # own client; lifespan not started
        results.append(c.post(P + "/purchases", json=body, headers=h).status_code)

    ts = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results) == [201] * 4, results
    assert db_count(client, m.Purchase) == 1


@pytest.mark.filedb
def test_concurrent_sales_cannot_oversell(shop, client):
    jid = shop.start("2026-11-02")
    shop.opening(jid, Rohu=10)
    body = {"journal_id": jid, "hotel_id": shop.hotel["Hotel A"], "fish_id": shop.fish["Rohu"], "quantity": 6}
    results = []

    def go():
        c = TestClient(app)
        results.append(c.post(P + "/hotel-sales", json=body).status_code)

    ts = [threading.Thread(target=go) for _ in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results) == [201, 422, 422], results
