"""All business logic. Routers stay thin."""
import calendar
import datetime as dt
import uuid
from decimal import Decimal
from typing import Optional

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import audit, money_records, rates, udhar
from . import models as m
from . import schemas as s
from .config import settings
from .errors import AppError, conflict, invalid, not_found  # noqa: F401  (re-exported for routers)
from .numbers import ZERO, D, money, qty  # noqa: F401
from .timeutil import utcnow

HTTPException = AppError  # routers used svc.HTTPException


def get_or_404(db: Session, model, id_: int, label: str, lock: bool = False):
    obj = db.get(model, id_, with_for_update=True) if lock else db.get(model, id_)
    if obj is None:
        raise not_found(label, id_)
    return obj


def check_unique_name(db: Session, model, name: str, exclude_id: Optional[int] = None):
    q = select(model).where(func.lower(model.name) == name.lower())
    if exclude_id is not None:
        q = q.where(model.id != exclude_id)
    if db.scalar(q) is not None:
        raise conflict(f"'{name}' already exists", "duplicate_name")


def clean(text: Optional[str]) -> Optional[str]:
    return (text or "").strip() or None


# =====================================================================================
# journal state
# =====================================================================================
def require_open(journal: m.Journal):
    if journal.status != "open":
        raise conflict("Journal is closed and read-only. Reopen it (with confirmation) to make corrections.",
                       "journal_closed")


def lock_journal(db: Session, journal_id: int) -> m.Journal:
    """Load a journal and take a row lock, so two requests cannot both pass a stock check."""
    return get_or_404(db, m.Journal, journal_id, "Journal", lock=True)


def open_journals(db: Session) -> list[m.Journal]:
    return db.scalars(select(m.Journal).where(m.Journal.status == "open").order_by(m.Journal.business_date)).all()


def previous_journal(db: Session, journal: m.Journal) -> Optional[m.Journal]:
    return db.scalars(
        select(m.Journal).where(m.Journal.business_date < journal.business_date).order_by(m.Journal.business_date.desc())
    ).first()


def previous_closing_map(db: Session, journal: m.Journal) -> Optional[dict]:
    """Closing stock of the latest earlier journal. None = no suggestion available
    (first journal, or the previous journal is not closed / is reopened)."""
    prev = previous_journal(db, journal)
    if prev is None or prev.status != "closed":
        return None
    return {c.fish_id: D(c.quantity) for c in prev.closings}


def create_journal(db: Session, business_date: dt.date, note: Optional[str] = None) -> m.Journal:
    existing = db.scalar(select(m.Journal).where(m.Journal.business_date == business_date))
    if existing is not None:
        raise conflict(f"A journal already exists for {business_date}", "journal_exists",
                       extra={"journal": dict(id=existing.id, business_date=existing.business_date,
                                              status=existing.status)})
    older = [j for j in open_journals(db) if j.business_date < business_date]
    if older:  # deterministic: the OLDEST open day is reported first; all are listed
        first = older[0]
        raise conflict(
            f"The journal for {first.business_date} is still open. Close it before starting {business_date}.",
            "older_open_journal",
            extra={"open_journal": dict(id=first.id, business_date=first.business_date),
                   "open_journals": [dict(id=j.id, business_date=j.business_date) for j in older]})
    j = m.Journal(business_date=business_date, status="open", note=clean(note))
    db.add(j)
    db.flush()
    db.add(m.JournalEvent(journal_id=j.id, event="opened"))
    db.flush()
    return j  # NO opening-stock rows are created: opening stock is optional


# =====================================================================================
# stock
# =====================================================================================
def _sum_by_fish(db: Session, model, journal_id: int) -> dict:
    rows = db.execute(
        select(model.fish_id, func.sum(model.quantity)).where(model.journal_id == journal_id).group_by(model.fish_id)
    ).all()
    return {fid: qty(v) for fid, v in rows}


def confirmed_openings(db: Session, journal_id: int) -> dict:
    rows = db.scalars(select(m.OpeningStock).where(m.OpeningStock.journal_id == journal_id,
                                                   m.OpeningStock.confirmed.is_(True))).all()
    return {o.fish_id: qty(o.quantity) for o in rows if o.quantity is not None}


def introduced_fish_ids(db: Session, journal: m.Journal) -> set[int]:
    """Fish that are part of this day's stock: confirmed opening (even 0) or bought today.
    (Legacy data: also fish already sold / already closed, so old records stay visible.)"""
    ids = set(confirmed_openings(db, journal.id))
    ids |= set(_sum_by_fish(db, m.Purchase, journal.id))
    ids |= set(_sum_by_fish(db, m.HotelSale, journal.id))
    if journal.status == "closed":
        ids |= {c.fish_id for c in journal.closings}
    return ids


def _fish_name(db: Session, fish_id: int) -> str:
    f = db.get(m.Fish, fish_id)
    return f.name if f else f"fish {fish_id}"


def available_to_sell(db: Session, journal_id: int, fish_id: int, exclude_sale_ids: tuple = ()) -> Decimal:
    """confirmed opening + purchased - hotel sales (other than `exclude_sale_ids`)."""
    opening = confirmed_openings(db, journal_id).get(fish_id, ZERO)
    bought = _sum_by_fish(db, m.Purchase, journal_id).get(fish_id, ZERO)
    q = select(func.sum(m.HotelSale.quantity)).where(m.HotelSale.journal_id == journal_id, m.HotelSale.fish_id == fish_id)
    if exclude_sale_ids:
        q = q.where(m.HotelSale.id.not_in(exclude_sale_ids))
    return qty(opening + bought - qty(db.scalar(q)))


def assert_stock_ok(db: Session, journal: m.Journal, fish_ids):
    """Safety net after any change: hotel sales never exceed opening + purchases for the touched fish."""
    opening = confirmed_openings(db, journal.id)
    bought = _sum_by_fish(db, m.Purchase, journal.id)
    sold = _sum_by_fish(db, m.HotelSale, journal.id)
    errs = []
    for fid in sorted({f for f in fish_ids if f is not None}):
        avail = qty(opening.get(fid, ZERO) + bought.get(fid, ZERO))
        if sold.get(fid, ZERO) > avail:
            name = _fish_name(db, fid)
            errs.append(dict(fish_id=fid, field="quantity", available=avail, sold=sold[fid],
                             message=f"{name}: stock would be {avail} kg but {sold[fid]} kg is sold to hotels"))
    if errs:
        raise invalid(errs[0]["message"], "insufficient_stock", errors=errs)


