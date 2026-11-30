"""Startup, update notice, audit log. `public` has no login (needed before the owner signs in)."""
import re
from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .. import audit, money_records, rates
from .. import models as m
from .. import schemas as s
from .. import services as svc
from ..config import settings
from ..database import get_db
from ..timeutil import today, utcnow
from .masters import hotel_out, supplier_out

API_VERSION = "2.1.0"
FEATURES = [
    "purchase_batches", "hotel_sale_batches", "idempotency_keys", "optional_opening_stock", "opening_suggestions",
    "normal_rates", "close_preview_reconciliation", "expenses", "savings", "audit_log", "older_open_journal_guard",
    "reopen_reason", "bootstrap", "app_update_notice", "partial_updates", "udhar",
]

public = APIRouter(tags=["meta"])
router = APIRouter(tags=["meta"])


def _ver(v: str):
    return [int(x) for x in re.findall(r"\d+", v or "")]


@public.get("/meta")
def meta():
    return dict(api_version=API_VERSION, features=FEATURES, server_time=utcnow().isoformat() + "Z",
                business_date=today(), business_timezone=settings.business_tz,
                idempotency_header="Idempotency-Key", requires_reopen_reason=settings.require_reopen_reason)


@public.get("/app-update")
def app_update(current_version: Optional[str] = None):
    """In-app update notice. Set LATEST_APP_VERSION / MIN_APP_VERSION / APP_DOWNLOAD_URL / APP_RELEASE_NOTES."""
    latest, minimum = settings.latest_app_version, settings.min_app_version
    cur = _ver(current_version or "")
    return dict(
        latest_version=latest or None, min_version=minimum or None, download_url=settings.app_download_url or None,
        release_notes=settings.app_release_notes or None,
        update_available=bool(latest and cur and _ver(latest) > cur),
        update_required=bool(minimum and cur and _ver(minimum) > cur),
    )


@router.get("/bootstrap", response_model=s.Bootstrap)
def bootstrap(db: Session = Depends(get_db)):
    """Everything the app needs on start, in one call."""
    d = today()
    dash = svc.dashboard(db, d)
    fish = db.scalars(select(m.Fish).where(m.Fish.is_active.is_(True)).order_by(m.Fish.name)).all()
    return dict(
        business_date=d, business_timezone=settings.business_tz,
        fish=[dict(id=f.id, name=f.name, is_active=f.is_active) for f in fish],
        suppliers=[supplier_out(db, x) for x in db.scalars(select(m.Supplier).where(m.Supplier.is_active.is_(True)).order_by(m.Supplier.name))],
        hotels=[hotel_out(db, h) for h in db.scalars(select(m.Hotel).where(m.Hotel.is_active.is_(True)).order_by(m.Hotel.name))],
        normal_rates=rates.rates_listing(db, d),
        open_journals=[dict(id=j.id, business_date=j.business_date) for j in svc.open_journals(db)],
        today_journal=dash["journal"], dashboard=dash, savings_balance=money_records.savings_balance(db),
    )


@router.get("/audit-log", response_model=list[s.AuditOut])
def audit_log(entity: Optional[str] = None, entity_id: Optional[int] = None, limit: int = 100,
              db: Session = Depends(get_db)):
    return audit.list_entries(db, entity, entity_id, limit)


def ready(db: Session) -> bool:
    db.execute(text("SELECT 1"))
    return True
