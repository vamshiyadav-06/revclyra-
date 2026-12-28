import logging
import asyncio
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import anyio.to_thread
import jwt
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as ConnectionPoolTimeout
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from backend.app.config import APP_VERSION, settings, security_settings_errors
from backend.app.security.auth import decode_access_token
from backend.app.security.ratelimit import client_ip, rate_limiter, warn_if_not_shared
from backend.app.security.body_size import BodyTooLarge, RequestBodySizeLimitMiddleware
from backend.app.database import init_db, SessionLocal, DatabaseConnectionError, describe_target
from backend.app.services.retrieval_service import retrieval_service
from backend.app.services.readiness import (
    cancel_deferred_startup, embedding_settings_errors, preload_settled, readiness_report, start_after_startup_work,
    start_model_preload,
)
from backend.app.services.capacity import BUSY_DETAIL, answer_bulkhead, sizing_warning
from backend.app.api.auth import router as auth_router
from backend.app.api.mfa import router as mfa_router
from backend.app.api.chats import router as chats_router
from backend.app.api.generated_files import documents_router as generated_documents_router
from backend.app.api.generated_files import router as generated_files_router
from backend.app.api.projects import router as projects_router
from backend.app.api.memories import router as memories_router
from backend.app.api.messages import router as messages_router
from backend.app.api.rag import router as rag_router
from backend.app.api.admin import router as admin_router
from backend.app.api.rag_inspect import router as rag_inspect_router
from backend.app.api.documents import router as documents_router
from backend.app.api.knowledge_categories import router as knowledge_categories_router
from backend.app.api.shared import router as shared_router
from backend.app.api.organisations import router as organisations_router
from backend.app.api.admin_organisations import router as admin_organisations_router
from backend.app.api.document_discovery import router as document_discovery_router
from backend.app.api.knowledge_intel import router as knowledge_intel_router
from backend.app.api.github_ingestion import router as github_ingestion_router
from backend.app.api.notifications import router as notifications_router
from backend.app.api.llm_monitoring import router as llm_monitoring_router
from backend.app.api.llm_resources import admin_router as llm_resources_admin_router, user_router as llm_queue_router
from backend.app.api.token_optimizer import admin_router as token_optimizer_admin_router

from backend.app.logging_config import setup_logging
from backend.app.observability.request_context import RequestContextMiddleware
from backend.app.api.metrics import router as metrics_router
from backend.app.ingestion.worker import ensure_embedded_worker, stop_embedded_worker

setup_logging()
logger = logging.getLogger("server")

def _start_ingestion_worker() -> None:
    try:
        ensure_embedded_worker()
    except Exception as exc:
        logger.error("[INGESTION] Embedded ingestion worker not started (%s)", type(exc).__name__)


def _start_github_crawler() -> None:
    try:
        from backend.app.services.github_ingest import runner as github_runner
        github_runner.ensure_running()
    except Exception as exc:
        logger.error("[GITHUB] Crawler threads not started (%s)", type(exc).__name__)


def _start_knowledge_monitor() -> None:
    try:
        from backend.app.services.knowledge_intel.monitor import ensure_monitor
        ensure_monitor()
    except Exception as exc:
        logger.error("[KNOWLEDGE] Knowledge monitor not started (%s)", type(exc).__name__)


def _startup_work_done() -> bool:
    """The model preload and the retrieval index warm-up (successful or not) have finished."""
    return preload_settled() and not retrieval_service.warm_up_running()