def build_stock(db: Session, journal: m.Journal, closing_override: Optional[dict] = None) -> dict:
    prev = previous_closing_map(db, journal)
    opening = confirmed_openings(db, journal.id)
    purchased = _sum_by_fish(db, m.Purchase, journal.id)
    sold = _sum_by_fish(db, m.HotelSale, journal.id)
    snapshot = None
    if closing_override is not None:
        closing = {k: qty(v) for k, v in closing_override.items()}
    elif journal.status == "closed":
        closing = {c.fish_id: qty(c.quantity) for c in journal.closings}
        snapshot = {c.fish_id: c for c in journal.closings}  # frozen rates from the day it was closed
    else:
        closing = None
    live_rates = rates.rates_for_date(db, journal.business_date) if (closing is not None and snapshot is None) else {}

    ids = introduced_fish_ids(db, journal)
    fish = {f.id: f for f in db.scalars(select(m.Fish).where(m.Fish.id.in_(ids)))} if ids else {}
    rows = []
    for fid in sorted(ids, key=lambda i: fish[i].name.lower() if i in fish else ""):
        if fid not in fish:
            continue
        p, h = purchased.get(fid, qty(0)), sold.get(fid, qty(0))
        confirmed = fid in opening
        op = opening.get(fid, qty(0))
        source = "confirmed" if confirmed else ("purchase_only" if p > 0 else "legacy")
        available = qty(op + p)
        remaining = closing.get(fid) if closing is not None else None
        normal = qty(available - h - remaining) if remaining is not None else None
        current = remaining if remaining is not None else qty(available - h)
        suggested = None if prev is None else qty(prev.get(fid, ZERO))
        rate = rsrc = value = None
        if normal is not None:
            if snapshot is not None:
                c = snapshot.get(fid)
                rate = money(c.normal_rate) if (c is not None and c.normal_rate is not None) else None
                rsrc = (c.rate_source if c is not None and c.rate_source else "none")
            else:
                info = live_rates.get(fid) or rates.NONE
                rate, rsrc = info.rate, info.source
            value = money(normal * rate) if rate is not None else (money(0) if normal == 0 else None)
        rows.append(dict(
            fish_id=fid, fish_name=fish[fid].name, previous_closing=suggested, suggested_opening=suggested,
            opening_quantity=op, opening_confirmed=confirmed, opening_source=source, purchased=p, available=available,
            hotel_sold=h, normal_customer=normal, remaining=remaining, current_stock=current,
            normal_rate=rate, normal_rate_source=rsrc, normal_customer_value=value,
        ))
    keys = ["previous_closing", "opening_quantity", "purchased", "available", "hotel_sold", "normal_customer", "remaining"]
    totals = {k: _total(rows, k) for k in keys}
    vals = [r["normal_customer_value"] for r in rows if r["normal_customer"] is not None]
    totals["normal_customer_value"] = money(sum((v for v in vals if v is not None), ZERO)) if closing is not None else None
    return {"rows": rows, "totals": totals}


def _total(rows: list, key: str):
    vals = [r[key] for r in rows]
    if not vals:
        return qty(0)
    if any(v is None for v in vals):
        return None
    return qty(sum(vals, ZERO))


def opening_suggestions(db: Session, journal: m.Journal) -> dict:
    prev = previous_journal(db, journal)
    base = dict(previous_journal_id=prev.id if prev else None, previous_business_date=prev.business_date if prev else None)
    if prev is None:
        return dict(available=False, unavailable_reason="no_previous_journal", items=[], **base)
    if prev.status != "closed":
        return dict(available=False, unavailable_reason="previous_journal_not_closed", items=[], **base)
    confirmed = confirmed_openings(db, journal.id)
    items = []
    for c in sorted(prev.closings, key=lambda c: c.fish.name.lower()):
        items.append(dict(fish_id=c.fish_id, fish_name=c.fish.name, quantity=qty(c.quantity),
                          confirmed=c.fish_id in confirmed, confirmed_quantity=confirmed.get(c.fish_id)))
    return dict(available=True, unavailable_reason=None, items=items, **base)


def set_opening_stock(db: Session, journal: m.Journal, data: s.OpeningIn):
    journal = lock_journal(db, journal.id)
    require_open(journal)
    prev = previous_closing_map(db, journal)
    wanted: dict[int, Optional[Decimal]] = {}
    if data.accept_all_suggestions:
        if prev is None:
            raise invalid("No suggested opening stock is available; enter quantities manually", "no_suggestion")
        wanted = {fid: None for fid in prev}
    seen = set()
    for it in data.items:
        if it.fish_id in seen:
            raise invalid(f"Duplicate fish {it.fish_id} in request", "duplicate_item")
        seen.add(it.fish_id)
        wanted[it.fish_id] = it.quantity
    touched = []
    for fid, q in wanted.items():
        fish = get_or_404(db, m.Fish, fid, "Fish")
        if q is None:
            if prev is None:
                raise invalid(f"No suggested opening quantity for {fish.name}; enter the quantity manually",
                              "no_suggestion")
            q = prev.get(fid, ZERO)
        row = db.scalar(select(m.OpeningStock).where(m.OpeningStock.journal_id == journal.id,
                                                     m.OpeningStock.fish_id == fid))
        if row is None:
            row = m.OpeningStock(journal_id=journal.id, fish_id=fid)
            db.add(row)
        row.quantity, row.confirmed = qty(q), True
        touched.append(fid)
    db.flush()
    db.expire(journal, ["openings"])
    assert_stock_ok(db, journal, touched)


def delete_opening_row(db: Session, journal: m.Journal, fish_id: int):
    journal = lock_journal(db, journal.id)
    require_open(journal)
    row = db.scalar(select(m.OpeningStock).where(m.OpeningStock.journal_id == journal.id,
                                                 m.OpeningStock.fish_id == fish_id))
    if row is None:
        raise not_found("Opening stock for fish", fish_id)
    db.delete(row)
    db.flush()
    db.expire(journal, ["openings"])
    assert_stock_ok(db, journal, [fish_id])


# =====================================================================================
# purchases
# =====================================================================================
def purchase_out(p: m.Purchase) -> dict:
    return dict(
        id=p.id, journal_id=p.journal_id, business_date=p.journal.business_date, supplier_id=p.supplier_id,
        supplier_name=p.supplier.name, fish_id=p.fish_id, fish_name=p.fish.name, quantity=qty(p.quantity),
        rate=money(p.rate), amount=money(p.amount), paid_now=money(p.paid_now), payment_mode=p.payment_mode,
        due_created=money(p.due_created), bill_id=p.bill_id, note=p.note, created_at=p.created_at,
    )


def bill_out(b: m.PurchaseBill) -> dict:
    lines = [purchase_out(p) for p in b.lines]
    amount = money(sum((l["amount"] for l in lines), ZERO))
    paid = money(b.paid_now)
    return dict(
        id=b.id, journal_id=b.journal_id, business_date=b.journal.business_date, supplier_id=b.supplier_id,
        supplier_name=b.supplier.name, lines=lines, total_quantity=qty(sum((l["quantity"] for l in lines), ZERO)),
        amount=amount, paid_now=paid, payment_mode=b.payment_mode, due_created=money(amount - paid),
        note=b.note, created_at=b.created_at,
    )


def purchase_list(purchases: list[m.Purchase]) -> dict:
    entries = [purchase_out(p) for p in purchases]
    bills, seen = [], set()
    for p in purchases:
        if p.bill_id is not None and p.bill_id not in seen:
            seen.add(p.bill_id)
            bills.append(bill_out(p.bill))
    total_amount = money(sum((e["amount"] for e in entries), ZERO))
    paid = money(sum((e["paid_now"] for e in entries if e["bill_id"] is None), ZERO)
                 + sum((b["paid_now"] for b in bills), ZERO))
    return {
        "entries": entries, "bills": bills,
        "totals": dict(
            total_quantity=qty(sum((e["quantity"] for e in entries), ZERO)),
            total_amount=total_amount, total_paid_now=paid, total_due_created=money(total_amount - paid),
        ),
    }


def _check_purchase_payment(amount: Decimal, paid: Decimal, mode):
    if paid > amount:
        raise invalid(f"Paid now ({paid}) cannot exceed purchase amount ({amount})", "overpayment",
                      errors=[dict(field="paid_now", message=f"cannot exceed {amount}")])
    if paid > 0 and mode is None:
        raise invalid("payment_mode (cash or upi) is required when paid_now is greater than 0", "payment_mode_required",
                      errors=[dict(field="payment_mode", message="required when paid_now > 0")])


def _active_fish(db: Session, fish_id: int, keep_if: Optional[int] = None) -> m.Fish:
    fish = get_or_404(db, m.Fish, fish_id, "Fish")
    if not fish.is_active and keep_if != fish.id:
        raise invalid(f"{fish.name} is inactive", "inactive")
    return fish


