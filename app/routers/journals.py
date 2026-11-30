import datetime as dt
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import idempotency as idem
from .. import models as m
from .. import schemas as s
from .. import services as svc
from ..database import get_db
from ..timeutil import today

router = APIRouter(tags=["journals"])


def _detail(db, j):
    return svc.journal_detail(db, j)


@router.post("/journals", response_model=s.JournalDetail, status_code=201)
def start_journal(body: s.JournalCreate, request: Request, db: Session = Depends(get_db)):
    def work():
        j = svc.create_journal(db, body.business_date or today(), body.note)
        return _detail(db, j)

    return idem.run(db, request, body, 201, work)


@router.get("/journals/open", response_model=s.OpenJournals)
def list_open_journals(db: Session = Depends(get_db)):
    """Journals still open, OLDEST first. A new day cannot be started while an older one is open."""
    return dict(open_journals=[dict(id=j.id, business_date=j.business_date) for j in svc.open_journals(db)])


@router.get("/journals/by-date/{business_date}", response_model=s.JournalDetail)
def journal_by_date(business_date: dt.date, db: Session = Depends(get_db)):
    j = db.scalar(select(m.Journal).where(m.Journal.business_date == business_date))
    if j is None:
        raise svc.not_found("Journal for", business_date)
    return _detail(db, j)


@router.get("/journals/{journal_id}", response_model=s.JournalDetail)
def get_journal(journal_id: int, db: Session = Depends(get_db)):
    return _detail(db, svc.get_or_404(db, m.Journal, journal_id, "Journal"))


@router.patch("/journals/{journal_id}", response_model=s.JournalDetail)
def patch_journal(journal_id: int, body: s.JournalPatch, request: Request, db: Session = Depends(get_db)):
    def work():
        j = svc.get_or_404(db, m.Journal, journal_id, "Journal")
        svc.patch_journal(db, j, body)
        return _detail(db, j)

    return idem.run(db, request, body, 200, work)


@router.get("/journals/{journal_id}/opening-suggestions", response_model=s.OpeningSuggestions)
def get_opening_suggestions(journal_id: int, db: Session = Depends(get_db)):
    """Yesterday's closing as a SUGGESTION only. It never becomes stock until the owner confirms it."""
    return svc.opening_suggestions(db, svc.get_or_404(db, m.Journal, journal_id, "Journal"))


@router.put("/journals/{journal_id}/opening-stock", response_model=s.JournalDetail)
def confirm_opening_stock(journal_id: int, body: s.OpeningIn, request: Request, db: Session = Depends(get_db)):
    def work():
        j = svc.get_or_404(db, m.Journal, journal_id, "Journal")
        svc.set_opening_stock(db, j, body)
        return _detail(db, j)

    return idem.run(db, request, body, 200, work)


@router.delete("/journals/{journal_id}/opening-stock/{fish_id}", response_model=s.JournalDetail)
def remove_opening_stock(journal_id: int, fish_id: int, request: Request, db: Session = Depends(get_db)):
    def work():
        j = svc.get_or_404(db, m.Journal, journal_id, "Journal")
        svc.delete_opening_row(db, j, fish_id)
        return _detail(db, j)

    return idem.run(db, request, None, 200, work)


@router.post("/journals/{journal_id}/close-preview", response_model=s.ClosePreview)
def close_preview(journal_id: int, body: s.ClosingIn, db: Session = Depends(get_db)):
    j = svc.get_or_404(db, m.Journal, journal_id, "Journal")
    out = svc.close_preview(db, j, body)
    db.rollback()  # preview never saves
    return out


@router.post("/journals/{journal_id}/close", response_model=s.JournalDetail)
def close_journal(journal_id: int, body: s.ClosingIn, request: Request, db: Session = Depends(get_db)):
    def work():
        j = svc.get_or_404(db, m.Journal, journal_id, "Journal")
        svc.close_journal(db, j, body)  # validates everything again
        return _detail(db, j)

    return idem.run(db, request, body, 200, work)


@router.post("/journals/{journal_id}/reopen", response_model=s.JournalDetail)
def reopen_journal(journal_id: int, body: s.ReopenIn, request: Request, db: Session = Depends(get_db)):
    def work():
        j = svc.get_or_404(db, m.Journal, journal_id, "Journal")
        svc.reopen_journal(db, j, body)
        return _detail(db, j)

    return idem.run(db, request, body, 200, work)


@router.get("/history", response_model=list[s.HistoryRow])
def history(
    from_date: Optional[dt.date] = None,
    to_date: Optional[dt.date] = None,
    limit: int = Query(60, ge=1, le=366),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    q = select(m.Journal).order_by(m.Journal.business_date.desc()).limit(limit).offset(offset)
    if from_date:
        q = q.where(m.Journal.business_date >= from_date)
    if to_date:
        q = q.where(m.Journal.business_date <= to_date)
    out = []
    for j in db.scalars(q):
        closed = j.status == "closed"
        cash = svc.money(j.cash_amount) if closed else None
        upi = svc.money(j.upi_amount) if closed else None
        out.append(dict(id=j.id, business_date=j.business_date, status=j.status, cash_amount=cash,
                        upi_amount=upi, total_money=svc.money(cash + upi) if closed else None, note=j.note))
    return out
