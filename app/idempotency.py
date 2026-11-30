"""Idempotency-Key support for every retryable write.

Client sends   Idempotency-Key: <random string, 8-128 chars>   (a UUID per user action).
 * first request  -> processed; key + response stored in the SAME transaction as the change
 * same key, same request  -> stored response returned again ("Idempotent-Replay: true"), nothing re-done
 * same key, different request -> 409 idempotency_key_reused
 * two identical requests racing -> the database unique constraint lets exactly one win; the loser replays it
Requests without the header behave as before (no de-duplication: two identical purchases are two purchases).
"""
import datetime as dt
import hashlib
import json
import random
import re
from typing import Any, Callable, Optional

from fastapi import Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, TypeAdapter
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import models as m
from .config import settings
from .errors import AppError
from .timeutil import utcnow

HEADER = "Idempotency-Key"
_KEY_RE = re.compile(r"^[A-Za-z0-9._:\-]{8,128}$")


def _hash(endpoint: str, body: Any) -> str:
    canon = json.dumps(jsonable_encoder(body), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(f"{endpoint}\n{canon}".encode()).hexdigest()


def _replay(rec: m.IdempotencyRecord, endpoint: str, h: str) -> Response:
    if rec.endpoint != endpoint or rec.request_hash != h:
        raise AppError(409, "This Idempotency-Key was already used for a different request.",
                       "idempotency_key_reused")
    if rec.status_code is None:  # cannot happen (key and result commit together) but never guess
        raise AppError(409, "A request with this Idempotency-Key is still being processed. Retry shortly.",
                       "idempotency_in_progress", headers={"Retry-After": "1"})
    headers = {"Idempotent-Replay": "true"}
    if rec.response_body is None:
        return Response(status_code=rec.status_code, headers=headers)
    return JSONResponse(json.loads(rec.response_body), status_code=rec.status_code, headers=headers)


def _purge_old(db: Session):
    cutoff = utcnow().replace(microsecond=0) - dt.timedelta(days=settings.idempotency_ttl_days)
    db.execute(delete(m.IdempotencyRecord).where(m.IdempotencyRecord.created_at < cutoff))


def run(db: Session, request: Request, body: Optional[BaseModel], status: int,
        producer: Callable[[], Any]) -> Response:
    """Run `producer` (it does the work and returns the response as pydantic model / dict / None),
    commit, and return it. With an Idempotency-Key the whole thing is made exactly-once."""
    key = request.headers.get(HEADER)
    sent = body.model_dump(mode="json", exclude_unset=True) if body is not None else None
    if key is not None and not _KEY_RE.match(key):
        raise AppError(422, "Idempotency-Key must be 8-128 characters: letters, digits, . _ : -",
                       "invalid_idempotency_key")

    route = request.scope.get("route")
    adapter = TypeAdapter(route.response_model) if getattr(route, "response_model", None) is not None else None

    def finish(payload) -> tuple[Optional[Any], Optional[str]]:
        if payload is None:
            return None, None
        if isinstance(payload, BaseModel):
            data = payload.model_dump(mode="json")
        elif adapter is not None:  # same validation/serialisation FastAPI would apply: numbers, 'Z' times, no extra keys
            data = adapter.dump_python(adapter.validate_python(payload, from_attributes=True), mode="json")
        else:
            data = jsonable_encoder(payload)
        return data, json.dumps(data, separators=(",", ":"))

    if key is None:
        data, _ = finish(producer())
        db.commit()
        return Response(status_code=status) if data is None else JSONResponse(data, status_code=status)

    endpoint = f"{request.method} {request.url.path}"
    h = _hash(f"{endpoint}?{request.url.query}", sent)
    existing = db.scalar(select(m.IdempotencyRecord).where(m.IdempotencyRecord.key == key))
    if existing is not None:
        return _replay(existing, endpoint, h)

    rec = m.IdempotencyRecord(key=key, endpoint=endpoint, request_hash=h)
    db.add(rec)
    try:
        db.flush()  # claims the key; a concurrent twin waits here and then loses
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(m.IdempotencyRecord).where(m.IdempotencyRecord.key == key))
        if existing is None:
            raise
        return _replay(existing, endpoint, h)

    data, text = finish(producer())
    rec.status_code, rec.response_body = status, text
    if random.random() < 0.02:
        _purge_old(db)
    try:
        db.commit()
    except IntegrityError:  # twin committed first (databases that only detect the clash at commit)
        db.rollback()
        existing = db.scalar(select(m.IdempotencyRecord).where(m.IdempotencyRecord.key == key))
        if existing is None:
            raise
        return _replay(existing, endpoint, h)
    return Response(status_code=status) if data is None else JSONResponse(data, status_code=status)
