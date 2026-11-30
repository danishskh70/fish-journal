"""Udhar: credit given to people, repayments, clearing."""
import datetime as dt
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from .. import idempotency as idem
from .. import schemas as s
from .. import udhar as ud
from ..database import get_db

router = APIRouter(tags=["udhar"])
ReasonQ = Query(None, max_length=500, description="Why this is being deleted (kept in the audit log)")


@router.post("/udhar", response_model=s.UdharOut, status_code=201)
def create_udhar(body: s.UdharIn, request: Request, db: Session = Depends(get_db)):
    """Give credit to a person. It shows in the money of `entry_date` (journal detail -> `udhar`)."""
    return idem.run(db, request, body, 201, lambda: ud.udhar_out(ud.create(db, body)))


@router.get("/udhar", response_model=s.UdharList)
def list_udhar(status: Literal["all", "open", "cleared"] = "all", person: Optional[str] = None,
               from_date: Optional[dt.date] = None, to_date: Optional[dt.date] = None, db: Session = Depends(get_db)):
    return ud.list_entries(db, status, person, from_date, to_date)


@router.get("/udhar/people", response_model=list[s.UdharPerson])
def udhar_people(only_open: bool = True, db: Session = Depends(get_db)):
    """Who owes the shop, biggest first. Use for the udhar home screen and name autocomplete."""
    return ud.people(db, only_open)


@router.get("/udhar/{udhar_id}", response_model=s.UdharOut)
def get_udhar(udhar_id: int, db: Session = Depends(get_db)):
    return ud.udhar_out(ud.get(db, udhar_id))


def _update(udhar_id: int, body: s.UdharUpdate, request: Request, db: Session):
    def work():
        u = ud.get(db, udhar_id)
        ud.update(db, u, body)
        return ud.udhar_out(u)

    return idem.run(db, request, body, 200, work)


@router.put("/udhar/{udhar_id}", response_model=s.UdharOut)
def update_udhar(udhar_id: int, body: s.UdharUpdate, request: Request, db: Session = Depends(get_db)):
    return _update(udhar_id, body, request, db)


@router.patch("/udhar/{udhar_id}", response_model=s.UdharOut)
def patch_udhar(udhar_id: int, body: s.UdharUpdate, request: Request, db: Session = Depends(get_db)):
    return _update(udhar_id, body, request, db)


@router.delete("/udhar/{udhar_id}", status_code=204)
def delete_udhar(udhar_id: int, request: Request, reason: Optional[str] = ReasonQ, db: Session = Depends(get_db)):
    return idem.run(db, request, None, 204, lambda: ud.delete(db, ud.get(db, udhar_id), reason))


@router.post("/udhar/{udhar_id}/payments", response_model=s.UdharOut, status_code=201)
def pay_udhar(udhar_id: int, body: s.UdharPaymentIn, request: Request, db: Session = Depends(get_db)):
    """Person pays back part (or all) of it. Cannot be more than what is left."""
    def work():
        ud.add_payment(db, udhar_id, body)
        return ud.udhar_out(ud.get(db, udhar_id))

    return idem.run(db, request, body, 201, work)


@router.post("/udhar/{udhar_id}/settle", response_model=s.UdharOut)
def settle_udhar(udhar_id: int, body: s.UdharSettleIn, request: Request, db: Session = Depends(get_db)):
    """One tap: person paid everything left. Udhar becomes `cleared`."""
    return idem.run(db, request, body, 200, lambda: ud.udhar_out(ud.settle(db, udhar_id, body)))


@router.put("/udhar-payments/{payment_id}", response_model=s.UdharOut)
def update_udhar_payment(payment_id: int, body: s.UdharPaymentUpdate, request: Request, db: Session = Depends(get_db)):
    def work():
        p = ud.get_payment(db, payment_id)
        ud.update_payment(db, p, body)
        return ud.udhar_out(ud.get(db, p.udhar_id))

    return idem.run(db, request, body, 200, work)


@router.delete("/udhar-payments/{payment_id}", status_code=204)
def delete_udhar_payment(payment_id: int, request: Request, reason: Optional[str] = ReasonQ, db: Session = Depends(get_db)):
    """Undo a repayment (the udhar becomes open again)."""
    return idem.run(db, request, None, 204, lambda: ud.delete_payment(db, ud.get_payment(db, payment_id), reason))
