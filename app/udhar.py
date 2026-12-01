"""Udhar: credit given to a person, paid back later (in parts or at once).
Separate from hotel/supplier ledgers, sales and expenses. Appears in the money of the day it was given."""
import datetime as dt
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import audit
from . import models as m
from .errors import invalid, not_found
from .numbers import ZERO, money


def _paid(u: m.UdharEntry) -> object:
    return money(sum((money(p.amount) for p in u.payments), ZERO))


def payment_out(p: m.UdharPayment) -> dict:
    return dict(id=p.id, udhar_id=p.udhar_id, person_name=p.udhar.person_name, amount=money(p.amount),
                payment_mode=p.payment_mode, payment_date=p.payment_date, note=p.note, created_at=p.created_at)


def udhar_out(u: m.UdharEntry) -> dict:
    paid = _paid(u)
    outstanding = money(money(u.amount) - paid)
    cleared_on = max((p.payment_date for p in u.payments), default=None) if outstanding == 0 else None
    return dict(id=u.id, person_name=u.person_name, phone=u.phone, entry_date=u.entry_date, amount=money(u.amount),
                paid=paid, outstanding=outstanding, status="cleared" if outstanding == 0 else "open",
                cleared_on=cleared_on, note=u.note, payments=[payment_out(p) for p in u.payments],
                created_at=u.created_at)


def get(db: Session, udhar_id: int, lock: bool = False) -> m.UdharEntry:
    u = db.get(m.UdharEntry, udhar_id, with_for_update=True) if lock else db.get(m.UdharEntry, udhar_id)
    if u is None:
        raise not_found("Udhar", udhar_id)
    return u


def get_payment(db: Session, payment_id: int) -> m.UdharPayment:
    p = db.get(m.UdharPayment, payment_id)
    if p is None:
        raise not_found("Udhar payment", payment_id)
    return p


def create(db: Session, data) -> m.UdharEntry:
    u = m.UdharEntry(person_name=data.person_name, phone=(data.phone or "").strip() or None,
                     entry_date=data.entry_date, amount=money(data.amount), note=(data.note or "").strip() or None)
    db.add(u)
    db.flush()
    return u


def _assert_paid_within_amount(u: m.UdharEntry):
    db_paid, amt = _paid(u), money(u.amount)
    if db_paid > amt:
        raise invalid(f"Paid back ({db_paid}) cannot be more than the udhar amount ({amt})", "overpayment",
                      errors=[dict(field="amount", message=f"cannot exceed {amt}", paid=db_paid)])


def update(db: Session, u: m.UdharEntry, data):
    u = get(db, u.id, lock=True)
    before = udhar_out(u)
    sent = data.model_fields_set
    if "person_name" in sent and data.person_name is not None:
        name = data.person_name.strip()
        if not name:
            raise invalid("person_name must not be empty")
        u.person_name = name
    if "phone" in sent:
        u.phone = (data.phone or "").strip() or None
    if "entry_date" in sent and data.entry_date is not None:
        u.entry_date = data.entry_date
    if "amount" in sent and data.amount is not None:
        u.amount = money(data.amount)
    if "note" in sent:
        u.note = (data.note or "").strip() or None
    db.flush()
    db.expire(u, ["payments"])
    _assert_paid_within_amount(u)
    audit.record(db, "udhar", u.id, "update", data.reason, before, udhar_out(u))


def delete(db: Session, u: m.UdharEntry, reason: Optional[str]):
    audit.record(db, "udhar", u.id, "delete", reason, udhar_out(u))
    db.delete(u)
    db.flush()


def add_payment(db: Session, udhar_id: int, data) -> m.UdharPayment:
    u = get(db, udhar_id, lock=True)  # lock: two phones cannot both pay the last rupees
    outstanding = money(money(u.amount) - _paid(u))
    if money(data.amount) > outstanding:
        raise invalid(f"Payment {money(data.amount)} is more than the remaining udhar {outstanding} of {u.person_name}",
                      "overpayment", errors=[dict(field="amount", message=f"cannot exceed {outstanding}",
                                                  outstanding=outstanding)])
    p = m.UdharPayment(udhar_id=u.id, amount=money(data.amount), payment_mode=data.payment_mode.value,
                       payment_date=data.payment_date, note=(data.note or "").strip() or None)
    db.add(p)
    db.flush()
    db.expire(u, ["payments"])
    return p


