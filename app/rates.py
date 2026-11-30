"""Normal-customer (walk-in) rates: a default per fish with history, plus one-day overrides."""
import datetime as dt
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit
from . import models as m
from .errors import invalid, not_found
from .numbers import money
from .timeutil import today


@dataclass
class RateInfo:
    rate: Optional[object]  # Decimal or None
    source: str  # day_override | default | none
    effective_from: Optional[dt.date]
    is_carried_over: bool


NONE = RateInfo(None, "none", None, False)


def rates_for_date(db: Session, d: dt.date) -> dict[int, RateInfo]:
    """Applicable walk-in rate per fish on business day `d` (day override > newest default effective <= d)."""
    out: dict[int, RateInfo] = {}
    defaults = db.scalars(
        select(m.NormalRate).where(m.NormalRate.effective_from <= d).order_by(m.NormalRate.effective_from, m.NormalRate.id)
    ).all()
    for r in defaults:  # ascending, so the last row per fish wins
        out[r.fish_id] = RateInfo(money(r.rate), "default", r.effective_from, r.effective_from < d)
    for o in db.scalars(select(m.NormalDayRate).where(m.NormalDayRate.business_date == d)):
        out[o.fish_id] = RateInfo(money(o.rate), "day_override", d, False)
    return out


def rate_out(fish: m.Fish, info: Optional[RateInfo]) -> dict:
    info = info or NONE
    return dict(fish_id=fish.id, fish_name=fish.name, rate=info.rate, source=info.source,
                effective_from=info.effective_from, is_carried_over=info.is_carried_over)


def rates_listing(db: Session, d: dt.date) -> dict:
    infos = rates_for_date(db, d)
    fish = db.scalars(select(m.Fish).where(m.Fish.is_active.is_(True)).order_by(m.Fish.name)).all()
    rows = [rate_out(f, infos.get(f.id)) for f in fish]
    needs = [r["fish_id"] for r in rows if r["source"] == "none" or r["is_carried_over"]]
    return dict(business_date=d, rates=rows, needs_confirmation=needs)


def _fish(db: Session, fish_id: int) -> m.Fish:
    f = db.get(m.Fish, fish_id)
    if f is None:
        raise not_found("Fish", fish_id)
    return f


def set_default(db: Session, fish_id: int, rate, effective_from: dt.date, note: Optional[str]) -> dict:
    fish = _fish(db, fish_id)
    db.add(m.NormalRate(fish_id=fish.id, rate=money(rate), effective_from=effective_from, note=note))
    db.flush()
    return rate_out(fish, rates_for_date(db, today()).get(fish.id))


def set_day_rate(db: Session, fish_id: int, d: dt.date, rate, note: Optional[str]) -> dict:
    fish = _fish(db, fish_id)
    row = db.scalar(select(m.NormalDayRate).where(m.NormalDayRate.fish_id == fish.id, m.NormalDayRate.business_date == d))
    if row is None:
        db.add(m.NormalDayRate(fish_id=fish.id, business_date=d, rate=money(rate), note=note))
    else:
        before = dict(rate=money(row.rate), note=row.note)
        row.rate, row.note = money(rate), note
        db.flush()
        audit.record(db, "normal_day_rate", row.id, "update", None, before, dict(rate=money(rate), note=note))
    db.flush()
    return rate_out(fish, rates_for_date(db, d).get(fish.id))


def set_day_rates(db: Session, d: dt.date, items) -> dict:
    seen = set()
    for it in items:
        if it.fish_id in seen:
            raise invalid(f"Fish {it.fish_id} appears twice", "duplicate_item")
        seen.add(it.fish_id)
    for it in items:
        set_day_rate(db, it.fish_id, d, it.rate, it.note)
    return rates_listing(db, d)


def delete_day_rate(db: Session, fish_id: int, d: dt.date):
    row = db.scalar(select(m.NormalDayRate).where(m.NormalDayRate.fish_id == fish_id, m.NormalDayRate.business_date == d))
    if row is None:
        raise not_found("Day rate for fish", fish_id)
    audit.record(db, "normal_day_rate", row.id, "delete", None, dict(rate=money(row.rate), note=row.note, date=d))
    db.delete(row)
    db.flush()


def history(db: Session, fish_id: int) -> dict:
    fish = _fish(db, fish_id)
    rows = []
    for r in db.scalars(select(m.NormalRate).where(m.NormalRate.fish_id == fish_id)):
        rows.append(dict(id=r.id, kind="default", rate=money(r.rate), effective_date=r.effective_from,
                         note=r.note, created_at=r.created_at))
    for r in db.scalars(select(m.NormalDayRate).where(m.NormalDayRate.fish_id == fish_id)):
        rows.append(dict(id=r.id, kind="day_override", rate=money(r.rate), effective_date=r.business_date,
                         note=r.note, created_at=r.created_at))
    rows.sort(key=lambda x: (x["effective_date"], x["created_at"], x["id"]), reverse=True)
    return dict(fish_id=fish.id, fish_name=fish.name,
                current=rate_out(fish, rates_for_date(db, today()).get(fish.id)), history=rows)
