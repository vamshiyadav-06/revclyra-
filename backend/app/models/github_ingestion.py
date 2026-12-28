"""GitHub knowledge ingestion: configured repositories, crawl settings, jobs, the persistent crawl frontier
(discovered links = global visited registry per job), ingested resources, parent/child relationships and logs.

Extracted text, chunks and embeddings are NOT stored here: every ingested resource becomes a normal knowledge-base
Document (documents / document_chunks / chunk_embeddings) processed by the existing ingestion queue, so the
existing RAG pipeline retrieves it. These tables hold provenance (source URL, parent URL, repository, branch,
commit, path, content hash) and crawl state. Timestamps are naive UTC (models.ingestion.utcnow).
"""
import uuid

from sqlalchemy import (Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint,
                        text)

from backend.app.database import Base
from backend.app.models.ingestion import utcnow


def _id() -> str:
    return str(uuid.uuid4())


# Job states
GH_JOB_QUEUED = "queued"
GH_JOB_RUNNING = "running"
GH_JOB_PAUSED = "paused"
GH_JOB_STOPPED = "stopped"
GH_JOB_COMPLETED = "completed"
GH_JOB_FAILED = "failed"
GH_JOB_ACTIVE = (GH_JOB_QUEUED, GH_JOB_RUNNING, GH_JOB_PAUSED)

# Link states
LINK_QUEUED = "queued"
LINK_PROCESSING = "processing"
LINK_DONE = "done"
LINK_SKIPPED = "skipped"
LINK_FAILED = "failed"
LINK_CANCELLED = "cancelled"
LINK_OPEN = (LINK_QUEUED, LINK_PROCESSING)