def settle(db: Session, udhar_id: int, data) -> m.UdharEntry:
    """Pay everything that is left. The udhar becomes 'cleared'."""
    u = get(db, udhar_id, lock=True)
    outstanding = money(money(u.amount) - _paid(u))
    if outstanding == 0:
        raise invalid("This udhar is already cleared", "already_cleared")
    db.add(m.UdharPayment(udhar_id=u.id, amount=outstanding, payment_mode=data.payment_mode.value,
                          payment_date=data.payment_date, note=(data.note or "").strip() or None))
    db.flush()
    db.expire(u, ["payments"])
    return u


def update_payment(db: Session, p: m.UdharPayment, data):
    u = get(db, p.udhar_id, lock=True)
    before = payment_out(p)
    sent = data.model_fields_set
    if "amount" in sent and data.amount is not None:
        p.amount = money(data.amount)
    if "payment_mode" in sent and data.payment_mode is not None:
        p.payment_mode = data.payment_mode.value
    if "payment_date" in sent and data.payment_date is not None:
        p.payment_date = data.payment_date
    if "note" in sent:
        p.note = (data.note or "").strip() or None
    db.flush()
    db.expire(u, ["payments"])
    _assert_paid_within_amount(u)
    audit.record(db, "udhar_payment", p.id, "update", data.reason, before, payment_out(p))


def delete_payment(db: Session, p: m.UdharPayment, reason: Optional[str]):
    u = get(db, p.udhar_id, lock=True)
    audit.record(db, "udhar_payment", p.id, "delete", reason, payment_out(p))
    db.delete(p)
    db.flush()
    db.expire(u, ["payments"])


def list_entries(db: Session, status: str = "all", person: Optional[str] = None,
                 from_date: Optional[dt.date] = None, to_date: Optional[dt.date] = None) -> dict:
    q = select(m.UdharEntry).order_by(m.UdharEntry.entry_date.desc(), m.UdharEntry.id.desc())
    if person:
        q = q.where(func.lower(m.UdharEntry.person_name) == person.strip().lower())
    if from_date:
        q = q.where(m.UdharEntry.entry_date >= from_date)
    if to_date:
        q = q.where(m.UdharEntry.entry_date <= to_date)
    rows = [udhar_out(u) for u in db.scalars(q)]
    if status in ("open", "cleared"):
        rows = [r for r in rows if r["status"] == status]
    given = money(sum((r["amount"] for r in rows), ZERO))
    paid = money(sum((r["paid"] for r in rows), ZERO))
    return dict(entries=rows, total_given=given, total_paid=paid, total_outstanding=money(given - paid))


def people(db: Session, only_open: bool = True) -> list[dict]:
    """One row per person (name compared without case). Handy for autocomplete and the 'who owes me' screen."""
    by: dict[str, dict] = {}
    for u in db.scalars(select(m.UdharEntry).order_by(m.UdharEntry.entry_date, m.UdharEntry.id)):
        o = udhar_out(u)
        key = u.person_name.strip().lower()
        r = by.setdefault(key, dict(person_name=u.person_name, phone=u.phone, total_given=ZERO, total_paid=ZERO,
                                    outstanding=ZERO, open_count=0, last_entry_date=u.entry_date))
        r["person_name"], r["phone"] = u.person_name, u.phone or r["phone"]  # newest spelling wins
        r["total_given"] += o["amount"]
        r["total_paid"] += o["paid"]
        r["outstanding"] += o["outstanding"]
        r["open_count"] += 1 if o["status"] == "open" else 0
        r["last_entry_date"] = max(r["last_entry_date"], u.entry_date)
    out = [dict(r, total_given=money(r["total_given"]), total_paid=money(r["total_paid"]),
                outstanding=money(r["outstanding"])) for r in by.values()]
    if only_open:
        out = [r for r in out if r["outstanding"] > 0]
    return sorted(out, key=lambda r: (-r["outstanding"], r["person_name"].lower()))


def outstanding_total(db: Session) -> object:
    given = db.scalar(select(func.sum(m.UdharEntry.amount)))
    paid = db.scalar(select(func.sum(m.UdharPayment.amount)))
    return money(money(given) - money(paid))


def for_day(db: Session, d: dt.date) -> dict:
    given = [udhar_out(u) for u in db.scalars(select(m.UdharEntry).where(m.UdharEntry.entry_date == d).order_by(m.UdharEntry.id))]
    received = [payment_out(p) for p in db.scalars(
        select(m.UdharPayment).where(m.UdharPayment.payment_date == d).order_by(m.UdharPayment.id))]
    return dict(given=given, received=received,
                given_total=money(sum((g["amount"] for g in given), ZERO)),
                received_total=money(sum((r["amount"] for r in received), ZERO)),
                outstanding_total=outstanding_total(db))
