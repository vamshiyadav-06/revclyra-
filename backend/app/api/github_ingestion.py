"""Admin API for GitHub knowledge ingestion. Administrators only; changes are audited.

Adding or uploading repository URLs only stores them (no fetch, crawl, download or embedding). Validate makes one
GitHub API call per repository. Only POST /jobs (the START INGESTION button) starts crawling.
"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.models.github_ingestion import GithubIngestionJob, GithubRepository
from backend.app.models.ingestion import utcnow
from backend.app.models.user import User
from backend.app.security.auth import get_current_admin_user
from backend.app.services import audit_log
from backend.app.services.github_ingest import crawler, runner, status
from backend.app.services.github_ingest.github_api import GithubClient

router = APIRouter(prefix="/admin/github-ingestion", tags=["Admin / GitHub ingestion"])
MAX_URL_FILE = 1024 * 1024
MAX_URLS_PER_REQUEST = 500


def _bad(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


class AddRepositories(BaseModel):
    urls: List[str] = Field(..., min_length=1, max_length=MAX_URLS_PER_REQUEST)


class RepositoryPatch(BaseModel):
    enabled: Optional[bool] = None
    branch_mode: Optional[Literal["default", "linked", "all"]] = None


class SettingsPatch(BaseModel):
    max_depth: Optional[int] = None
    max_urls_per_job: Optional[int] = None
    max_file_bytes: Optional[int] = None
    max_branches_per_repo: Optional[int] = None
    follow_linked_repositories: Optional[bool] = None
    max_linked_repositories: Optional[int] = None
    follow_external_links: Optional[bool] = None
    approved_external_domains: Optional[str] = None
    max_external_depth: Optional[int] = None
    include_source_code: Optional[bool] = None
    request_delay_ms: Optional[int] = None


class StartJob(BaseModel):
    mode: Literal["sync", "full"] = "sync"


def _add(db: Session, urls: List[str], admin: User, source: str) -> Dict[str, Any]:
    added, existing, invalid = [], [], []
    for url in urls[:MAX_URLS_PER_REQUEST]:
        try:
            row, created = crawler.register_repository(db, url, admin.id, source=source)
        except crawler.JobError as exc:
            invalid.append({"url": url[:300], "reason": str(exc)})
            continue
        (added if created else existing).append(status.repository_row(row))
    return {"added": added, "existing": existing, "invalid": invalid}


# ----------------------------------------------------------------------------------- overview & repositories

@router.get("/overview")
def overview(db: Session = Depends(get_db), admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    repos = db.query(GithubRepository).order_by(GithubRepository.created_at).all()
    active = crawler.active_job(db)
    latest = active or db.query(GithubIngestionJob).order_by(GithubIngestionJob.created_at.desc()).first()
    return {
        "enabled": settings.GITHUB_INGESTION_ENABLED,
        "token_configured": bool(settings.GITHUB_TOKEN),  # never the token itself
        "repositories": [status.repository_row(r) for r in repos],
        "settings": crawler.settings_dict(crawler.crawl_settings(db)),
        "job": status.job_progress(db, latest) if latest else None,
        "active": bool(active),
    }


@router.post("/repositories")
def add_repositories(body: AddRepositories, request: Request, db: Session = Depends(get_db),
                     admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    """Stores the URLs only. Nothing is read, crawled or embedded until START INGESTION."""
    result = _add(db, body.urls, admin, "manual")
    audit_log.record("github_repositories_added", request=request, principal=admin,
                     details={"added": len(result["added"]), "invalid": len(result["invalid"])})
    return result


@router.post("/repositories/upload")
async def upload_repositories(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db),
                              admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    """A TXT or CSV file of GitHub URLs. Only the URLs are stored."""
    name = (file.filename or "").lower()
    if not name.endswith((".txt", ".csv")):
        raise HTTPException(status_code=400, detail="Upload a .txt or .csv file.")
    data = await file.read(MAX_URL_FILE + 1)
    if len(data) > MAX_URL_FILE:
        raise HTTPException(status_code=400, detail="The file is larger than 1 MB.")
    urls = crawler.parse_url_file(data)
    if not urls:
        raise HTTPException(status_code=400, detail="No URLs found in the file.")
    if len(urls) > MAX_URLS_PER_REQUEST:
        raise HTTPException(status_code=400, detail=f"At most {MAX_URLS_PER_REQUEST} URLs per file.")
    result = _add(db, urls, admin, "file")
    audit_log.record("github_repositories_uploaded", request=request, principal=admin,
                     details={"urls": len(urls), "added": len(result["added"]), "invalid": len(result["invalid"])})
    return result


@router.patch("/repositories/{repository_id}")
def patch_repository(repository_id: str, body: RepositoryPatch, request: Request, db: Session = Depends(get_db),
                     admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    repo = db.get(GithubRepository, repository_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found.")
    if body.enabled is not None:
        repo.enabled = body.enabled
    if body.branch_mode is not None:
        repo.branch_mode = body.branch_mode
    db.commit()
    audit_log.record("github_repository_updated", request=request, principal=admin, target=repo.url,
                     details=body.model_dump(exclude_none=True))
    return status.repository_row(repo)


@router.delete("/repositories/{repository_id}")
def delete_repository(repository_id: str, request: Request, db: Session = Depends(get_db),
                      admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    """Removes the URL from the configuration. Knowledge already ingested from it stays in the knowledge base
    (remove it from the Knowledge page) and is no longer updated."""
    repo = db.get(GithubRepository, repository_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found.")
    active = crawler.active_job(db)
    if active is not None:
        raise HTTPException(status_code=409, detail="Stop the running ingestion job first.")
    url = repo.url
    db.delete(repo)
    db.commit()
    audit_log.record("github_repository_removed", request=request, principal=admin, target=url)
    return {"removed": repository_id}


@router.post("/repositories/validate")
def validate_repositories(request: Request, ids: Optional[List[str]] = Body(None, embed=True),
                          db: Session = Depends(get_db),
                          admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    """Checks accessibility (one GitHub API call per repository; metadata only, no content)."""
    query = db.query(GithubRepository)
    if ids:
        query = query.filter(GithubRepository.id.in_(ids[:MAX_URLS_PER_REQUEST]))
    client = GithubClient()
    results = []
    for repo in query.order_by(GithubRepository.created_at).limit(100).all():
        access, info = client.check_access(f"{repo.owner}/{repo.name}")
        repo.access_status, repo.last_checked_at = access, utcnow()
        if info:
            repo.default_branch, repo.is_private = info["default_branch"], info["private"]
            repo.license_spdx, repo.description = info["license"], info["description"]
        results.append(status.repository_row(repo))
        if access == "rate_limited":
            break
    db.commit()
    audit_log.record("github_repositories_validated", request=request, principal=admin, details={"count": len(results)})
    return {"repositories": results, "api_calls": client.api_calls}


# ----------------------------------------------------------------------------------- settings

@router.put("/settings")
def put_settings(body: SettingsPatch, request: Request, db: Session = Depends(get_db),
                 admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    try:
        row = crawler.update_settings(db, body.model_dump(exclude_none=True), admin.id)
    except (crawler.JobError, ValueError) as exc:
        raise _bad(exc)
    audit_log.record("github_crawl_settings_updated", request=request, principal=admin,
                     details=body.model_dump(exclude_none=True))
    return crawler.settings_dict(row)


# ----------------------------------------------------------------------------------- jobs

def _require_enabled() -> None:
    """No crawler runs while the feature is off, so a job set to running would never progress or finish."""
    if not settings.GITHUB_INGESTION_ENABLED:
        raise HTTPException(status_code=409, detail="GitHub ingestion is disabled (GITHUB_INGESTION_ENABLED).")


@router.post("/jobs")
def start(body: StartJob, request: Request, db: Session = Depends(get_db),
          admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    """START INGESTION."""
    _require_enabled()
    try:
        job = crawler.start_job(db, admin.id, body.mode)
    except crawler.JobError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    audit_log.record("github_ingestion_started", request=request, principal=admin, target=job.id,
                     details={"mode": body.mode, "repositories": job.repositories_total})
    if settings.INGESTION_WORKER_MODE == "embedded":
        runner.ensure_running()
    runner.wake()
    return status.job_progress(db, job)


def _job_action(action, name: str, job_id: str, request: Request, db: Session, admin: User) -> Dict[str, Any]:
    try:
        result = action(db, job_id)
    except crawler.JobError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    job = result[0] if isinstance(result, tuple) else result
    audit_log.record(f"github_ingestion_{name}", request=request, principal=admin, target=job_id)
    runner.wake()
    return status.job_progress(db, job)


@router.post("/jobs/{job_id}/pause")
def pause(job_id: str, request: Request, db: Session = Depends(get_db), admin: User = Depends(get_current_admin_user)):
    return _job_action(crawler.pause_job, "paused", job_id, request, db, admin)


@router.post("/jobs/{job_id}/resume")
def resume(job_id: str, request: Request, db: Session = Depends(get_db), admin: User = Depends(get_current_admin_user)):
    _require_enabled()
    return _job_action(crawler.resume_job, "resumed", job_id, request, db, admin)


@router.post("/jobs/{job_id}/stop")
def stop(job_id: str, request: Request, db: Session = Depends(get_db), admin: User = Depends(get_current_admin_user)):
    return _job_action(crawler.stop_job, "stopped", job_id, request, db, admin)


@router.post("/jobs/{job_id}/retry-failed")
def retry(job_id: str, request: Request, db: Session = Depends(get_db), admin: User = Depends(get_current_admin_user)):
    _require_enabled()
    return _job_action(crawler.retry_failed, "retry_failed", job_id, request, db, admin)


@router.get("/jobs")
def jobs(limit: int = Query(30, ge=1, le=200), db: Session = Depends(get_db),
         admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    return {"jobs": status.history(db, limit)}


@router.get("/jobs/{job_id}")
def job(job_id: str, db: Session = Depends(get_db), admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    row = db.get(GithubIngestionJob, job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return status.job_progress(db, row)


@router.get("/jobs/{job_id}/links")
def links(job_id: str, status_filter: Optional[str] = Query(None, alias="status"), kind: Optional[str] = None,
          search: Optional[str] = None, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
          db: Session = Depends(get_db), admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    return status.link_rows(db, job_id, status_filter, kind, search, offset, limit)


@router.get("/jobs/{job_id}/logs")
def job_logs(job_id: str, limit: int = Query(200, ge=1, le=1000), db: Session = Depends(get_db),
             admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    return {"logs": status.logs(db, job_id, limit)}


@router.get("/resources")
def resources(repository_id: Optional[str] = None, search: Optional[str] = None, offset: int = Query(0, ge=0),
              limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db),
              admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    """Ingested resources with their source URL, parent URL, commit and knowledge-base status."""
    return status.resource_rows(db, repository_id, offset, limit, search)