@asynccontextmanager
async def lifespan(app: FastAPI):
    insecure = security_settings_errors()
    if insecure:
        for problem in insecure:
            logger.critical("INSECURE CONFIGURATION - backend not started. %s", problem)
        raise RuntimeError("Insecure configuration in .env: " + " ".join(insecure))
    warn_if_not_shared()
    embedding_problems = embedding_settings_errors()
    if embedding_problems:
        for problem in embedding_problems:
            logger.critical("INVALID EMBEDDING CONFIGURATION - backend not started. %s", problem)
        raise RuntimeError("Invalid embedding configuration: " + " ".join(embedding_problems))
    try:
        # Synchronous endpoints share this pool; the framework default (40) is small for many users.
        anyio.to_thread.current_default_thread_limiter().total_tokens = settings.THREADPOOL_SIZE
    except Exception as exc:
        logger.warning("[CAPACITY] Could not set the thread pool size (%s)", type(exc).__name__)
    capacity_warning = sizing_warning()
    if capacity_warning:
        logger.warning("[CAPACITY] %s", capacity_warning)
    logger.info("[SERVER] Starting SAP BRIM AI backend (environment: %s, version: %s)...", settings.ENVIRONMENT, APP_VERSION)
    logger.info("[DATABASE] Connecting to PostgreSQL at %s...", describe_target(settings.DATABASE_URL))
    try:
        init_db()
        logger.info("[DATABASE] Connected successfully to PostgreSQL (pgvector active)")
    except DatabaseConnectionError as exc:
        logger.critical("[DATABASE ERROR] DATABASE UNAVAILABLE - backend not started. %s", exc)
        raise
    if settings.RETRIEVAL_CACHE_WARMUP:
        retrieval_service.schedule_warm_up(delay=0.0)
    if settings.EMBEDDING_PRELOAD:
        # Background load + warm of the required models, after the index warm-up scheduled above (they slow each
        # other down when run together); /health/ready stays not-ready until it finishes.
        start_model_preload()
    # What user requests need (models, retrieval index) is prepared first; the background services below start
    # when that is done (or after STARTUP_BACKGROUND_MAX_DELAY_SECONDS), so they do not compete with it.
    background_services = []
    if settings.INGESTION_WORKER_MODE == "embedded":
        # Resumes any queued or interrupted ingestion from its checkpoints (the queue is in the database).
        background_services.append(("[INGESTION] Embedded ingestion worker", _start_ingestion_worker))
        # GitHub crawler threads: idle unless an admin started a job (which survives restarts and resumes here).
        background_services.append(("[GITHUB] Crawler threads", _start_github_crawler))
    if settings.KI_ENABLED:
        # Knowledge Intelligence scheduler: every process starts one; the database lease lets only one work.
        background_services.append(("[KNOWLEDGE] Knowledge monitor", _start_knowledge_monitor))
    start_after_startup_work(background_services, _startup_work_done, settings.STARTUP_BACKGROUND_MAX_DELAY_SECONDS)
    try:
        # Unbilled LLM provider checks (list models / key info); a shared lease lets one worker run them.
        from backend.app.services.llm_health import start_monitor
        start_monitor()
    except Exception as exc:
        logger.error("[HEALTH] LLM provider monitor not started (%s)", type(exc).__name__)
    # Batched writer of the LLM usage history (llm_usage_events / llm_resource_events).
    from backend.app.services.llm_resources.accounting import accounting as llm_accounting
    llm_accounting.start()
    # Takes over waiting answers of workers that stopped (llm_resources/queue.py), at startup and periodically.
    from backend.app.services.llm_resources.queue import request_queue as llm_request_queue
    llm_request_queue.start()
    # Token optimizer tokenizers load in the background (counts are heuristic, and say so, until they are ready).
    from backend.app.services.token_optimizer.tokenizer import tokenizers as optimizer_tokenizers
    optimizer_tokenizers.warm()
    # PDF previews of generated Word documents; re-queues conversions a previous process left unfinished.
    try:
        from backend.app.services.document_preview_worker import preview_worker
        preview_worker.start()
    except Exception as exc:
        logger.error("[PREVIEW] Document preview worker not started (%s)", type(exc).__name__)
    logger.info("[SERVER] SAP BRIM AI backend ready to accept requests.")
    yield
    cancel_deferred_startup()
    from backend.app.services.llm_health import stop_monitor as stop_llm_health_monitor
    await asyncio.to_thread(stop_llm_health_monitor, 5.0)
    from backend.app.services.github_ingest import runner as github_runner
    await asyncio.to_thread(github_runner.stop, 10.0)
    if settings.KI_ENABLED:
        from backend.app.services.knowledge_intel.monitor import stop_monitor
        await asyncio.to_thread(stop_monitor, 10.0)
    logger.info("[SERVER] Shutting down SAP BRIM AI backend.")
    # Running ingestion tasks stop at their next page segment and return to the queue with their checkpoint.
    await asyncio.to_thread(stop_embedded_worker, 10.0)
    from backend.app.services.document_preview_worker import preview_worker
    await asyncio.to_thread(preview_worker.stop, 5.0)
    # Let answers that are still generating finish and be saved before the process exits.
    still_running = await asyncio.to_thread(answer_bulkhead.drain, settings.SHUTDOWN_DRAIN_SECONDS)
    if still_running:
        logger.warning("[SERVER] %d answer(s) were still running when the drain period ended.", still_running)
    # After the drain, so the usage of the answers that just finished is saved too.
    await asyncio.to_thread(llm_accounting.stop, 5.0)
    await asyncio.to_thread(llm_request_queue.stop, 2.0)
    # Queued embedding requests fail fast instead of hanging; scheduler workers stop.
    from backend.app.services.embedding_service import shutdown_embedding_runtimes
    await asyncio.to_thread(shutdown_embedding_runtimes, 5.0)

