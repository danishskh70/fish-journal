"""Daily expenses and the owner's savings account. Neither is part of purchases, sales or supplier/hotel payments."""
import datetime as dt
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import audit
from . import models as m
from .errors import not_found
from .numbers import ZERO, money


def expense_out(e: m.Expense) -> dict:
    return dict(id=e.id, expense_date=e.expense_date, amount=money(e.amount), category=e.category,
                description=e.description, payment_mode=e.payment_mode, note=e.note,
                created_at=e.created_at, updated_at=e.updated_at)


def savings_out(x: m.SavingsEntry) -> dict:
    return dict(id=x.id, entry_date=x.entry_date, entry_type=x.entry_type, amount=money(x.amount),
                payment_mode=x.payment_mode, note=x.note, created_at=x.created_at, updated_at=x.updated_at)


# ---------- expenses ----------
def get_expense(db: Session, expense_id: int) -> m.Expense:
    e = db.get(m.Expense, expense_id)
    if e is None:
        raise not_found("Expense", expense_id)
    return e


def create_expense(db: Session, data) -> m.Expense:
    e = m.Expense(expense_date=data.expense_date, amount=money(data.amount), category=data.category,
                  description=data.description, payment_mode=data.payment_mode.value if data.payment_mode else None,
                  note=data.note)
    db.add(e)
    db.flush()
    return e


def update_expense(db: Session, e: m.Expense, data):
    before = expense_out(e)
    sent = data.model_fields_set
    if "expense_date" in sent and data.expense_date is not None:
        e.expense_date = data.expense_date
    if "amount" in sent and data.amount is not None:
        e.amount = money(data.amount)
    for f in ("category", "description", "note"):
        if f in sent:
            setattr(e, f, (getattr(data, f) or "").strip() or None)
    if "payment_mode" in sent:
        e.payment_mode = data.payment_mode.value if data.payment_mode else None
    db.flush()
    audit.record(db, "expense", e.id, "update", data.reason, before, expense_out(e))


def delete_expense(db: Session, e: m.Expense, reason: Optional[str]):
    audit.record(db, "expense", e.id, "delete", reason, expense_out(e))
    db.delete(e)
    db.flush()


def list_expenses(db: Session, from_date=None, to_date=None) -> dict:
    q = select(m.Expense).order_by(m.Expense.expense_date.desc(), m.Expense.id.desc())
    if from_date:
        q = q.where(m.Expense.expense_date >= from_date)
    if to_date:
        q = q.where(m.Expense.expense_date <= to_date)
    entries = [expense_out(e) for e in db.scalars(q)]
    return dict(entries=entries, total=money(sum((e["amount"] for e in entries), ZERO)))


def expenses_total(db: Session, d: dt.date):
    return money(db.scalar(select(func.sum(m.Expense.amount)).where(m.Expense.expense_date == d)))


# ---------- savings ----------
def get_savings(db: Session, entry_id: int) -> m.SavingsEntry:
    x = db.get(m.SavingsEntry, entry_id)
    if x is None:
        raise not_found("Savings entry", entry_id)
    return x


def create_savings(db: Session, data) -> m.SavingsEntry:
    x = m.SavingsEntry(entry_date=data.entry_date, entry_type=data.entry_type.value, amount=money(data.amount),
                       payment_mode=data.payment_mode.value if data.payment_mode else None, note=data.note)
    db.add(x)
    db.flush()
    return x


def update_savings(db: Session, x: m.SavingsEntry, data):
    before = savings_out(x)
    sent = data.model_fields_set
    if "entry_date" in sent and data.entry_date is not None:
        x.entry_date = data.entry_date
    if "entry_type" in sent and data.entry_type is not None:
        x.entry_type = data.entry_type.value
    if "amount" in sent and data.amount is not None:
        x.amount = money(data.amount)
    if "payment_mode" in sent:
        x.payment_mode = data.payment_mode.value if data.payment_mode else None
    if "note" in sent:
        x.note = (data.note or "").strip() or None
    db.flush()
    audit.record(db, "savings", x.id, "update", data.reason, before, savings_out(x))


def delete_savings(db: Session, x: m.SavingsEntry, reason: Optional[str]):
    audit.record(db, "savings", x.id, "delete", reason, savings_out(x))
    db.delete(x)
    db.flush()


def _sum_type(db: Session, entry_type: str, gte=None, lte=None):
    q = select(func.sum(m.SavingsEntry.amount)).where(m.SavingsEntry.entry_type == entry_type)
    if gte:
        q = q.where(m.SavingsEntry.entry_date >= gte)
    if lte:
        q = q.where(m.SavingsEntry.entry_date <= lte)
    return money(db.scalar(q))


def savings_balance(db: Session, upto: Optional[dt.date] = None):
    return money(_sum_type(db, "deposit", lte=upto) - _sum_type(db, "withdrawal", lte=upto))


def list_savings(db: Session, from_date=None, to_date=None) -> dict:
    q = select(m.SavingsEntry).order_by(m.SavingsEntry.entry_date.desc(), m.SavingsEntry.id.desc())
    if from_date:
        q = q.where(m.SavingsEntry.entry_date >= from_date)
    if to_date:
        q = q.where(m.SavingsEntry.entry_date <= to_date)
    entries = [savings_out(x) for x in db.scalars(q)]
    return dict(entries=entries,
                deposits_total=_sum_type(db, "deposit", from_date, to_date),
                withdrawals_total=_sum_type(db, "withdrawal", from_date, to_date),
                balance=savings_balance(db, to_date))
