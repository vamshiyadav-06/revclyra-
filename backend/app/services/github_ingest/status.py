"""Read-only views for the admin dashboard: job progress (from the job counters and the frontier), discovered
links, ingestion history, logs and ingested resources. Everything is computed from the database."""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.models.github_ingestion import (LINK_OPEN, DiscoveredLink, GithubDocument, GithubIngestionJob,
                                                 GithubIngestionLog, GithubRepository, IngestionRelationship)

logger = logging.getLogger(__name__)

COUNTERS = ("repositories_total", "repositories_done", "linked_repositories", "branches_discovered",
            "folders_discovered", "files_discovered", "links_discovered", "links_processed", "nested_links_processed",
            "external_processed", "files_extracted", "files_unchanged", "duplicates", "documents_registered",
            "documents_removed", "failed", "skipped")


def _iso(value) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def job_summary(job: GithubIngestionJob) -> Dict[str, Any]:
    return {
        "id": job.id, "status": job.status, "mode": job.mode, "created_at": _iso(job.created_at),
        "started_at": _iso(job.started_at), "finished_at": _iso(job.finished_at), "paused_at": _iso(job.paused_at),
        "limit_reached": bool(job.limit_reached),
        **{name: int(getattr(job, name) or 0) for name in COUNTERS},
    }


def job_progress(db: Session, job: GithubIngestionJob) -> Dict[str, Any]:
    by_status = dict(db.execute(select(DiscoveredLink.status, func.count()).where(
        DiscoveredLink.job_id == job.id, DiscoveredLink.kind != "ignored").group_by(DiscoveredLink.status)).all())
    by_kind = dict(db.execute(select(DiscoveredLink.kind, func.count()).where(
        DiscoveredLink.job_id == job.id).group_by(DiscoveredLink.kind)).all())
    total = sum(by_status.values())
    open_count = sum(by_status.get(s, 0) for s in LINK_OPEN)
    finished = total - open_count
    processing_repos = [r[0] for r in db.execute(select(DiscoveredLink.repo_full_name).distinct().where(
        DiscoveredLink.job_id == job.id, DiscoveredLink.status.in_(LINK_OPEN),
        DiscoveredLink.repo_full_name.isnot(None)).limit(50))]
    doc_ids = select(GithubDocument.document_id).where(GithubDocument.last_job_id == job.id,
                                                      GithubDocument.document_id.isnot(None))
    kb_status = dict(db.execute(select(Document.status, func.count()).where(Document.id.in_(doc_ids))
                                .group_by(Document.status)).all())
    chunks = db.execute(select(func.count()).select_from(DocumentChunk)
                        .where(DocumentChunk.document_id.in_(doc_ids))).scalar_one()
    relationships = db.execute(select(func.count()).select_from(IngestionRelationship)
                               .where(IngestionRelationship.job_id == job.id)).scalar_one()
    resources = db.execute(select(func.count()).select_from(GithubDocument)
                           .where(GithubDocument.last_job_id == job.id)).scalar_one()
    discovered_rows = sum(by_kind.values())
    return {
        **job_summary(job),
        "current_url": job.current_url if job.status == "running" else None,
        "current_repository": job.current_repository if job.status == "running" else None,
        "current_depth": job.current_depth if job.status == "running" else None,
        "api_blocked_until": _iso(job.api_blocked_until),
        # Discovery keeps adding links, so this is the share of links known so far that are finished.
        "progress_percent": round(100.0 * finished / total, 1) if total else 0.0,
        "links_total": total, "links_open": open_count, "links_by_status": by_status, "links_by_kind": by_kind,
        "repositories_processing": processing_repos,
        "knowledge_base": {
            "documents_by_status": kb_status,
            "chunks": int(chunks),
        },
        "records": {"discovered_links": discovered_rows, "relationships": int(relationships),
                    "resources": int(resources), "chunks": int(chunks)},
        "error": job.error,
    }


def link_rows(db: Session, job_id: str, status: Optional[str] = None, kind: Optional[str] = None,
              search: Optional[str] = None, offset: int = 0, limit: int = 100) -> Dict[str, Any]:
    query = select(DiscoveredLink).where(DiscoveredLink.job_id == job_id)
    if status:
        query = query.where(DiscoveredLink.status == status)
    if kind:
        query = query.where(DiscoveredLink.kind == kind)
    if search:
        query = query.where(DiscoveredLink.url.ilike(f"%{search[:200]}%"))
    total = db.execute(select(func.count()).select_from(query.subquery())).scalar_one()
    rows = db.execute(query.order_by(DiscoveredLink.depth, DiscoveredLink.discovered_at)
                      .offset(max(0, offset)).limit(max(1, min(limit, 500)))).scalars().all()
    return {"total": int(total), "items": [{
        "id": r.id, "url": r.url, "kind": r.kind, "status": r.status, "depth": r.depth,
        "external_depth": r.external_depth, "parent_url": r.parent_url, "repository": r.repo_full_name,
        "branch": r.branch, "path": r.path, "skip_reason": r.skip_reason, "error": r.error,
        "http_status": r.http_status, "attempts": r.attempts, "discovered_at": _iso(r.discovered_at),
        "processed_at": _iso(r.processed_at)} for r in rows]}


