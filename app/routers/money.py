"""Daily expenses, savings account, normal-customer rates."""
import datetime as dt
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from .. import idempotency as idem
from .. import money_records as mr
from .. import rates
from .. import schemas as s
from ..database import get_db
from ..timeutil import today

router = APIRouter(tags=["money"])
ReasonQ = Query(None, max_length=500, description="Why this record is being deleted (kept in the audit log)")


# ---------- expenses ----------
@router.post("/expenses", response_model=s.ExpenseOut, status_code=201)
def create_expense(body: s.ExpenseIn, request: Request, db: Session = Depends(get_db)):
    return idem.run(db, request, body, 201, lambda: mr.expense_out(mr.create_expense(db, body)))


@router.get("/expenses", response_model=s.ExpenseList)
def list_expenses(from_date: Optional[dt.date] = None, to_date: Optional[dt.date] = None, db: Session = Depends(get_db)):
    return mr.list_expenses(db, from_date, to_date)


@router.get("/expenses/{expense_id}", response_model=s.ExpenseOut)
def get_expense(expense_id: int, db: Session = Depends(get_db)):
    return mr.expense_out(mr.get_expense(db, expense_id))


def _update_expense(expense_id: int, body: s.ExpenseUpdate, request: Request, db: Session):
    def work():
        e = mr.get_expense(db, expense_id)
        mr.update_expense(db, e, body)
        return mr.expense_out(e)

    return idem.run(db, request, body, 200, work)


@router.put("/expenses/{expense_id}", response_model=s.ExpenseOut)
def update_expense(expense_id: int, body: s.ExpenseUpdate, request: Request, db: Session = Depends(get_db)):
    return _update_expense(expense_id, body, request, db)


@router.patch("/expenses/{expense_id}", response_model=s.ExpenseOut)
def patch_expense(expense_id: int, body: s.ExpenseUpdate, request: Request, db: Session = Depends(get_db)):
    return _update_expense(expense_id, body, request, db)


@router.delete("/expenses/{expense_id}", status_code=204)
def delete_expense(expense_id: int, request: Request, reason: Optional[str] = ReasonQ, db: Session = Depends(get_db)):
    def work():
        mr.delete_expense(db, mr.get_expense(db, expense_id), reason)

    return idem.run(db, request, None, 204, work)


# ---------- savings account ----------
@router.post("/savings", response_model=s.SavingsOut, status_code=201)
def create_savings(body: s.SavingsIn, request: Request, db: Session = Depends(get_db)):
    return idem.run(db, request, body, 201, lambda: mr.savings_out(mr.create_savings(db, body)))


@router.get("/savings", response_model=s.SavingsList)
def list_savings(from_date: Optional[dt.date] = None, to_date: Optional[dt.date] = None, db: Session = Depends(get_db)):
    return mr.list_savings(db, from_date, to_date)


@router.get("/savings/{entry_id}", response_model=s.SavingsOut)
def get_savings(entry_id: int, db: Session = Depends(get_db)):
    return mr.savings_out(mr.get_savings(db, entry_id))


def _update_savings(entry_id: int, body: s.SavingsUpdate, request: Request, db: Session):
    def work():
        x = mr.get_savings(db, entry_id)
        mr.update_savings(db, x, body)
        return mr.savings_out(x)

    return idem.run(db, request, body, 200, work)


@router.put("/savings/{entry_id}", response_model=s.SavingsOut)
def update_savings(entry_id: int, body: s.SavingsUpdate, request: Request, db: Session = Depends(get_db)):
    return _update_savings(entry_id, body, request, db)


@router.patch("/savings/{entry_id}", response_model=s.SavingsOut)
def patch_savings(entry_id: int, body: s.SavingsUpdate, request: Request, db: Session = Depends(get_db)):
    return _update_savings(entry_id, body, request, db)


@router.delete("/savings/{entry_id}", status_code=204)
def delete_savings(entry_id: int, request: Request, reason: Optional[str] = ReasonQ, db: Session = Depends(get_db)):
    def work():
        mr.delete_savings(db, mr.get_savings(db, entry_id), reason)

    return idem.run(db, request, None, 204, work)


# ---------- normal-customer rates ----------
@router.get("/normal-rates", response_model=s.NormalRatesForDate)
def current_normal_rates(business_date: Optional[dt.date] = None, db: Session = Depends(get_db)):
    """Walk-in rate per active fish for a day (default today): day override > newest default.
    `needs_confirmation` lists fish whose rate is carried over from an older day or missing."""
    return rates.rates_listing(db, business_date or today())


@router.get("/normal-rates/{fish_id}/history", response_model=s.NormalRateHistory)
def normal_rate_history(fish_id: int, db: Session = Depends(get_db)):
    return rates.history(db, fish_id)


@router.put("/normal-rates/day/{business_date}", response_model=s.NormalRatesForDate)
def set_day_rates(business_date: dt.date, body: s.NormalDayRatesIn, request: Request, db: Session = Depends(get_db)):
    """Set today's walk-in rates for several fish in one call (all or nothing)."""
    return idem.run(db, request, body, 200, lambda: rates.set_day_rates(db, business_date, body.rates))


@router.put("/normal-rates/{fish_id}", response_model=s.NormalRateOut)
def set_default_rate(fish_id: int, body: s.NormalRateIn, request: Request, db: Session = Depends(get_db)):
    """New DEFAULT rate from `effective_from` (default today). History is append-only; old journals never change."""
    return idem.run(db, request, body, 200, lambda: rates.set_default(db, fish_id, body.rate, body.effective_from, body.note))


@router.put("/normal-rates/{fish_id}/day/{business_date}", response_model=s.NormalRateOut)
def set_day_rate(fish_id: int, business_date: dt.date, body: s.NormalDayRateIn, request: Request,
                 db: Session = Depends(get_db)):
    return idem.run(db, request, body, 200, lambda: rates.set_day_rate(db, fish_id, business_date, body.rate, body.note))


@router.delete("/normal-rates/{fish_id}/day/{business_date}", status_code=204)
def delete_day_rate(fish_id: int, business_date: dt.date, request: Request, db: Session = Depends(get_db)):
    return idem.run(db, request, None, 204, lambda: rates.delete_day_rate(db, fish_id, business_date))
