import math
from contextlib import asynccontextmanager
from pathlib import Path, PurePath

from fastapi import FastAPI, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import Scope

from app import content_capture, guardrails, idempotency, providers, ratelimit
from app.config import settings
from app.csrf import CSRFMiddleware
from app.db import Base, SessionLocal, engine
from app.gateway import UpstreamHTTPError
from app.idempotency import IdempotencyReplay
from app.routers import (
    account,
    audio,
    auth,
    embeddings,
    gemini,
    images,
    integration,
    keys,
    messages,
    openai_compat,
    proxy,
    responses,
    usage,
    workspace,
)
from app.routers import guardrails as guardrails_router
from app.routers import providers as providers_router
from app.routers import requests as requests_router

STATIC_DIR = Path(__file__).parent / "static"


# The first path segments the API owns. An address under one of them that no route answered is a wrong URL, not a page of
# the app: it gets a real 404 (JSON, like every other API error) rather than the HTML shell with status 200, which an SDK
# or a script would try to read as JSON and fail on in a confusing way.
API_PREFIXES = frozenset({"api", "v1", "v1beta"})


def _is_api_path(path: str) -> bool:
    """True for a path under an API prefix. StaticFiles hands over a path joined with the platform's own separator
    (a backslash on Windows), so it is split with the platform's own rules, not on a slash."""
    parts = PurePath(path.lstrip("/\\")).parts
    return bool(parts) and parts[0] in API_PREFIXES


class SPAStaticFiles(StaticFiles):
    """Serve the built SPA. Real files are resolved by StaticFiles, whose
    lookup enforces path containment (traversal attempts resolve outside the
    directory and 404). Any other unmatched path returns index.html so
    client-side routes (/dashboard, /requests, ...) survive a refresh, except
    under an API prefix, where a path no route answered is a plain 404."""

    async def get_response(self, path: str, scope: Scope):
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404:
                raise
            if _is_api_path(path):
                raise
            return await super().get_response("index.html", scope)


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        from app.bootstrap import bootstrap

        bootstrap(db)  # schema migration
    idempotency.cleanup_expired_startup()  # sweep expired idempotency records
    content_capture.cleanup_expired_startup()  # delete stored prompt/response content past its retention
    guardrails.cleanup_expired_startup()  # delete guardrail hits and blocked rows past their 30-day retention
    providers.warm_cache()  # best-effort liveness check for any configured provider
    yield
    providers.close_client()
    ratelimit.close_client()


app = FastAPI(
    title="LLM Usage Tracker",
    version=settings.VERSION,
    lifespan=lifespan,
)

# Registered before CORS on purpose: the last-added middleware is outermost, so CORS
# still wraps (and decorates) a CSRF rejection in cross-origin dev.
app.add_middleware(CSRFMiddleware)

if settings.cors_origins_list:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,  # the session cookie rides on cross-origin dev requests
        allow_methods=["*"],
        allow_headers=["*"],
    )


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok", "version": settings.VERSION}


@app.get("/version")
def version() -> dict:
    """Deployment identity, for drift detection (see scripts/check_drift.py).

    `version` is the hand-maintained app release string (unchanged). `commit`
    and `branch` are the exact deployed Git identity, read from Render's runtime
    env (RENDER_GIT_COMMIT / RENDER_GIT_BRANCH); both are null off-Render
    (local / docker-compose) — a local SHA is never fabricated. The commit SHA
    is public (it's in the public repo), so this endpoint stays unauthenticated
    like /healthz and never exposes any secret."""
    return {
        "version": settings.VERSION,
        "commit": settings.RENDER_GIT_COMMIT or None,
        "branch": settings.RENDER_GIT_BRANCH or None,
    }


def _finite_safe(obj):
    """The same value with every non-finite float (inf, nan) written as text: a validation error echoes the rejected
    input back, and JSON cannot carry Infinity, so echoing one made the 422 itself fail as a 500."""
    if isinstance(obj, float) and not math.isfinite(obj):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _finite_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite_safe(v) for v in obj]
    return obj


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's own 422 body (`{"detail": [...]}`), made safe to encode when the rejected input was Infinity or NaN."""
    return JSONResponse(status_code=422, content={"detail": _finite_safe(jsonable_encoder(exc.errors()))})


@app.exception_handler(UpstreamHTTPError)
async def upstream_http_error_handler(_: Request, exc: UpstreamHTTPError) -> Response:
    """A native passthrough endpoint's real provider error — relayed with the
    provider's own status code and body, untouched, matching the success
    path's "raw provider response" contract. See UpstreamHTTPError."""
    return Response(
        content=exc.content,
        status_code=exc.status_code,
        media_type=exc.content_type or "application/json",
    )


@app.exception_handler(IdempotencyReplay)
async def idempotency_replay_handler(_: Request, exc: IdempotencyReplay) -> Response:
    """Replay a stored idempotent response byte-for-byte with its original
    status and content-type, so a retry with the same Idempotency-Key returns
    exactly what the first call did without touching the provider. See
    app.idempotency."""
    return Response(
        content=exc.content,
        status_code=exc.status_code,
        media_type=exc.content_type,
        headers={"Idempotent-Replayed": "true"},
    )


app.include_router(auth.router)
app.include_router(account.router)
app.include_router(workspace.router)
app.include_router(keys.router)
app.include_router(integration.router)
app.include_router(proxy.router)
app.include_router(openai_compat.router)
app.include_router(messages.router)
app.include_router(responses.router)
app.include_router(embeddings.router)
app.include_router(images.router)
app.include_router(audio.router)
app.include_router(gemini.router)
app.include_router(guardrails_router.router)
app.include_router(providers_router.router)
app.include_router(requests_router.router)
app.include_router(usage.router)


# Serve the built React SPA (only present in the production image). Mounted last
# so /api/*, /v1/*, /healthz, /docs all take precedence.
if STATIC_DIR.is_dir():
    app.mount("/", SPAStaticFiles(directory=STATIC_DIR, html=True), name="spa")