def _active_supplier(db: Session, supplier_id: int, keep_if: Optional[int] = None) -> m.Supplier:
    sup = get_or_404(db, m.Supplier, supplier_id, "Supplier")
    if not sup.is_active and keep_if != sup.id:
        raise invalid(f"{sup.name} is inactive", "inactive")
    return sup


def _sync_single_payment(p: m.Purchase, journal: m.Journal, paid: Decimal, mode: Optional[str]):
    if paid > 0:
        if p.payment is None:
            p.payment = m.SupplierPayment(purchase_id=p.id)
        p.payment.supplier_id, p.payment.journal_id = p.supplier_id, journal.id
        p.payment.amount, p.payment.payment_mode = paid, mode
        p.payment.payment_date = journal.business_date
    elif p.payment is not None:
        p.payment = None


def create_purchase(db: Session, data: s.PurchaseIn) -> m.Purchase:
    journal = lock_journal(db, data.journal_id)
    require_open(journal)
    supplier = _active_supplier(db, data.supplier_id)
    fish = _active_fish(db, data.fish_id)
    amount, paid = money(data.quantity * data.rate), money(data.paid_now)
    _check_purchase_payment(amount, paid, data.payment_mode)
    p = m.Purchase(journal_id=journal.id, supplier_id=supplier.id, fish_id=fish.id, quantity=qty(data.quantity),
                   rate=money(data.rate), amount=amount, paid_now=paid, due_created=money(amount - paid),
                   payment_mode=data.payment_mode.value if paid > 0 else None, note=clean(data.note))
    db.add(p)
    db.flush()
    _sync_single_payment(p, journal, paid, p.payment_mode)
    db.flush()
    assert_non_negative(db, "supplier", supplier.id)
    return p


def update_purchase(db: Session, p: m.Purchase, data: s.PurchaseUpdate):
    journal = lock_journal(db, p.journal_id)
    require_open(journal)
    before = purchase_out(p)
    sent = data.model_fields_set
    old_supplier, old_fish = p.supplier_id, p.fish_id
    supplier = _active_supplier(db, data.supplier_id, p.supplier_id) if data.supplier_id is not None else p.supplier
    fish = _active_fish(db, data.fish_id, p.fish_id) if data.fish_id is not None else p.fish
    if p.bill_id is not None:
        if supplier.id != p.supplier_id:
            raise invalid("This line belongs to a bill; the supplier of a bill cannot be changed here",
                          "bill_line", errors=[dict(field="supplier_id", message="change the bill instead")])
        if sent & {"paid_now", "payment_mode"}:
            raise invalid("This line belongs to a bill; change the payment on the bill", "bill_line",
                          errors=[dict(field="paid_now", message="change it on the bill")])
    quantity = qty(data.quantity) if data.quantity is not None else qty(p.quantity)
    rate = money(data.rate) if data.rate is not None else money(p.rate)
    amount = money(quantity * rate)
    p.supplier_id, p.fish_id, p.quantity, p.rate, p.amount = supplier.id, fish.id, quantity, rate, amount
    if "note" in sent:
        p.note = clean(data.note)
    if p.bill_id is None:
        paid = money(data.paid_now) if data.paid_now is not None else money(p.paid_now)
        mode = (data.payment_mode.value if data.payment_mode else None) if "payment_mode" in sent else p.payment_mode
        _check_purchase_payment(amount, paid, mode)
        p.paid_now, p.due_created = paid, money(amount - paid)
        p.payment_mode = mode if paid > 0 else None
        db.flush()
        _sync_single_payment(p, journal, paid, p.payment_mode)
    else:
        db.flush()
        db.expire(p.bill, ["lines"])
        _check_bill_payment(p.bill)
    db.flush()
    assert_stock_ok(db, journal, {old_fish, p.fish_id})
    assert_non_negative(db, "supplier", p.supplier_id)
    if old_supplier != p.supplier_id:
        assert_non_negative(db, "supplier", old_supplier)
    audit.record(db, "purchase", p.id, "update", data.reason, before, purchase_out(p))


def delete_purchase(db: Session, p: m.Purchase, reason: Optional[str] = None):
    journal = lock_journal(db, p.journal_id)
    require_open(journal)
    before, sid, fid = purchase_out(p), p.supplier_id, p.fish_id
    bill = p.bill
    if bill is not None:
        if len(bill.lines) == 1:  # last line: the bill goes with it
            audit.record(db, "purchase_bill", bill.id, "delete", reason, bill_out(bill))
            db.delete(bill)
        else:
            remaining = money(sum((money(l.amount) for l in bill.lines if l.id != p.id), ZERO))
            if money(bill.paid_now) > remaining:
                raise invalid("Removing this line would leave the bill with less value than was paid now. "
                              "Lower the bill's paid_now first.", "bill_line")
            audit.record(db, "purchase", p.id, "delete", reason, before)
            bill.lines.remove(p)
    else:
        audit.record(db, "purchase", p.id, "delete", reason, before)
        db.delete(p)  # cascades to its immediate payment
    db.flush()
    assert_stock_ok(db, journal, [fid])
    assert_non_negative(db, "supplier", sid)


# ----- bills -----
def _check_bill_payment(bill: m.PurchaseBill):
    total = money(sum((money(l.amount) for l in bill.lines), ZERO))
    _check_purchase_payment(total, money(bill.paid_now), bill.payment_mode)


def _sync_bill_payment(bill: m.PurchaseBill, journal: m.Journal):
    paid = money(bill.paid_now)
    if paid > 0:
        if bill.payment is None:
            bill.payment = m.SupplierPayment(bill_id=bill.id)
        bill.payment.supplier_id, bill.payment.journal_id = bill.supplier_id, journal.id
        bill.payment.amount, bill.payment.payment_mode = paid, bill.payment_mode
        bill.payment.payment_date = journal.business_date
    elif bill.payment is not None:
        bill.payment = None


def create_purchase_batch(db: Session, data: s.PurchaseBatchIn) -> m.PurchaseBill:
    journal = lock_journal(db, data.journal_id)
    require_open(journal)
    supplier = _active_supplier(db, data.supplier_id)
    errors, lines, total = [], [], ZERO
    fish_cache: dict[int, m.Fish] = {}
    for i, it in enumerate(data.items):
        f = fish_cache.get(it.fish_id) or db.get(m.Fish, it.fish_id)
        if f is None:
            errors.append(dict(index=i, fish_id=it.fish_id, field="fish_id", message=f"Fish {it.fish_id} not found"))
            continue
        fish_cache[f.id] = f
        if not f.is_active:
            errors.append(dict(index=i, fish_id=f.id, field="fish_id", message=f"{f.name} is inactive"))
            continue
        amount = money(it.quantity * it.rate)
        total += amount
        lines.append((it, f, amount))
    paid = money(data.paid_now)
    if paid > money(total):
        errors.append(dict(index=None, field="paid_now", message=f"Paid now ({paid}) cannot exceed bill total ({money(total)})"))
    if paid > 0 and data.payment_mode is None:
        errors.append(dict(index=None, field="payment_mode", message="payment_mode (cash or upi) is required when paid_now > 0"))
    if errors:
        raise batch_error(errors)
    bill = m.PurchaseBill(journal_id=journal.id, supplier_id=supplier.id, paid_now=paid,
                          payment_mode=data.payment_mode.value if paid > 0 else None, note=clean(data.note))
    db.add(bill)
    db.flush()
    for it, f, amount in lines:  # the payment is on the bill only: lines carry 0 so nothing is counted twice
        bill.lines.append(m.Purchase(journal_id=journal.id, supplier_id=supplier.id, fish_id=f.id,
                                     quantity=qty(it.quantity), rate=money(it.rate), amount=amount,
                                     paid_now=ZERO, due_created=ZERO, payment_mode=None, note=clean(it.note)))
    db.flush()
    _sync_bill_payment(bill, journal)
    db.flush()
    assert_non_negative(db, "supplier", supplier.id)
    return bill


