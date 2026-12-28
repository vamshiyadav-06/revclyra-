"""Knowledge Intelligence: approval-based updates of the knowledge base (migrations 0026_knowledge_intelligence
and 0027_knowledge_discovery).

A KnowledgeSource is a registered SAP source with explicit, separate permissions (discover, collect, store, embed,
redistribute). A KnowledgeUpdate is one detected revision of one item of a source; it moves through the state machine
in services/knowledge_intel/states.py and every move is a KnowledgeUpdateEvent. Approved content becomes an ordinary
Document ingested by the existing queue, kept out of retrieval (documents.kb_state = 'staged') until validation
passes; a KnowledgeVersion records each publication and rollback. Notifications, the email outbox and processed
inbound replies are persisted so restarts never lose or repeat them. Timestamps are naive UTC.
"""

import uuid

from sqlalchemy import (Boolean, Column, DateTime, Float, ForeignKey, Integer, JSON, String, Text, UniqueConstraint,
                        text)

from backend.app.database import Base
from backend.app.models.ingestion import utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class KnowledgeSource(Base):
    __tablename__ = "knowledge_sources"

    id = Column(String(36), primary_key=True, default=_uuid)
    key = Column(String(64), unique=True, nullable=False)
    name = Column(String(200), nullable=False)
    product_category = Column(String(64), nullable=False)
    official_location = Column(String(1000), nullable=True)
    # admin_upload | http_document | auto_discovery | email_subscription | official_api | licensed_feed | not_configured
    access_mechanism = Column(String(32), nullable=False, default="not_configured")
    # unauthorized | authorized | revoked. Only "authorized" lets the permissions below take effect.
    authorization_status = Column(String(16), nullable=False, default="unauthorized")
    may_discover = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    may_collect = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    may_store = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    may_embed = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    may_redistribute = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    # Recorded for completeness; RevClyra never trains or fine-tunes models on any source.
    may_train = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    usage_notes = Column(Text, nullable=True)
    authorized_by = Column(String(36), nullable=True)
    authorized_at = Column(DateTime, nullable=True)
    # Access groups given to documents from this source (document-level access control).
    allowed_groups = Column(JSON, nullable=False, default=lambda: ["all"])
    # Mechanism settings without secrets, e.g. {"urls": [...]} or {"keywords": [...]}.
    config = Column(JSON, nullable=False, default=dict)
    enabled = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    sync_interval_hours = Column(Integer, nullable=False, default=24)
    # idle | ok | changed | unavailable | not_authorized | error
    status = Column(String(24), nullable=False, default="idle")
    last_checked_at = Column(DateTime, nullable=True)
    last_success_at = Column(DateTime, nullable=True)
    last_change_at = Column(DateTime, nullable=True)
    next_check_at = Column(DateTime, nullable=True)
    consecutive_failures = Column(Integer, nullable=False, default=0)
    last_error_code = Column(String(64), nullable=True)
    # Per-item conditional-request state ({url: {"etag": ..., "last_modified": ..., "fingerprint": ...}}).
    fetch_state = Column(JSON, nullable=False, default=dict)
    # Report of the last automatic discovery scan (auto_discovery sources only).
    last_scan = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class KnowledgeUpdate(Base):
    __tablename__ = "knowledge_updates"
    __table_args__ = (
        # Rediscovering an unchanged revision of the same item never creates a second update.
        UniqueConstraint("source_id", "item_key", "fingerprint", name="uq_knowledge_update_revision"),
    )

    id = Column(String(36), primary_key=True, default=_uuid)
    ref = Column(String(32), unique=True, nullable=False)  # BRIM-UPD-0001
    source_id = Column(String(36), ForeignKey("knowledge_sources.id", ondelete="RESTRICT"), nullable=False, index=True)
    item_key = Column(String(1000), nullable=False)  # stable identity of the item inside its source
    fingerprint = Column(String(64), nullable=False)  # sha256 of the normalised content (the revision)
    content_sha256 = Column(String(64), nullable=False)  # sha256 of the stored bytes (integrity)
    content_path = Column(String(1024), nullable=True)  # private staging copy (never served)
    filename = Column(String(255), nullable=False)
    title = Column(String(500), nullable=False)
    canonical_url = Column(String(1000), nullable=True)
    published_at = Column(DateTime, nullable=True)  # only when the source states it
    detected_at = Column(DateTime, nullable=False, default=utcnow)
    sap_product = Column(String(100), nullable=True)
    sap_modules = Column(JSON, nullable=False, default=list)
    sap_release = Column(String(100), nullable=True)
    edition = Column(String(100), nullable=True)
    effective_at = Column(DateTime, nullable=True)
    # NEW | UPDATED | CORRECTION | DEPRECATION | SUPERSEDED | CONFLICTING | DUPLICATE | IRRELEVANT
    classification = Column(String(16), nullable=False)
    relevance = Column(Float, nullable=False, default=0.0)
    analysis = Column(JSON, nullable=False, default=dict)  # deterministic findings (identifiers, conflicts, ...)
    summary = Column(Text, nullable=False, default="")
    requires_expert = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    state = Column(String(20), nullable=False, index=True)
    state_changed_at = Column(DateTime, nullable=False, default=utcnow)
    expires_at = Column(DateTime, nullable=True)
    last_reminded_at = Column(DateTime, nullable=True)
    approved_by = Column(String(36), nullable=True)
    approved_via = Column(String(16), nullable=True)  # dashboard | email
    approved_at = Column(DateTime, nullable=True)
    approved_fingerprint = Column(String(64), nullable=True)
    previous_update_id = Column(String(36), ForeignKey("knowledge_updates.id", ondelete="SET NULL"), nullable=True)
    superseded_by_id = Column(String(36), ForeignKey("knowledge_updates.id", ondelete="SET NULL"), nullable=True)
    document_id = Column(String(36), ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True)
    progress = Column(Integer, nullable=False, default=0)
    evaluation = Column(JSON, nullable=False, default=dict)
    version_id = Column(String(36), nullable=True)
    error_code = Column(String(64), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class KnowledgeDiscoveredDocument(Base):
    """Discovery history: one document found by an auto_discovery source, and what became of it."""
    __tablename__ = "knowledge_discovered_documents"
    __table_args__ = (UniqueConstraint("source_id", "doc_key", name="uq_knowledge_discovered_document"),)

    id = Column(String(36), primary_key=True, default=_uuid)
    source_id = Column(String(36), ForeignKey("knowledge_sources.id", ondelete="CASCADE"), nullable=False)
    doc_key = Column(String(64), nullable=False)  # sha256 of the SAP document id, or of the canonical URL
    url = Column(String(1000), nullable=False)
    title = Column(String(500), nullable=False)
    sap_document_id = Column(String(255), nullable=True)
    version = Column(String(64), nullable=True)  # as stated by the source
    source_updated = Column(String(64), nullable=True)  # as stated by the source
    found_by = Column(JSON, nullable=False, default=list)  # provider names
    status = Column(String(16), nullable=False)  # pending | checked | no_access | failed
    last_outcome = Column(String(64), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    update_id = Column(String(36), ForeignKey("knowledge_updates.id", ondelete="SET NULL"), nullable=True)
    first_seen_at = Column(DateTime, nullable=False, default=utcnow)
    last_seen_at = Column(DateTime, nullable=False, default=utcnow)
    last_checked_at = Column(DateTime, nullable=True)


class KnowledgeUpdateEvent(Base):
    __tablename__ = "knowledge_update_events"

    id = Column(String(36), primary_key=True, default=_uuid)
    update_id = Column(String(36), ForeignKey("knowledge_updates.id", ondelete="CASCADE"), nullable=False, index=True)
    from_state = Column(String(20), nullable=True)
    to_state = Column(String(20), nullable=False)
    actor_type = Column(String(16), nullable=False)  # user | email | system
    actor_id = Column(String(64), nullable=True)
    channel = Column(String(16), nullable=False)  # dashboard | email | system
    detail = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, nullable=False, default=utcnow, index=True)


class KnowledgeApprovalToken(Base):
    """The secret behind one approval email: its Message-ID. A reply must reference it (In-Reply-To/References)."""
    __tablename__ = "knowledge_approval_tokens"

    id = Column(String(36), primary_key=True, default=_uuid)
    update_id = Column(String(36), ForeignKey("knowledge_updates.id", ondelete="CASCADE"), nullable=False, index=True)
    message_id_hash = Column(String(64), unique=True, nullable=False)
    recipient = Column(String(320), nullable=False)
    fingerprint = Column(String(64), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class KnowledgeVersion(Base):
    __tablename__ = "knowledge_versions"

    id = Column(String(36), primary_key=True, default=_uuid)
    number = Column(Integer, unique=True, nullable=False)  # monotonic; retrieval caches key on the newest
    kind = Column(String(16), nullable=False)  # publish | rollback
    update_id = Column(String(36), ForeignKey("knowledge_updates.id", ondelete="SET NULL"), nullable=True)
    document_id = Column(String(36), nullable=True)
    retired_document_id = Column(String(36), nullable=True)
    source_revision = Column(String(64), nullable=True)
    sap_modules = Column(JSON, nullable=False, default=list)
    approved_by = Column(String(36), nullable=True)
    approved_via = Column(String(16), nullable=True)
    created_by = Column(String(64), nullable=True)
    chunks_added = Column(Integer, nullable=False, default=0)
    chunks_retired = Column(Integer, nullable=False, default=0)
    evaluation = Column(JSON, nullable=False, default=dict)
    rolled_back_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class KnowledgeMonitorState(Base):
    """Single row (id 1): pause flag, the scheduler lease that keeps one process doing the work, last tick."""
    __tablename__ = "knowledge_monitor_state"

    id = Column(Integer, primary_key=True)
    paused = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    lease_owner = Column(String(128), nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
    last_tick_at = Column(DateTime, nullable=True)
    last_tick_error = Column(String(64), nullable=True)
    last_email_poll_at = Column(DateTime, nullable=True)
    email_status = Column(String(32), nullable=True)  # ok | error code of the last provider call
    email_checked_at = Column(DateTime, nullable=True)


class Notification(Base):
    __tablename__ = "notifications"

    id = Column(String(36), primary_key=True, default=_uuid)
    dedupe_key = Column(String(200), unique=True, nullable=False)
    audience = Column(String(16), nullable=False, index=True)  # admins | all
    kind = Column(String(32), nullable=False)
    update_id = Column(String(36), ForeignKey("knowledge_updates.id", ondelete="CASCADE"), nullable=True, index=True)
    title = Column(String(200), nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow, index=True)


class NotificationReceipt(Base):
    __tablename__ = "notification_receipts"

    notification_id = Column(String(36), ForeignKey("notifications.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    read_at = Column(DateTime, nullable=True)
    dismissed_at = Column(DateTime, nullable=True)
    snoozed_until = Column(DateTime, nullable=True)


class EmailOutbox(Base):
    __tablename__ = "email_outbox"

    id = Column(String(36), primary_key=True, default=_uuid)
    dedupe_key = Column(String(200), unique=True, nullable=False)
    kind = Column(String(32), nullable=False)
    update_id = Column(String(36), ForeignKey("knowledge_updates.id", ondelete="SET NULL"), nullable=True, index=True)
    recipient = Column(String(320), nullable=False)
    subject = Column(String(300), nullable=False)
    body = Column(Text, nullable=False)
    message_id = Column(String(255), nullable=False)
    in_reply_to = Column(String(255), nullable=True)
    status = Column(String(16), nullable=False, default="queued", index=True)  # queued | sent | dead
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime, nullable=True)
    last_error_code = Column(String(64), nullable=True)
    sent_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class EmailInbound(Base):
    """One processed inbound message (its Message-ID makes reprocessing impossible). The body is never stored."""
    __tablename__ = "email_inbound"

    id = Column(String(36), primary_key=True, default=_uuid)
    message_id_hash = Column(String(64), unique=True, nullable=False)
    sender = Column(String(320), nullable=True)
    update_id = Column(String(36), ForeignKey("knowledge_updates.id", ondelete="SET NULL"), nullable=True, index=True)
    command = Column(String(16), nullable=True)
    outcome = Column(String(16), nullable=False)  # applied | answered | rejected | ignored
    reason = Column(String(64), nullable=True)
    received_at = Column(DateTime, nullable=False, default=utcnow, index=True)
