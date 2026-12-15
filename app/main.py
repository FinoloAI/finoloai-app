import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from sqlalchemy import text

from .config import get_settings
from .db import Base, SessionLocal, engine
from .ratelimit import limiter
from .routers import analytics, auth, groww

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("finolo")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    s.validate_for_production()
    if s.environment != "production":
        # Dev convenience; production schema is managed by Alembic migrations.
        Base.metadata.create_all(engine)
    worker = None
    if s.run_worker_in_api:
        from .worker import Worker

        worker = Worker()
        threading.Thread(target=worker.run_forever, daemon=True, name="finolo-worker").start()
    yield
    if worker:
        worker.stop_event.set()


settings = get_settings()
app = FastAPI(
    title="Finolo AI API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None if settings.environment == "production" else "/api/docs",
    openapi_url=None if settings.environment == "production" else "/api/openapi.json",
)
app.state.limiter = limiter

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type"],
)


@app.exception_handler(RateLimitExceeded)
async def _rate_limited(request: Request, exc: RateLimitExceeded):
    return JSONResponse({"detail": "Too many attempts. Please wait a minute and try again."}, status_code=429)


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    log.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "Internal server error"}, status_code=500)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Cache-Control", "no-store")
    return response


app.include_router(auth.router)
app.include_router(groww.router)
app.include_router(analytics.router)


@app.get("/api/health")
def health():
    with SessionLocal() as db:
        db.execute(text("SELECT 1"))
    return {"status": "ok"}