def history(db: Session, limit: int = 30) -> List[Dict[str, Any]]:
    jobs = db.execute(select(GithubIngestionJob).order_by(GithubIngestionJob.created_at.desc())
                      .limit(max(1, min(limit, 200)))).scalars().all()
    return [job_summary(job) for job in jobs]


def logs(db: Session, job_id: Optional[str], limit: int = 200) -> List[Dict[str, Any]]:
    query = select(GithubIngestionLog)
    if job_id:
        query = query.where(GithubIngestionLog.job_id == job_id)
    rows = db.execute(query.order_by(GithubIngestionLog.created_at.desc()).limit(max(1, min(limit, 1000)))).scalars()
    return [{"at": _iso(r.created_at), "level": r.level, "event": r.event, "message": r.message, "url": r.url}
            for r in rows]


def repository_row(repo: GithubRepository) -> Dict[str, Any]:
    try:
        meta = json.loads(repo.branches_json or "{}")
    except ValueError:
        meta = {}
    return {
        "id": repo.id, "url": repo.url, "owner": repo.owner, "name": repo.name, "full_name": f"{repo.owner}/{repo.name}",
        "enabled": bool(repo.enabled), "branch_mode": repo.branch_mode, "access_status": repo.access_status,
        "is_private": repo.is_private, "default_branch": repo.default_branch, "license": repo.license_spdx,
        "description": repo.description, "source": repo.source,
        "branches_known": len(meta.get("names") or []), "branch_commits": meta.get("commits") or {},
        "last_checked_at": _iso(repo.last_checked_at), "last_ingested_at": _iso(repo.last_ingested_at),
        "created_at": _iso(repo.created_at),
    }


def resource_rows(db: Session, repository_id: Optional[str] = None, offset: int = 0, limit: int = 100,
                  search: Optional[str] = None) -> Dict[str, Any]:
    query = select(GithubDocument, Document.status).outerjoin(Document, Document.id == GithubDocument.document_id)
    if repository_id:
        query = query.where(GithubDocument.repository_id == repository_id)
    if search:
        query = query.where(GithubDocument.source_url.ilike(f"%{search[:200]}%"))
    total = db.execute(select(func.count()).select_from(query.subquery())).scalar_one()
    rows = db.execute(query.order_by(GithubDocument.updated_at.desc()).offset(max(0, offset))
                      .limit(max(1, min(limit, 500)))).all()
    return {"total": int(total), "items": [{
        "id": g.id, "source_url": g.source_url, "parent_url": g.parent_url, "repository": g.repo_full_name,
        "branch": g.branch, "commit_sha": g.commit_sha, "path": g.path, "title": g.title,
        "content_type": g.content_type, "category": g.category, "status": g.status, "document_id": g.document_id,
        "kb_status": kb_status, "content_hash": g.content_hash, "updated_at": _iso(g.updated_at)}
        for g, kb_status in rows]}


def source_links(db: Session, chunk_ids: Iterable[Optional[str]]) -> Dict[str, str]:
    """chunk id -> the original URL (GitHub file or external page) of crawled knowledge, for admin citations.

    Chunks of other documents (uploads, BRIM corpus) are simply absent. Callers must only show this to admins:
    regular users never see sources (answer_privacy).
    """
    ids = {str(c) for c in chunk_ids if c}
    if not ids:
        return {}
    try:
        rows = db.execute(
            select(DocumentChunk.id, GithubDocument.source_url, GithubDocument.status)
            .join(GithubDocument, GithubDocument.document_id == DocumentChunk.document_id)
            .where(DocumentChunk.id.in_(ids), GithubDocument.status != "removed")).all()
    except Exception:  # never let a citation decoration break an answer
        logger.warning("[GITHUB] source link lookup failed", exc_info=False)
        return {}
    links: Dict[str, str] = {}
    for chunk_id, url, status in sorted(rows, key=lambda r: r[2] != "registered"):  # the owning resource first
        links.setdefault(chunk_id, url)
    return links