class GithubRepository(Base):
    __tablename__ = "github_repositories"

    id = Column(String(36), primary_key=True, default=_id)
    url = Column(String(500), nullable=False, unique=True)  # canonical https://github.com/owner/name
    owner = Column(String(100), nullable=False)
    name = Column(String(100), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    # default: only the default branch; linked: default branch + branches linked from crawled documents;
    # all: every branch (up to the max_branches_per_repo setting).
    branch_mode = Column(String(16), nullable=False, default="linked", server_default=text("'linked'"))
    # unchecked | accessible | not_found | no_access | rate_limited | error
    access_status = Column(String(20), nullable=False, default="unchecked", server_default=text("'unchecked'"))
    is_private = Column(Boolean, nullable=True)
    default_branch = Column(String(255), nullable=True)
    license_spdx = Column(String(64), nullable=True)
    description = Column(Text, nullable=True)
    branches_json = Column(Text, nullable=True)  # {"branch": "last ingested commit sha"}
    last_checked_at = Column(DateTime, nullable=True)
    last_ingested_at = Column(DateTime, nullable=True)
    added_by = Column(String(36), nullable=True)
    source = Column(String(20), nullable=False, default="manual", server_default=text("'manual'"))  # manual | file
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class GithubCrawlSettings(Base):
    """Singleton row (id=1) of admin-editable crawl limits."""
    __tablename__ = "github_crawl_settings"

    id = Column(Integer, primary_key=True, default=1)
    max_depth = Column(Integer, nullable=False, default=6, server_default=text("6"))
    max_urls_per_job = Column(Integer, nullable=False, default=2000, server_default=text("2000"))
    max_file_bytes = Column(Integer, nullable=False, default=5 * 1024 * 1024, server_default=text("5242880"))
    max_branches_per_repo = Column(Integer, nullable=False, default=20, server_default=text("20"))
    follow_linked_repositories = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    max_linked_repositories = Column(Integer, nullable=False, default=10, server_default=text("10"))
    follow_external_links = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    # Comma-separated; effective list = these AND SSRF_ALLOWED_DOMAINS (deployment allowlist).
    approved_external_domains = Column(Text, nullable=False, default="help.sap.com,learning.sap.com,developers.sap.com,community.sap.com",
                                       server_default=text("'help.sap.com,learning.sap.com,developers.sap.com,community.sap.com'"))
    max_external_depth = Column(Integer, nullable=False, default=2, server_default=text("2"))
    include_source_code = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    request_delay_ms = Column(Integer, nullable=False, default=250, server_default=text("250"))
    updated_by = Column(String(36), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class GithubIngestionJob(Base):
    __tablename__ = "github_ingestion_jobs"

    id = Column(String(36), primary_key=True, default=_id)
    status = Column(String(16), nullable=False, default=GH_JOB_QUEUED, index=True)
    mode = Column(String(16), nullable=False, default="sync")  # sync (skip unchanged) | full (re-ingest all)
    created_by = Column(String(36), nullable=True)
    settings_json = Column(Text, nullable=False, default="{}")  # settings snapshot used by this job
    repositories_total = Column(Integer, nullable=False, default=0)
    repositories_done = Column(Integer, nullable=False, default=0)
    linked_repositories = Column(Integer, nullable=False, default=0)
    branches_discovered = Column(Integer, nullable=False, default=0)
    folders_discovered = Column(Integer, nullable=False, default=0)
    files_discovered = Column(Integer, nullable=False, default=0)
    links_discovered = Column(Integer, nullable=False, default=0)
    links_processed = Column(Integer, nullable=False, default=0)
    nested_links_processed = Column(Integer, nullable=False, default=0)
    external_processed = Column(Integer, nullable=False, default=0)
    files_extracted = Column(Integer, nullable=False, default=0)
    files_unchanged = Column(Integer, nullable=False, default=0)
    duplicates = Column(Integer, nullable=False, default=0)
    documents_registered = Column(Integer, nullable=False, default=0)
    documents_removed = Column(Integer, nullable=False, default=0)
    failed = Column(Integer, nullable=False, default=0)
    skipped = Column(Integer, nullable=False, default=0)
    limit_reached = Column(Boolean, nullable=False, default=False)
    current_url = Column(String(2000), nullable=True)
    current_repository = Column(String(255), nullable=True)
    current_depth = Column(Integer, nullable=True)
    api_blocked_until = Column(DateTime, nullable=True)  # GitHub API rate limit reached: API links wait
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    started_at = Column(DateTime, nullable=True)
    paused_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class DiscoveredLink(Base):
    """The crawl frontier and visited registry of one job: one row per canonical URL (unique per job)."""
    __tablename__ = "discovered_links"
    __table_args__ = (
        UniqueConstraint("job_id", "url_hash", name="uq_discovered_links_job_url"),
        Index("ix_discovered_links_claim", "job_id", "status", "next_attempt_at"),
    )

    id = Column(String(36), primary_key=True, default=_id)
    job_id = Column(String(36), ForeignKey("github_ingestion_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    url = Column(String(2000), nullable=False)
    url_hash = Column(String(64), nullable=False)
    # repo | branch | blob | external
    kind = Column(String(16), nullable=False)
    repository_id = Column(String(36), ForeignKey("github_repositories.id", ondelete="SET NULL"), nullable=True)
    repo_full_name = Column(String(255), nullable=True)
    branch = Column(String(255), nullable=True)
    path = Column(String(1000), nullable=True)
    blob_sha = Column(String(64), nullable=True)
    size_bytes = Column(Integer, nullable=True)
    depth = Column(Integer, nullable=False, default=0)
    external_depth = Column(Integer, nullable=False, default=0)
    parent_url = Column(String(2000), nullable=True)
    parent_link_id = Column(String(36), nullable=True)
    status = Column(String(16), nullable=False, default=LINK_QUEUED)
    skip_reason = Column(String(64), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime, nullable=True)
    error = Column(String(500), nullable=True)
    http_status = Column(Integer, nullable=True)
    lease_owner = Column(String(120), nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
    discovered_at = Column(DateTime, nullable=False, default=utcnow)
    processed_at = Column(DateTime, nullable=True)


class GithubDocument(Base):
    """One ingested resource (a repository file at a branch, or an external page) and the knowledge-base
    Document holding its text. resource_key is stable across jobs (repo+branch+path, or the URL)."""
    __tablename__ = "github_documents"

    id = Column(String(36), primary_key=True, default=_id)
    resource_key = Column(String(64), nullable=False, unique=True)
    source_url = Column(String(2000), nullable=False)
    parent_url = Column(String(2000), nullable=True)
    repository_id = Column(String(36), ForeignKey("github_repositories.id", ondelete="SET NULL"), nullable=True, index=True)
    repo_full_name = Column(String(255), nullable=True)
    branch = Column(String(255), nullable=True)
    commit_sha = Column(String(64), nullable=True)
    path = Column(String(1000), nullable=True)
    blob_sha = Column(String(64), nullable=True)
    title = Column(String(500), nullable=True)
    content_type = Column(String(100), nullable=True)
    content_hash = Column(String(64), nullable=True, index=True)
    category = Column(String(64), nullable=True)
    links_json = Column(Text, nullable=True)  # links found in the content (re-used when the content is unchanged)
    document_id = Column(String(36), ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True)
    # registered | duplicate | unchanged | removed | failed
    status = Column(String(16), nullable=False, default="registered")
    error = Column(String(500), nullable=True)
    last_job_id = Column(String(36), nullable=True, index=True)
    first_seen_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)
    removed_at = Column(DateTime, nullable=True)


class IngestionRelationship(Base):
    """parent -> child edges found while crawling (contains / links_to / branch_of / repository_link)."""
    __tablename__ = "ingestion_relationships"
    __table_args__ = (UniqueConstraint("job_id", "parent_hash", "child_hash", name="uq_ingestion_relationships_edge"),)

    id = Column(String(36), primary_key=True, default=_id)
    job_id = Column(String(36), ForeignKey("github_ingestion_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    parent_url = Column(String(2000), nullable=False)
    parent_hash = Column(String(64), nullable=False)
    child_url = Column(String(2000), nullable=False)
    child_hash = Column(String(64), nullable=False, index=True)
    relation = Column(String(24), nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class GithubIngestionLog(Base):
    __tablename__ = "github_ingestion_logs"

    id = Column(String(36), primary_key=True, default=_id)
    job_id = Column(String(36), ForeignKey("github_ingestion_jobs.id", ondelete="CASCADE"), nullable=True, index=True)
    level = Column(String(10), nullable=False, default="info")
    event = Column(String(40), nullable=False)
    url = Column(String(2000), nullable=True)
    message = Column(String(1000), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow, index=True)