def update_purchase_bill(db: Session, bill: m.PurchaseBill, data: s.PurchaseBillUpdate):
    journal = lock_journal(db, bill.journal_id)
    require_open(journal)
    before = bill_out(bill)
    sent = data.model_fields_set
    touched_fish = {l.fish_id for l in bill.lines}
    if data.items is not None:
        by_id = {l.id: l for l in bill.lines}
        keep, errors = set(), []
        for i, it in enumerate(data.items):
            if it.id is not None and it.id not in by_id:
                errors.append(dict(index=i, field="id", message=f"Line {it.id} is not part of this bill"))
                continue
            try:
                f = _active_fish(db, it.fish_id, by_id[it.id].fish_id if it.id else None)
            except AppError as e:
                errors.append(dict(index=i, fish_id=it.fish_id, field="fish_id", message=e.message))
                continue
            amount = money(it.quantity * it.rate)
            if it.id is not None:
                keep.add(it.id)
                ln = by_id[it.id]
                ln.fish_id, ln.quantity, ln.rate, ln.amount = f.id, qty(it.quantity), money(it.rate), amount
                if "note" in it.model_fields_set:
                    ln.note = clean(it.note)
            else:
                bill.lines.append(m.Purchase(journal_id=journal.id, supplier_id=bill.supplier_id, fish_id=f.id,
                                             quantity=qty(it.quantity), rate=money(it.rate), amount=amount,
                                             paid_now=ZERO, due_created=ZERO, note=clean(it.note)))
            touched_fish.add(f.id)
        if errors:
            raise batch_error(errors)
        for ln in list(bill.lines):
            if ln.id is not None and ln.id not in keep and ln.id in by_id:
                bill.lines.remove(ln)
    if "paid_now" in sent and data.paid_now is not None:
        bill.paid_now = money(data.paid_now)
    if "payment_mode" in sent:
        bill.payment_mode = data.payment_mode.value if data.payment_mode else None
    if money(bill.paid_now) == 0:
        bill.payment_mode = None
    if "note" in sent:
        bill.note = clean(data.note)
    db.flush()
    db.expire(bill, ["lines"])
    try:
        _check_bill_payment(bill)
    except AppError as e:
        raise batch_error([dict(index=None, field="paid_now", message=e.message)])
    _sync_bill_payment(bill, journal)
    db.flush()
    assert_stock_ok(db, journal, touched_fish)
    assert_non_negative(db, "supplier", bill.supplier_id)
    audit.record(db, "purchase_bill", bill.id, "update", data.reason, before, bill_out(bill))


def delete_purchase_bill(db: Session, bill: m.PurchaseBill, reason: Optional[str] = None):
    journal = lock_journal(db, bill.journal_id)
    require_open(journal)
    sid, fish_ids = bill.supplier_id, {l.fish_id for l in bill.lines}
    audit.record(db, "purchase_bill", bill.id, "delete", reason, bill_out(bill))
    db.delete(bill)
    db.flush()
    assert_stock_ok(db, journal, fish_ids)
    assert_non_negative(db, "supplier", sid)


def batch_error(errors: list) -> AppError:
    n = len(errors)
    first = errors[0]["message"]
    return invalid(f"Nothing was saved: {n} problem{'s' if n != 1 else ''}. {first}", "batch_invalid", errors=errors)


# =====================================================================================
# hotel sales
# =====================================================================================
def hotel_sale_out(x: m.HotelSale) -> dict:
    return dict(
        id=x.id, journal_id=x.journal_id, business_date=x.journal.business_date, hotel_id=x.hotel_id,
        hotel_name=x.hotel.name, fish_id=x.fish_id, fish_name=x.fish.name, quantity=qty(x.quantity),
        rate=money(x.rate), rate_overridden=bool(x.rate_overridden), amount=money(x.amount),
        batch_ref=x.batch_ref, note=x.note, created_at=x.created_at,
    )


def hotel_sale_list(sales: list[m.HotelSale]) -> dict:
    entries = [hotel_sale_out(x) for x in sales]
    return {
        "entries": entries,
        "total_quantity": qty(sum((e["quantity"] for e in entries), ZERO)),
        "total_amount": money(sum((e["amount"] for e in entries), ZERO)),
    }


def hotel_sale_batch_out(lines: list[m.HotelSale]) -> dict:
    first = lines[0]
    entries = [hotel_sale_out(x) for x in lines]
    return dict(batch_ref=first.batch_ref, journal_id=first.journal_id, business_date=first.journal.business_date,
                hotel_id=first.hotel_id, hotel_name=first.hotel.name, lines=entries,
                total_quantity=qty(sum((e["quantity"] for e in entries), ZERO)),
                total_amount=money(sum((e["amount"] for e in entries), ZERO)))


def default_rate(db: Session, hotel_id: int, fish_id: int) -> Optional[Decimal]:
    r = db.scalar(select(m.HotelRate).where(m.HotelRate.hotel_id == hotel_id, m.HotelRate.fish_id == fish_id))
    return money(r.rate) if r else None


def _resolve_sale_rate(db: Session, hotel: m.Hotel, fish: m.Fish, requested) -> tuple[Decimal, bool]:
    agreed = default_rate(db, hotel.id, fish.id)
    if requested is not None:
        rate = money(requested)
    elif agreed is not None:
        rate = agreed
    else:
        raise invalid(f"No agreed rate for {hotel.name} / {fish.name}. Set the hotel rate or send a rate for this sale",
                      "no_rate", errors=[dict(field="rate", message="no agreed rate; send a rate")])
    return rate, (agreed is None or rate != agreed)


def _stock_error(fish: m.Fish, available: Decimal, requested) -> dict:
    return dict(fish_id=fish.id, field="quantity", available=max(available, ZERO), requested=qty(requested),
                message=f"Not enough {fish.name}: {max(available, ZERO)} kg available to sell, {qty(requested)} kg requested")


def create_hotel_sale(db: Session, data: s.HotelSaleIn) -> m.HotelSale:
    journal = lock_journal(db, data.journal_id)
    require_open(journal)
    hotel = _active_party(db, m.Hotel, data.hotel_id, "Hotel")
    fish = _active_fish(db, data.fish_id)
    rate, overridden = _resolve_sale_rate(db, hotel, fish, data.rate)
    avail = available_to_sell(db, journal.id, fish.id)
    if data.quantity > avail:
        e = _stock_error(fish, avail, data.quantity)
        raise invalid(e["message"], "insufficient_stock", errors=[e])
    x = m.HotelSale(journal_id=journal.id, hotel_id=hotel.id, fish_id=fish.id, quantity=qty(data.quantity), rate=rate,
                    rate_overridden=overridden, amount=money(qty(data.quantity) * rate), note=clean(data.note))
    db.add(x)
    db.flush()
    assert_stock_ok(db, journal, [fish.id])
    return x


def _active_party(db: Session, model, party_id: int, label: str, keep_if: Optional[int] = None):
    p = get_or_404(db, model, party_id, label)
    if not p.is_active and keep_if != p.id:
        raise invalid(f"{p.name} is inactive", "inactive")
    return p


