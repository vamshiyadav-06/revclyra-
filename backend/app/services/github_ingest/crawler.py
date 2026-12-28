"""Queue-based recursive crawler for GitHub knowledge ingestion.

State lives in PostgreSQL (models/github_ingestion.py): a job, and its frontier `discovered_links` (one row per
canonical URL per job, so duplicates and cycles are never fetched twice). Worker threads (runner.py) claim links
with SELECT ... FOR UPDATE SKIP LOCKED and a lease, so several threads/processes can work one job and a crashed
worker's link is taken over after its lease expires. Pause/resume/stop/retry only change rows.

Link kinds:
  repo      https://github.com/o/r            -> metadata, branch list; queues the default branch (all branches
                                                with branch_mode=all)
  branch    https://github.com/o/r/tree/b     -> one recursive tree call; queues every eligible file
  ghref     a github.com tree/blob URL found inside content -> resolved to (repo, branch, path); queues that
                                                branch (e.g. README links to tree/v757) and the repository
  blob      a repository file                 -> downloaded (skipped when its blob SHA is unchanged), registered
                                                in the knowledge base, links inside it queued
  external  an approved non-GitHub page/PDF   -> fetched (robots.txt respected), registered, links queued
  ignored   recorded for the "discovered links" view but out of scope (domain, depth, page type, limits)

Depth counts levels of links followed from inside content (repo -> branch -> file costs no depth), so the
max_depth setting bounds how far nested links are followed. Every ingested resource becomes an ordinary
knowledge-base Document (document_processing_service.register_uploaded_file + the existing ingestion queue),
which the existing RAG pipeline retrieves; github_documents keeps its source URL, parent and commit.
"""
from __future__ import annotations

import hashlib
import json
import logging
import posixpath
import re
import time
import uuid
from datetime import timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib import robotparser
from urllib.parse import urlsplit

from sqlalchemy import and_, event, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.document import Document
from backend.app.models.github_ingestion import (
    GH_JOB_ACTIVE, GH_JOB_COMPLETED, GH_JOB_PAUSED, GH_JOB_QUEUED, GH_JOB_RUNNING, GH_JOB_STOPPED, LINK_CANCELLED,
    LINK_DONE, LINK_FAILED, LINK_OPEN, LINK_PROCESSING, LINK_QUEUED, LINK_SKIPPED, DiscoveredLink,
    GithubCrawlSettings, GithubDocument, GithubIngestionJob, GithubIngestionLog, GithubRepository,
    IngestionRelationship)
from backend.app.models.ingestion import utcnow
from backend.app.security.safe_http import SafeHttpError, safe_http
from backend.app.security.ssrf_protection import OutboundPolicy, _configured_domains
from backend.app.security.url_policy import hostname_allowed
from backend.app.services.github_ingest import content, urls
from backend.app.services.github_ingest.github_api import GithubClient, GithubError, classify

logger = logging.getLogger("github_ingest")

API_KINDS = ("repo", "branch", "ghref")
FETCH_KINDS = ("repo", "branch", "ghref", "blob", "external")
MAX_ATTEMPTS = 3
USER_AGENT = "Revclyra-Knowledge-Ingestion"
KB_FOLDER_GITHUB = "github"
KB_FOLDER_WEB = "web"


class JobError(ValueError):
    """A job action that is not possible now (message is shown to the admin)."""


# ----------------------------------------------------------------------------------------- settings

SETTING_FIELDS = ("max_depth", "max_urls_per_job", "max_file_bytes", "max_branches_per_repo",
                  "follow_linked_repositories", "max_linked_repositories", "follow_external_links",
                  "approved_external_domains", "max_external_depth", "include_source_code", "request_delay_ms")
LIMITS = {"max_depth": (0, 20), "max_urls_per_job": (1, 100_000), "max_file_bytes": (1024, 50 * 1024 * 1024),
          "max_branches_per_repo": (1, 200), "max_linked_repositories": (0, 200), "max_external_depth": (0, 10),
          "request_delay_ms": (0, 10_000)}


def crawl_settings(db: Session) -> GithubCrawlSettings:
    row = db.get(GithubCrawlSettings, 1)
    if row is None:
        row = GithubCrawlSettings(id=1)
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


def settings_dict(row: GithubCrawlSettings) -> Dict[str, Any]:
    data = {name: getattr(row, name) for name in SETTING_FIELDS}
    data["effective_external_domains"] = effective_external_domains(row.approved_external_domains)
    return data


def update_settings(db: Session, values: Dict[str, Any], user_id: Optional[str]) -> GithubCrawlSettings:
    row = crawl_settings(db)
    for name, value in values.items():
        if name not in SETTING_FIELDS or value is None:
            continue
        if name in LIMITS:
            low, high = LIMITS[name]
            value = int(value)
            if not low <= value <= high:
                raise JobError(f"{name} must be between {low} and {high}.")
        if name == "approved_external_domains":
            value = ",".join(normalise_domains(value))
        setattr(row, name, value)
    row.updated_by = user_id
    db.commit()
    db.refresh(row)
    return row


def normalise_domains(value: Any) -> List[str]:
    items = value if isinstance(value, (list, tuple)) else str(value or "").replace("\n", ",").split(",")
    out = []
    for item in items:
        domain = str(item).strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0].rstrip(".")
        if not domain:
            continue
        if not re.fullmatch(r"(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}", domain):
            raise JobError(f"'{domain[:80]}' is not a domain name.")
        if domain not in out:
            out.append(domain)
    return out


def effective_external_domains(approved: str) -> List[str]:
    """Admin-approved external domains that the deployment allowlist (SSRF_ALLOWED_DOMAINS, mirrored by the egress
    proxy) also permits. GitHub hosts are handled by the GitHub client, not as external pages."""
    deployment = _configured_domains()
    out = []
    for domain in normalise_domains(approved or ""):
        if domain.endswith("github.com") or domain.endswith("githubusercontent.com"):
            continue
        if hostname_allowed(domain, deployment):
            out.append(domain)
    return out