_production = settings.ENVIRONMENT.lower() == "production"

app = FastAPI(
    title=settings.PROJECT_NAME,
    description="Enterprise SAP Knowledge Assistant with Developer-Managed RAG and Strict Domain Boundaries",
    version=APP_VERSION,
    lifespan=lifespan,
    # The API description is not published in production (AUDIT_REPORT F-42).
    docs_url=None if _production else "/docs",
    redoc_url=None if _production else "/redoc",
    openapi_url=None if _production else "/openapi.json",
)

def _rate_limit_identity(request: Request) -> str:
    """A signature-verified user id, otherwise the client IP. Never the raw Authorization header:
    any random header value would otherwise open a fresh bucket (AUDIT_REPORT F-06)."""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        try:
            return f"user:{decode_access_token(auth[7:])['sub']}"
        except jwt.PyJWTError:
            pass
    return f"ip:{client_ip(request)}"


def _logged_identity(identity: str) -> str:
    """A rate-limit identity as a log line shows it: a signed-in user by the first 8 characters of the id, as the
    chat log names users (no user identifiers in logs); a client address unchanged."""
    kind, _, value = identity.partition(":")
    return f"user:{value[:8]}..." if kind == "user" else identity


def _rate_limit_scope(request: Request):
    path = request.url.path
    # Public organisation endpoints (sign-in, activation, requests) share the auth budget; their handlers
    # add tighter per-IP limits of their own.
    if path.startswith(("/api/auth/", "/api/org/auth/", "/api/org/activation/", "/api/org/requests")):
        return "auth", settings.AUTH_RATE_LIMIT_PER_MINUTE
    # Both chat extraction endpoints share one budget: extract-url makes a server-side fetch of a user-supplied
    # URL, so it must be bounded exactly like document extraction (audit API-03).
    if path.endswith(("extract-document", "extract-url")):
        return "extract", settings.EXTRACT_RATE_LIMIT_PER_MINUTE
    if path.startswith("/api/rag/") or ("/messages" in path and request.method == "POST"):
        # One budget for all answer endpoints and chats, so new chats do not reset it.
        return "answer", settings.ANSWER_RATE_LIMIT_PER_MINUTE
    return None, None


@app.middleware("http")
async def request_security_controls(request: Request, call_next):
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            body_limit = settings.MAX_TOTAL_UPLOAD_BYTES + 1024 * 1024 if request.url.path == "/api/documents/upload" else settings.MAX_REQUEST_BODY_BYTES
            if int(content_length) > body_limit:
                return JSONResponse(status_code=413, content={"detail": "Request body too large."})
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "Invalid content length."})
    scope, limit = _rate_limit_scope(request)
    allowed = True
    if scope:
        allowed = await asyncio.to_thread(rate_limiter.allow, scope, _rate_limit_identity(request), limit, 60)
    if not allowed:
        logger.warning("[SECURITY] Rate limit exceeded on scope='%s' for client=%s", scope,
                       _logged_identity(_rate_limit_identity(request)))
        return JSONResponse(status_code=429, content={"detail": "Too many requests. Try again shortly."})
    response = await call_next(request)
    if request.url.path.startswith("/api/admin") and response.status_code == status.HTTP_401_UNAUTHORIZED:
        # Authentication dependencies run before the admin dependency, so anonymous/invalid-token
        # attempts need one central audit point. No credential or request body is recorded.
        from backend.app.services import audit_log
        audit_log.record("admin_access", "denied", request=request,
                         details={"reason": "authentication_required"})
    return response