def create_hotel_sale_batch(db: Session, data: s.HotelSaleBatchIn) -> list[m.HotelSale]:
    journal = lock_journal(db, data.journal_id)
    require_open(journal)
    hotel = _active_party(db, m.Hotel, data.hotel_id, "Hotel")
    errors, prepared = [], []
    for i, it in enumerate(data.items):
        fish = db.get(m.Fish, it.fish_id)
        if fish is None:
            errors.append(dict(index=i, fish_id=it.fish_id, field="fish_id", message=f"Fish {it.fish_id} not found"))
            continue
        if not fish.is_active:
            errors.append(dict(index=i, fish_id=fish.id, field="fish_id", message=f"{fish.name} is inactive"))
            continue
        try:
            rate, overridden = _resolve_sale_rate(db, hotel, fish, it.rate)
        except AppError as e:
            errors.append(dict(index=i, fish_id=fish.id, field="rate", message=e.message))
            continue
        prepared.append((i, it, fish, rate, overridden))
    running: dict[int, Decimal] = {}  # stock left after the earlier lines of THIS batch
    for i, it, fish, rate, overridden in prepared:
        left = running.get(fish.id)
        if left is None:
            left = available_to_sell(db, journal.id, fish.id)
        if it.quantity > left:
            e = _stock_error(fish, left, it.quantity)
            errors.append(dict(index=i, **e))
        else:
            running[fish.id] = qty(left - it.quantity)
    if errors:
        errors.sort(key=lambda e: e.get("index", -1))
        raise batch_error(errors)
    ref = uuid.uuid4().hex
    out = []
    for i, it, fish, rate, overridden in prepared:
        x = m.HotelSale(journal_id=journal.id, hotel_id=hotel.id, fish_id=fish.id, quantity=qty(it.quantity), rate=rate,
                        rate_overridden=overridden, amount=money(qty(it.quantity) * rate), batch_ref=ref,
                        note=clean(it.note))
        db.add(x)
        out.append(x)
    db.flush()
    assert_stock_ok(db, journal, {x.fish_id for x in out})
    return out


def update_hotel_sale(db: Session, x: m.HotelSale, data: s.HotelSaleUpdate):
    journal = lock_journal(db, x.journal_id)
    require_open(journal)
    before = hotel_sale_out(x)
    sent = data.model_fields_set
    old_hotel, old_fish = x.hotel_id, x.fish_id
    hotel = _active_party(db, m.Hotel, data.hotel_id, "Hotel", x.hotel_id) if data.hotel_id is not None else x.hotel
    fish = _active_fish(db, data.fish_id, x.fish_id) if data.fish_id is not None else x.fish
    quantity = qty(data.quantity) if data.quantity is not None else qty(x.quantity)
    combo_changed = hotel.id != x.hotel_id or fish.id != x.fish_id
    if "rate" in sent and data.rate is not None:
        rate, overridden = _resolve_sale_rate(db, hotel, fish, data.rate)
    elif "rate" in sent or combo_changed:  # explicit null, or a different hotel/fish: agreed rate again
        rate, overridden = _resolve_sale_rate(db, hotel, fish, None)
    else:
        rate, overridden = money(x.rate), bool(x.rate_overridden)
    avail = available_to_sell(db, journal.id, fish.id, exclude_sale_ids=(x.id,))  # edited sale not counted twice
    if quantity > avail:
        e = _stock_error(fish, avail, quantity)
        raise invalid(e["message"], "insufficient_stock", errors=[e])
    x.hotel_id, x.fish_id, x.quantity, x.rate, x.rate_overridden = hotel.id, fish.id, quantity, rate, overridden
    x.amount = money(quantity * rate)
    if "note" in sent:
        x.note = clean(data.note)
    db.flush()
    assert_stock_ok(db, journal, {old_fish, x.fish_id})
    assert_non_negative(db, "hotel", x.hotel_id)
    if old_hotel != x.hotel_id:
        assert_non_negative(db, "hotel", old_hotel)
    audit.record(db, "hotel_sale", x.id, "update", data.reason, before, hotel_sale_out(x))


def delete_hotel_sale(db: Session, x: m.HotelSale, reason: Optional[str] = None):
    journal = lock_journal(db, x.journal_id)
    require_open(journal)
    hid = x.hotel_id
    audit.record(db, "hotel_sale", x.id, "delete", reason, hotel_sale_out(x))
    db.delete(x)
    db.flush()
    assert_non_negative(db, "hotel", hid)


def delete_hotel_sale_batch(db: Session, ref: str, reason: Optional[str] = None):
    lines = db.scalars(select(m.HotelSale).where(m.HotelSale.batch_ref == ref).order_by(m.HotelSale.id)).all()
    if not lines:
        raise not_found("Hotel sale batch", ref)
    journal = lock_journal(db, lines[0].journal_id)
    require_open(journal)
    hid = lines[0].hotel_id
    for x in lines:
        audit.record(db, "hotel_sale", x.id, "delete", reason, hotel_sale_out(x))
        db.delete(x)
    db.flush()
    assert_non_negative(db, "hotel", hid)


# =====================================================================================
# payments
# =====================================================================================
def supplier_payment_out(p: m.SupplierPayment) -> dict:
    return dict(
        id=p.id, supplier_id=p.supplier_id, supplier_name=p.supplier.name, amount=money(p.amount),
        payment_mode=p.payment_mode, payment_date=p.payment_date, purchase_id=p.purchase_id, bill_id=p.bill_id,
        is_immediate=p.purchase_id is not None or p.bill_id is not None, note=p.note, created_at=p.created_at,
    )


def hotel_payment_out(p: m.HotelPayment) -> dict:
    return dict(
        id=p.id, hotel_id=p.hotel_id, hotel_name=p.hotel.name, amount=money(p.amount),
        payment_mode=p.payment_mode, payment_date=p.payment_date, note=p.note, created_at=p.created_at,
    )


# =====================================================================================
# balances / ledgers
# =====================================================================================
def _date_filters(q, col, gte, lte):
    if gte is not None:
        q = q.where(col >= gte)
    if lte is not None:
        q = q.where(col <= lte)
    return q


def _opening_sum(db: Session, model, col, pid: int, gte=None, lte=None) -> Decimal:
    q = select(func.sum(model.amount)).where(col == pid)
    q = _date_filters(q, model.balance_date, gte, lte)
    return money(db.scalar(q))


def supplier_opening(db: Session, sid: int, gte=None, lte=None) -> Decimal:
    return _opening_sum(db, m.SupplierOpeningBalance, m.SupplierOpeningBalance.supplier_id, sid, gte, lte)


def hotel_opening(db: Session, hid: int, gte=None, lte=None) -> Decimal:
    return _opening_sum(db, m.HotelOpeningBalance, m.HotelOpeningBalance.hotel_id, hid, gte, lte)


def supplier_sums(db: Session, sid: int, gte=None, lte=None):
    """(purchase amounts, payments made) in the date window. Opening balance not included."""
    q1 = select(func.sum(m.Purchase.amount)).join(m.Journal, m.Journal.id == m.Purchase.journal_id).where(
        m.Purchase.supplier_id == sid
    )
    q2 = select(func.sum(m.SupplierPayment.amount)).where(m.SupplierPayment.supplier_id == sid)
    q1 = _date_filters(q1, m.Journal.business_date, gte, lte)
    q2 = _date_filters(q2, m.SupplierPayment.payment_date, gte, lte)
    return money(db.scalar(q1)), money(db.scalar(q2))


def hotel_sums(db: Session, hid: int, gte=None, lte=None):
    """(sale amounts, payments received) in the date window. Opening balance not included."""
    q1 = select(func.sum(m.HotelSale.amount)).join(m.Journal, m.Journal.id == m.HotelSale.journal_id).where(
        m.HotelSale.hotel_id == hid
    )
    q2 = select(func.sum(m.HotelPayment.amount)).where(m.HotelPayment.hotel_id == hid)
    q1 = _date_filters(q1, m.Journal.business_date, gte, lte)
    q2 = _date_filters(q2, m.HotelPayment.payment_date, gte, lte)
    return money(db.scalar(q1)), money(db.scalar(q2))


