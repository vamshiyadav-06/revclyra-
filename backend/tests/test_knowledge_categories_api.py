"""BRIM knowledge folders, Task 6: the admin-only /api/knowledge/brim endpoints (throwaway *_test database).

Spec §5.6 and §10.5/§10.6: Super Admin only; reads only enqueue; reclassify returns 202 and 409 while busy.
"""

import uuid

import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.knowledge.brim_classifier import CATEGORY_IDS
from backend.app.main import app
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.models.user import User
from backend.app.security.auth import create_access_token, hash_password
from backend.app.services import knowledge_classification_service as svc
from backend.app.services import knowledge_classification_worker as kcw
from backend.app.services.document_processing_service import document_processing_service

client = TestClient(app)
UNIT = [1.0] + [0.0] * (settings.EMBEDDING_DIM - 1)
SOM = "The provider contract is created from the solution quotation and distributed through order distribution infrastructure."
BASE = "/api/knowledge/brim"


@pytest.fixture(scope="module")
def tokens():
    db = SessionLocal()
    admin = User(email=f"brim_admin_{uuid.uuid4().hex[:8]}@example.com", name="BRIM Admin",
                 password_hash=hash_password(uuid.uuid4().hex), is_admin=True, role="admin")
    member = User(email=f"brim_user_{uuid.uuid4().hex[:8]}@example.com", name="BRIM User",
                  password_hash=hash_password(uuid.uuid4().hex), is_admin=False, role="consultant")
    db.add_all([admin, member])
    db.commit()
    out = {"admin": {"Authorization": f"Bearer {create_access_token({'sub': admin.id, 'ver': admin.token_version})}"},
           "member": {"Authorization": f"Bearer {create_access_token({'sub': member.id, 'ver': member.token_version})}"}}
    yield out
    db.query(User).filter(User.id.in_([admin.id, member.id])).delete(synchronize_session=False)
    db.commit()
    db.close()


@pytest.fixture
def worker(monkeypatch):
    """A worker that never starts a thread, so tests see exactly what was queued."""
    w = kcw.ClassificationWorker(autostart=False, backoff=(0.0, 0.0))
    monkeypatch.setattr(kcw, "classification_worker", w)
    return w


@pytest.fixture
def som_doc():
    db = SessionLocal()
    doc = Document(filename=f"pytest-brim-api-{uuid.uuid4().hex}.pdf", title="API test", status="completed",
                   file_hash=uuid.uuid4().hex * 2, source_tier="official_sap", page_count=3, file_size_bytes=3000)
    db.add(doc)
    db.flush()
    for i in range(6):
        db.add(DocumentChunk(document_id=doc.id, document_name=doc.filename, chunk_index=i, page_number=1,
                             section="S", chunk_text=SOM, embedding=UNIT, embedding_model=settings.EMBEDDING_MODEL,
                             embedding_version=settings.EMBEDDING_VERSION))
    db.commit()
    doc_id = doc.id
    yield doc_id
    db.query(Document).filter(Document.id == doc_id).delete(synchronize_session=False)
    db.commit()
    db.close()


ENDPOINTS = [("get", f"{BASE}/categories", None), ("get", f"{BASE}/categories/som", None),
             ("patch", f"{BASE}/documents/x/category", {"category": "som"}), ("post", f"{BASE}/reclassify", None)]


@pytest.mark.parametrize("method,url,body", ENDPOINTS)
def test_requires_super_admin(method, url, body, tokens, worker):
    kwargs = {"json": body} if body is not None else {}
    assert client.request(method.upper(), url, **kwargs).status_code in (401, 403)
    assert client.request(method.upper(), url, headers=tokens["member"], **kwargs).status_code == 403
    assert worker.pending_count() == 0  # a refused request queues nothing


def test_categories_shape(tokens, worker):
    resp = client.get(f"{BASE}/categories", headers=tokens["admin"])
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert [c["id"] for c in data["categories"]] == list(CATEGORY_IDS)
    for c in data["categories"]:
        assert {"id", "name", "documents", "pages", "chunks", "size_bytes", "coverage",
                "awaiting_classification"} <= set(c)
    assert {"documents", "chunks", "size_bytes", "preliminary_coverage_percent"} <= set(data["totals"])
    assert {"reclassify_running", "queued"} <= set(data)