# ----------------------------------------------------------------------------------------- helpers

def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def log(db: Session, job_id: Optional[str], event: str, message: str = "", url: Optional[str] = None,
        level: str = "info") -> None:
    db.add(GithubIngestionLog(job_id=job_id, event=event[:40], message=(message or "")[:1000],
                              url=(url or None) and url[:2000], level=level))


_JOB_WRITES = "gh_job_writes"


def _job_writes(db: Session) -> Dict[str, Dict[str, Any]]:
    """Job-row writes pending in this session, applied just before it commits (see _apply_job_writes).

    Every crawler transaction inserts frontier rows (unique-key locks) and updates the one shared job row. Done in
    the order they happen, two workers can each hold one and wait for the other (deadlock, seen live). Writing the
    job row last, once, at commit means no transaction ever waits on an insert while holding the job row.
    """
    if _JOB_WRITES not in db.info:
        db.info[_JOB_WRITES] = {}
        event.listen(db, "before_commit", _apply_job_writes)
        # after_soft_rollback fires on every rollback() call, also when no SQL ran since the last commit (the
        # pending writes are in memory only); after_rollback would miss that case and leak them into the next commit.
        event.listen(db, "after_soft_rollback",
                     lambda session, previous: session.info.get(_JOB_WRITES, {}).clear() if previous.parent is None
                     else None)
    if not db.in_transaction():
        db.begin()  # so the next commit() or rollback() really runs (and fires the events above)
    return db.info[_JOB_WRITES]


def _apply_job_writes(db: Session) -> None:
    writes = db.info.get(_JOB_WRITES) or {}
    for job_id in sorted(writes):
        values: Dict[str, Any] = {}
        for name, value in writes[job_id].items():
            if name.startswith("="):
                values[name[1:]] = value
            elif value:
                values[name] = getattr(GithubIngestionJob, name) + value
        if values:
            db.execute(update(GithubIngestionJob).where(GithubIngestionJob.id == job_id).values(**values))
    writes.clear()


def _bump(db: Session, job_id: str, **deltas: int) -> None:
    pending = _job_writes(db).setdefault(job_id, {})
    for name, amount in deltas.items():
        if amount:
            pending[name] = pending.get(name, 0) + amount


def _set_job(db: Session, job_id: str, **values: Any) -> None:
    pending = _job_writes(db).setdefault(job_id, {})
    for name, value in values.items():
        pending["=" + name] = value


def _snapshot(job: GithubIngestionJob) -> Dict[str, Any]:
    try:
        return json.loads(job.settings_json or "{}")
    except ValueError:
        return {}


def _branch_folder(branch: str) -> str:
    return re.sub(r"[^\w\-.]", "_", branch)[:100] or "branch"


def _repo_meta(repo: GithubRepository) -> Dict[str, Any]:
    try:
        return json.loads(repo.branches_json or "{}")
    except ValueError:
        return {}


def _save_repo_meta(repo: GithubRepository, meta: Dict[str, Any]) -> None:
    repo.branches_json = json.dumps(meta)[:200_000]


# ----------------------------------------------------------------------------------------- repositories

def register_repository(db: Session, url: str, user_id: Optional[str], source: str = "manual",
                        enabled: bool = True) -> Tuple[GithubRepository, bool]:
    """(row, created). Only stores the URL: nothing is fetched (Validate and Start are separate actions)."""
    ref = urls.parse_github(url)
    if ref is None or ref.kind == "skip":
        raise JobError("Not a GitHub repository URL (expected https://github.com/<owner>/<repository>).")
    canonical = ref.repo_url
    existing = db.query(GithubRepository).filter(func.lower(GithubRepository.url) == canonical.lower()).first()
    if existing is not None:
        if source != "linked" and existing.source == "linked":
            existing.source, existing.enabled = source, enabled
            db.commit()
        return existing, False
    row = GithubRepository(url=canonical, owner=ref.owner, name=ref.repo, added_by=user_id, source=source,
                           enabled=enabled)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row, True


def parse_url_file(data: bytes) -> List[str]:
    """URLs from an uploaded TXT/CSV file (any column, one or more per line)."""
    text = data.decode("utf-8-sig", errors="replace")
    found = []
    for match in re.finditer(r"https?://[^\s,;\"'<>]+", text):
        url = match.group(0).rstrip(".)")
        if url not in found:
            found.append(url)
    return found


# ----------------------------------------------------------------------------------------- job control

def active_job(db: Session, lock: bool = False) -> Optional[GithubIngestionJob]:
    query = select(GithubIngestionJob).where(GithubIngestionJob.status.in_(GH_JOB_ACTIVE)) \
        .order_by(GithubIngestionJob.created_at.desc()).limit(1)
    if lock:
        query = query.with_for_update()
    return db.execute(query).scalars().first()


def start_job(db: Session, user_id: Optional[str], mode: str = "sync") -> GithubIngestionJob:
    """The START INGESTION action: snapshot settings, seed the frontier with every enabled repository."""
    if mode not in ("sync", "full"):
        raise JobError("mode must be 'sync' or 'full'.")
    # Serialise concurrent Start clicks: lock the settings row, then check for an active job.
    crawl_settings(db)
    db.execute(select(GithubCrawlSettings).where(GithubCrawlSettings.id == 1).with_for_update())
    if active_job(db) is not None:
        db.rollback()
        raise JobError("An ingestion job is already running or paused.")
    repos = db.query(GithubRepository).filter(GithubRepository.enabled.is_(True)) \
        .order_by(GithubRepository.created_at).all()
    if not repos:
        db.rollback()
        raise JobError("No enabled repository is configured.")
    snapshot = settings_dict(crawl_settings(db))
    now = utcnow()
    job = GithubIngestionJob(status=GH_JOB_RUNNING, mode=mode, created_by=user_id, settings_json=json.dumps(snapshot),
                             repositories_total=len(repos), started_at=now, created_at=now, updated_at=now)
    db.add(job)
    db.flush()
    for repo in repos:
        _insert_link(db, job, repo.url, "repo", depth=0, external_depth=0, repository_id=repo.id,
                     repo_full_name=f"{repo.owner}/{repo.name}")
    log(db, job.id, "job_started", f"{len(repos)} repositories, mode {mode}")
    db.commit()
    return job


