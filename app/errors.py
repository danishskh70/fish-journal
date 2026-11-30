"""One error shape for the whole API.

Every error response is JSON:  {"detail": ..., "code": "...", "message": "...", "errors": [...]}
`detail` keeps its older meaning (string, list of strings, or object) so existing clients keep working;
`code` is a stable machine-readable name; `errors` lists per-item problems (batches, validation).
"""
import logging
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("fish_journal")

_DEFAULT_CODES = {
    400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found", 405: "method_not_allowed",
    409: "conflict", 413: "too_large", 422: "invalid", 429: "rate_limited",
}


class AppError(StarletteHTTPException):
    def __init__(self, status_code: int, message: str, code: str, errors: Optional[list] = None,
                 detail: Any = None, extra: Optional[dict] = None, headers: Optional[dict] = None):
        super().__init__(status_code, detail if detail is not None else message, headers=headers)
        self.message = message
        self.code = code
        self.errors = errors or []
        self.extra = extra or {}


def not_found(label: str, id_) -> AppError:
    return AppError(404, f"{label} {id_} not found", "not_found")


def conflict(msg: str, code: str = "conflict", **kw) -> AppError:
    return AppError(409, msg, code, **kw)


def invalid(msg: str, code: str = "invalid", **kw) -> AppError:
    return AppError(422, msg, code, **kw)


def _body(status: int, detail, code: str, message: str, errors=None, extra=None) -> dict:
    out = {"detail": detail, "code": code, "message": message, "errors": errors or []}
    out.update(extra or {})
    return jsonable_encoder(out)


def _message_of(detail) -> str:
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        return "; ".join(str(x) for x in detail[:3])
    if isinstance(detail, dict):
        return str(detail.get("warning") or detail.get("message") or "Request failed")
    return "Request failed"


def install_error_handlers(app: FastAPI):
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError):
        return JSONResponse(_body(exc.status_code, exc.detail, exc.code, exc.message, exc.errors, exc.extra),
                            status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException):
        code = _DEFAULT_CODES.get(exc.status_code, "error")
        if isinstance(exc.detail, dict) and exc.detail.get("requires_confirmation"):
            code = "confirmation_required"
        return JSONResponse(_body(exc.status_code, exc.detail, code, _message_of(exc.detail)),
                            status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        errs = []
        for e in exc.errors():
            loc = [str(p) for p in e.get("loc", ()) if p not in ("body", "query", "path")]
            errs.append({"field": ".".join(loc), "message": e.get("msg", "invalid value"), "type": e.get("type")})
        first = errs[0] if errs else {"field": "", "message": "invalid request"}
        msg = f"{first['field']}: {first['message']}" if first["field"] else first["message"]
        return JSONResponse(
            _body(422, jsonable_encoder(exc.errors(), custom_encoder={Exception: str}), "validation_error", msg, errs),
            status_code=422)

    @app.exception_handler(IntegrityError)
    async def _integrity(_: Request, exc: IntegrityError):
        log.warning("integrity error: %s", exc.orig)
        return JSONResponse(_body(409, "The change conflicts with existing data", "conflict",
                                  "The change conflicts with existing data"), status_code=409)

    @app.exception_handler(OperationalError)
    async def _operational(_: Request, exc: OperationalError):
        log.error("database operational error: %s", exc.orig)
        return JSONResponse(_body(503, "Database busy or unavailable. Try again.", "database_unavailable",
                                  "Database busy or unavailable. Try again."), status_code=503,
                            headers={"Retry-After": "2"})

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(_body(500, "Internal server error", "internal_error", "Internal server error"),
                            status_code=500)