DOCS_PATHS = {"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}


@app.middleware("http")
async def browser_security_headers(request: Request, call_next):
    # Behind a TLS-terminating proxy the scheme comes from X-Forwarded-Proto, believed only from
    # TRUSTED_PROXIES (ProxyHeadersMiddleware, outermost). /health stays reachable over plain HTTP for
    # container and load-balancer probes; it reveals nothing (F-41, F-42). /metrics is scraped the same way on the
    # private network (Caddy never proxies it) and answers only with METRICS_TOKEN.
    if (settings.ENVIRONMENT.lower() == "production" and request.url.scheme != "https"
            and request.url.path not in ("/health", "/health/ready", "/metrics")):
        return JSONResponse(status_code=400, content={"detail": "HTTPS is required."})
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.url.path not in DOCS_PATHS:
        # API responses are data, never pages: nothing may run or be framed, and nothing (answers,
        # chat history, tokens) may be stored by browsers or shared caches (AUDIT_REPORT F-26).
        response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        response.headers["Cache-Control"] = "no-store"
        response.headers.setdefault("Pragma", "no-cache")
    if settings.ENVIRONMENT.lower() == "production":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response

# CORS configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.ALLOWED_ORIGINS.split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Refresh-Request"],
)

# Outermost: resolve the real client IP and scheme before rate limiting and the HTTPS check, believing
# X-Forwarded-* only from the configured reverse proxies (AUDIT_REPORT F-06, F-41).
_trusted_proxies = [p.strip() for p in settings.TRUSTED_PROXIES.split(",") if p.strip()]
app.add_middleware(
    RequestBodySizeLimitMiddleware,
    default_limit=settings.MAX_REQUEST_BODY_BYTES,
    upload_limit=settings.MAX_TOTAL_UPLOAD_BYTES + 1024 * 1024,
)
# Request id and HTTP metrics (Phase 3): outside everything but the proxy-header middleware, so refusals from the
# inner middlewares (413, 429, HTTPS required) also carry X-Request-ID.
app.add_middleware(RequestContextMiddleware)
if _trusted_proxies:
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=_trusted_proxies)

DATABASE_UNAVAILABLE_DETAIL = "Database unavailable: the PostgreSQL server cannot be reached. Please try again shortly."


@app.exception_handler(BodyTooLarge)
async def request_body_too_large_handler(request: Request, exc: BodyTooLarge):
    return JSONResponse(status_code=413, content={"detail": "Request body too large."})


# PostgreSQL went away after startup: report it explicitly instead of a generic 500.
@app.exception_handler(OperationalError)
@app.exception_handler(DatabaseConnectionError)
async def database_unavailable_handler(request: Request, exc: Exception):
    logger.error(f"[DATABASE ERROR] Database unavailable on {request.method} {request.url.path}: {exc}")
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": DATABASE_UNAVAILABLE_DETAIL},
    )


# Every connection of the pool is in use and none became free in DATABASE_POOL_TIMEOUT seconds: the service is
# busy, not broken. Say so (and when to retry) instead of a generic 500.
@app.exception_handler(ConnectionPoolTimeout)
async def connection_pool_exhausted_handler(request: Request, exc: Exception):
    logger.error("[CAPACITY] No database connection became free within %ss on %s %s",
                 settings.DATABASE_POOL_TIMEOUT, request.method, request.url.path)
    return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"detail": BUSY_DETAIL},
                        headers={"Retry-After": "5"})


# Global safe error handling: never leak stack traces to client. The request id ties the user's report to
# the log line; one failing request never affects another.
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    # The id RequestContextMiddleware gave this request (the same one its metrics recorded); a fresh one only when
    # the handler runs without that middleware.
    request_id = getattr(request.state, "request_id", None) or uuid.uuid4().hex[:12]
    logger.error(f"[API ERROR] [{request_id}] Unhandled exception on {request.method} {request.url.path}: {exc}",
                 exc_info=True, extra={"request_id": request_id})
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "An internal server error occurred. Please contact the administrator.",
                 "request_id": request_id},
        headers={"X-Request-ID": request_id},
    )