def supplier_balance(db: Session, sid: int, lte=None) -> Decimal:
    a, b = supplier_sums(db, sid, lte=lte)
    return money(supplier_opening(db, sid, lte=lte) + a - b)


def hotel_balance(db: Session, hid: int, lte=None) -> Decimal:
    a, b = hotel_sums(db, hid, lte=lte)
    return money(hotel_opening(db, hid, lte=lte) + a - b)


# ---------- opening balances ----------
def _ob_model(kind: str):
    return (m.HotelOpeningBalance, m.HotelOpeningBalance.hotel_id) if kind == "hotel" else (
        m.SupplierOpeningBalance, m.SupplierOpeningBalance.supplier_id)


def get_opening_balance(db: Session, kind: str, party_id: int) -> dict:
    model, col = _ob_model(kind)
    row = db.scalar(select(model).where(col == party_id))
    if row is None:
        return dict(amount=money(0), balance_date=None)
    return dict(amount=money(row.amount), balance_date=row.balance_date)


def set_opening_balance(db: Session, kind: str, party, amount, balance_date: dt.date) -> dict:
    model, col = _ob_model(kind)
    row = db.scalar(select(model).where(col == party.id))
    amount = money(amount)
    before = get_opening_balance(db, kind, party.id)
    if amount == 0:
        if row is not None:
            db.delete(row)  # zero opening balance = no entry
    elif row is not None:
        row.amount, row.balance_date = amount, balance_date
    else:
        db.add(model(**{f"{kind}_id": party.id}, amount=amount, balance_date=balance_date))
    db.flush()
    assert_non_negative(db, kind, party.id)
    after = get_opening_balance(db, kind, party.id)
    if before != after:
        audit.record(db, f"{kind}_opening_balance", party.id, "update", None, before, after)
    return after


def assert_non_negative(db: Session, kind: str, party_id: int):
    """No advance payments: the running balance may never drop below zero on any date."""
    if settings.allow_advance_payments:
        return
    if kind == "hotel":
        party = db.get(m.Hotel, party_id)
        led = hotel_ledger(db, party)
    else:
        party = db.get(m.Supplier, party_id)
        led = supplier_ledger(db, party)
    for e in led["entries"]:
        if e["running_balance"] < 0:
            raise invalid(
                f"This change would make the balance of {party.name} negative ({e['running_balance']}) on "
                f"{e['date']}. Payments cannot exceed the outstanding balance.", "overpayment",
                errors=[dict(field="amount", message="payment exceeds outstanding balance", date=e["date"],
                             balance=e["running_balance"])],
            )


def _check_not_over(db: Session, kind: str, party, amount, pay_date):
    outstanding = supplier_balance(db, party.id, lte=pay_date) if kind == "supplier" else hotel_balance(db, party.id, lte=pay_date)
    if not settings.allow_advance_payments and money(amount) > outstanding:
        raise invalid(f"Payment {money(amount)} exceeds outstanding balance {outstanding} of {party.name} as of {pay_date}",
                      "overpayment", errors=[dict(field="amount", message=f"cannot exceed {outstanding}",
                                                  outstanding=outstanding)])


def create_supplier_payment(db: Session, data: s.SupplierPaymentIn) -> m.SupplierPayment:
    sup = get_or_404(db, m.Supplier, data.supplier_id, "Supplier", lock=True)
    _check_not_over(db, "supplier", sup, data.amount, data.payment_date)
    p = m.SupplierPayment(supplier_id=sup.id, amount=money(data.amount), payment_mode=data.payment_mode.value,
                          payment_date=data.payment_date, purchase_id=None, journal_id=None, note=clean(data.note))
    db.add(p)
    db.flush()
    assert_non_negative(db, "supplier", sup.id)
    return p


def update_supplier_payment(db: Session, p: m.SupplierPayment, data: s.SupplierPaymentIn):
    sup = get_or_404(db, m.Supplier, data.supplier_id, "Supplier", lock=True)
    before, old = supplier_payment_out(p), p.supplier_id
    p.supplier_id, p.amount = sup.id, money(data.amount)
    p.payment_mode, p.payment_date = data.payment_mode.value, data.payment_date
    if "note" in data.model_fields_set:
        p.note = clean(data.note)
    db.flush()
    assert_non_negative(db, "supplier", sup.id)
    if old != sup.id:
        assert_non_negative(db, "supplier", old)
    audit.record(db, "supplier_payment", p.id, "update", data.reason, before, supplier_payment_out(p))


def delete_supplier_payment(db: Session, p: m.SupplierPayment, reason: Optional[str] = None):
    audit.record(db, "supplier_payment", p.id, "delete", reason, supplier_payment_out(p))
    db.delete(p)
    db.flush()


def create_hotel_payment(db: Session, data: s.HotelPaymentIn) -> m.HotelPayment:
    h = get_or_404(db, m.Hotel, data.hotel_id, "Hotel", lock=True)
    _check_not_over(db, "hotel", h, data.amount, data.payment_date)
    p = m.HotelPayment(hotel_id=h.id, amount=money(data.amount), payment_mode=data.payment_mode.value,
                       payment_date=data.payment_date, note=clean(data.note))
    db.add(p)
    db.flush()
    assert_non_negative(db, "hotel", h.id)
    return p


def update_hotel_payment(db: Session, p: m.HotelPayment, data: s.HotelPaymentIn):
    h = get_or_404(db, m.Hotel, data.hotel_id, "Hotel", lock=True)
    before, old = hotel_payment_out(p), p.hotel_id
    p.hotel_id, p.amount = h.id, money(data.amount)
    p.payment_mode, p.payment_date = data.payment_mode.value, data.payment_date
    if "note" in data.model_fields_set:
        p.note = clean(data.note)
    db.flush()
    assert_non_negative(db, "hotel", h.id)
    if old != h.id:
        assert_non_negative(db, "hotel", old)
    audit.record(db, "hotel_payment", p.id, "update", data.reason, before, hotel_payment_out(p))


def delete_hotel_payment(db: Session, p: m.HotelPayment, reason: Optional[str] = None):
    audit.record(db, "hotel_payment", p.id, "delete", reason, hotel_payment_out(p))
    db.delete(p)
    db.flush()


def _finish_ledger(party, raw: list, from_date, to_date) -> dict:
    raw.sort(key=lambda t: (t[0]["date"], t[1], t[0]["reference_id"]))
    entries = [t[0] for t in raw]
    previous = ZERO
    if from_date is not None:
        previous = sum((e["balance_change"] for e in entries if e["date"] < from_date), ZERO)
    window = [
        e for e in entries
        if (from_date is None or e["date"] >= from_date) and (to_date is None or e["date"] <= to_date)
    ]
    running = money(previous)
    for e in window:
        running = money(running + e["balance_change"])
        e["running_balance"] = running
    return dict(
        id=party.id, name=party.name, from_date=from_date, to_date=to_date,
        previous_balance=money(previous), entries=window, closing_balance=running,
    )


