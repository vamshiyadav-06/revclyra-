"""Shared helpers that replaced duplicated implementations keep the behaviour of every former copy
(audit API-09, API-16, AI-09, AI-10, AI-22, AI-36)."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models.user import User
import importlib

from backend.app.services import brim_scope, document_generator
from backend.app.services.query_terms import BASE_STOP_WORDS, query_tokens
from backend.app.services.sap_classifier import SAPClassifier
from backend.tests.org_helpers import OrgFixtures, headers_for

client = TestClient(app)

# Modules, not the singletons several packages re-export under the same names.
context_packing_service, evidence_selection_service, reranking_service, retrieval_service, repo_store = (
    importlib.import_module(name) for name in (
        "backend.app.services.context_packing_service", "backend.app.services.evidence_selection_service",
        "backend.app.services.reranking_service", "backend.app.services.retrieval_service",
        "backend.app.retrieval.repo_store",
    )
)


# --- AI-09 / AI-10: one stop-word base and one tokenizer --------------------------------------------------------

def test_modules_share_the_base_stop_words_and_retrieval_keeps_its_extra_auxiliary_verbs():
    for module in (context_packing_service, evidence_selection_service, reranking_service, repo_store):
        assert module.STOP_WORDS == set(BASE_STOP_WORDS)
    extra = retrieval_service.STOP_WORDS - set(BASE_STOP_WORDS)
    assert extra == {"been", "being", "could", "had", "has", "have", "onto", "should", "would"}


def test_query_tokens_keep_sap_identifiers_and_drop_stop_words():
    query = "How does FKKINV_MON post to DFKKOP and /SAPAPO/OM in FI-CA?"
    # Unchanged behaviour of every former copy: a leading "/" is not part of the token.
    assert query_tokens(query) == ["fkkinv_mon", "post", "dfkkop", "sapapo/om", "fi-ca"]
    assert evidence_selection_service.EvidenceSelectionService._extract_query_tokens(query) == query_tokens(query)
    assert reranking_service.RerankingService._extract_query_tokens(query) == query_tokens(query)
    # retrieval drops its auxiliary verbs too
    assert retrieval_service.RetrievalService.extract_query_tokens("What has been posted?") == ["posted"]


# --- AI-22: compiled once, same boundaries as before --------------------------------------------------------

@pytest.mark.parametrize("text, term, expected", [
    ("Is CI posted?", "ci", True),
    ("billing run", "ci", False),
    ("FI-CA posting", "fi", False),  # short module names are not hits inside hyphenated terms
    ("CI/CD pipeline", "ci", False),
    ("use FI-CA", "fi-ca", True),
])
def test_brim_scope_term_boundaries(text, term, expected):
    assert brim_scope.contains_term(text, term) is expected


@pytest.mark.parametrize("text, term, expected", [
    ("what is cap", "cap", True),
    ("capital markets", "cap", False),
    ("fi-ca setup", "fi", True),  # the classifier's boundary differs from brim_scope on purpose
    ("finance", "fi", False),
])
def test_classifier_term_boundaries(text, term, expected):
    assert SAPClassifier._contains_term(text, term) is expected


# --- AI-36: one document-message helper ---------------------------------------------------------------------

def test_documents_message_falls_back_to_the_content_when_creation_fails(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("disk full")
    monkeypatch.setattr(document_generator, "create_documents", boom)
    assert document_generator.documents_message("u1", "the answer", ["docx"], "q") == "the answer"
    monkeypatch.setattr(document_generator, "create_documents", lambda *a, **k: ("[Download](x.docx)", []))
    assert document_generator.documents_message("u1", "the answer", ["docx"], "q") == "[Download](x.docx)"


# --- API-09 / API-16: admin user endpoints ------------------------------------------------------------------

@pytest.fixture
def fx():
    fixtures = OrgFixtures()
    yield fixtures
    fixtures.cleanup()


def test_login_lockout_timestamps_carry_a_utc_offset(fx):
    admin, locked = fx.user(is_admin=True), fx.user()
    with SessionLocal() as db:
        db.query(User).filter(User.id == locked.id).update({
            "login_locked_at": datetime.utcnow(), "login_unlock_key_expires_at": datetime.utcnow() + timedelta(minutes=5),
        })
        db.commit()
    rows = client.get("/api/admin/login-lockouts", headers=headers_for(admin.id)).json()["users"]
    row = next(r for r in rows if r["id"] == locked.id)
    assert row["locked_at"].endswith("+00:00") and row["key_expires_at"].endswith("+00:00")


def test_admin_user_search_treats_like_wildcards_as_text(fx):
    admin = fx.user(is_admin=True)
    marker = f"zq{datetime.utcnow().strftime('%H%M%S%f')}"
    literal = fx.user(email=f"{marker}_x@example.com")
    other = fx.user(email=f"{marker}ax@example.com")
    found = {u["id"] for u in client.get("/api/admin/users", params={"search": f"{marker}_"},
                                          headers=headers_for(admin.id)).json()}
    assert literal.id in found and other.id not in found  # "_" no longer matches any character
    everyone = client.get("/api/admin/users", params={"search": "%"}, headers=headers_for(admin.id)).json()
    assert all("%" in u["email"] for u in everyone)


# --- API-12: document status counts in one grouped query ------------------------------------------------------

def test_rag_inspect_document_counts_per_document(fx, monkeypatch):
    import uuid
    from backend.app.api import rag_inspect
    from backend.app.config import settings
    from backend.app.models.chunk import DocumentChunk
    from backend.app.models.document import Document

    monkeypatch.setattr(rag_inspect, "discover_knowledge_base_files", lambda: [])
    admin = fx.user(is_admin=True)
    names = [f"api12-{uuid.uuid4().hex[:8]}-{i}.pdf" for i in range(2)]
    with SessionLocal() as db:
        docs = [Document(filename=name, title=name, file_hash=uuid.uuid4().hex, page_count=1) for name in names]
        db.add_all(docs)
        db.flush()
        db.add_all(DocumentChunk(document_id=docs[0].id, document_name=names[0], chunk_index=i, page_number=1,
                                 chunk_text=f"chunk {i}", embedding=[0.0] * settings.EMBEDDING_DIM) for i in range(3))
        db.commit()
        ids = [d.id for d in docs]
    try:
        body = client.get("/api/rag-inspect/documents", headers=headers_for(admin.id)).json()
        rows = {d["filename"]: d for d in body["documents"] if d["filename"] in names}
        assert (rows[names[0]]["chunk_count"], rows[names[0]]["embedded_count"], rows[names[0]]["is_indexed"]) == (3, 3, True)
        assert (rows[names[1]]["chunk_count"], rows[names[1]]["embedded_count"], rows[names[1]]["is_indexed"]) == (0, 0, False)
    finally:
        with SessionLocal() as db:
            db.query(Document).filter(Document.id.in_(ids)).delete(synchronize_session=False)
            db.commit()