# Include routers
app.include_router(auth_router, prefix=settings.API_V1_STR)
app.include_router(mfa_router, prefix=settings.API_V1_STR)
app.include_router(chats_router, prefix=settings.API_V1_STR)
app.include_router(generated_files_router, prefix=settings.API_V1_STR)
app.include_router(generated_documents_router, prefix=settings.API_V1_STR)
app.include_router(projects_router, prefix=settings.API_V1_STR)
app.include_router(memories_router, prefix=settings.API_V1_STR)
app.include_router(messages_router, prefix=settings.API_V1_STR)
app.include_router(rag_router, prefix=settings.API_V1_STR)
app.include_router(admin_router, prefix=settings.API_V1_STR)
app.include_router(rag_inspect_router, prefix=settings.API_V1_STR)
app.include_router(documents_router, prefix=settings.API_V1_STR)
app.include_router(knowledge_categories_router, prefix=settings.API_V1_STR)
app.include_router(shared_router, prefix=settings.API_V1_STR)
app.include_router(organisations_router, prefix=settings.API_V1_STR)
app.include_router(admin_organisations_router, prefix=settings.API_V1_STR)
app.include_router(document_discovery_router, prefix=settings.API_V1_STR)
app.include_router(knowledge_intel_router, prefix=settings.API_V1_STR)
app.include_router(github_ingestion_router, prefix=settings.API_V1_STR)
app.include_router(notifications_router, prefix=settings.API_V1_STR)
app.include_router(llm_monitoring_router, prefix=settings.API_V1_STR)
app.include_router(llm_resources_admin_router, prefix=settings.API_V1_STR)
app.include_router(llm_queue_router, prefix=settings.API_V1_STR)
app.include_router(token_optimizer_admin_router, prefix=settings.API_V1_STR)
# GET /metrics for Prometheus: outside /api, token-protected, off without METRICS_TOKEN (api/metrics.py).
app.include_router(metrics_router)

@app.get("/", tags=["Info"])
def root():
    # Production publishes no service name, version or docs path (SEC-08); development keeps them.
    if _production:
        return {"status": "running"}
    return {
        "service": settings.PROJECT_NAME,
        "version": APP_VERSION,
        "status": "running",
        "docs": "/docs",
        "health": "/health",
        "api": "/api"
    }

# Health checks run on their own small executor with a hard timeout. On the shared thread pool they would
# queue behind long answers, and an orchestrator would then restart a service that is merely busy.
_health_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="health")


@app.get("/health", tags=["Health"])
async def health_check():
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(_health_executor, _probe_dependencies),
            timeout=settings.HEALTH_CHECK_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        logger.error("Health check timed out after %.1f s", settings.HEALTH_CHECK_TIMEOUT_SECONDS)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "unhealthy", "detail": "Health check timed out."},
        )


@app.get("/health/ready", tags=["Health"])
async def readiness_check():
    """Readiness for orchestrators: schema at head, required models loaded, retrieval index built.
    Booleans only (no counts, names or versions); never loads a model or runs inference."""
    loop = asyncio.get_running_loop()

    def probe():
        db = SessionLocal()
        try:
            return readiness_report(db)
        finally:
            db.close()

    try:
        ready, checks = await asyncio.wait_for(
            loop.run_in_executor(_health_executor, probe), timeout=settings.HEALTH_CHECK_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        ready, checks = False, {"timeout": False}
    body = {"status": "ready" if ready else "not_ready", "checks": checks}
    return body if ready else JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=body)


def _probe_dependencies():
    """Liveness and database reachability only. Counts, model and version are admin-only
    (GET /api/admin/system-health) so anonymous callers learn nothing about the corpus (F-42)."""
    db = SessionLocal()
    try:
        db.execute(text("SELECT 1"))
        if settings.REDIS_URL and not rate_limiter.check():
            logger.error("Health check: configured Redis rate-limit storage is unavailable")
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={
                    "status": "unhealthy",
                    "database": {"status": "connected"},
                    "rate_limits": {"status": "unavailable"},
                },
            )
        return {"status": "healthy", "database": {"status": "connected"}}
    except OperationalError as exc:
        logger.error(f"Health check: PostgreSQL unreachable at {describe_target(settings.DATABASE_URL)}: {exc.orig}")
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "unhealthy", "database": {"status": "unavailable"}, "detail": DATABASE_UNAVAILABLE_DETAIL},
        )
    finally:
        db.close()

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "backend.app.main:app",
        host=os.getenv("WEB_BIND", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
        reload=False,
        access_log=False,
    )