def supplier_ledger(db: Session, supplier: m.Supplier, from_date=None, to_date=None) -> dict:
    raw = []
    for p in db.scalars(select(m.Purchase).where(m.Purchase.supplier_id == supplier.id)):
        in_bill = p.bill_id is not None
        raw.append((dict(
            date=p.journal.business_date, entry_type="purchase", reference_id=p.id, fish_id=p.fish_id,
            fish_name=p.fish.name, quantity=qty(p.quantity), rate=money(p.rate), amount=money(p.amount),
            paid_now=None if in_bill else money(p.paid_now), due_created=None if in_bill else money(p.due_created),
            payment_mode=None if in_bill else p.payment_mode, balance_change=money(p.amount), bill_id=p.bill_id,
            note=p.note,
        ), 0))
    for pay in db.scalars(select(m.SupplierPayment).where(m.SupplierPayment.supplier_id == supplier.id)):
        immediate = pay.purchase_id is not None or pay.bill_id is not None
        raw.append((dict(
            date=pay.payment_date, entry_type="immediate_payment" if immediate else "payment",
            reference_id=pay.id, amount=money(pay.amount), payment_mode=pay.payment_mode,
            balance_change=-money(pay.amount), bill_id=pay.bill_id, note=pay.note,
        ), 1 if immediate else 2))
    ob = db.scalar(select(m.SupplierOpeningBalance).where(m.SupplierOpeningBalance.supplier_id == supplier.id))
    if ob:
        raw.append((dict(date=ob.balance_date, entry_type="opening_balance", reference_id=ob.id,
                         amount=money(ob.amount), balance_change=money(ob.amount)), -1))
    return _finish_ledger(supplier, raw, from_date, to_date)


def hotel_ledger(db: Session, hotel: m.Hotel, from_date=None, to_date=None) -> dict:
    raw = []
    for x in db.scalars(select(m.HotelSale).where(m.HotelSale.hotel_id == hotel.id)):
        raw.append((dict(
            date=x.journal.business_date, entry_type="sale", reference_id=x.id, fish_id=x.fish_id,
            fish_name=x.fish.name, quantity=qty(x.quantity), rate=money(x.rate), amount=money(x.amount),
            balance_change=money(x.amount), batch_ref=x.batch_ref, note=x.note,
        ), 0))
    for pay in db.scalars(select(m.HotelPayment).where(m.HotelPayment.hotel_id == hotel.id)):
        raw.append((dict(
            date=pay.payment_date, entry_type="payment", reference_id=pay.id, amount=money(pay.amount),
            payment_mode=pay.payment_mode, balance_change=-money(pay.amount), note=pay.note,
        ), 1))
    ob = db.scalar(select(m.HotelOpeningBalance).where(m.HotelOpeningBalance.hotel_id == hotel.id))
    if ob:
        raw.append((dict(date=ob.balance_date, entry_type="opening_balance", reference_id=ob.id,
                         amount=money(ob.amount), balance_change=money(ob.amount)), -1))
    return _finish_ledger(hotel, raw, from_date, to_date)


def hotel_monthly_summary(db: Session, hotel: m.Hotel, year: int, month: int) -> dict:
    if not 1 <= month <= 12:
        raise invalid("month must be 1-12")
    first = dt.date(year, month, 1)
    last = dt.date(year, month, calendar.monthrange(year, month)[1])
    # an opening balance dated inside the month is brought forward as the month's opening outstanding
    opening = money(hotel_balance(db, hotel.id, lte=first - dt.timedelta(days=1)) + hotel_opening(db, hotel.id, gte=first, lte=last))
    sales, paid = hotel_sums(db, hotel.id, gte=first, lte=last)
    return dict(
        hotel_id=hotel.id, hotel_name=hotel.name, year=year, month=month, opening_outstanding=opening,
        fish_taken=sales, payments_received=paid, closing_outstanding=money(opening + sales - paid),
    )


# =====================================================================================
# reconciliation (information only)
# =====================================================================================
def reconciliation(rows: list[dict], intro_complete: bool, cash, upi, expenses_total, udhar_given=0, udhar_received=0) -> dict:
    qty_total, value, missing = ZERO, ZERO, []
    for r in rows:
        n = r["normal_customer"]
        if n is None:
            continue
        qty_total += n
        if r["normal_customer_value"] is None:
            missing.append(dict(fish_id=r["fish_id"], fish_name=r["fish_name"]))
        else:
            value += r["normal_customer_value"]
    cash_upi = money(money(cash) + money(upi))
    value = money(value)
    return dict(
        normal_customer_quantity=qty(qty_total), sales_value=value, sales_value_complete=not missing and intro_complete,
        missing_rate_fish=missing, cash_plus_upi=cash_upi, difference=money(value - cash_upi),
        expenses_total=money(expenses_total), difference_after_expenses=money(value - money(expenses_total) - cash_upi),
        udhar_given_total=money(udhar_given), udhar_received_total=money(udhar_received),
        difference_adjusted=money(value - money(expenses_total) - money(udhar_given) + money(udhar_received) - cash_upi),
    )


# =====================================================================================
# journal detail
# =====================================================================================
def journal_detail(db: Session, journal: m.Journal) -> dict:
    d = journal.business_date
    stock = build_stock(db, journal)
    purchases = db.scalars(select(m.Purchase).where(m.Purchase.journal_id == journal.id).order_by(m.Purchase.id)).all()
    sales = db.scalars(select(m.HotelSale).where(m.HotelSale.journal_id == journal.id).order_by(m.HotelSale.id)).all()
    sale_list = hotel_sale_list(sales)
    purchase_data = purchase_list(purchases)
    normal = [
        dict(fish_id=r["fish_id"], fish_name=r["fish_name"], quantity=r["normal_customer"], rate=r["normal_rate"],
             rate_source=r["normal_rate_source"], value=r["normal_customer_value"])
        for r in stock["rows"] if r["normal_customer"] is not None
    ]
    closed = journal.status == "closed"
    money_rec = None
    if closed:
        cash, upi = money(journal.cash_amount), money(journal.upi_amount)
        money_rec = dict(cash_amount=cash, upi_amount=upi, total=money(cash + upi))

    hotel_pays = db.scalars(select(m.HotelPayment).where(m.HotelPayment.payment_date == d).order_by(m.HotelPayment.id)).all()
    later = db.scalars(
        select(m.SupplierPayment)
        .where(m.SupplierPayment.payment_date == d, m.SupplierPayment.purchase_id.is_(None),
               m.SupplierPayment.bill_id.is_(None))
        .order_by(m.SupplierPayment.id)
    ).all()
    hotel_bal = []
    for h in db.scalars(select(m.Hotel).order_by(m.Hotel.name)):
        a, b = hotel_sums(db, h.id, lte=d)
        o = hotel_opening(db, h.id, lte=d)
        if a != 0 or b != 0 or o != 0:
            hotel_bal.append(dict(id=h.id, name=h.name, outstanding=money(o + a - b)))
    sup_bal = []
    for sp in db.scalars(select(m.Supplier).order_by(m.Supplier.name)):
        a, b = supplier_sums(db, sp.id, lte=d)
        o = supplier_opening(db, sp.id, lte=d)
        if a != 0 or b != 0 or o != 0:
            sup_bal.append(dict(id=sp.id, name=sp.name, outstanding=money(o + a - b)))
    exp = money_records.list_expenses(db, d, d)
    sav = money_records.list_savings(db, d, d)
    ud = udhar.for_day(db, d)
    paid_now_total = purchase_data["totals"]["total_paid_now"]
    later_total = money(sum((money(p.amount) for p in later), ZERO))
    summary = dict(
        cash_amount=money_rec["cash_amount"] if money_rec else None, upi_amount=money_rec["upi_amount"] if money_rec else None,
        cash_plus_upi=money_rec["total"] if money_rec else None, expenses_total=exp["total"],
        savings_deposits_total=sav["deposits_total"], savings_withdrawals_total=sav["withdrawals_total"],
        hotel_payments_received_total=money(sum((money(p.amount) for p in hotel_pays), ZERO)),
        udhar_given_total=ud["given_total"], udhar_received_total=ud["received_total"],
        supplier_payments_total=money(paid_now_total + later_total),
        reconciliation=reconciliation(stock["rows"], True, journal.cash_amount, journal.upi_amount, exp["total"],
                                  ud["given_total"], ud["received_total"]) if closed else None,
    )
    return dict(
        id=journal.id, business_date=d, status=journal.status, closed_at=journal.closed_at, note=journal.note,
        stock=stock, opening_suggestions=opening_suggestions(db, journal), purchases=purchase_data,
        sales=dict(
            hotel_sales=sale_list["entries"], total_hotel_quantity=sale_list["total_quantity"],
            total_hotel_amount=sale_list["total_amount"], normal_customer=normal,
            total_normal_customer_quantity=stock["totals"]["normal_customer"],
        ),
        money=money_rec, money_summary=summary, expenses=exp, savings=sav, udhar=ud,
        hotel_info=dict(
            sales_total=sale_list["total_amount"],
            payments_received=[hotel_payment_out(p) for p in hotel_pays], outstanding_balances=hotel_bal,
        ),
        supplier_info=dict(
            paid_immediately_total=paid_now_total,
            dues_created_total=purchase_data["totals"]["total_due_created"],
            later_payments=[supplier_payment_out(p) for p in later], outstanding_balances=sup_bal,
        ),
        events=[dict(event=e.event, reason=e.reason, created_at=e.created_at) for e in journal.events],
    )


