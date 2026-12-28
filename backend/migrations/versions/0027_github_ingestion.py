"""GitHub knowledge ingestion: repositories, crawl settings, jobs, discovered links (crawl frontier),
ingested resources, relationships and logs. Additive; no existing table is changed.

Revision ID: 0027_github_ingestion
Revises: 0026_knowledge_intelligence
"""
from alembic import op
import sqlalchemy as sa

revision = "0027_github_ingestion"
down_revision = "0026_knowledge_intelligence"
branch_labels = None
depends_on = None

TABLES = ("github_ingestion_logs", "ingestion_relationships", "github_documents", "discovered_links",
          "github_ingestion_jobs", "github_crawl_settings", "github_repositories")


def _ts(name, nullable=True):
    return sa.Column(name, sa.DateTime(), nullable=nullable)


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    # A fresh database gets these tables from the baseline (present-day models).
    if "github_repositories" in existing:
        return
    op.create_table(
        "github_repositories",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("url", sa.String(500), nullable=False, unique=True),
        sa.Column("owner", sa.String(100), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("branch_mode", sa.String(16), nullable=False, server_default=sa.text("'linked'")),
        sa.Column("access_status", sa.String(20), nullable=False, server_default=sa.text("'unchecked'")),
        sa.Column("is_private", sa.Boolean(), nullable=True),
        sa.Column("default_branch", sa.String(255), nullable=True),
        sa.Column("license_spdx", sa.String(64), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("branches_json", sa.Text(), nullable=True),
        _ts("last_checked_at"), _ts("last_ingested_at"),
        sa.Column("added_by", sa.String(36), nullable=True),
        sa.Column("source", sa.String(20), nullable=False, server_default=sa.text("'manual'")),
        _ts("created_at", False), _ts("updated_at", False),
    )
    op.create_table(
        "github_crawl_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("max_depth", sa.Integer(), nullable=False, server_default=sa.text("6")),
        sa.Column("max_urls_per_job", sa.Integer(), nullable=False, server_default=sa.text("2000")),
        sa.Column("max_file_bytes", sa.Integer(), nullable=False, server_default=sa.text("5242880")),
        sa.Column("max_branches_per_repo", sa.Integer(), nullable=False, server_default=sa.text("20")),
        sa.Column("follow_linked_repositories", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("max_linked_repositories", sa.Integer(), nullable=False, server_default=sa.text("10")),
        sa.Column("follow_external_links", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("approved_external_domains", sa.Text(), nullable=False,
                  server_default=sa.text("'help.sap.com,learning.sap.com,developers.sap.com,community.sap.com'")),
        sa.Column("max_external_depth", sa.Integer(), nullable=False, server_default=sa.text("2")),
        sa.Column("include_source_code", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("request_delay_ms", sa.Integer(), nullable=False, server_default=sa.text("250")),
        sa.Column("updated_by", sa.String(36), nullable=True),
        _ts("updated_at", False),
    )
    counters = ["repositories_total", "repositories_done", "linked_repositories", "branches_discovered",
                "folders_discovered", "files_discovered", "links_discovered", "links_processed",
                "nested_links_processed", "external_processed", "files_extracted", "files_unchanged", "duplicates",
                "documents_registered", "documents_removed", "failed", "skipped"]
    op.create_table(
        "github_ingestion_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("created_by", sa.String(36), nullable=True),
        sa.Column("settings_json", sa.Text(), nullable=False),
        *[sa.Column(name, sa.Integer(), nullable=False, server_default=sa.text("0")) for name in counters],
        sa.Column("limit_reached", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("current_url", sa.String(2000), nullable=True),
        sa.Column("current_repository", sa.String(255), nullable=True),
        sa.Column("current_depth", sa.Integer(), nullable=True),
        _ts("api_blocked_until"),
        sa.Column("error", sa.Text(), nullable=True),
        _ts("created_at", False), _ts("started_at"), _ts("paused_at"), _ts("finished_at"), _ts("updated_at", False),
    )
    op.create_index("ix_github_ingestion_jobs_status", "github_ingestion_jobs", ["status"])
    op.create_table(
        "discovered_links",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("github_ingestion_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("url", sa.String(2000), nullable=False),
        sa.Column("url_hash", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("repository_id", sa.String(36), sa.ForeignKey("github_repositories.id", ondelete="SET NULL"), nullable=True),
        sa.Column("repo_full_name", sa.String(255), nullable=True),
        sa.Column("branch", sa.String(255), nullable=True),
        sa.Column("path", sa.String(1000), nullable=True),
        sa.Column("blob_sha", sa.String(64), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("external_depth", sa.Integer(), nullable=False),
        sa.Column("parent_url", sa.String(2000), nullable=True),
        sa.Column("parent_link_id", sa.String(36), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("skip_reason", sa.String(64), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        _ts("next_attempt_at"),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("lease_owner", sa.String(120), nullable=True),
        _ts("lease_expires_at"), _ts("discovered_at", False), _ts("processed_at"),
        sa.UniqueConstraint("job_id", "url_hash", name="uq_discovered_links_job_url"),
    )
    op.create_index("ix_discovered_links_job_id", "discovered_links", ["job_id"])
    op.create_index("ix_discovered_links_claim", "discovered_links", ["job_id", "status", "next_attempt_at"])
    op.create_table(
        "github_documents",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("resource_key", sa.String(64), nullable=False, unique=True),
        sa.Column("source_url", sa.String(2000), nullable=False),
        sa.Column("parent_url", sa.String(2000), nullable=True),
        sa.Column("repository_id", sa.String(36), sa.ForeignKey("github_repositories.id", ondelete="SET NULL"), nullable=True),
        sa.Column("repo_full_name", sa.String(255), nullable=True),
        sa.Column("branch", sa.String(255), nullable=True),
        sa.Column("commit_sha", sa.String(64), nullable=True),
        sa.Column("path", sa.String(1000), nullable=True),
        sa.Column("blob_sha", sa.String(64), nullable=True),
        sa.Column("title", sa.String(500), nullable=True),
        sa.Column("content_type", sa.String(100), nullable=True),
        sa.Column("content_hash", sa.String(64), nullable=True),
        sa.Column("category", sa.String(64), nullable=True),
        sa.Column("links_json", sa.Text(), nullable=True),
        sa.Column("document_id", sa.String(36), sa.ForeignKey("documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column("last_job_id", sa.String(36), nullable=True),
        _ts("first_seen_at", False), _ts("updated_at", False), _ts("removed_at"),
    )
    for column in ("repository_id", "content_hash", "document_id", "last_job_id"):
        op.create_index(f"ix_github_documents_{column}", "github_documents", [column])
    op.create_table(
        "ingestion_relationships",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("github_ingestion_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("parent_url", sa.String(2000), nullable=False),
        sa.Column("parent_hash", sa.String(64), nullable=False),
        sa.Column("child_url", sa.String(2000), nullable=False),
        sa.Column("child_hash", sa.String(64), nullable=False),
        sa.Column("relation", sa.String(24), nullable=False),
        _ts("created_at", False),
        sa.UniqueConstraint("job_id", "parent_hash", "child_hash", name="uq_ingestion_relationships_edge"),
    )
    op.create_index("ix_ingestion_relationships_job_id", "ingestion_relationships", ["job_id"])
    op.create_index("ix_ingestion_relationships_child_hash", "ingestion_relationships", ["child_hash"])
    op.create_table(
        "github_ingestion_logs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("github_ingestion_jobs.id", ondelete="CASCADE"), nullable=True),
        sa.Column("level", sa.String(10), nullable=False),
        sa.Column("event", sa.String(40), nullable=False),
        sa.Column("url", sa.String(2000), nullable=True),
        sa.Column("message", sa.String(1000), nullable=True),
        _ts("created_at", False),
    )
    op.create_index("ix_github_ingestion_logs_job_id", "github_ingestion_logs", ["job_id"])
    op.create_index("ix_github_ingestion_logs_created_at", "github_ingestion_logs", ["created_at"])


def downgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    for table in TABLES:
        if table in existing:
            op.drop_table(table)