def _job_for_action(db: Session, job_id: str) -> GithubIngestionJob:
    job = db.get(GithubIngestionJob, job_id, with_for_update=True, populate_existing=True)
    if job is None:
        raise JobError("Job not found.")
    return job


def pause_job(db: Session, job_id: str) -> GithubIngestionJob:
    job = _job_for_action(db, job_id)
    if job.status not in (GH_JOB_RUNNING, GH_JOB_QUEUED):
        db.rollback()
        raise JobError(f"A {job.status} job cannot be paused.")
    job.status, job.paused_at = GH_JOB_PAUSED, utcnow()
    log(db, job.id, "job_paused")
    db.commit()
    return job


def resume_job(db: Session, job_id: str) -> GithubIngestionJob:
    job = _job_for_action(db, job_id)
    if job.status != GH_JOB_PAUSED:
        db.rollback()
        raise JobError(f"A {job.status} job cannot be resumed.")
    job.status, job.paused_at = GH_JOB_RUNNING, None
    log(db, job.id, "job_resumed")
    db.commit()
    return job


def stop_job(db: Session, job_id: str) -> GithubIngestionJob:
    """Stops discovery: queued links are cancelled; links being fetched finish and are kept."""
    job = _job_for_action(db, job_id)
    if job.status not in GH_JOB_ACTIVE:
        db.rollback()
        raise JobError(f"A {job.status} job cannot be stopped.")
    db.execute(update(DiscoveredLink).where(DiscoveredLink.job_id == job.id, DiscoveredLink.status == LINK_QUEUED)
               .values(status=LINK_CANCELLED, processed_at=utcnow()))
    job.status, job.finished_at, job.current_url = GH_JOB_STOPPED, utcnow(), None
    log(db, job.id, "job_stopped")
    db.commit()
    return job


def retry_failed(db: Session, job_id: str) -> Tuple[GithubIngestionJob, int]:
    job = _job_for_action(db, job_id)
    other = active_job(db)
    if other is not None and other.id != job.id:
        db.rollback()
        raise JobError("Another ingestion job is active.")
    result = db.execute(update(DiscoveredLink)
                        .where(DiscoveredLink.job_id == job.id, DiscoveredLink.status == LINK_FAILED)
                        .values(status=LINK_QUEUED, attempts=0, next_attempt_at=None, error=None, http_status=None,
                                processed_at=None))
    count = result.rowcount or 0
    if count:
        _bump(db, job.id, failed=-count, links_processed=-count)
        job.status, job.finished_at, job.paused_at = GH_JOB_RUNNING, None, None
        log(db, job.id, "retry_failed", f"{count} failed links queued again")
    db.commit()
    return job, count


# ----------------------------------------------------------------------------------------- frontier

def _insert_link(db: Session, job: GithubIngestionJob, url: str, kind: str, *, depth: int, external_depth: int,
                 parent: Optional[DiscoveredLink] = None, status: str = LINK_QUEUED, skip_reason: Optional[str] = None,
                 **fields: Any) -> bool:
    """Adds a URL to the job's frontier; False when it is already known (visited registry) or a limit stops it."""
    snapshot = _snapshot(job)
    # Workers insert concurrently, and each count sees only committed rows plus its own: without this lock two
    # branch listings both passed the URL limit (live: 362 links admitted under a limit of 300). Held until commit.
    db.execute(select(func.pg_advisory_xact_lock(_job_lock_key(job.id))))
    if kind != "ignored":
        fetchable = db.execute(select(func.count()).select_from(DiscoveredLink).where(
            DiscoveredLink.job_id == job.id, DiscoveredLink.kind != "ignored")).scalar_one()
        if fetchable >= int(snapshot.get("max_urls_per_job", 2000)):
            if not job.limit_reached:
                _set_job(db, job.id, limit_reached=True)
                job.limit_reached = True
                log(db, job.id, "url_limit_reached", f"max_urls_per_job={snapshot.get('max_urls_per_job')}",
                    level="warning")
            kind, status, skip_reason = "ignored", LINK_SKIPPED, "url_limit"
    if kind == "ignored":
        ignored = db.execute(select(func.count()).select_from(DiscoveredLink).where(
            DiscoveredLink.job_id == job.id, DiscoveredLink.kind == "ignored")).scalar_one()
        if ignored >= 5 * int(snapshot.get("max_urls_per_job", 2000)):
            return False
    now = utcnow()
    values = dict(id=str(uuid.uuid4()), job_id=job.id, url=url[:2000], url_hash=urls.url_hash(url), kind=kind, depth=depth,
                  external_depth=external_depth, parent_url=parent.url if parent else None,
                  parent_link_id=parent.id if parent else None, status=status, skip_reason=skip_reason, attempts=0,
                  discovered_at=now, processed_at=now if status == LINK_SKIPPED else None, **fields)
    result = db.execute(pg_insert(DiscoveredLink).values(**values)
                        .on_conflict_do_nothing(constraint="uq_discovered_links_job_url"))
    added = bool(result.rowcount)
    if parent is not None:
        if kind == "branch":
            relation = "branch_of"
        elif kind == "blob" and parent.kind == "branch":
            relation = "contains"
        elif kind == "repo":
            relation = "repository_link"
        else:
            relation = "links_to"
        _edge(db, job.id, parent.url, url, relation)
    if added:
        _bump(db, job.id, links_discovered=1, skipped=1 if status == LINK_SKIPPED else 0)
    return added