def patch_journal(db: Session, journal: m.Journal, data: s.JournalPatch):
    journal.note = clean(data.note)
    db.flush()


# =====================================================================================
# closing / reopening
# =====================================================================================
def validate_close(db: Session, journal: m.Journal, body: s.ClosingIn):
    problems: list[dict] = []
    intro = introduced_fish_ids(db, journal)
    names = {f.id: f.name for f in db.scalars(select(m.Fish).where(m.Fish.id.in_(intro)))} if intro else {}
    override, seen = {}, set()
    for item in body.stocks:
        if item.fish_id in seen:
            problems.append(dict(code="duplicate_fish", fish_id=item.fish_id,
                                 message=f"Remaining quantity sent twice for fish {item.fish_id}"))
        seen.add(item.fish_id)
        if item.fish_id not in intro:
            problems.append(dict(code="fish_not_in_journal", fish_id=item.fish_id,
                                 message=f"Fish {item.fish_id} is not part of this journal (no opening stock or purchase today)"))
            continue
        override[item.fish_id] = item.quantity
    for fid in sorted(intro, key=lambda i: names.get(i, "").lower()):
        if fid not in override:
            problems.append(dict(code="remaining_missing", fish_id=fid,
                                 message=f"Remaining quantity missing for {names.get(fid, fid)}"))
    stock = build_stock(db, journal, override)
    for r in stock["rows"]:
        if r["normal_customer"] is not None and r["normal_customer"] < 0:
            problems.append(dict(
                code="remaining_too_high", fish_id=r["fish_id"],
                message=f"Remaining quantity for {r['fish_name']} is more than available stock minus hotel sales "
                        f"(normal customer quantity would be {r['normal_customer']})"))
    return problems, stock, override


def close_preview(db: Session, journal: m.Journal, body: s.ClosingIn) -> dict:
    """Read-only. Saves nothing (the router rolls the transaction back as well)."""
    require_open(journal)
    problems, stock, override = validate_close(db, journal, body)
    cash, upi = money(body.cash_amount), money(body.upi_amount)
    exp_total = money_records.expenses_total(db, journal.business_date)
    day_udhar = udhar.for_day(db, journal.business_date)
    all_given = all(r["remaining"] is not None for r in stock["rows"])
    return dict(
        can_close=not problems, problems=[p["message"] for p in problems], problem_details=problems, stock=stock,
        sales_normal_customer=[
            dict(fish_id=r["fish_id"], fish_name=r["fish_name"], quantity=r["normal_customer"], rate=r["normal_rate"],
                 rate_source=r["normal_rate_source"], value=r["normal_customer_value"])
            for r in stock["rows"] if r["normal_customer"] is not None
        ],
        money=dict(cash_amount=cash, upi_amount=upi, total=money(cash + upi)),
        reconciliation=reconciliation(stock["rows"], all_given, cash, upi, exp_total,
                                      day_udhar["given_total"], day_udhar["received_total"]),
    )


def close_journal(db: Session, journal: m.Journal, body: s.ClosingIn):
    journal = lock_journal(db, journal.id)
    require_open(journal)
    problems, stock, override = validate_close(db, journal, body)
    if problems:
        raise AppError(422, "The day cannot be closed yet", "close_invalid", detail=[p["message"] for p in problems],
                       errors=problems)
    infos = rates.rates_for_date(db, journal.business_date)
    db.execute(delete(m.ClosingStock).where(m.ClosingStock.journal_id == journal.id))
    db.expire(journal, ["closings"])
    for fid, q in override.items():
        info = infos.get(fid) or rates.NONE
        db.add(m.ClosingStock(journal_id=journal.id, fish_id=fid, quantity=qty(q), normal_rate=info.rate,
                              rate_source=info.source))  # rates frozen with the day
    journal.cash_amount = money(body.cash_amount)
    journal.upi_amount = money(body.upi_amount)
    journal.status = "closed"
    journal.closed_at = utcnow()
    db.add(m.JournalEvent(journal_id=journal.id, event="closed", reason=clean(body.note)))
    db.flush()
    db.expire(journal, ["closings", "events"])


REOPEN_WARNING = (
    "Reopening a closed journal lets you change its records. After you close it again, later stock "
    "suggestions and outstanding balances are recalculated. Send {\"confirm\": true, \"reason\": \"why\"} to continue."
)


def reopen_journal(db: Session, journal: m.Journal, data: s.ReopenIn):
    journal = lock_journal(db, journal.id)
    if journal.status != "closed":
        raise conflict("Journal is already open", "journal_open")
    if not data.confirm:
        raise AppError(409, REOPEN_WARNING, "confirmation_required",
                       detail={"requires_confirmation": True, "warning": REOPEN_WARNING,
                               "reason_required": settings.require_reopen_reason})
    reason = clean(data.reason)
    if settings.require_reopen_reason and reason is None:
        raise invalid("A reason is required to reopen a closed journal", "reason_required",
                      errors=[dict(field="reason", message="required")])
    journal.status = "open"
    journal.closed_at = None
    db.add(m.JournalEvent(journal_id=journal.id, event="reopened", reason=reason))
    db.flush()
    audit.record(db, "journal", journal.id, "reopen", reason)
    db.expire(journal, ["events"])


# =====================================================================================
# dashboard / bootstrap
# =====================================================================================
def dashboard(db: Session, d: dt.date) -> dict:
    j = db.scalar(select(m.Journal).where(m.Journal.business_date == d))
    journal, rows = None, []
    if j:
        journal = dict(id=j.id, business_date=j.business_date, status=j.status)
        rows = build_stock(db, j)["rows"]
    hotels = [dict(id=h.id, name=h.name, outstanding=hotel_balance(db, h.id)) for h in db.scalars(select(m.Hotel).order_by(m.Hotel.name))]
    sups = [dict(id=x.id, name=x.name, outstanding=supplier_balance(db, x.id)) for x in db.scalars(select(m.Supplier).order_by(m.Supplier.name))]
    # hotel and supplier totals are kept separate on purpose: no combined net position
    return dict(
        business_date=d, journal=journal, open_journals=[dict(id=o.id, business_date=o.business_date, status=o.status) for o in open_journals(db)],
        stock_overview=rows,
        hotel_outstanding_total=money(sum((h["outstanding"] for h in hotels), ZERO)),
        supplier_outstanding_total=money(sum((x["outstanding"] for x in sups), ZERO)),
        hotels=hotels, suppliers=sups, savings_balance=money_records.savings_balance(db),
        udhar_outstanding_total=udhar.outstanding_total(db),
    )
