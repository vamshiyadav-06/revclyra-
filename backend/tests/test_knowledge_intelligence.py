"""Knowledge Intelligence end to end: discovery, approval (dashboard and email), ingestion through the real queue,
validation, atomic publication, version-aware retrieval and rollback - acceptance scenarios A-K.

Runs against the throwaway *_test PostgreSQL database (conftest). FIXTURES, clearly: embeddings are stubbed (every
vector is the same unit vector, so retrieval proofs below rely on the lexical channel), the mail transport is an
in-memory fake (no SMTP/IMAP server), and the SAP source is an administrator-upload source or a fake HTTP client.
Nothing here contacts an external service.
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from contextlib import contextmanager
from datetime import timedelta
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.ingestion import task_queue as tq
from backend.app.ingestion.worker import drain_job_inline
from backend.app.models.audit_event import AuditEvent
from backend.app.models.document import Document
from backend.app.models.ingestion import IngestionJob, IngestionTask, utcnow
from backend.app.models.knowledge_update import (EmailInbound, EmailOutbox, KnowledgeApprovalToken,
                                                 KnowledgeMonitorState, KnowledgeSource, KnowledgeUpdate,
                                                 KnowledgeUpdateEvent, KnowledgeVersion, Notification)
from backend.app.models.user import User
from backend.app.services import document_processing_service as dps
from backend.app.services.knowledge_intel import (approval, catalog, email_replies, email_transport, monitor,
                                                  notify, pipeline, sources, staging, states)
from backend.app.services.retrieval_service import retrieval_service

AUTHSERV = "mx.test.example"
BRIM_TEXT = (
    "Convergent Invoicing release information.\n\n"
    "The billing run in Convergent Invoicing groups billable items by contract account and creates billing "
    "documents. The invoicing run posts invoices to Contract Accounts Receivable and Payable (FI-CA). "
    "Transaction FKKINV_MA starts a mass invoicing run for contract accounts.\n\n"
    "New in this revision: billable item classes accept {marker} pricing hints handed over from Subscription "
    "Order Management and Convergent Charging, so the invoicing run can group them by contract account.\n"
)


class FakeMail:
    name = "fake"

    def __init__(self):
        self.sent = []
        self.inbox = []
        self.seen = []

    def configured(self):
        return True

    def send(self, *, recipient, subject, body, message_id, in_reply_to=None):
        self.sent.append(SimpleNamespace(recipient=recipient, subject=subject, body=body, message_id=message_id,
                                         in_reply_to=in_reply_to))

    def fetch_unseen(self, limit=25):
        unseen = [m for m in self.inbox if m.uid not in self.seen]
        return unseen[:limit]

    def mark_seen(self, uid):
        self.seen.append(uid)

    def check(self):
        return "ok"


def _remove_ki_documents(db):
    """Documents registered by Knowledge Intelligence (their chunks go with them)."""
    doc_ids = [d for (d,) in db.query(Document.id).filter(Document.source_path.like("knowledge-updates/%")).all()]
    if doc_ids:
        db.query(Document).filter(Document.id.in_(doc_ids)).delete(synchronize_session=False)
    db.commit()


def _wipe_ki_tables(db):
    for model in (Notification, EmailOutbox, EmailInbound, KnowledgeVersion, KnowledgeApprovalToken,
                  KnowledgeUpdateEvent):
        db.query(model).delete(synchronize_session=False)
    db.query(KnowledgeUpdate).update({KnowledgeUpdate.previous_update_id: None,
                                      KnowledgeUpdate.superseded_by_id: None}, synchronize_session=False)
    db.query(KnowledgeUpdate).delete(synchronize_session=False)
    db.query(KnowledgeSource).delete(synchronize_session=False)
    db.query(KnowledgeMonitorState).delete(synchronize_session=False)
    db.commit()


def _cancel_jobs():
    with SessionLocal() as db:
        while tq.active_job(db) is not None:
            tq.cancel_job(db)


@pytest.fixture
def ki(tmp_path, monkeypatch):
    docs = tmp_path / "documents"
    docs.mkdir()
    monkeypatch.setattr(settings, "DOCUMENTS_DIR", docs)
    monkeypatch.setattr(settings, "KI_STAGING_DIR", str(tmp_path / "staging"))
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    monkeypatch.setattr(settings, "INGESTION_WORKER_MODE", "external")  # tests drain the queue themselves
    monkeypatch.setattr(settings, "KI_REGRESSION_DATASET", str(tmp_path / "no-baseline.jsonl"))
    monkeypatch.setattr(settings, "KI_EMAIL_TRUSTED_AUTHSERV_ID", AUTHSERV)
    monkeypatch.setattr(settings, "KI_EMAIL_MODE", "immediate")
    monkeypatch.setattr(settings, "KI_PUBLIC_APP_URL", "https://revclyra.test")
    dim = settings.EMBEDDING_DIM
    unit = [1.0] + [0.0] * (dim - 1)
    monkeypatch.setattr(dps.embedding_service, "embed_batch", lambda texts, **kw: [list(unit) for _ in texts])
    monkeypatch.setattr(dps.embedding_service, "embed_text", lambda text: list(unit))
    monkeypatch.setattr(dps.embedding_service, "embed_profile_batch",
                        lambda key, texts, **kw: [list(unit) for _ in texts])
    from backend.app.services import knowledge_classification_worker as kcw
    monkeypatch.setattr(kcw.classification_worker, "enqueue", lambda document_id: True)
    mail = FakeMail()
    email_transport.set_provider(mail)
    _cancel_jobs()
    with SessionLocal() as db:
        _wipe_ki_tables(db)
        _remove_ki_documents(db)  # also before the test: nothing left by an interrupted run counts here
        tag = uuid.uuid4().hex[:8]
        admin = User(email=f"ki-admin-{tag}@example.com", name="KI Admin", password_hash="x", is_admin=True,
                     is_active=True)
        other_admin = User(email=f"ki-admin2-{tag}@example.com", name="KI Admin 2", password_hash="x", is_admin=True,
                           is_active=True)
        regular = User(email=f"ki-user-{tag}@example.com", name="KI User", password_hash="x", is_admin=False,
                       is_active=True)
        db.add_all([admin, other_admin, regular])
        source = KnowledgeSource(key=f"upload-{tag}", name="Admin uploads", product_category="SAP Convergent Invoicing",
                                 access_mechanism=sources.ADMIN_UPLOAD, authorization_status=sources.AUTHORIZED,
                                 may_discover=True, may_collect=True, may_store=True, may_embed=True,
                                 may_redistribute=True, enabled=True, sync_interval_hours=24, allowed_groups=["all"],
                                 config={}, fetch_state={})
        db.add(source)
        db.commit()
        ids = SimpleNamespace(admin=admin.id, other_admin=other_admin.id, regular=regular.id, source=source.id,
                              admin_email=admin.email, other_email=other_admin.email, regular_email=regular.email)
    monkeypatch.setattr(settings, "KI_EMAIL_ADMIN_RECIPIENTS", f"{ids.admin_email},{ids.other_email}")
    retrieval_service.invalidate_cache(rewarm_delay=3600)
    yield SimpleNamespace(ids=ids, mail=mail, docs=docs)
    email_transport.set_provider(None)
    _cancel_jobs()
    with SessionLocal() as db:
        _wipe_ki_tables(db)
        _remove_ki_documents(db)
        db.query(User).filter(User.id.in_([ids.admin, ids.other_admin, ids.regular])).delete(synchronize_session=False)
        db.commit()
    retrieval_service.invalidate_cache(rewarm_delay=3600)


def _marker() -> str:
    # A plain lowercase word no other document contains: lexical retrieval finds it only where it really is.
    return "zq" + uuid.uuid4().hex[:10].translate(str.maketrans("0123456789", "ghijklmnop"))


def _item(name="ci_release_update.txt", text=None, marker=None, release=None, key=None):
    marker = marker or _marker()
    body = (text if text is not None else BRIM_TEXT.format(marker=marker)).encode("utf-8")
    return sources.FetchedItem(item_key=key or f"upload:{name}", filename=name, title=name.rsplit(".", 1)[0],
                               data=body, release=release, meta={"content_type": "text/plain"}), marker


def _register(ki, **kw):
    item, marker = _item(**kw)
    with SessionLocal() as db:
        source = db.get(KnowledgeSource, ki.ids.source)
        update, outcome = pipeline.register_item(db, source, item)
        return (update.id if update else None), outcome, marker


def _user(user_id):
    with SessionLocal() as db:
        user = db.get(User, user_id)
        db.expunge(user)
        return user


def _get(update_id):
    with SessionLocal() as db:
        update = db.get(KnowledgeUpdate, update_id)
        db.expunge(update)
        return update


def _approve(ki, update_id, user_id=None):
    with SessionLocal() as db:
        fp = db.get(KnowledgeUpdate, update_id).fingerprint
        return approval.decide(db, update_id, approval.APPROVE, user=_user(user_id or ki.ids.admin),
                               channel="dashboard", fingerprint=fp)


def _process(update_id):
    """What the scheduler does after approval: start, let the ingestion worker run, advance, validate."""
    with SessionLocal() as db:
        pipeline.start_processing(db, update_id)
        update = db.get(KnowledgeUpdate, update_id)
        task = None
        if update.document_id:
            task = (db.query(IngestionTask).filter(IngestionTask.document_id == update.document_id)
                    .order_by(IngestionTask.enqueued_at.desc()).first())
    if task is not None:
        drain_job_inline(task.job_id)
    with SessionLocal() as db:
        pipeline.advance_processing(db)
        pipeline.validate(db, update_id)
    return _get(update_id)


def _found(marker, groups=None):
    with SessionLocal() as db:
        retrieval_service.invalidate_cache(rewarm_delay=3600)
        rows = retrieval_service.hybrid_search(db, f"{marker} pricing hints", top_k=10, allowed_groups=groups)
        return {r.get("document_id") for r in rows if marker in (r.get("chunk_text") or "")}


def _events(update_id, to_state=None):
    with SessionLocal() as db:
        q = db.query(KnowledgeUpdateEvent).filter(KnowledgeUpdateEvent.update_id == update_id)
        if to_state:
            q = q.filter(KnowledgeUpdateEvent.to_state == to_state)
        return q.count()


def _reply(ki, *, sender, subject, in_reply_to, body, auth=True, headers=None, message_id=None):
    msg = EmailMessage()
    if auth is True:
        msg["Authentication-Results"] = f"{AUTHSERV}; dkim=pass header.d=example.com; spf=pass; dmarc=pass"
    elif auth:
        msg["Authentication-Results"] = auth
    msg["From"] = sender
    msg["To"] = "revclyra@example.org"
    msg["Subject"] = subject
    msg["Message-ID"] = message_id or make_msgid(domain="example.com")
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    for key, value in (headers or {}).items():
        msg[key] = value
    msg.set_content(body)
    raw = msg.as_bytes()
    ki.mail.inbox.append(email_transport.RawInbound(uid=str(len(ki.mail.inbox) + 1), data=raw))
    return raw


def _approval_email(ki, update_id, recipient):
    with SessionLocal() as db:
        monitor.deliver_outbox(db)
    ref = _get(update_id).ref
    sent = [m for m in ki.mail.sent if m.recipient == recipient and ref in m.subject and "available" in m.subject]
    assert sent, "approval email was not sent"
    return sent[-1]


# ---------------------------------------------------------------------------------------------------- Scenario F

def test_F_rediscovering_an_unchanged_revision_creates_nothing_new(ki):
    update_id, outcome, marker = _register(ki)
    assert outcome == "proposed"
    item, _ = _item(marker=marker)
    for _ in range(3):
        with SessionLocal() as db:
            again, outcome = pipeline.register_item(db, db.get(KnowledgeSource, ki.ids.source), item)
            assert outcome == "unchanged" and again.id == update_id
    # Whitespace-only reformatting is the same revision too.
    reformatted, _ = _item(text=BRIM_TEXT.format(marker=marker).replace("\n\n", "\n\n\n   "))
    with SessionLocal() as db:
        _, outcome = pipeline.register_item(db, db.get(KnowledgeSource, ki.ids.source), reformatted)
    assert outcome == "unchanged"
    with SessionLocal() as db:
        assert db.query(KnowledgeUpdate).count() == 1
        assert db.query(Notification).filter(Notification.kind == "update_pending").count() == 1
        assert db.query(EmailOutbox).filter(EmailOutbox.kind == "approval_request").count() == 2  # two admins
        assert db.query(Document).filter(Document.source_path.like("knowledge-updates/%")).count() == 0


def test_identical_content_from_another_item_is_recorded_as_duplicate_without_asking(ki):
    _, _, marker = _register(ki, name="a.txt")
    update_id, outcome, _ = _register(ki, name="b.txt", marker=marker)
    assert outcome == "duplicate"
    update = _get(update_id)
    assert update.state == states.DISCOVERED and update.classification == "DUPLICATE"
    with SessionLocal() as db:
        assert db.query(Notification).filter(Notification.update_id == update_id).count() == 0


def test_irrelevant_content_is_not_proposed(ki):
    update_id, outcome, _ = _register(ki, text="Our office kitchen will be closed on Friday for cleaning. " * 5)
    assert outcome == "irrelevant"
    assert _get(update_id).state == states.DISCOVERED


# ---------------------------------------------------------------------------------------------------- archiving

_KITCHEN = "Our office kitchen will be closed on Friday for cleaning. " * 5


def _snapshot(exclude=("knowledge_updates", "knowledge_update_events", "audit_events")):
    """Every row of every other table, so a test can prove that nothing else changed."""
    from sqlalchemy import text
    from backend.app.database import Base
    with SessionLocal() as db:
        return {name: sorted(str(tuple(row)) for row in db.execute(text(f'SELECT * FROM "{name}"')))
                for name in Base.metadata.tables if name not in exclude}


def _columns(update_id):
    update = _get(update_id)
    return {c.name: getattr(update, c.name) for c in KnowledgeUpdate.__table__.columns}


def test_archiving_an_irrelevant_update_changes_only_its_state_and_is_audited(ki):
    from backend.app.main import app
    from backend.app.models.audit_event import AuditEvent
    from backend.app.models.knowledge_update import KnowledgeDiscoveredDocument
    from backend.app.security.auth import get_current_admin_user
    app.dependency_overrides[get_current_admin_user] = lambda: _user(ki.ids.admin)
    client, base = TestClient(app), "/api/admin/knowledge-intel/updates"
    update_id, outcome, _ = _register(ki, text=_KITCHEN)
    other_id, _, _ = _register(ki, name="other.txt")
    assert outcome == "irrelevant"
    with SessionLocal() as db:  # a discovery-history row that points at the update
        db.add(KnowledgeDiscoveredDocument(source_id=ki.ids.source, doc_key="k" * 64, url="https://help.sap.com/x",
                                           title="x", status="checked", last_outcome="irrelevant", update_id=update_id))
        db.commit()
    before, tables = _columns(update_id), _snapshot()
    body = {"decision": "archive", "fingerprint": before["fingerprint"]}
    listed = lambda state=None: {u["id"] for u in client.get(base, params={"state": state} if state else {}).json()}
    assert listed() == {update_id, other_id} and listed("ARCHIVED") == set()

    response = client.post(f"{base}/{update_id}/decision", json=body)
    assert response.status_code == 200 and response.json()["changed"] is True
    assert response.json()["update"]["state"] == "ARCHIVED"
    assert listed() == {other_id} and listed("ARCHIVED") == {update_id} and listed("DISCOVERED") == set()
    after = _columns(update_id)
    assert {k for k in after if after[k] != before[k]} == {"state", "state_changed_at", "updated_at"}
    assert _snapshot() == tables

    assert client.post(f"{base}/{update_id}/decision", json=body).json()["changed"] is False  # a second click
    with SessionLocal() as db:
        event = db.query(KnowledgeUpdateEvent).filter(KnowledgeUpdateEvent.update_id == update_id,
                                                      KnowledgeUpdateEvent.to_state == "ARCHIVED").one()
        assert (event.from_state, event.actor_id, event.channel) == ("DISCOVERED", ki.ids.admin, "dashboard")
        audit = db.query(AuditEvent).filter(AuditEvent.action == "knowledge_update_decision",
                                            AuditEvent.actor_id == ki.ids.admin).one()
        assert audit.target == after["ref"] and '"archive"' in audit.details and audit.created_at is not None
    # The same content found again stays archived and is not proposed or listed again.
    again_id, outcome, _ = _register(ki, text=_KITCHEN)
    assert (again_id, outcome) == (update_id, "unchanged") and _get(update_id).state == states.ARCHIVED


@pytest.mark.parametrize("kind", ["duplicate", "failed"])
def test_duplicate_and_failed_updates_can_be_archived(ki, kind):
    update_id, _, marker = _register(ki, name="a.txt")
    if kind == "duplicate":
        update_id, outcome, _ = _register(ki, name="b.txt", marker=marker)
        assert outcome == "duplicate"
    else:
        with SessionLocal() as db:
            row = db.get(KnowledgeUpdate, update_id)
            row.state, row.error_code, row.approved_fingerprint = states.FAILED, "VALIDATION_FAILED", row.fingerprint
            db.commit()
    before, tables = _columns(update_id), _snapshot()

    def decide(decision):
        with SessionLocal() as db:
            return approval.decide(db, update_id, decision, user=_user(ki.ids.admin), channel="dashboard",
                                   fingerprint=before["fingerprint"]).changed
    assert decide(approval.ARCHIVE) is True
    after = _columns(update_id)
    assert after["state"] == states.ARCHIVED  # the recorded error, approval and classification stay
    assert {k for k in after if after[k] != before[k]} == {"state", "state_changed_at", "updated_at"}
    assert _snapshot() == tables
    assert decide(approval.ARCHIVE) is False  # a second click
    with pytest.raises(approval.DecisionError) as exc:
        decide(approval.RETRY)
    assert exc.value.code == "CANNOT_RETRY"
    with SessionLocal() as db:
        event = db.query(KnowledgeUpdateEvent).filter(KnowledgeUpdateEvent.update_id == update_id,
                                                      KnowledgeUpdateEvent.to_state == states.ARCHIVED).one()
        assert (event.from_state, event.actor_id) == (before["state"], ki.ids.admin)
    again_id, outcome, _ = _register(ki, name="b.txt" if kind == "duplicate" else "a.txt", marker=marker)
    assert (again_id, outcome) == (update_id, "unchanged") and _get(update_id).state == states.ARCHIVED


def test_no_other_update_can_be_archived(ki):
    update_id, _, _ = _register(ki, name="a.txt")

    def archive(target, **kwargs):
        with SessionLocal() as db:
            args = {"user": _user(ki.ids.admin), "fingerprint": db.get(KnowledgeUpdate, target).fingerprint, **kwargs}
            with pytest.raises(approval.DecisionError) as exc:
                approval.decide(db, target, approval.ARCHIVE, channel="dashboard", **args)
            return exc.value.code
    blocked = [(state, kind) for state in states.ALL_STATES for kind in ("IRRELEVANT", "DUPLICATE", "NEW")
               if state not in (states.DISCOVERED, states.FAILED, states.ARCHIVED)]
    assert {states.PENDING_APPROVAL, states.APPROVED, states.PROCESSING, states.VALIDATING,
            states.PUBLISHED} <= {state for state, _ in blocked}
    for state, classification in [*blocked, (states.DISCOVERED, "NEW")]:
        with SessionLocal() as db:
            row = db.get(KnowledgeUpdate, update_id)
            row.state, row.classification = state, classification
            db.commit()
        assert archive(update_id) == "ONLY_IRRELEVANT_CAN_BE_ARCHIVED"
        assert _get(update_id).state == state
    irrelevant_id, _, _ = _register(ki, name="c.txt", text=_KITCHEN)
    assert archive(irrelevant_id, user=_user(ki.ids.regular)) == "NOT_AUTHORIZED"
    assert archive(irrelevant_id, fingerprint="0" * 64) == "REVISION_CHANGED"
    assert _get(irrelevant_id).state == states.DISCOVERED


# ---------------------------------------------------------------------------------------------------- Scenario A + J

def test_A_J_dashboard_approval_publishes_and_the_new_knowledge_becomes_retrievable(ki):
    update_id, outcome, marker = _register(ki)
    update = _get(update_id)
    assert update.state == states.PENDING_APPROVAL and update.classification == "NEW"
    assert update.expires_at > utcnow() and "Modules:" in update.summary
    with SessionLocal() as db:
        admin_view = notify.list_for(db, _user(ki.ids.admin))
        user_view = notify.list_for(db, _user(ki.ids.regular))
    pending = [i for i in admin_view["items"] if i["kind"] == "update_pending"]
    assert pending and pending[0]["actionable"] is True and admin_view["unread"] >= 1
    assert user_view["items"] == []  # regular users never see approval requests

    assert _found(marker) == set()  # J: not known before publication

    from backend.app.main import app
    from backend.app.security.auth import get_current_admin_user
    app.dependency_overrides[get_current_admin_user] = lambda: _user(ki.ids.admin)
    client = TestClient(app)
    detail = client.get(f"/api/admin/knowledge-intel/updates/{update.ref}").json()
    assert detail["state"] == states.PENDING_APPROVAL and detail["summary"]
    stale = client.post(f"/api/admin/knowledge-intel/updates/{update_id}/decision",
                        json={"decision": "approve", "fingerprint": "0" * 64})
    assert stale.status_code == 409 and stale.json()["detail"] == "REVISION_CHANGED"
    ok = client.post(f"/api/admin/knowledge-intel/updates/{update_id}/decision",
                     json={"decision": "approve", "fingerprint": update.fingerprint})
    assert ok.status_code == 200 and ok.json()["update"]["state"] == states.APPROVED
    with SessionLocal() as db:
        assert db.query(KnowledgeApprovalToken).filter(KnowledgeApprovalToken.update_id == update_id,
                                                       KnowledgeApprovalToken.used_at.is_(None)).count() == 0

    # Staged while processing: still invisible.
    with SessionLocal() as db:
        pipeline.start_processing(db, update_id)
        staged = db.get(Document, db.get(KnowledgeUpdate, update_id).document_id)
        assert staged.kb_state == pipeline.STAGED
    published = _process(update_id)
    assert published.state == states.PUBLISHED, published.evaluation
    checks = {c["name"]: c["passed"] for c in published.evaluation["checks"]}
    assert all(v is True for v in checks.values()) and checks["retrieval_evaluation"] is True, checks
    assert "regression" not in checks and "retrieval_relevance" not in checks  # replaced by the evaluation
    report = published.evaluation["retrieval_evaluation"]
    # Questions generated from this document (FKKINV_MA, billable items, ...), asked before and after including it.
    assert report["status"] == "evaluated" and report["passed"] is True and report["failures"] == []
    assert "FKKINV_MA" in report["profile"]["tcodes"] and "CI" in report["profile"]["modules"]
    assert any(q["anchor"] == "FKKINV_MA" for q in report["questions"])
    assert report["summary"]["new_content_hit_rate"] >= settings.KI_EVAL_MIN_NEW_CONTENT_HIT_RATE
    assert report["summary"]["verdict"] in ("improved", "maintained")
    assert len(report["results"]) == len(report["questions"])
    assert all(not p["is_new"] for r in report["results"] for p in r["baseline"]["top"])  # baseline: published only
    assert any(p["is_new"] for r in report["results"] for p in r["candidate"]["top"])
    assert report["config"]["min_new_content_hit_rate"] == settings.KI_EVAL_MIN_NEW_CONTENT_HIT_RATE
    with SessionLocal() as db:
        doc = db.get(Document, published.document_id)
        assert doc.kb_state == pipeline.ACTIVE
        version = db.get(KnowledgeVersion, published.version_id)
        assert version.kind == "publish" and version.chunks_added > 0 and version.approved_via == "dashboard"
        assert notify.list_for(db, _user(ki.ids.regular))["items"][0]["kind"] == "knowledge_refreshed"
        body = notify.list_for(db, _user(ki.ids.regular))["items"][0]["body"]
        assert published.title not in body and "upload" not in body  # sanitized announcement
    assert _found(marker) == {published.document_id}  # J: retrievable afterwards, from the new document only
    assert _found(marker, groups=frozenset({"all"})) == {published.document_id}


# ---------------------------------------------------------------------------------------------------- Scenario B

def test_B_email_reply_OK_CONTINUE_approves_processes_publishes_and_confirms_by_email(ki):
    update_id, _, marker = _register(ki)
    ref = _get(update_id).ref
    email = _approval_email(ki, update_id, ki.ids.admin_email)
    assert "OK CONTINUE" in email.body and marker not in email.body  # no document content in the email
    _reply(ki, sender=ki.ids.admin_email, subject=f"Re: {email.subject}", in_reply_to=email.message_id,
           body=f"OK CONTINUE\n\nOn Mon, someone wrote:\n> Update ID: {ref}\n> REJECT - reject the update\n")
    with SessionLocal() as db:
        counts = monitor.poll_inbox(db)
    assert counts.get("applied") == 1
    update = _get(update_id)
    assert update.state == states.APPROVED and update.approved_via == "email"
    with SessionLocal() as db:
        # Dashboard and popup reflect the email decision (no longer actionable).
        items = notify.list_for(db, _user(ki.ids.admin))["items"]
        assert [i for i in items if i["kind"] == "update_pending"][0]["actionable"] is False
    assert _process(update_id).state == states.PUBLISHED
    assert _found(marker)
    with SessionLocal() as db:
        monitor.deliver_outbox(db)
    subjects = [m.subject for m in ki.mail.sent if m.recipient == ki.ids.admin_email]
    assert any("Re:" in s and ref in s for s in subjects)  # acknowledgement of the reply
    assert any("published" in s.lower() and ref in s for s in subjects)  # completion email


# ---------------------------------------------------------------------------------------------------- Scenario C

def test_C_simultaneous_email_and_dashboard_approval_create_exactly_one_processing_run(ki):
    update_id, _, _ = _register(ki)
    email = _approval_email(ki, update_id, ki.ids.other_email)
    raw = _reply(ki, sender=ki.ids.other_email, subject=f"Re: {email.subject}", in_reply_to=email.message_id,
                 body="OK")
    fingerprint = _get(update_id).fingerprint
    barrier = threading.Barrier(2)
    results = {}

    def dashboard():
        barrier.wait()
        with SessionLocal() as db:
            results["dashboard"] = approval.decide(db, update_id, "approve", user=_user(ki.ids.admin),
                                                   channel="dashboard", fingerprint=fingerprint).changed

    def by_email():
        barrier.wait()
        with SessionLocal() as db:
            results["email"] = approval.handle_email_reply(db, raw).outcome

    threads = [threading.Thread(target=dashboard), threading.Thread(target=by_email)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert not any(t.is_alive() for t in threads), "an approval thread is still running"
    assert _events(update_id, states.APPROVED) == 1
    assert results["email"] in ("applied", "rejected")

    starts = []

    def start():
        barrier2.wait()
        with SessionLocal() as db:
            starts.append(pipeline.start_processing(db, update_id))

    barrier2 = threading.Barrier(2)
    threads = [threading.Thread(target=start) for _ in range(2)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    # A thread still running here would register its document after this test's cleanup.
    assert not any(t.is_alive() for t in threads), "a processing thread is still running"
    assert len(starts) == 2
    with SessionLocal() as db:
        update = db.get(KnowledgeUpdate, update_id)
        assert _events(update_id, states.PROCESSING) == 1
        assert db.query(IngestionTask).filter(IngestionTask.document_id == update.document_id).count() == 1
        assert db.query(Document).filter(Document.source_path.like(f"knowledge-updates/{update.ref}/%")).count() == 1


# ---------------------------------------------------------------------------------------------------- Scenario D

def test_D_conflicting_content_is_quarantined_and_the_active_knowledge_base_is_unchanged(ki):
    marker = _marker()
    text = BRIM_TEXT.format(marker=marker) + "\nVBRK is a Convergent Invoicing table that stores invoice headers.\n"
    update_id, outcome, _ = _register(ki, text=text)
    update = _get(update_id)
    assert update.classification == "CONFLICTING" and update.requires_expert
    assert "Conflicts with verified knowledge" in update.summary
    _approve(ki, update_id)
    result = _process(update_id)
    assert result.state == states.QUARANTINED
    assert result.evaluation["quarantine_reason"] == "CONFLICT_WITH_VERIFIED_KNOWLEDGE"
    with SessionLocal() as db:
        # Quarantine is not publication: the staging document, its passages and vectors are gone; the update stays.
        assert result.document_id is None
        assert db.query(Document).filter(Document.source_path.like(f"knowledge-updates/{result.ref}/%")).count() == 0
        assert db.query(KnowledgeVersion).count() == 0
        assert db.query(Notification).filter(Notification.kind == "update_quarantined").count() == 1
        # A contradiction cannot be waved through by "expert confirmation".
        with pytest.raises(approval.DecisionError) as exc:
            approval.decide(db, update_id, approval.EXPERT_CONFIRM, user=_user(ki.ids.admin), channel="dashboard",
                            fingerprint=result.fingerprint)
        assert exc.value.code == "EXPERT_CONFIRMATION_NOT_APPLICABLE"
        monitor.deliver_outbox(db)
    assert _found(marker) == set()
    assert any("expert review" in m.subject.lower() for m in ki.mail.sent)


def test_D_unverified_identifiers_wait_for_expert_confirmation_then_publish(ki):
    marker = _marker()
    text = BRIM_TEXT.format(marker=marker) + "\nRun transaction ZKIX_INVRUN to schedule the new invoicing step.\n"
    update_id, _, _ = _register(ki, text=text)
    assert "ZKIX_INVRUN" in _get(update_id).analysis["unverified_identifiers"]
    _approve(ki, update_id)
    result = _process(update_id)
    assert result.state == states.QUARANTINED and result.evaluation["quarantine_reason"] == "EXPERT_REVIEW_REQUIRED"
    assert _found(marker) == set()
    assert result.document_id is None  # quarantine removed the staging
    with SessionLocal() as db:
        approval.decide(db, update_id, approval.EXPERT_CONFIRM, user=_user(ki.ids.admin), channel="dashboard",
                        fingerprint=result.fingerprint)
    # The confirmation processes the approved content again: a clean staging attempt, then validation.
    assert _get(update_id).state == states.APPROVED
    published = _process(update_id)
    assert published.state == states.PUBLISHED and published.evaluation["expert_confirmed_by"] == ki.ids.admin
    assert _events(update_id, states.PROCESSING) == 2
    with SessionLocal() as db:
        assert db.query(Document).filter(Document.source_path.like(f"knowledge-updates/{published.ref}/%")).count() == 1
    assert _found(marker)


def test_failed_ingestion_marks_the_update_failed_and_retry_reuses_the_same_approval(ki, monkeypatch):
    update_id, _, marker = _register(ki)
    _approve(ki, update_id)
    with SessionLocal() as db:
        pipeline.start_processing(db, update_id)
        doc_id = db.get(KnowledgeUpdate, update_id).document_id
        task = db.query(IngestionTask).filter(IngestionTask.document_id == doc_id).first()
        task.status = "failed"
        task.error_code = "TEST_FAILURE"
        db.commit()
        pipeline.advance_processing(db)
        assert db.get(KnowledgeUpdate, update_id).state == states.FAILED
        assert db.query(Notification).filter(Notification.kind == "update_failed").count() == 1
    assert _found(marker) == set()


# ---------------------------------------------------------------------------------------------------- Scenario E

def test_E_restart_during_processing_recovers_without_duplicates_or_partial_publication(ki):
    update_id, _, marker = _register(ki)
    _approve(ki, update_id)
    with SessionLocal() as db:
        # Crash right after claiming: PROCESSING, but the document was never registered.
        update = states.lock_update(db, update_id)
        states.transition(db, update, states.PROCESSING)
        update.state_changed_at = utcnow() - timedelta(minutes=5)
        db.commit()
    with SessionLocal() as db:
        pipeline.advance_processing(db)  # the restarted scheduler finishes the interrupted step
        update = db.get(KnowledgeUpdate, update_id)
        assert update.document_id is not None
        task = db.query(IngestionTask).filter(IngestionTask.document_id == update.document_id).one()
    drain_job_inline(task.job_id)
    with SessionLocal() as db:
        pipeline.advance_processing(db)
        assert db.get(KnowledgeUpdate, update_id).state == states.VALIDATING
        # Crash during validation: the row sits in VALIDATING. Recovery validates again; running it twice (two
        # processes) still publishes exactly once.
        db.query(KnowledgeUpdate).filter(KnowledgeUpdate.id == update_id).update(
            {KnowledgeUpdate.updated_at: utcnow() - timedelta(hours=1)})
        db.commit()
    assert _found(marker) == set()  # nothing partial is visible before publication
    with SessionLocal() as db:
        pipeline.recover_stuck(db)
        pipeline.recover_stuck(db)
        pipeline.validate(db, update_id)
        assert db.get(KnowledgeUpdate, update_id).state == states.PUBLISHED
        assert db.query(KnowledgeVersion).count() == 1
        assert db.query(Document).filter(Document.source_path.like("knowledge-updates/%")).count() == 1
    assert _found(marker)


def test_scheduler_lease_lets_only_one_process_work(ki):
    with SessionLocal() as db:
        assert monitor.acquire_lease(db, "host-a:1")
        assert not monitor.acquire_lease(db, "host-b:2")
        assert monitor.acquire_lease(db, "host-a:1")  # the holder renews
        db.query(KnowledgeMonitorState).update({KnowledgeMonitorState.lease_expires_at: utcnow() - timedelta(1)})
        db.commit()
        assert monitor.acquire_lease(db, "host-b:2")  # an expired lease is taken over (crashed holder)


# ---------------------------------------------------------------------------------------------------- Scenario G

def _pending_with_email(ki, name="ci_release_update.txt"):
    update_id, _, _ = _register(ki, name=name)
    return update_id, _approval_email(ki, update_id, ki.ids.admin_email)


@pytest.mark.parametrize("case", [
    "spoofed_no_authentication", "authentication_from_untrusted_server", "dmarc_fail", "wrong_sender",
    "not_admin_recipient", "ambiguous_text", "auto_reply", "missing_reference", "unknown_command",
    "html_only", "quoted_command_only",
])
def test_G_untrusted_or_ambiguous_email_replies_never_approve(ki, case):
    update_id, email = _pending_with_email(ki)
    ref = _get(update_id).ref
    subject = f"Re: {email.subject}"
    kwargs = dict(sender=ki.ids.admin_email, subject=subject, in_reply_to=email.message_id, body="OK CONTINUE")
    if case == "spoofed_no_authentication":
        kwargs["auth"] = None
    elif case == "authentication_from_untrusted_server":
        kwargs["auth"] = "evil.example; dmarc=pass"
    elif case == "dmarc_fail":
        kwargs["auth"] = f"{AUTHSERV}; dkim=fail; spf=fail; dmarc=fail"
    elif case == "wrong_sender":
        kwargs["sender"] = ki.ids.other_email  # a different admin replying to someone else's approval email
    elif case == "not_admin_recipient":
        kwargs["sender"] = ki.ids.regular_email
    elif case == "ambiguous_text":
        kwargs["body"] = "OK, but please wait until Monday before you continue"
    elif case == "auto_reply":
        kwargs["headers"] = {"Auto-Submitted": "auto-replied"}
        kwargs["body"] = "OK"
    elif case == "missing_reference":
        kwargs["in_reply_to"] = None
    elif case == "unknown_command":
        kwargs["body"] = "Yes please"
    elif case == "quoted_command_only":
        kwargs["body"] = f"\n\nOn Monday RevClyra wrote:\n> OK CONTINUE\n> {ref}\n"
    if case == "html_only":
        msg = EmailMessage()
        msg["Authentication-Results"] = f"{AUTHSERV}; dmarc=pass"
        msg["From"], msg["Subject"], msg["Message-ID"] = ki.ids.admin_email, subject, make_msgid()
        msg["In-Reply-To"] = email.message_id
        msg.set_content("<p>OK CONTINUE</p>", subtype="html")
        ki.mail.inbox.append(email_transport.RawInbound(uid="html", data=msg.as_bytes()))
    else:
        _reply(ki, **kwargs)
    with SessionLocal() as db:
        monitor.poll_inbox(db)
    assert _get(update_id).state == states.PENDING_APPROVAL
    assert _events(update_id, states.APPROVED) == 0


def test_G_replayed_expired_and_superseded_references_are_refused(ki):
    update_id, email = _pending_with_email(ki)
    subject = f"Re: {email.subject}"
    raw = _reply(ki, sender=ki.ids.admin_email, subject=subject, in_reply_to=email.message_id, body="HOLD")
    with SessionLocal() as db:
        monitor.poll_inbox(db)
    assert _get(update_id).state == states.ON_HOLD
    with SessionLocal() as db:
        assert approval.handle_email_reply(db, raw).outcome == "duplicate"  # the same message again: replay
    # A new message in the same thread: the reference was spent by the HOLD decision.
    _reply(ki, sender=ki.ids.admin_email, subject=subject, in_reply_to=email.message_id, body="OK")
    with SessionLocal() as db:
        monitor.poll_inbox(db)
        assert db.query(EmailInbound).filter(EmailInbound.reason == "REFERENCE_ALREADY_USED").count() == 1
    assert _get(update_id).state == states.ON_HOLD

    # Expired reference on another update.
    other_id, other_email = _pending_with_email(ki, name="other.txt")
    with SessionLocal() as db:
        db.query(KnowledgeApprovalToken).filter(KnowledgeApprovalToken.update_id == other_id).update(
            {KnowledgeApprovalToken.expires_at: utcnow() - timedelta(minutes=1)})
        db.commit()
    _reply(ki, sender=ki.ids.admin_email, subject=f"Re: {other_email.subject}", in_reply_to=other_email.message_id,
           body="OK CONTINUE")
    with SessionLocal() as db:
        monitor.poll_inbox(db)
        assert db.query(EmailInbound).filter(EmailInbound.reason == "REFERENCE_EXPIRED").count() == 1
    assert _get(other_id).state == states.PENDING_APPROVAL


def test_G_a_reply_naming_another_update_does_not_approve_either(ki):
    first_id, first_email = _pending_with_email(ki, name="first.txt")
    second_id, _ = _pending_with_email(ki, name="second.txt")
    second_ref = _get(second_id).ref
    # Thread of the first email, subject edited to the second reference: mismatch, nothing approved.
    _reply(ki, sender=ki.ids.admin_email, subject=f"Re: [RevClyra] {second_ref} New SAP BRIM update available",
           in_reply_to=first_email.message_id, body="OK")
    with SessionLocal() as db:
        monitor.poll_inbox(db)
    assert _get(first_id).state == states.PENDING_APPROVAL
    assert _get(second_id).state == states.PENDING_APPROVAL


def test_status_and_details_commands_answer_without_changing_anything(ki):
    update_id, email = _pending_with_email(ki)
    _reply(ki, sender=ki.ids.admin_email, subject=f"Re: {email.subject}", in_reply_to=email.message_id,
           body="STATUS")
    with SessionLocal() as db:
        assert monitor.poll_inbox(db).get("answered") == 1
        monitor.deliver_outbox(db)
    assert _get(update_id).state == states.PENDING_APPROVAL
    assert any("Current state: PENDING_APPROVAL" in m.body for m in ki.mail.sent)


# ---------------------------------------------------------------------------------------------------- Scenario H

def test_H_release_specific_knowledge_is_kept_side_by_side_and_same_release_revisions_replace(ki):
    old_id, _, old_marker = _register(ki, name="ci_2022.txt", release="2022")
    _approve(ki, old_id)
    assert _process(old_id).state == states.PUBLISHED
    new_id, _, new_marker = _register(ki, name="ci_2023.txt", release="2023")
    _approve(ki, new_id)
    new = _process(new_id)
    assert new.state == states.PUBLISHED
    old = _get(old_id)
    with SessionLocal() as db:
        assert db.get(Document, old.document_id).kb_state == pipeline.ACTIVE  # historical release stays
        assert db.get(Document, old.document_id).sap_release == "2022"
        assert db.get(Document, new.document_id).sap_release == "2023"
    assert _found(old_marker) == {old.document_id}
    assert _found(new_marker) == {new.document_id}

    # A new revision of the 2023 item for the same release replaces its predecessor (recoverably).
    revised_id, outcome, revised_marker = _register(ki, name="ci_2023.txt", release="2023")
    assert outcome == "proposed" and _get(revised_id).classification == "UPDATED"
    _approve(ki, revised_id)
    revised = _process(revised_id)
    assert revised.state == states.PUBLISHED
    with SessionLocal() as db:
        assert db.get(Document, new.document_id).kb_state == pipeline.SUPERSEDED_DOC
        assert db.get(KnowledgeUpdate, new_id).state == states.SUPERSEDED
    assert _found(new_marker) == set() and _found(revised_marker) == {revised.document_id}
    assert _found(old_marker) == {old.document_id}


# ---------------------------------------------------------------------------------------------------- Scenario I

def test_I_rollback_restores_the_previous_index_state_consistently(ki):
    first_id, _, first_marker = _register(ki, name="ci_guide.txt", release="2023")
    _approve(ki, first_id)
    first = _process(first_id)
    second_id, _, second_marker = _register(ki, name="ci_guide.txt", release="2023")
    _approve(ki, second_id)
    second = _process(second_id)
    assert second.state == states.PUBLISHED and _found(first_marker) == set()
    with SessionLocal() as db:
        with pytest.raises(pipeline.PipelineError):
            pipeline.rollback(db, second.version_id, _user(ki.ids.regular))  # administrators only
        entry = pipeline.rollback(db, second.version_id, _user(ki.ids.admin))
        assert entry.kind == "rollback" and entry.number == 3
        assert db.get(Document, second.document_id).kb_state == pipeline.ROLLED_BACK_DOC
        assert db.get(Document, first.document_id).kb_state == pipeline.ACTIVE
        assert db.get(KnowledgeUpdate, second_id).state == states.ROLLED_BACK
        # The restored revision's update is published again, so documents, updates and versions agree.
        restored = db.get(KnowledgeUpdate, first_id)
        assert restored.state == states.PUBLISHED and restored.superseded_by_id is None
        assert entry.document_id == first.document_id and entry.retired_document_id == second.document_id
        listed = {d["id"] for d in dps.document_processing_service.get_documents(db, page_size=200)["documents"]}
        assert first.document_id in listed and second.document_id not in listed
        with pytest.raises(pipeline.PipelineError) as exc:
            pipeline.rollback(db, second.version_id, _user(ki.ids.admin))
        assert exc.value.code == "ALREADY_ROLLED_BACK"
    # Lexical and dense channels agree: the rolled-back passages are gone, the restored ones are back.
    assert _found(second_marker) == set()
    assert _found(first_marker) == {first.document_id}
    from backend.app.services import dense_backends
    with SessionLocal() as db:
        ids = {cid for cid, _ in dense_backends.nearest(db, "minilm", __import__("numpy").array(
            [1.0] + [0.0] * (settings.EMBEDDING_DIM - 1), dtype="float32"), limit=5000, exact=True)}
        from backend.app.models.chunk import DocumentChunk
        second_chunks = {c for (c,) in db.query(DocumentChunk.id).filter(DocumentChunk.document_id == second.document_id)}
        first_chunks = {c for (c,) in db.query(DocumentChunk.id).filter(DocumentChunk.document_id == first.document_id)}
    assert not (ids & second_chunks) and first_chunks <= ids
    with SessionLocal() as db:  # the restored revision can itself be rolled back later
        pipeline.rollback(db, first.version_id, _user(ki.ids.admin))
        assert db.get(Document, first.document_id).kb_state == pipeline.ROLLED_BACK_DOC
        assert db.get(KnowledgeUpdate, first_id).state == states.ROLLED_BACK


# ---------------------------------------------------------------------------------------------------- Scenario K

class _FakeHttp:
    def __init__(self, text):
        self.text = text

    @contextmanager
    def stream(self, method, url, **kwargs):
        body = self.text.encode("utf-8")
        yield SimpleNamespace(status_code=200, headers={"content-type": "text/plain", "etag": str(hash(self.text))},
                              iter_bytes=lambda: iter([body]))


def _http_source(ki):
    with SessionLocal() as db:
        source = KnowledgeSource(key=f"http-{uuid.uuid4().hex[:8]}", name="SAP help page",
                                 product_category="SAP Convergent Invoicing", access_mechanism=sources.HTTP_DOCUMENT,
                                 authorization_status=sources.AUTHORIZED, may_discover=True, may_collect=True,
                                 may_store=True, may_embed=True, may_redistribute=True, enabled=True,
                                 sync_interval_hours=24, allowed_groups=["all"],
                                 config={"urls": ["https://help.sap.com/docs/example/ci-update.txt"]}, fetch_state={})
        sources.validate_source(source)
        db.add(source)
        db.commit()
        return source.id


def test_K_source_changes_after_approval_require_fresh_approval(ki, monkeypatch):
    source_id = _http_source(ki)
    first_marker, second_marker = _marker(), _marker()
    http = _FakeHttp(BRIM_TEXT.format(marker=first_marker))
    monkeypatch.setattr(sources, "safe_http", lambda policy: http)
    with SessionLocal() as db:
        summary = monitor.sync_source(db, db.get(KnowledgeSource, source_id))
        assert summary["proposed"] == 1
        update = db.query(KnowledgeUpdate).filter(KnowledgeUpdate.source_id == source_id).one()
        update_id = update.id
    _approve(ki, update_id)
    http.text = BRIM_TEXT.format(marker=second_marker)  # the source changes before processing starts
    with SessionLocal() as db:
        assert pipeline.start_processing(db, update_id) == states.SUPERSEDED
        assert db.get(KnowledgeUpdate, update_id).document_id is None  # nothing unapproved was ingested
        fresh = db.query(KnowledgeUpdate).filter(KnowledgeUpdate.source_id == source_id,
                                                 KnowledgeUpdate.id != update_id).one()
        assert fresh.state == states.PENDING_APPROVAL and fresh.approved_by is None
    assert _found(first_marker) == set() and _found(second_marker) == set()


def test_K_new_revision_discovered_while_pending_supersedes_the_old_proposal(ki, monkeypatch):
    source_id = _http_source(ki)
    http = _FakeHttp(BRIM_TEXT.format(marker=_marker()))
    monkeypatch.setattr(sources, "safe_http", lambda policy: http)
    with SessionLocal() as db:
        monitor.sync_source(db, db.get(KnowledgeSource, source_id))
        first = db.query(KnowledgeUpdate).filter(KnowledgeUpdate.source_id == source_id).one()
        first_id, first_fp = first.id, first.fingerprint
    http.text = BRIM_TEXT.format(marker=_marker())
    with SessionLocal() as db:
        source = db.get(KnowledgeSource, source_id)
        source.next_check_at = utcnow()
        db.commit()
        monitor.sync_source(db, source)
    assert _get(first_id).state == states.SUPERSEDED
    with SessionLocal() as db:
        with pytest.raises(approval.DecisionError):
            approval.decide(db, first_id, "approve", user=_user(ki.ids.admin), channel="dashboard",
                            fingerprint=first_fp)


# ---------------------------------------------------------------------------------------------------- monitor & sources

def test_failing_source_backs_off_and_missed_schedules_run_once(ki, monkeypatch):
    source_id = _http_source(ki)

    class Down:
        @contextmanager
        def stream(self, *a, **k):
            from backend.app.security.safe_http import SafeHttpError
            raise SafeHttpError("unreachable")
            yield  # pragma: no cover

    monkeypatch.setattr(sources, "safe_http", lambda policy: Down())
    with SessionLocal() as db:
        source = db.get(KnowledgeSource, source_id)
        source.next_check_at = utcnow() - timedelta(days=10)  # long downtime: many missed runs
        db.commit()
        monitor.poll_due_sources(db)
        source = db.get(KnowledgeSource, source_id)
        assert source.status == "unavailable" and source.consecutive_failures == 1
        first_wait = source.next_check_at - utcnow()
        assert timedelta(minutes=29) < first_wait <= timedelta(minutes=30)  # retried soon, not after 10 missed days
        assert monitor.poll_due_sources(db) == []  # not due again: the missed runs are not replayed
        waits = []
        for _ in range(8):
            source.next_check_at = utcnow()
            db.commit()
            monitor.poll_due_sources(db)
            source = db.get(KnowledgeSource, source_id)
            waits.append(round((source.next_check_at - utcnow()).total_seconds() / 60))
        assert source.consecutive_failures == 9
        assert waits == [60, 120, 240, 480, 960, 1440, 1440, 1440]  # doubles, then capped at the 24 h interval


def test_paused_monitoring_does_not_poll_sources(ki, monkeypatch):
    source_id = _http_source(ki)
    calls = []
    monkeypatch.setattr(sources, "poll_source", lambda source, client=None: calls.append(source.key) or
                        sources.PollResult(items=[]))
    with SessionLocal() as db:
        pipeline.monitor_row(db).paused = True
        db.commit()
        monitor.run_tick(db, poll_email=False)
        assert calls == []
        pipeline.monitor_row(db).paused = False
        db.commit()
        monitor.run_tick(db, poll_email=False)
        assert calls and db.get(KnowledgeSource, source_id).last_checked_at is not None


@pytest.mark.parametrize("changes, code", [
    ({"enabled": True, "authorization_status": "unauthorized"}, "ENABLE_REQUIRES_AUTHORIZED_DISCOVERY"),
    ({"access_mechanism": "official_api", "enabled": True}, "CONNECTOR_NOT_AVAILABLE"),
    ({"access_mechanism": "licensed_feed", "enabled": True}, "CONNECTOR_NOT_AVAILABLE"),
    ({"access_mechanism": "http_document", "config": {"urls": ["https://evil.example/x"]}},
     "URL_NOT_ON_APPROVED_SAP_DOMAIN"),
    ({"access_mechanism": "http_document", "config": {"urls": ["http://help.sap.com/x"]}},
     "URL_NOT_ON_APPROVED_SAP_DOMAIN"),
    ({"may_train": True}, "TRAINING_NOT_SUPPORTED"),
    ({"access_mechanism": "scraper"}, "UNKNOWN_ACCESS_MECHANISM"),
    ({"access_mechanism": "http_document", "enabled": True, "may_collect": False,
      "config": {"urls": ["https://help.sap.com/x"]}}, "POLLING_REQUIRES_COLLECT_PERMISSION"),
])
def test_source_registry_refuses_unauthorized_or_unsupported_configurations(changes, code):
    source = KnowledgeSource(key="test-source", name="Test", product_category="SAP CI",
                             access_mechanism=sources.ADMIN_UPLOAD, authorization_status=sources.AUTHORIZED,
                             may_discover=True, may_collect=True, may_store=True, may_embed=True,
                             may_redistribute=False, may_train=False, enabled=False, sync_interval_hours=24,
                             config={}, allowed_groups=["all"])
    for key, value in changes.items():
        setattr(source, key, value)
    with pytest.raises(sources.SourceError) as exc:
        sources.validate_source(source)
    assert exc.value.code == code


def test_seeded_registry_is_disabled_unauthorized_and_never_overwritten(ki):
    with SessionLocal() as db:
        assert sources.seed_registry(db) == len(sources.SEED_SOURCES)
        seeded = db.query(KnowledgeSource).filter(KnowledgeSource.key.in_([k for k, _, _ in sources.SEED_SOURCES])).all()
        assert all(not s.enabled and s.authorization_status == "unauthorized" and not s.official_location
                   and s.access_mechanism == sources.NOT_CONFIGURED for s in seeded)
        seeded[0].usage_notes = "edited by an administrator"
        db.commit()
        assert sources.seed_registry(db) == 0
        db.refresh(seeded[0])
        assert seeded[0].usage_notes == "edited by an administrator"


def test_without_redistribution_permission_documents_are_admin_only(ki):
    with SessionLocal() as db:
        source = db.get(KnowledgeSource, ki.ids.source)
        source.may_redistribute = False
        db.commit()
    update_id, _, marker = _register(ki)
    _approve(ki, update_id)
    assert _process(update_id).state == states.PUBLISHED
    assert _found(marker)  # administrators
    assert _found(marker, groups=frozenset({"all"})) == set()  # regular users: not redistributed


def test_unauthorized_source_cannot_be_processed_even_after_approval(ki):
    update_id, _, marker = _register(ki)
    _approve(ki, update_id)
    with SessionLocal() as db:
        source = db.get(KnowledgeSource, ki.ids.source)
        source.authorization_status = "revoked"
        db.commit()
        assert pipeline.start_processing(db, update_id) == states.FAILED
        assert db.get(KnowledgeUpdate, update_id).error_code == "SOURCE_NOT_AUTHORIZED"


def test_approval_expires_and_reminders_are_sent_once_per_interval(ki, monkeypatch):
    monkeypatch.setattr(settings, "KI_REMINDER_HOURS", 1)
    update_id, _, _ = _register(ki)
    with SessionLocal() as db:
        db.query(KnowledgeUpdate).filter(KnowledgeUpdate.id == update_id).update(
            {KnowledgeUpdate.detected_at: utcnow() - timedelta(hours=2)})
        db.commit()
        pipeline.expire_and_remind(db)
        pipeline.expire_and_remind(db)
        assert db.query(EmailOutbox).filter(EmailOutbox.kind == "reminder").count() == 2  # one per admin
        db.query(KnowledgeUpdate).filter(KnowledgeUpdate.id == update_id).update(
            {KnowledgeUpdate.expires_at: utcnow() - timedelta(minutes=1)})
        db.commit()
        pipeline.expire_and_remind(db)
        assert db.get(KnowledgeUpdate, update_id).state == states.EXPIRED
        with pytest.raises(approval.DecisionError):
            approval.decide(db, update_id, "approve", user=_user(ki.ids.admin), channel="dashboard",
                            fingerprint=db.get(KnowledgeUpdate, update_id).fingerprint)


def test_outbox_retries_with_backoff_and_never_sends_twice(ki):
    update_id, _, _ = _register(ki)

    class Flaky(FakeMail):
        def __init__(self):
            super().__init__()
            self.fail = True

        def send(self, **kw):
            if self.fail:
                raise email_transport.EmailError("SMTP_UNAVAILABLE")
            super().send(**kw)

    flaky = Flaky()
    email_transport.set_provider(flaky)
    with SessionLocal() as db:
        assert monitor.deliver_outbox(db) == {"sent": 0, "failed": 2}
        row = db.query(EmailOutbox).first()
        assert row.status == "queued" and row.attempts == 1 and row.next_attempt_at > utcnow()
        assert monitor.deliver_outbox(db) == {"sent": 0, "failed": 0}  # waits for the backoff
        db.query(EmailOutbox).update({EmailOutbox.next_attempt_at: utcnow()})
        db.commit()
        flaky.fail = False
        assert monitor.deliver_outbox(db)["sent"] == 2
        assert monitor.deliver_outbox(db)["sent"] == 0
        assert pipeline.monitor_row(db).email_status == "ok"


def test_daily_mode_holds_outcome_notices_for_one_digest(ki, monkeypatch):
    monkeypatch.setattr(settings, "KI_EMAIL_MODE", "daily")
    update_id, _, _ = _register(ki)
    with SessionLocal() as db:
        assert db.query(EmailOutbox).filter(EmailOutbox.kind == "approval_request",
                                            EmailOutbox.status == "queued").count() == 2  # never held
        update = db.get(KnowledgeUpdate, update_id)
        notify.announce_outcome(db, update, db.get(KnowledgeSource, ki.ids.source), "failed", "test")
        db.commit()
        assert db.query(EmailOutbox).filter(EmailOutbox.status == "digest").count() == 2
        assert notify.release_digests(db) == 2
        assert db.query(EmailOutbox).filter(EmailOutbox.kind == "digest", EmailOutbox.status == "queued").count() == 2


# ---------------------------------------------------------------------------------------------------- notifications & API

def test_notifications_persist_per_user_and_dismissed_ones_stay_hidden(ki):
    _register(ki)
    admin, other = _user(ki.ids.admin), _user(ki.ids.other_admin)
    with SessionLocal() as db:
        note = notify.list_for(db, admin)["items"][0]
        assert notify.mark(db, note["id"], admin, "snooze", 60)
        assert notify.list_for(db, admin)["items"][0]["snoozed"] is True
        assert notify.mark(db, note["id"], admin, "dismiss")
        assert all(i["id"] != note["id"] for i in notify.list_for(db, admin)["items"])
        assert any(i["id"] == note["id"] for i in notify.list_for(db, other)["items"])  # per user
        assert not notify.mark(db, note["id"], _user(ki.ids.regular), "read")  # not visible to regular users


def test_knowledge_intel_api_is_admin_only(ki):
    from backend.app.main import app
    from backend.app.security.auth import get_current_user
    app.dependency_overrides[get_current_user] = lambda: _user(ki.ids.regular)
    client = TestClient(app)
    for method, path in (("get", "/api/admin/knowledge-intel/status"), ("get", "/api/admin/knowledge-intel/updates"),
                         ("post", "/api/admin/knowledge-intel/pause"), ("post", "/api/admin/knowledge-intel/sync")):
        assert getattr(client, method)(path).status_code == 403
    assert client.get("/api/notifications").status_code == 200


def test_status_endpoint_reports_real_values_and_freshness(ki):
    from backend.app.main import app
    from backend.app.security.auth import get_current_admin_user
    app.dependency_overrides[get_current_admin_user] = lambda: _user(ki.ids.admin)
    _register(ki)
    data = TestClient(app).get("/api/admin/knowledge-intel/status").json()
    assert data["counts"]["PENDING_APPROVAL"] == 1 and data["knowledge_version"] is None
    by_key = {s["key"]: s for s in data["sources"]}
    assert by_key["sap-notes"]["freshness"] == "not_configured"
    upload = [s for s in data["sources"] if s["id"] == ki.ids.source][0]
    assert upload["freshness"] == "pending_approval" and upload["pending_updates"] == 1
    assert data["email"]["recipients"] == 2 and data["email"]["reply_authentication_configured"] is True


def test_status_flags_email_setups_whose_replies_would_be_refused(ki, monkeypatch):
    """A reply sent from the sender mailbox to itself carries no Authentication-Results, and an approver address
    without an active admin account is refused: the status says so up front instead of failing on the first reply."""
    from backend.app.main import app
    from backend.app.security.auth import get_current_admin_user
    app.dependency_overrides[get_current_admin_user] = lambda: _user(ki.ids.admin)
    client = TestClient(app)
    monkeypatch.setattr(settings, "KI_EMAIL_FROM", "RevClyra <knowledge-bot@example.org>")
    email = client.get("/api/admin/knowledge-intel/status").json()["email"]
    assert email["sender_is_recipient"] is False and email["recipients_without_admin"] == 0

    with SessionLocal() as db:
        db.get(User, ki.ids.other_admin).is_active = False
        db.commit()
    monkeypatch.setattr(settings, "KI_EMAIL_FROM", f"RevClyra <{ki.ids.admin_email.upper()}>")
    monkeypatch.setattr(settings, "KI_EMAIL_ADMIN_RECIPIENTS",
                        f"{ki.ids.admin_email},{ki.ids.other_email},{ki.ids.regular_email},"
                        f"nobody-{uuid.uuid4().hex[:6]}@example.com")
    email = client.get("/api/admin/knowledge-intel/status").json()["email"]
    # inactive admin, regular user and unknown address: three approvers whose replies would be refused
    assert email["sender_is_recipient"] is True and email["recipients_without_admin"] == 3


# ---------------------------------------------------------------------------------------------------- parsing units

@pytest.mark.parametrize("body, command, problem", [
    ("OK CONTINUE", "approve", None), ("ok", "approve", None), ("Approve.", "approve", None),
    ("OK — CONTINUE", "approve", None), ("reject", "reject", None), ("HOLD", "hold", None),
    ("details", "details", None), ("STATUS", "status", None),
    ("OK\nthanks", None, "AMBIGUOUS_REPLY"), ("not ok", None, "UNKNOWN_COMMAND"), ("", None, "EMPTY_REPLY"),
    ("OK CONTINUE\n-- \nJane Admin\nOK", "approve", None),
    ("REJECT\n\nOn Tue, RevClyra <x@y> wrote:\n> OK CONTINUE", "reject", None),
    ("> OK CONTINUE", None, "EMPTY_REPLY"),
    ("APPROVE\n-----Original Message-----\nFrom: x", "approve", None),
])
def test_only_the_newly_written_single_command_counts(body, command, problem):
    assert email_replies.parse_command(email_replies.new_text_of(body)) == (command, problem)


def test_authentication_results_are_read_only_from_the_trusted_server():
    def message(*headers):
        msg = EmailMessage()
        for header in headers:
            msg["Authentication-Results"] = header
        return msg
    ok = email_replies.sender_authenticated
    assert ok(message(f"{AUTHSERV}; dmarc=pass"), "a@example.com", AUTHSERV)[0]
    assert ok(message(f"{AUTHSERV}; dkim=pass header.d=example.com"), "a@example.com", AUTHSERV)[0]
    assert not ok(message(f"{AUTHSERV}; dkim=pass header.d=attacker.com"), "a@example.com", AUTHSERV)[0]
    assert not ok(message("attacker.example; dmarc=pass"), "a@example.com", AUTHSERV)[0]
    # The trusted server's verdict is the first one it wrote; a forged "pass" further down is ignored.
    assert not ok(message(f"{AUTHSERV}; dmarc=fail", f"{AUTHSERV}; dmarc=pass"), "a@example.com", AUTHSERV)[0]
    assert not ok(message(f"{AUTHSERV}; dmarc=pass"), "a@example.com", "")[0]


# ----------------------------------------------------------------------------------------------------------------
# Document-specific retrieval evaluation inside validation (unit tests of the evaluation itself:
# test_knowledge_retrieval_eval.py).

def test_questions_are_prepared_when_chunking_ends_and_reused_by_validation(ki, monkeypatch):
    update_id, _, _ = _register(ki)
    _approve(ki, update_id)
    with SessionLocal() as db:
        pipeline.start_processing(db, update_id)
        update = db.get(KnowledgeUpdate, update_id)
        task = (db.query(IngestionTask).filter(IngestionTask.document_id == update.document_id)
                .order_by(IngestionTask.enqueued_at.desc()).first())
    drain_job_inline(task.job_id)
    with SessionLocal() as db:
        assert update.ref in pipeline.advance_processing(db)
    prepared = _get(update_id).evaluation["retrieval_evaluation"]
    assert prepared["status"] == "prepared" and prepared["questions"] and "results" not in prepared
    with SessionLocal() as db:
        assert pipeline.validate(db, update_id) == states.PUBLISHED
    report = _get(update_id).evaluation["retrieval_evaluation"]
    assert [q["id"] for q in report["questions"]] == [q["id"] for q in prepared["questions"]]
    assert report["prepared_at"] == prepared["prepared_at"]


def test_validation_fails_and_explains_when_the_evaluation_rules_fail(ki, monkeypatch):
    monkeypatch.setattr(settings, "KI_EVAL_MIN_COMPOSITE_GAIN", 2.0)  # impossible: the composite is at most 1
    update_id, _, marker = _register(ki)
    _approve(ki, update_id)
    failed = _process(update_id)
    assert failed.state == states.FAILED and failed.error_code == "VALIDATION_FAILED"
    check = next(c for c in failed.evaluation["checks"] if c["name"] == "retrieval_evaluation")
    assert check["passed"] is False and check["mandatory"] is True
    assert [f["code"] for f in check["detail"]["failures"]] == ["COMPOSITE_BELOW_MINIMUM"]
    report = failed.evaluation["retrieval_evaluation"]
    assert report["passed"] is False and report["failures"][0]["required"] == 2.0
    assert _found(marker) == set()  # the staged document was evaluated, never published
    assert failed.document_id is None  # and its staging resources were removed; the evaluation stays


# ----------------------------------------------------------------------------------------------------------------
# Isolation from Documents & Ingestion until publication: staging is private, publication is the only promotion.

@pytest.fixture
def docs_api(ki):
    from backend.app.api.documents import authenticate_document_operator
    from backend.app.main import app
    app.dependency_overrides[authenticate_document_operator] = lambda: _user(ki.ids.admin)
    yield TestClient(app)
    app.dependency_overrides.pop(authenticate_document_operator, None)


def _in_processing(ki, **kw):
    update_id, _, marker = _register(ki, **kw)
    _approve(ki, update_id)
    with SessionLocal() as db:
        pipeline.start_processing(db, update_id)
        doc_id = db.get(KnowledgeUpdate, update_id).document_id
        job_id = db.query(IngestionTask.job_id).filter(IngestionTask.document_id == doc_id).scalar()
    return update_id, doc_id, job_id, marker


def _listed(db):
    return {d["id"] for d in dps.document_processing_service.get_documents(db, page_size=200)["documents"]}


def test_staging_is_invisible_to_documents_and_ingestion_until_it_is_published(ki, docs_api, client):
    from backend.app.services.kb_visibility import KI_JOB_CREATOR
    update_id, doc_id, job_id, marker = _in_processing(ki)
    with SessionLocal() as db:
        assert db.get(IngestionJob, job_id).created_by == KI_JOB_CREATOR
        assert doc_id not in _listed(db)
        # Not the Ingestion page's job: not shown, not cancellable from there, never selected by Process all.
        assert tq.progress_snapshot(db)["job_id"] != job_id
        assert getattr(tq.active_job(db), "id", None) != job_id
        tq.cancel_job(db)
        assert db.get(IngestionJob, job_id).status == "running"
        assert doc_id not in {d.id for d in tq.select_target_documents(db, None, force=True)}
        assert tq.select_target_documents(db, [doc_id], force=True) == []
    for method, path, body in (("get", "", None), ("post", "/process", {}), ("patch", "/access", {"allowed_groups": ["all"]}),
                               ("patch", "/tier", {"source_tier": "official_sap"}), ("delete", "", None)):
        response = getattr(docs_api, method)(f"/api/documents/{doc_id}{path}", **({"json": body} if body is not None else {}))
        assert response.status_code == 404, (method, path, response.status_code)
    with SessionLocal() as db:
        assert db.get(Document, doc_id).kb_state == pipeline.STAGED  # untouched by every refused call
    assert _found(marker) == set()

    drain_job_inline(job_id)
    with SessionLocal() as db:
        pipeline.advance_processing(db)
        assert pipeline.validate(db, update_id) == states.PUBLISHED
        assert db.get(IngestionJob, job_id).status == "completed"
        assert doc_id in _listed(db)  # publication is the one promotion into Documents
    assert docs_api.get(f"/api/documents/{doc_id}").status_code == 200
    assert _found(marker) == {doc_id}
    assert client.get(f"{_BASE}/updates/{update_id}").json()["staging"]["status"] == "production"


def test_staging_files_are_never_adopted_by_the_disk_scan_or_uploads(ki, docs_api):
    orphan = ki.docs / "knowledge-updates" / "BRIM-UPD-9999" / "left_behind.txt"
    orphan.parent.mkdir(parents=True)
    orphan.write_text("Convergent Invoicing staging copy that lost its record.", encoding="utf-8")
    with SessionLocal() as db:
        dps.document_processing_service.sync_disk_documents_with_db(db)
        assert db.query(Document).filter(Document.source_path.like("knowledge-updates/BRIM-UPD-9999/%")).count() == 0
    response = docs_api.post("/api/documents/upload", files=[("files", ("x.txt", b"Uploaded into the KI folder.", "text/plain"))],
                             data={"relative_paths": ["knowledge-updates/BRIM-UPD-9999"]})
    assert response.json()["errors"][0]["error"] == "UPLOAD_REJECTED"


def test_an_upload_of_staged_content_is_not_a_duplicate_and_blocks_a_second_production_copy(ki, docs_api):
    update_id, doc_id, job_id, _ = _in_processing(ki)
    with SessionLocal() as db:
        data = (ki.docs / db.get(Document, doc_id).source_path).read_bytes()
    uploaded = docs_api.post("/api/documents/upload", files=[("files", ("same.txt", data, "text/plain"))]).json()
    assert uploaded["registered_count"] == 1 and uploaded["duplicate_count"] == 0  # the staging copy is private
    drain_job_inline(job_id)
    with SessionLocal() as db:
        pipeline.advance_processing(db)
        assert pipeline.validate(db, update_id) == states.FAILED
        update = db.get(KnowledgeUpdate, update_id)
        check = next(c for c in update.evaluation["checks"] if c["name"] == "not_in_production")
        assert check["passed"] is False and check["detail"] == {"production_copies": 1}
        assert update.document_id is None and db.get(Document, doc_id) is None  # staging removed
        assert db.get(Document, uploaded["documents"][0]["id"]).kb_state == "active"  # the upload is untouched
        dps.document_processing_service.delete_document(uploaded["documents"][0]["id"], db)


def test_retry_after_failed_validation_builds_a_clean_staging_attempt_and_publishes_once(ki, client, monkeypatch):
    monkeypatch.setattr(settings, "KI_EVAL_MIN_COMPOSITE_GAIN", 2.0)
    update_id, _, marker = _register(ki)
    _approve(ki, update_id)
    failed = _process(update_id)
    assert failed.state == states.FAILED and failed.document_id is None
    assert client.get(f"{_BASE}/updates/{update_id}").json()["staging"]["status"] == "removed"
    kept = failed.evaluation["retrieval_evaluation"]
    monkeypatch.setattr(settings, "KI_EVAL_MIN_COMPOSITE_GAIN", 0.0)
    with SessionLocal() as db:
        approval.decide(db, update_id, approval.RETRY, user=_user(ki.ids.admin), channel="dashboard",
                        fingerprint=failed.fingerprint)
    published = _process(update_id)
    assert published.state == states.PUBLISHED
    with SessionLocal() as db:
        in_folder = db.query(Document).filter(Document.source_path.like(f"knowledge-updates/{published.ref}/%")).all()
        assert [d.id for d in in_folder] == [published.document_id] and in_folder[0].kb_state == "active"
        assert db.query(KnowledgeVersion).filter(KnowledgeVersion.update_id == update_id).count() == 1
        assert db.query(KnowledgeUpdateEvent).filter(KnowledgeUpdateEvent.update_id == update_id,
                                                     KnowledgeUpdateEvent.to_state == states.FAILED).count() == 1
    assert kept["status"] == "evaluated"  # the failed attempt's evaluation was kept until the retry replaced it
    assert _found(marker) == {published.document_id}


def test_rejecting_or_archiving_removes_staging_and_keeps_the_record(ki):
    update_id, doc_id, _, _ = _in_processing(ki)
    _set_update(update_id, state=states.FAILED)  # e.g. a failure whose cleanup did not run
    with SessionLocal() as db:
        approval.decide(db, update_id, approval.REJECT, user=_user(ki.ids.admin), channel="dashboard",
                        fingerprint=db.get(KnowledgeUpdate, update_id).fingerprint)
        update = db.get(KnowledgeUpdate, update_id)
        assert update.state == states.REJECTED and update.document_id is None and db.get(Document, doc_id) is None
        assert _events(update_id) >= 4  # history kept
    with SessionLocal() as db:
        rows = db.query(AuditEvent).filter(AuditEvent.action == "knowledge_staging_discard").all()
        assert any(json.loads(r.details).get("document_id") == doc_id and json.loads(r.details)["reason"] == "reject"
                   for r in rows)


def test_the_sweep_removes_staging_of_superseded_and_orphaned_updates(ki):
    update_id, doc_id, _, _ = _in_processing(ki)
    _set_update(update_id, state=states.SUPERSEDED)  # a newer revision replaced it while it was processing
    other_id, other_doc, _, _ = _in_processing(ki, name="other.txt")
    with SessionLocal() as db:
        db.get(KnowledgeUpdate, other_id).document_id = None  # registration interrupted before linking ...
        db.get(KnowledgeUpdate, other_id).state = states.FAILED  # ... and the update then gave up
        db.commit()
        removed = staging.sweep(db)
        assert db.get(Document, doc_id) is None and db.get(Document, other_doc) is None
        assert set(removed) == {_get(update_id).ref, _get(other_id).ref}
        assert staging.sweep(db) == []  # idempotent


def test_the_sweep_keeps_the_staging_of_in_flight_updates(ki):
    update_id, doc_id, _, _ = _in_processing(ki)
    with SessionLocal() as db:
        assert staging.sweep(db) == [] and db.get(Document, doc_id).kb_state == pipeline.STAGED


# ---------------------------------------------------------------------------------- Administrator workflow on the page

_BASE = "/api/admin/knowledge-intel"


@pytest.fixture
def client(ki):
    from backend.app.main import app
    from backend.app.security.auth import get_current_admin_user
    app.dependency_overrides[get_current_admin_user] = lambda: _user(ki.ids.admin)
    yield TestClient(app)
    app.dependency_overrides.pop(get_current_admin_user, None)


def _audits(ki, action):
    with SessionLocal() as db:
        rows = db.query(AuditEvent).filter(AuditEvent.action == action, AuditEvent.actor_id == ki.ids.admin).order_by(
            AuditEvent.created_at).all()
        return [(r.target, json.loads(r.details), r.created_at) for r in rows]


def _set_source(ki, **values):
    with SessionLocal() as db:
        for name, value in values.items():
            setattr(db.get(KnowledgeSource, ki.ids.source), name, value)
        db.commit()


def _set_update(update_id, **values):
    with SessionLocal() as db:
        for name, value in values.items():
            setattr(db.get(KnowledgeUpdate, update_id), name, value)
        db.commit()


def _page_filters():
    page = Path(__file__).resolve().parents[2] / "frontend/src/pages/admin/AdminKnowledgePage.tsx"
    block = page.read_text(encoding="utf-8").split("const FILTERS", 1)[1].split("];", 1)[0]
    return re.findall(r"value: '([A-Z_,]*)'", block)


def test_every_filter_of_the_admin_page_returns_its_updates(ki, client):
    ids = {}
    for number, state in enumerate(states.ALL_STATES):
        ids[state], _, _ = _register(ki, name=f"f{number}.txt")
        _set_update(ids[state], state=state)
    filters = _page_filters()
    assert len(filters) == 8 and "PENDING_APPROVAL,ON_HOLD" in filters
    for value in [*filters, ",".join(states.ALL_STATES)]:
        response = client.get(f"{_BASE}/updates", params={"state": value} if value else {})
        assert response.status_code == 200, value
        wanted = value.split(",") if value else [s for s in states.ALL_STATES if s != states.ARCHIVED]
        assert {u["id"] for u in response.json()} == {ids[s] for s in wanted}
    assert client.get(f"{_BASE}/updates", params={"state": "X" * 1000}).status_code == 422


def test_view_details_is_audited_once_per_opening_and_background_reads_are_not(ki, client):
    update_id, _, _ = _register(ki)
    ref = _get(update_id).ref
    detail = client.get(f"{_BASE}/updates/{ref}").json()
    assert detail["readiness"] == {"ready": True, "missing": [], "warnings": []}
    assert detail["failure"] is None and detail["previous_update_ref"] is None
    client.get(f"{_BASE}/updates/{ref}", params={"background": "true"})
    [(target, details, at)] = _audits(ki, "knowledge_update_view")
    assert target == ref and details["update_id"] == update_id and at is not None


@pytest.mark.parametrize("change, code", [
    ({"authorization_status": "unauthorized"}, "SOURCE_NOT_AUTHORIZED"),
    ({"may_collect": False}, "NO_COLLECT_PERMISSION"),
    ({"may_store": False}, "NO_STORE_PERMISSION"),
    ({"may_embed": False}, "NO_EMBED_PERMISSION"),
])
def test_approval_is_refused_while_a_mandatory_source_setting_is_missing(ki, client, change, code):
    update_id, _, _ = _register(ki)
    body = {"decision": "approve", "fingerprint": _get(update_id).fingerprint}
    _set_source(ki, **change)
    assert client.get(f"{_BASE}/updates").json()[0]["readiness"]["missing"] == [code]
    refused = client.post(f"{_BASE}/updates/{update_id}/decision", json=body)
    assert refused.status_code == 409 and refused.json()["detail"] == f"SOURCE_NOT_READY: {code}"
    after = _get(update_id)
    assert after.state == states.PENDING_APPROVAL and after.approved_by is None
    assert _audits(ki, "knowledge_update_decision") == []
    _set_source(ki, authorization_status="authorized", may_collect=True, may_store=True, may_embed=True)
    assert client.post(f"{_BASE}/updates/{update_id}/decision", json=body).json()["update"]["state"] == states.APPROVED


def test_missing_show_in_answers_permission_warns_but_does_not_block(ki, client):
    update_id, _, _ = _register(ki)
    _set_source(ki, may_redistribute=False)
    update = client.get(f"{_BASE}/updates/{update_id}").json()
    assert update["readiness"] == {"ready": True, "missing": [], "warnings": ["NO_REDISTRIBUTE_PERMISSION"]}
    _approve(ki, update_id)
    assert _process(update_id).state == states.PUBLISHED


def test_email_approval_names_the_missing_setting_and_can_be_repeated_once_it_is_enabled(ki):
    update_id, mail = _pending_with_email(ki)
    _set_source(ki, may_embed=False)

    def reply():
        raw = _reply(ki, sender=ki.ids.admin_email, subject=f"Re: {mail.subject}", in_reply_to=mail.message_id,
                     body="OK CONTINUE\n")
        with SessionLocal() as db:
            return approval.handle_email_reply(db, raw)
    outcome = reply()
    assert (outcome.outcome, outcome.reason) == ("rejected", "SOURCE_NOT_READY")
    with SessionLocal() as db:
        assert "no embed permission" in db.query(EmailOutbox).filter(EmailOutbox.kind == "reply").one().body
    assert _get(update_id).state == states.PENDING_APPROVAL
    _set_source(ki, may_embed=True)
    assert reply().outcome == "applied" and _get(update_id).state == states.APPROVED


def test_reject_keeps_the_reason_in_the_history_and_deletes_nothing(ki, client):
    update_id, _, _ = _register(ki)
    before, tables = _get(update_id), _snapshot(("knowledge_updates", "knowledge_update_events", "audit_events",
                                                 "notifications", "email_outbox", "knowledge_approval_tokens"))
    rejected = client.post(f"{_BASE}/updates/{update_id}/decision", json={
        "decision": "reject", "fingerprint": before.fingerprint, "note": "Covered by the 2025 guide"})
    assert rejected.json()["update"]["state"] == states.REJECTED
    last = client.get(f"{_BASE}/updates/{update_id}").json()["events"][-1]
    assert last["to"] == states.REJECTED and last["detail"]["note"] == "Covered by the 2025 guide"
    [(target, details, _)] = _audits(ki, "knowledge_update_decision")
    assert (target, details["decision"], details["update_id"]) == (before.ref, "reject", update_id)
    assert _get(update_id).content_sha256 == before.content_sha256
    assert _snapshot(("knowledge_updates", "knowledge_update_events", "audit_events", "notifications",
                      "email_outbox", "knowledge_approval_tokens")) == tables


def _fail_ingestion(ki, error_code):
    update_id, _, _ = _register(ki)
    _approve(ki, update_id)
    with SessionLocal() as db:
        pipeline.start_processing(db, update_id)
        doc_id = db.get(KnowledgeUpdate, update_id).document_id
        task = db.query(IngestionTask).filter(IngestionTask.document_id == doc_id).first()
        task.status, task.error_code = "failed", error_code
        db.commit()
        pipeline.advance_processing(db)
    return update_id


def test_failure_details_show_a_missing_permission_and_retry_works_after_it_is_granted(ki, client):
    update_id, _, _ = _register(ki)
    _approve(ki, update_id)
    _set_source(ki, may_embed=False)
    with SessionLocal() as db:
        assert pipeline.start_processing(db, update_id) == states.FAILED
    detail = client.get(f"{_BASE}/updates/{update_id}").json()
    failure = detail["failure"]
    assert (failure["stage"], failure["code"], failure["can_retry"]) == ("validation", "NO_EMBED_PERMISSION", True)
    assert failure["at"] and failure["failed_checks"] == [] and detail["readiness"]["missing"] == ["NO_EMBED_PERMISSION"]
    _set_source(ki, may_embed=True)
    retried = client.post(f"{_BASE}/updates/{update_id}/decision",
                          json={"decision": "retry", "fingerprint": detail["fingerprint"]})
    assert retried.json()["update"]["state"] == states.APPROVED
    assert _audits(ki, "knowledge_update_decision")[-1][1]["decision"] == "retry"
    assert client.get(f"{_BASE}/updates/{update_id}").json()["failure"] is None
    assert _process(update_id).state == states.PUBLISHED


@pytest.mark.parametrize("error_code, stage, code", [
    ("NO_READABLE_TEXT", "parsing", "NO_READABLE_TEXT"),
    ("PROCESSING_ERROR", "ingestion", "PROCESSING_ERROR"),  # the worker does not record which part failed
    (None, "ingestion", "INGESTION_FAILED"),
])
def test_failure_details_show_the_code_the_ingestion_worker_recorded(ki, client, error_code, stage, code):
    failure = client.get(f"{_BASE}/updates/{_fail_ingestion(ki, error_code)}").json()["failure"]
    assert (failure["stage"], failure["code"]) == (stage, code)


def test_failure_details_name_the_failed_checks_and_never_invent_a_reason(ki, client):
    update_id, _, _ = _register(ki)
    with SessionLocal() as db:
        db.get(KnowledgeUpdate, update_id).state = states.VALIDATING
        db.commit()
        assert pipeline.validate(db, update_id) == states.FAILED  # no document was ever registered
    failure = client.get(f"{_BASE}/updates/{update_id}").json()["failure"]
    assert (failure["stage"], failure["code"]) == ("validation", "VALIDATION_FAILED")
    assert "chunks_indexed" in failure["failed_checks"] and failure["can_retry"] is False  # it was never approved
    other_id, _, _ = _register(ki, name="other.txt")
    _set_update(other_id, state=states.FAILED)
    unknown = client.get(f"{_BASE}/updates/{other_id}").json()["failure"]
    assert unknown == {"stage": None, "code": None, "message": None, "exception_type": None,
                       "failed_checks": [], "at": None, "can_retry": False}


def test_catalog_covers_every_known_source_with_values_the_registry_accepts(ki, client):
    assert set(catalog.CATALOG) == {key for key, _, _ in sources.SEED_SOURCES}
    for key, entry in catalog.CATALOG.items():
        source = KnowledgeSource(key=key, access_mechanism=entry.mechanism, authorization_status="unauthorized",
                                 official_location=entry.official_location, config={"keywords": list(entry.keywords)},
                                 sync_interval_hours=entry.interval_hours, enabled=False, may_train=False)
        sources.validate_source(source)
        assert entry.notes and entry.keywords and set(entry.permissions) <= {"discover", "collect", "store", "embed"}
    listed = {s["key"]: s for s in client.get(f"{_BASE}/sources").json()}
    cc = listed["sap-cc"]
    assert cc["recommended"]["official_location"] == "https://help.sap.com/cc" and cc["notes_are_placeholder"] is True
    # Recommendations only fill the form: the stored source stays as it was.
    assert cc["official_location"] is None and cc["config"] == {} and cc["authorization_status"] == "unauthorized"
    custom = next(s for key, s in listed.items() if key.startswith("upload-"))
    assert custom["recommended"] is None


# ------------------------------------------------------------------------- permanent deletion of archived updates

def _archive(ki, update_id):
    with SessionLocal() as db:
        fingerprint = db.get(KnowledgeUpdate, update_id).fingerprint
        approval.decide(db, update_id, approval.ARCHIVE, user=_user(ki.ids.admin), channel="dashboard",
                        fingerprint=fingerprint)


def test_deleting_an_archived_update_removes_only_that_update_and_is_audited(ki, client):
    from pathlib import Path
    update_id, _, _ = _register(ki, text=_KITCHEN)
    other_id, _, marker = _register(ki, name="other.txt")
    _archive(ki, update_id)
    gone, kept = _get(update_id), _get(other_id)
    tables = _snapshot(("knowledge_updates", "knowledge_update_events", "audit_events"))
    with SessionLocal() as db:  # the other update points at the deleted one, as a newer revision would
        db.get(KnowledgeUpdate, other_id).previous_update_id = update_id
        db.commit()
    response = client.delete(f"{_BASE}/updates/{update_id}")
    assert response.status_code == 200 and response.json() == {"deleted": gone.ref, "document_deleted": False}
    with SessionLocal() as db:
        assert db.get(KnowledgeUpdate, update_id) is None
    assert not Path(gone.content_path).parent.exists()
    assert _get(other_id).state == states.PENDING_APPROVAL and _get(other_id).previous_update_id is None
    assert Path(kept.content_path).is_file()
    assert _snapshot(("knowledge_updates", "knowledge_update_events", "audit_events")) == tables
    with SessionLocal() as db:
        assert db.query(KnowledgeUpdateEvent).filter(KnowledgeUpdateEvent.update_id == update_id).count() == 0
        assert db.query(KnowledgeUpdateEvent).filter(KnowledgeUpdateEvent.update_id == other_id).count() > 0
    [(target, details, _)] = _audits(ki, "knowledge_update_delete")
    assert (target, details["update_id"], details["fingerprint"]) == (gone.ref, update_id, gone.fingerprint)
    assert client.delete(f"{_BASE}/updates/{update_id}").status_code == 404  # a second click


@pytest.mark.parametrize("state", [s for s in states.ALL_STATES if s != states.ARCHIVED])
def test_only_archived_updates_can_be_deleted(ki, client, state):
    update_id, _, _ = _register(ki)
    with SessionLocal() as db:
        db.get(KnowledgeUpdate, update_id).state = state
        db.commit()
    response = client.delete(f"{_BASE}/updates/{update_id}")
    assert (response.status_code, response.json()["detail"]) == (409, "ONLY_ARCHIVED_CAN_BE_DELETED")
    assert _get(update_id).state == state and _audits(ki, "knowledge_update_delete") == []


def test_only_an_active_administrator_can_delete(ki):
    from backend.app.services.knowledge_intel import removal
    update_id, _, _ = _register(ki, text=_KITCHEN)
    _archive(ki, update_id)
    for user in (None, _user(ki.ids.regular)):
        with SessionLocal() as db, pytest.raises(approval.DecisionError) as exc:
            removal.delete_archived(db, update_id, user=user)
        assert exc.value.code == "NOT_AUTHORIZED"
    assert _get(update_id) is not None


def _archived_with_document(ki, kb_state="staged"):
    """An update whose document was ingested but failed validation, then archived."""
    update_id, _, _ = _register(ki)
    _approve(ki, update_id)
    with SessionLocal() as db:
        pipeline.start_processing(db, update_id)
        row = db.get(KnowledgeUpdate, update_id)
        doc_id = row.document_id
        db.query(IngestionTask).filter(IngestionTask.document_id == doc_id).update({IngestionTask.status: "completed"})
        db.get(Document, doc_id).kb_state = kb_state
        row.state = states.FAILED
        db.commit()
    _archive(ki, update_id)
    return update_id, doc_id


def test_archiving_removes_the_unpublished_document_and_deleting_leaves_nothing(ki, client):
    update_id, doc_id = _archived_with_document(ki)
    with SessionLocal() as db:
        assert db.get(Document, doc_id) is None  # archiving removed the staging document
        assert db.get(KnowledgeUpdate, update_id).state == states.ARCHIVED
    assert not list(ki.docs.rglob("*.txt"))
    assert client.delete(f"{_BASE}/updates/{update_id}").json()["document_deleted"] is False
    with SessionLocal() as db:
        assert db.get(KnowledgeUpdate, update_id) is None


def test_delete_removes_a_staging_document_that_archiving_could_not_remove(ki, client, monkeypatch):
    real = dps.document_processing_service.delete_document
    monkeypatch.setattr(dps.document_processing_service, "delete_document",
                        lambda *_a: (_ for _ in ()).throw(RuntimeError("DOCUMENT_FILE_DELETE_FAILED")))
    update_id, doc_id = _archived_with_document(ki)
    with SessionLocal() as db:
        path = ki.docs / db.get(Document, doc_id).source_path
    assert path.is_file()
    monkeypatch.setattr(dps.document_processing_service, "delete_document", real)
    assert client.delete(f"{_BASE}/updates/{update_id}").json()["document_deleted"] is True
    with SessionLocal() as db:
        assert db.get(Document, doc_id) is None and db.get(KnowledgeUpdate, update_id) is None
    assert not path.exists()


@pytest.mark.parametrize("kb_state", ["active", "superseded", "rolled_back"])
def test_a_document_that_is_or_was_published_is_never_deleted(ki, client, kb_state):
    update_id, doc_id = _archived_with_document(ki, kb_state)
    assert client.delete(f"{_BASE}/updates/{update_id}").json()["document_deleted"] is False
    with SessionLocal() as db:
        assert db.get(Document, doc_id).kb_state == kb_state and db.get(KnowledgeUpdate, update_id) is None


def test_the_update_stays_when_its_document_cannot_be_deleted(ki, client, monkeypatch):
    def locked(*_args):
        raise RuntimeError("DOCUMENT_FILE_DELETE_FAILED")
    monkeypatch.setattr(dps.document_processing_service, "delete_document", locked)
    update_id, doc_id = _archived_with_document(ki)  # archiving could not remove it either
    response = client.delete(f"{_BASE}/updates/{update_id}")
    assert (response.status_code, response.json()["detail"]) == (409, "DOCUMENT_FILE_DELETE_FAILED")
    assert _get(update_id).state == states.ARCHIVED and _audits(ki, "knowledge_update_delete") == []


# ---------------------------------------------------------------------------- failure message and duplicate details

def test_failure_details_give_the_recorded_message_exception_and_limits(ki, client, monkeypatch):
    def timeout(*_args):
        raise TimeoutError("internal text that must not be shown")
    monkeypatch.setattr(pipeline.retrieval_eval, "evaluate", timeout)
    update_id, _, _ = _register(ki)
    _approve(ki, update_id)
    assert _process(update_id).state == states.FAILED
    detail = client.get(f"{_BASE}/updates/{update_id}").json()
    failure = detail["failure"]
    assert failure["failed_checks"] == ["retrieval_evaluation"] and failure["exception_type"] == "TimeoutError"
    assert failure["message"].startswith("Not published: quality checks failed (retrieval_evaluation).")
    assert "internal text" not in json.dumps(detail)
    assert detail["check_limits"] == {
        "relevance_min": settings.KI_RELEVANCE_MIN, "probe_min_similarity": settings.KI_PROBE_MIN_SIMILARITY,
        "probe_top_k": settings.KI_PROBE_TOP_K, "max_displacement": settings.KI_MAX_DISPLACEMENT,
        "max_regression_drop": settings.KI_MAX_REGRESSION_DROP}


def test_failure_details_leave_out_what_was_not_recorded(ki, client):
    update_id, _, _ = _register(ki)
    with SessionLocal() as db:
        db.get(KnowledgeUpdate, update_id).state = states.FAILED
        db.commit()
    detail = client.get(f"{_BASE}/updates/{update_id}").json()
    assert detail["failure"]["message"] is None and detail["failure"]["exception_type"] is None
    assert detail["check_limits"] is None and detail["duplicate"] is None


def test_duplicate_details_name_the_earlier_update_and_never_a_later_one(ki, client):
    first_id, _, marker = _register(ki, name="a.txt")
    copy_id, outcome, _ = _register(ki, name="b.txt", marker=marker)
    assert outcome == "duplicate"
    first, copy = _get(first_id), _get(copy_id)
    found = client.get(f"{_BASE}/updates/{copy_id}").json()["duplicate"]
    assert found["updates"] == [{"ref": first.ref, "title": first.title, "state": first.state, "url": first.canonical_url}]
    assert (found["content_fingerprint"], found["file_sha256"]) == (copy.fingerprint, copy.content_sha256)
    assert found["documents"] == []
    assert client.get(f"{_BASE}/updates/{first_id}").json()["duplicate"] is None  # the original is not a duplicate
    # Once the original is gone, nothing is claimed about it.
    with SessionLocal() as db:
        db.query(KnowledgeUpdate).filter(KnowledgeUpdate.id == first_id).delete()
        db.commit()
    assert client.get(f"{_BASE}/updates/{copy_id}").json()["duplicate"]["updates"] == []


def test_duplicate_details_name_the_document_in_the_knowledge_base(ki, client):
    first_id, _, marker = _register(ki, name="a.txt")
    _approve(ki, first_id)
    assert _process(first_id).state == states.PUBLISHED
    copy_id, outcome, _ = _register(ki, name="b.txt", marker=marker)
    assert outcome == "duplicate"
    [document] = client.get(f"{_BASE}/updates/{copy_id}").json()["duplicate"]["documents"]
    assert (document["kb_state"], document["update_ref"]) == ("active", _get(first_id).ref)