def _job_lock_key(job_id: str) -> int:
    """A signed 64-bit advisory-lock key for one job's frontier."""
    return int.from_bytes(hashlib.sha256(f"gh-frontier:{job_id}".encode()).digest()[:8], "big", signed=True)


def _edge(db: Session, job_id: str, parent_url: str, child_url: str, relation: str) -> None:
    db.execute(pg_insert(IngestionRelationship).values(
        id=str(uuid.uuid4()), job_id=job_id, parent_url=parent_url[:2000], parent_hash=urls.url_hash(parent_url),
        child_url=child_url[:2000], child_hash=urls.url_hash(child_url), relation=relation, created_at=utcnow(),
    ).on_conflict_do_nothing(constraint="uq_ingestion_relationships_edge"))


def _route(db: Session, job: GithubIngestionJob, parent: DiscoveredLink, url: str,
           robots_disallowed: frozenset = frozenset()) -> None:
    """Decide what a link found inside content becomes (followed, or recorded as ignored with a reason)."""
    snapshot = _snapshot(job)
    depth = parent.depth + 1
    if depth > int(snapshot.get("max_depth", 6)):
        _insert_link(db, job, url, "ignored", depth=depth, external_depth=0, parent=parent, status=LINK_SKIPPED,
                     skip_reason="max_depth")
        return
    ref = urls.parse_github(url)
    if ref is not None:
        if ref.kind == "skip":
            _insert_link(db, job, url, "ignored", depth=depth, external_depth=0, parent=parent, status=LINK_SKIPPED,
                         skip_reason=ref.reason)
            return
        same_repo = parent.repo_full_name and ref.full_name.lower() == parent.repo_full_name.lower()
        if not same_repo and not _may_follow_repo(db, job, ref.repo_url, snapshot):
            _insert_link(db, job, url, "ignored", depth=depth, external_depth=0, parent=parent, status=LINK_SKIPPED,
                         skip_reason="linked_repositories_off" if not snapshot.get("follow_linked_repositories")
                         else "linked_repository_limit", repo_full_name=ref.full_name)
            return
        if ref.kind == "repo":
            if not same_repo:
                _insert_link(db, job, ref.repo_url, "repo", depth=depth, external_depth=0, parent=parent,
                             repo_full_name=ref.full_name)
            return
        _insert_link(db, job, url, "ghref", depth=depth, external_depth=0, parent=parent, repo_full_name=ref.full_name)
        return
    host = urlsplit(url).hostname or ""
    domains = snapshot.get("effective_external_domains") or []
    if not snapshot.get("follow_external_links"):
        reason = "external_links_off"
    elif not hostname_allowed(host, domains):
        reason = "domain_not_approved"
    elif parent.external_depth + 1 > int(snapshot.get("max_external_depth", 2)):
        reason = "max_external_depth"
    elif url in robots_disallowed:
        reason = "robots_txt"  # known before admission, so it never takes a place under the URL limit
    else:
        _insert_link(db, job, url, "external", depth=depth, external_depth=parent.external_depth + 1, parent=parent)
        return
    _insert_link(db, job, url, "ignored", depth=depth, external_depth=parent.external_depth + 1, parent=parent,
                 status=LINK_SKIPPED, skip_reason=reason)


def _may_follow_repo(db: Session, job: GithubIngestionJob, repo_url: str, snapshot: Dict[str, Any]) -> bool:
    """A repository that is not being crawled already may be followed while the linked-repository limit allows."""
    known = db.execute(select(DiscoveredLink.id).where(DiscoveredLink.job_id == job.id, DiscoveredLink.kind == "repo",
                                                       DiscoveredLink.url_hash == urls.url_hash(repo_url))).first()
    if known:
        return True
    if not snapshot.get("follow_linked_repositories"):
        return False
    linked = db.execute(select(func.count()).select_from(DiscoveredLink).where(
        DiscoveredLink.job_id == job.id, DiscoveredLink.kind == "repo",
        DiscoveredLink.parent_link_id.isnot(None))).scalar_one()
    return linked < int(snapshot.get("max_linked_repositories", 10))


# ----------------------------------------------------------------------------------------- claiming

def reap_expired(db: Session) -> int:
    now = utcnow()
    result = db.execute(update(DiscoveredLink).where(DiscoveredLink.status == LINK_PROCESSING,
                                                     DiscoveredLink.lease_expires_at < now)
                        .values(status=LINK_QUEUED, lease_owner=None, lease_expires_at=None))
    db.commit()
    return result.rowcount or 0


def claim(db: Session, owner: str) -> Optional[str]:
    """Claims the next link of a running job (shallow first) and returns its id."""
    now = utcnow()
    job = db.execute(select(GithubIngestionJob).where(GithubIngestionJob.status == GH_JOB_RUNNING)
                     .order_by(GithubIngestionJob.created_at).limit(1)).scalars().first()
    if job is None:
        db.rollback()
        return None
    conditions = [DiscoveredLink.job_id == job.id, DiscoveredLink.status == LINK_QUEUED,
                  or_(DiscoveredLink.next_attempt_at.is_(None), DiscoveredLink.next_attempt_at <= now)]
    if job.api_blocked_until and job.api_blocked_until > now:
        conditions.append(DiscoveredLink.kind.notin_(API_KINDS))
    link = db.execute(select(DiscoveredLink).where(and_(*conditions))
                      .order_by(DiscoveredLink.depth, DiscoveredLink.discovered_at)
                      .limit(1).with_for_update(skip_locked=True)).scalars().first()
    if link is None:
        db.rollback()
        _finish_if_done(db, job.id)
        return None
    link.status, link.lease_owner = LINK_PROCESSING, owner
    link.lease_expires_at = now + timedelta(seconds=settings.GITHUB_INGESTION_LEASE_SECONDS)
    link.attempts = (link.attempts or 0) + 1
    db.execute(update(GithubIngestionJob).where(GithubIngestionJob.id == job.id).values(
        current_url=link.url[:2000], current_repository=link.repo_full_name, current_depth=link.depth,
        updated_at=now))
    db.commit()
    return link.id


