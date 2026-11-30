"""Audit trail: a record's old values are kept whenever it is edited or deleted."""
import json
from typing import Any, Optional

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models as m


def _dump(v: Any) -> Optional[str]:
    return None if v is None else json.dumps(jsonable_encoder(v), separators=(",", ":"))


def record(db: Session, entity: str, entity_id: int, action: str, reason: Optional[str] = None,
           before: Any = None, after: Any = None):
    reason = (reason or "").strip() or None
    db.add(m.AuditLog(entity=entity, entity_id=entity_id, action=action, reason=reason,
                      before=_dump(before), after=_dump(after)))


def list_entries(db: Session, entity: Optional[str], entity_id: Optional[int], limit: int) -> list[dict]:
    q = select(m.AuditLog).order_by(m.AuditLog.id.desc()).limit(min(max(limit, 1), 500))
    if entity:
        q = q.where(m.AuditLog.entity == entity)
    if entity_id is not None:
        q = q.where(m.AuditLog.entity_id == entity_id)
    out = []
    for a in db.scalars(q):
        out.append(dict(
            id=a.id, entity=a.entity, entity_id=a.entity_id, action=a.action, reason=a.reason,
            before=json.loads(a.before) if a.before else None, after=json.loads(a.after) if a.after else None,
            created_at=a.created_at,
        ))
    return out
