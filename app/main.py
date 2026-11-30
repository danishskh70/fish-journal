import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import models  # noqa: F401  (register tables)
from .config import settings, validate_settings
from .database import SessionLocal
from .errors import install_error_handlers
from .routers import accounts, auth, journals, masters, meta, money, transactions, udhar
from .security import require_auth

logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("fish_journal")


@asynccontextmanager
async def lifespan(_: FastAPI):
    validate_settings()  # schema is created by Alembic: `alembic upgrade head`
    yield


app = FastAPI(
    title="Fish Business Daily Journal API", version=meta.API_VERSION, lifespan=lifespan,
    docs_url="/docs" if settings.enable_docs else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.enable_docs else None,
)
app.add_middleware(
    CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"], allow_headers=["*"],
    expose_headers=["Idempotent-Replay", "X-Request-ID"],
)
install_error_handlers(app)


@app.middleware("http")
async def request_log(request: Request, call_next):
    rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    start = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Request-ID"] = rid
    if request.url.path != "/health":
        log.info("%s %s -> %s %.0fms rid=%s", request.method, request.url.path, response.status_code,
                 (time.perf_counter() - start) * 1000, rid)
    return response


app.include_router(auth.router, prefix="/api/v1")
app.include_router(meta.public, prefix="/api/v1")
for r in (masters.router, journals.router, transactions.router, accounts.router, money.router, udhar.router, meta.router):
    app.include_router(r, prefix="/api/v1", dependencies=[Depends(require_auth)])


@app.get("/health", tags=["meta"])
@app.head("/health", tags=["meta"])
def health():
    return {"status": "ok"}


@app.get("/health/ready", tags=["meta"])
@app.head("/health/ready", tags=["meta"])
def health_ready():
    """Liveness plus a real database round trip (use this for the load balancer / uptime monitor)."""
    try:
        with SessionLocal() as db:
            meta.ready(db)
    except Exception:
        log.exception("readiness check failed")
        return JSONResponse({"status": "database_unavailable"}, status_code=503)
    return {"status": "ok"}