def _finish_if_done(db: Session, job_id: str) -> None:
    job = db.get(GithubIngestionJob, job_id, with_for_update=True, populate_existing=True)
    if job is None or job.status != GH_JOB_RUNNING:
        db.rollback()
        return
    open_links = db.execute(select(func.count()).select_from(DiscoveredLink).where(
        DiscoveredLink.job_id == job_id, DiscoveredLink.status.in_(LINK_OPEN))).scalar_one()
    if open_links:
        db.rollback()
        return
    now = utcnow()
    job.status, job.finished_at, job.current_url = GH_JOB_COMPLETED, now, None
    repo_ids = [r[0] for r in db.execute(select(DiscoveredLink.repository_id).where(
        DiscoveredLink.job_id == job_id, DiscoveredLink.kind == "repo", DiscoveredLink.status == LINK_DONE,
        DiscoveredLink.repository_id.isnot(None)))]
    if repo_ids:
        db.execute(update(GithubRepository).where(GithubRepository.id.in_(repo_ids)).values(last_ingested_at=now))
    log(db, job_id, "job_completed", f"{job.links_processed} links processed, {job.documents_registered} documents "
                                     f"registered, {job.failed} failed")
    db.commit()


# ----------------------------------------------------------------------------------------- processing

class Crawler:
    """Processes one claimed link at a time. One instance per worker thread."""

    def __init__(self, session_factory, client: Optional[GithubClient] = None, external_http=None,
                 sleep=time.sleep):
        self.session_factory = session_factory
        self.client = client or GithubClient()
        self.external_http = external_http
        self.sleep = sleep
        self._robots: Dict[str, Tuple[float, Optional[robotparser.RobotFileParser]]] = {}

    # -- entry point
    def process(self, link_id: str, owner: str) -> None:
        db = self.session_factory()
        try:
            link = db.get(DiscoveredLink, link_id, populate_existing=True)
            if link is None or link.lease_owner != owner or link.status != LINK_PROCESSING:
                return
            job = db.get(GithubIngestionJob, link.job_id, populate_existing=True)
            try:
                handler = getattr(self, f"_do_{link.kind}")
                outcome = handler(db, job, link)
            except GithubError as exc:
                db.rollback()
                self._failed(db, link_id, exc)
                return
            except Exception as exc:  # never lose a link to an unexpected error
                db.rollback()
                logger.warning("[GITHUB] link failed (%s)", type(exc).__name__)
                self._failed(db, link_id, GithubError("transient", f"{type(exc).__name__}"))
                return
            link = db.get(DiscoveredLink, link_id, populate_existing=True)
            if link.status != LINK_PROCESSING or link.lease_owner != owner:
                db.commit()  # the row was re-purposed meanwhile (e.g. a ghref became a blob): keep its state
                return
            link.status = LINK_SKIPPED if outcome and outcome.startswith("skip:") else LINK_DONE
            link.skip_reason = outcome[5:] if outcome and outcome.startswith("skip:") else link.skip_reason
            link.processed_at, link.lease_owner, link.lease_expires_at = utcnow(), None, None
            link.error, link.http_status = None, None  # an earlier attempt's transient error no longer applies
            nested = 1 if link.depth > 0 else 0
            _bump(db, link.job_id, links_processed=1, nested_links_processed=nested,
                  skipped=1 if link.status == LINK_SKIPPED else 0,
                  external_processed=1 if link.kind == "external" and link.status == LINK_DONE else 0,
                  repositories_done=1 if link.kind == "repo" and link.status == LINK_DONE else 0)
            db.commit()
            delay = int(_snapshot(job).get("request_delay_ms", 0) or 0)
            if delay and link.kind in FETCH_KINDS:
                self.sleep(delay / 1000)
        finally:
            db.close()

    def _failed(self, db: Session, link_id: str, exc: GithubError) -> None:
        link = db.get(DiscoveredLink, link_id, with_for_update=True, populate_existing=True)
        if link is None:
            db.rollback()
            return
        now = utcnow()
        link.lease_owner, link.lease_expires_at, link.http_status = None, None, exc.status
        link.error = str(exc)[:500]
        if exc.kind == "rate_limited":
            retry_at = exc.retry_at or now + timedelta(seconds=60)
            link.status, link.next_attempt_at = LINK_QUEUED, retry_at
            link.attempts = max(0, (link.attempts or 1) - 1)  # waiting for the limit is not a failed attempt
            db.execute(update(GithubIngestionJob).where(GithubIngestionJob.id == link.job_id)
                       .values(api_blocked_until=retry_at))
            log(db, link.job_id, "rate_limited", f"GitHub API limit reached; API calls wait until {retry_at:%H:%M} UTC"
                + ("" if self.client.token else " (set GITHUB_TOKEN for 5,000 requests/hour)"), level="warning")
        elif exc.kind == "transient" and (link.attempts or 0) < MAX_ATTEMPTS:
            link.status = LINK_QUEUED
            link.next_attempt_at = now + timedelta(seconds=15 * 2 ** (link.attempts or 1))
        else:
            link.status, link.processed_at = LINK_FAILED, now
            _bump(db, link.job_id, failed=1, links_processed=1)
            log(db, link.job_id, "link_failed", f"{exc.kind}: {str(exc)[:200]}", url=link.url, level="warning")
            if link.kind == "repo" and link.repository_id:
                repo = db.get(GithubRepository, link.repository_id)
                if repo is not None:
                    repo.access_status = {"not_found": "not_found", "no_access": "no_access"}.get(exc.kind, "error")
                    repo.last_checked_at = now
        db.commit()

    # -- repository
    def _repository_row(self, db: Session, link: DiscoveredLink) -> GithubRepository:
        repo = db.get(GithubRepository, link.repository_id) if link.repository_id else None
        if repo is None:
            ref = urls.parse_github(link.url)
            repo, _ = register_repository(db, ref.repo_url, None, source="linked", enabled=False)
            link.repository_id = repo.id
        return repo

    def _branch_names(self, db: Session, repo: GithubRepository, full_name: str) -> List[str]:
        meta = _repo_meta(repo)
        if "names" not in meta:
            meta["names"] = self.client.branches(full_name, limit=1000)
            _save_repo_meta(repo, meta)
            db.flush()
        return list(meta.get("names") or [])

    def _do_repo(self, db: Session, job: GithubIngestionJob, link: DiscoveredLink) -> str:
        repo = self._repository_row(db, link)
        full_name = f"{repo.owner}/{repo.name}"
        link.repo_full_name = full_name
        info = self.client.repository(full_name)
        repo.default_branch, repo.is_private = info["default_branch"], info["private"]
        repo.license_spdx, repo.description = info["license"], info["description"]
        repo.access_status, repo.last_checked_at = "accessible", utcnow()
        meta = _repo_meta(repo)
        meta.pop("names", None)  # refresh the branch list once per job
        _save_repo_meta(repo, meta)
        names = self._branch_names(db, repo, full_name)
        limit = int(_snapshot(job).get("max_branches_per_repo", 20))
        if repo.branch_mode == "all":
            branches = [repo.default_branch] + [b for b in names if b != repo.default_branch]
            branches = branches[:limit]
        else:
            branches = [repo.default_branch]
        if link.parent_link_id:
            _bump(db, job.id, linked_repositories=1)
        for branch in branches:
            _insert_link(db, job, urls.tree_url(full_name, branch), "branch", depth=link.depth,
                         external_depth=0, parent=link, repository_id=repo.id, repo_full_name=full_name, branch=branch)
        log(db, job.id, "repository", f"{full_name}: default branch {repo.default_branch}, {len(names)} branches, "
                                      f"license {repo.license_spdx or 'unknown'}", url=link.url)
        db.commit()
        return "done"

    def _do_ghref(self, db: Session, job: GithubIngestionJob, link: DiscoveredLink) -> str:
        ref = urls.parse_github(link.url)
        repo, _ = register_repository(db, ref.repo_url, None, source="linked", enabled=False)
        link.repository_id = repo.id
        full_name = f"{repo.owner}/{repo.name}"
        names = self._branch_names(db, repo, full_name)
        branch, path = urls.split_branch(ref.rest, names)
        if branch not in names:
            raise GithubError("not_found", "The linked branch does not exist.")
        # The repository itself (and its default branch) is crawled once per job.
        _insert_link(db, job, repo.url, "repo", depth=link.depth, external_depth=0, parent=link,
                     repository_id=repo.id, repo_full_name=full_name)
        allowed = repo.branch_mode in ("linked", "all") or branch == repo.default_branch
        branch_links = db.execute(select(func.count()).select_from(DiscoveredLink).where(
            DiscoveredLink.job_id == job.id, DiscoveredLink.kind == "branch",
            DiscoveredLink.repository_id == repo.id)).scalar_one()
        if not allowed:
            db.commit()
            return "skip:branch_mode_default_only"
        if branch_links >= int(_snapshot(job).get("max_branches_per_repo", 20)) and branch != repo.default_branch:
            db.commit()
            return "skip:branch_limit"
        link.branch, link.path = branch, path[:1000] or None
        branch_url = urls.tree_url(full_name, branch)
        if branch_url == link.url:
            # The link is the branch root itself (README "tree/v757"): this row becomes the branch.
            link.kind = "branch"
            db.commit()  # releases the frontier lock before the branch tree is fetched
            return self._do_branch(db, job, link)
        _insert_link(db, job, branch_url, "branch", depth=link.depth, external_depth=0,
                     parent=link, repository_id=repo.id, repo_full_name=full_name, branch=branch)
        db.commit()
        return "done"

    def _do_branch(self, db: Session, job: GithubIngestionJob, link: DiscoveredLink) -> str:
        repo = self._repository_row(db, link)
        full_name = f"{repo.owner}/{repo.name}"
        tree = self.client.branch_tree(full_name, link.branch)
        snapshot = _snapshot(job)
        meta = _repo_meta(repo)
        previous = (meta.get("commits") or {}).get(link.branch)
        meta.setdefault("commits", {})[link.branch] = tree.commit_sha
        _save_repo_meta(repo, meta)
        folders = sum(1 for e in tree.entries if e.type == "tree")
        files = [e for e in tree.entries if e.type == "blob"]
        _bump(db, job.id, branches_discovered=1, folders_discovered=folders, files_discovered=len(files))
        log(db, job.id, "branch", f"{full_name}@{link.branch}: commit {tree.commit_sha[:12]}"
                                  + (f" (was {previous[:12]})" if previous and previous != tree.commit_sha else "")
                                  + f", {len(files)} files, {folders} folders"
                                  + (" (tree truncated by GitHub)" if tree.truncated else ""), url=link.url)
        present = set()
        for entry in files:
            ok, _reason = content.eligible_path(entry.path, entry.size, int(snapshot.get("max_file_bytes")),
                                                bool(snapshot.get("include_source_code")))
            if not ok:
                continue
            present.add(entry.path)
            file_url = urls.blob_url(full_name, link.branch, entry.path)
            fields = dict(repository_id=repo.id, repo_full_name=full_name, branch=link.branch,
                          path=entry.path[:1000], blob_sha=entry.sha, size_bytes=entry.size)
            if not _insert_link(db, job, file_url, "blob", depth=link.depth, external_depth=0, parent=link, **fields):
                # Already known as a link found in content (kind ghref): it is this file, so fetch it as one.
                db.execute(update(DiscoveredLink).where(
                    DiscoveredLink.job_id == job.id, DiscoveredLink.url_hash == urls.url_hash(file_url),
                    DiscoveredLink.kind == "ghref", DiscoveredLink.status != LINK_PROCESSING,
                ).values(kind="blob", status=LINK_QUEUED, attempts=0, processed_at=None, skip_reason=None,
                         next_attempt_at=None, error=None, **fields))
        db.commit()
        if not tree.truncated:
            self._remove_missing(db, job, repo, link.branch, present)
        return "done"

    def _remove_missing(self, db: Session, job: GithubIngestionJob, repo: GithubRepository, branch: str,
                        present: set) -> None:
        """Files deleted from the branch since the last ingestion leave the knowledge base."""
        stale = db.query(GithubDocument).filter(GithubDocument.repository_id == repo.id,
                                                GithubDocument.branch == branch,
                                                GithubDocument.status.in_(("registered", "duplicate", "unchanged")),
                                                GithubDocument.path.isnot(None)).all()
        removed = 0
        for row in stale:
            if row.path in present:
                continue
            self._release_document(db, row)
            row.status, row.removed_at, row.last_job_id = "removed", utcnow(), job.id
            removed += 1
        if removed:
            _bump(db, job.id, documents_removed=removed)
            log(db, job.id, "files_removed", f"{removed} files no longer in {repo.owner}/{repo.name}@{branch} (deleted or no longer eligible)")
        db.commit()

    def _release_document(self, db: Session, row: GithubDocument) -> None:
        """Deletes the row's knowledge-base document when no other ingested resource still uses it and it was
        created by this feature (never an admin's own upload)."""
        document_id, row.document_id = row.document_id, None
        if not document_id:
            return
        others = db.query(GithubDocument.id).filter(GithubDocument.document_id == document_id,
                                                    GithubDocument.id != row.id,
                                                    GithubDocument.status != "removed").first()
        document = db.get(Document, document_id)
        if others or document is None:
            return
        if not (document.source_path or "").startswith((KB_FOLDER_GITHUB + "/", KB_FOLDER_WEB + "/")):
            return
        db.flush()
        from backend.app.services.document_processing_service import document_processing_service
        try:
            document_processing_service.delete_document(document_id, db)
        except Exception as exc:
            db.rollback()
            logger.warning("[GITHUB] could not remove a replaced document (%s)", type(exc).__name__)

    def _do_blob(self, db: Session, job: GithubIngestionJob, link: DiscoveredLink) -> str:
        repo = self._repository_row(db, link)
        full_name = f"{repo.owner}/{repo.name}"
        key = _hash(f"gh:{full_name.lower()}:{link.branch}:{link.path}")
        existing = db.query(GithubDocument).filter(GithubDocument.resource_key == key).first()
        commit_sha = (_repo_meta(repo).get("commits") or {}).get(link.branch)
        if (job.mode == "sync" and existing is not None and existing.blob_sha == link.blob_sha
                and existing.status in ("registered", "duplicate", "unchanged") and existing.document_id
                and db.get(Document, existing.document_id) is not None):
            existing.status, existing.last_job_id, existing.commit_sha = "unchanged", job.id, commit_sha
            _bump(db, job.id, files_unchanged=1)
            self._follow(db, job, link, json.loads(existing.links_json or "[]"))
            db.commit()
            return "done"
        snapshot = _snapshot(job)
        data = self.client.file_bytes(full_name, link.branch, link.path, bool(repo.is_private),
                                      int(snapshot.get("max_file_bytes")))
        try:
            prepared = content.prepare(link.url, link.path, data)
        except ValueError as exc:
            return f"skip:{str(exc)[:60]}"
        content.discover(prepared, link.url)
        folder = "/".join([KB_FOLDER_GITHUB, repo.owner, repo.name, _branch_folder(link.branch),
                           posixpath.dirname(link.path)]).rstrip("/")
        self._store(db, job, link, key, existing, prepared, folder, data,
                    repository_id=repo.id, repo_full_name=full_name, branch=link.branch, path=link.path,
                    blob_sha=link.blob_sha, commit_sha=commit_sha)
        self._follow(db, job, link, prepared.links)
        db.commit()
        return "done"

    def _do_external(self, db: Session, job: GithubIngestionJob, link: DiscoveredLink) -> str:
        snapshot = _snapshot(job)
        if not self._robots_allowed(link.url, snapshot):
            return "skip:robots_txt"
        domains = snapshot.get("effective_external_domains") or []
        if not domains:
            return "skip:domain_not_approved"
        http = self.external_http or safe_http_for(domains, int(snapshot.get("max_file_bytes")))
        try:
            final_url, headers, data = http.get_bytes(link.url, headers={"User-Agent": USER_AGENT,
                                                                          "Accept": "text/html,application/pdf,text/*"},
                                                      max_bytes=int(snapshot.get("max_file_bytes")))
        except Exception as exc:
            raise classify(exc) from None
        ctype = headers.get("content-type", "")
        name = posixpath.basename(urlsplit(link.url).path) or (urlsplit(link.url).hostname or "page")
        try:
            prepared = content.prepare(link.url, name, data, ctype)
        except ValueError as exc:
            return f"skip:{str(exc)[:60]}"
        content.discover(prepared, link.url)
        key = _hash(f"url:{link.url}")
        existing = db.query(GithubDocument).filter(GithubDocument.resource_key == key).first()
        host = urlsplit(link.url).hostname or "site"
        directory = posixpath.dirname(urlsplit(link.url).path).strip("/")
        folder = "/".join(p for p in [KB_FOLDER_WEB, host, re.sub(r"[^\w\-./]", "_", directory)[:200]] if p)
        self._store(db, job, link, key, existing, prepared, folder, data)
        self._follow(db, job, link, prepared.links)
        db.commit()
        return "done"

    def _do_ignored(self, db, job, link) -> str:  # never queued, kept for completeness
        return "skip:ignored"

    # -- storing and following
    def _store(self, db: Session, job: GithubIngestionJob, link: DiscoveredLink, key: str,
               existing: Optional[GithubDocument], prepared: content.Prepared, folder: str, raw: bytes,
               **fields: Any) -> None:
        from backend.app.ingestion import task_queue
        from backend.app.services.document_processing_service import document_processing_service
        content_hash = hashlib.sha256(prepared.data).hexdigest()
        if (existing is not None and existing.content_hash == content_hash and existing.document_id
                and existing.status != "removed" and db.get(Document, existing.document_id) is not None
                and job.mode == "sync"):
            existing.status, existing.last_job_id = "unchanged", job.id
            existing.links_json = json.dumps(prepared.links[:2000])
            for name, value in fields.items():
                setattr(existing, name, value)
            _bump(db, job.id, files_unchanged=1)
            return
        info = document_processing_service.register_uploaded_file(
            filename=prepared.filename, file_bytes=prepared.data, db=db,
            relative_path=f"{folder}/{prepared.filename}")
        document_id = info["id"]
        result = info.get("result")
        # Only a resource that owned its document (not a cross-branch duplicate) re-processes it in full mode.
        previous_document = existing.document_id if existing is not None and existing.status != "duplicate" else None
        if existing is None:
            existing = GithubDocument(resource_key=key, source_url=link.url, first_seen_at=utcnow())
            db.add(existing)
        elif existing.document_id and existing.document_id != document_id:
            self._release_document(db, existing)  # the content changed: the old version leaves the KB
        existing.source_url, existing.parent_url = link.url, link.parent_url
        existing.title, existing.content_type = prepared.title[:500], prepared.content_type[:100]
        existing.content_hash, existing.category = content_hash, prepared.category
        own = previous_document == document_id  # same content as this resource's own document (full mode)
        existing.links_json = json.dumps(prepared.links[:2000])
        existing.document_id, existing.last_job_id, existing.error = document_id, job.id, None
        existing.status = "duplicate" if result == "duplicate" and not own else "registered"
        existing.removed_at = None
        for name, value in fields.items():
            setattr(existing, name, value)
        _bump(db, job.id, files_extracted=1, duplicates=1 if existing.status == "duplicate" else 0,
              documents_registered=1 if result in ("registered", "requeued") else 0)
        db.commit()
        if result in ("registered", "requeued") or own:
            # Full re-ingestion processes the resource's own document again (chunks and embeddings rebuilt).
            task_queue.enqueue(db, [document_id], force=own, created_by="github-ingestion")
            _wake_ingestion()

    def _follow(self, db: Session, job: GithubIngestionJob, link: DiscoveredLink, found: Iterable[str]) -> None:
        current = db.get(GithubIngestionJob, job.id, populate_existing=True)
        if current is None or current.status not in (GH_JOB_RUNNING, GH_JOB_PAUSED):
            return  # stopped: no new discoveries
        found = list(found)
        snapshot = _snapshot(current)
        domains = snapshot.get("effective_external_domains") or []
        disallowed = set()
        if snapshot.get("follow_external_links"):
            # Checked before any insert of this transaction, so no frontier lock is held during the robots fetch.
            for url in found:
                if urls.parse_github(url) is None and hostname_allowed(urlsplit(url).hostname or "", domains) \
                        and not self._robots_allowed(url, snapshot):
                    disallowed.add(url)
        blocked = frozenset(disallowed)
        for url in found:
            _route(db, current, link, url, blocked)

    # -- robots.txt for external sites
    def _robots_allowed(self, url: str, snapshot: Dict[str, Any]) -> bool:
        host = urlsplit(url).hostname or ""
        cached = self._robots.get(host)
        if cached is None or time.monotonic() - cached[0] > 3600:
            parser: Optional[robotparser.RobotFileParser] = robotparser.RobotFileParser()
            try:
                http = self.external_http or safe_http_for(snapshot.get("effective_external_domains") or [], 512 * 1024)
                _, _, body = http.get_bytes(f"https://{host}/robots.txt", headers={"User-Agent": USER_AGENT},
                                            max_bytes=512 * 1024)
                parser.parse(body.decode("utf-8", "replace").splitlines())
            except SafeHttpError as exc:
                if getattr(exc, "status_code", None) in (401, 403):
                    parser.disallow_all = True
                else:
                    parser.allow_all = True  # no robots.txt (404) or unreachable: nothing is disallowed
            except Exception:
                parser.allow_all = True
            self._robots[host] = (time.monotonic(), parser)
            cached = self._robots[host]
        return cached[1].can_fetch(USER_AGENT, url)


def safe_http_for(domains: List[str], max_bytes: int):
    return safe_http(OutboundPolicy(name="github_crawl_external", allowed_domains=tuple(domains),
                                    max_bytes=max_bytes,
                                    timeout_seconds=float(getattr(settings, "SSRF_TIMEOUT_SECONDS", 15.0))))


def _wake_ingestion() -> None:
    try:
        if settings.INGESTION_WORKER_MODE == "embedded":
            from backend.app.ingestion.worker import ensure_embedded_worker
            worker = ensure_embedded_worker()
            if worker is not None:
                worker.wake()
    except Exception:
        pass  # an external worker polls the queue on its own
