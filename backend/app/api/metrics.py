"""
GET /metrics: Prometheus text for a scraper (Phase 3 observability).

Off (404, like any unknown path) unless METRICS_TOKEN is set; then only `Authorization: Bearer <METRICS_TOKEN>`
gets an answer. It is not under /api, so the Caddy site (which proxies /api/* and /health) never serves it:
Prometheus scrapes the backend on the private network, over plain HTTP like the health checks. Labels carry
providers, models, stages, route templates and outcomes only: never users, chats, documents or question text.
"""

import hmac

from fastapi import APIRouter, HTTPException, Request, Response, status
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from backend.app.config import settings
from backend.app.observability import collectors  # noqa: F401 (registers the runtime collector)
from backend.app.observability.metrics import REGISTRY

router = APIRouter()


@router.get("/metrics", include_in_schema=False)
def prometheus_metrics(request: Request) -> Response:
    """A plain `def`: FastAPI runs it in the threadpool, so the ingestion figures' database read never blocks
    the event loop."""
    token = settings.METRICS_TOKEN
    if not token:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    supplied = request.headers.get("authorization", "").encode("latin-1", "replace")
    if not hmac.compare_digest(supplied, f"Bearer {token}".encode("utf-8")):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated",
                            headers={"WWW-Authenticate": "Bearer"})
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)