def test_reads_only_enqueue(tokens, worker, som_doc):
    client.get(f"{BASE}/categories", headers=tokens["admin"])
    assert som_doc in worker._queued  # handed to the worker
    db = SessionLocal()
    try:
        from backend.app.models.document_category import DocumentCategory
        assert db.get(DocumentCategory, som_doc) is None  # but nothing was classified by the read
    finally:
        db.close()


def test_folder_and_unknown_folder(tokens, worker, som_doc):
    worker.enqueue(som_doc)
    worker.run_until_idle()
    resp = client.get(f"{BASE}/categories/som", headers=tokens["admin"])
    assert resp.status_code == 200
    body = resp.json()
    assert any(d["id"] == som_doc for d in body["documents"])
    assert body["topics"] and {"id", "label", "status", "matched_chunks", "authoritative_chunks"} <= set(body["topics"][0])
    assert client.get(f"{BASE}/categories/xyz", headers=tokens["admin"]).status_code == 404


def test_empty_folder_returns_topics_all_missing(tokens, worker):
    body = client.get(f"{BASE}/categories/cm", headers=tokens["admin"]).json()
    assert body["topics"]
    if not body["documents"]:
        assert all(t["status"] == "none" for t in body["topics"])
        assert body["coverage"]["percent"] == 0


def test_move_validation(tokens, worker, som_doc):
    assert client.patch(f"{BASE}/documents/{som_doc}/category", json={"category": "xyz"},
                        headers=tokens["admin"]).status_code == 422
    assert client.patch(f"{BASE}/documents/no-such-doc/category", json={"category": "som"},
                        headers=tokens["admin"]).status_code == 404


def test_move_requires_an_explicit_category(tokens, worker, som_doc):
    # Checkpoint 3 review L4: {} or a misspelled key must not silently reset a manual move.
    for body in ({}, {"categroy": "cc"}):
        assert client.patch(f"{BASE}/documents/{som_doc}/category", json=body,
                            headers=tokens["admin"]).status_code == 422


def test_move_failure_message_is_about_the_move(tokens, worker, som_doc, monkeypatch):
    monkeypatch.setattr(svc, "set_category", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    resp = client.patch(f"{BASE}/documents/{som_doc}/category", json={"category": "cc"}, headers=tokens["admin"])
    assert resp.status_code == 500 and resp.json()["detail"] == "Could not move the document. Try again."


def test_reclassify_all_is_audited(tokens, worker, som_doc):
    # Checkpoint 3 review L5.
    from backend.app.models.audit_event import AuditEvent

    def count():
        s = SessionLocal()
        try:
            return s.query(AuditEvent).filter(AuditEvent.action == "brim_reclassify_all").count()
        finally:
            s.close()

    before = count()
    assert client.post(f"{BASE}/reclassify", headers=tokens["admin"]).status_code == 202
    worker.run_until_idle()
    assert count() == before + 1


def test_move_and_reset_roundtrip(tokens, worker, som_doc):
    worker.enqueue(som_doc)
    worker.run_until_idle()
    moved = client.patch(f"{BASE}/documents/{som_doc}/category", json={"category": "cc"}, headers=tokens["admin"])
    assert moved.status_code == 200 and moved.json()["category"] == "cc" and moved.json()["source"] == "manual"
    reset = client.patch(f"{BASE}/documents/{som_doc}/category", json={"category": None}, headers=tokens["admin"])
    assert reset.status_code == 200 and reset.json()["category"] == "som" and reset.json()["source"] == "auto"


def test_reclassify_queues_everything_and_is_exclusive(tokens, worker, som_doc):
    first = client.post(f"{BASE}/reclassify", headers=tokens["admin"])
    assert first.status_code == 202 and first.json()["queued"] >= 1
    assert client.post(f"{BASE}/reclassify", headers=tokens["admin"]).status_code == 409
    worker.run_until_idle()
    assert client.post(f"{BASE}/reclassify", headers=tokens["admin"]).status_code == 202
    worker.run_until_idle()


def test_reclassify_409_while_processing(tokens, worker, monkeypatch):
    monkeypatch.setattr(document_processing_service, "get_progress_status", lambda: {"is_processing": True})
    assert client.post(f"{BASE}/reclassify", headers=tokens["admin"]).status_code == 409


def test_service_failure_returns_500_without_details(tokens, worker, monkeypatch):
    monkeypatch.setattr(svc, "summary", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db secret detail")))
    resp = client.get(f"{BASE}/categories", headers=tokens["admin"])
    assert resp.status_code == 500 and "secret" not in resp.text
