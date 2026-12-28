"""PDF previews of generated documents shown beside the chat.

Covers the Word export the previews are made from, the LibreOffice conversion (through the real subprocess path
with a stand-in converter, and with real LibreOffice when it is installed), the background worker (retries,
failures, restart recovery, single claim), the chat association and restoration, and the authenticated API
(ownership, preview, downloads, no storage paths).
"""

import io
import os
import sys
import time
import uuid
import zipfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models.chat import Chat
from backend.app.models.generated_document import (
    PREVIEW_FAILED, PREVIEW_NOT_APPLICABLE, PREVIEW_PENDING, PREVIEW_PROCESSING, PREVIEW_READY, GeneratedDocument,
)
from backend.app.models.message import Message
from backend.app.models.user import User
from backend.app.security.auth import get_current_user, hash_password
from backend.app.services import document_generator as dg
from backend.app.services import document_preview as dp
from backend.app.services import document_preview_worker as dpw
from backend.app.services import generated_documents as gd

FAKE_SOFFICE = Path(__file__).parent / "fixtures" / "fake_soffice.py"

MD = """# SAP BRIM Billing Proposal

An introduction with **bold** text.

## Scope

- Subscription Order Management
- Convergent Charging

## Pricing

| Item | Amount |
|---|---|
| Licences | 1,250 |
"""


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "GENERATED_FILES_DIR", tmp_path / "generated")
    monkeypatch.setattr(settings, "GENERATED_FILE_TTL_DAYS", 14)
    monkeypatch.setattr(settings, "DOCUMENT_GENERATION_ENABLED", True)
    monkeypatch.setattr(settings, "DOCUMENT_PREVIEW_ENABLED", True)
    monkeypatch.setattr(settings, "DOCUMENT_PREVIEW_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(settings, "DOCUMENT_PREVIEW_RETRY_BASE_SECONDS", 0)
    monkeypatch.setattr(dg, "_last_purge", 0.0)
    # Isolated temporary root, so leftover conversion directories are visible to the assertions.
    work_root = tmp_path / "tmp"
    work_root.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(work_root))
    yield work_root


@pytest.fixture()
def fake_converter(monkeypatch):
    monkeypatch.setattr(dp, "converter_command", lambda: [sys.executable, str(FAKE_SOFFICE)])
    monkeypatch.setenv("FAKE_SOFFICE_MODE", "ok")
    monkeypatch.setenv("FAKE_SOFFICE_PAGES", "3")


@pytest.fixture()
def worker(monkeypatch):
    """A worker driven in the test thread; registration enqueues into it instead of the app's worker."""
    instance = dpw.DocumentPreviewWorker(autostart=False)
    monkeypatch.setattr(dpw, "preview_worker", instance)
    return instance


def _ok_convert(pages: int = 4):
    def convert(path, fmt):
        import pymupdf as fitz

        document = fitz.open()
        for _ in range(pages):
            document.new_page()
        return dp.PreviewResult(data=document.tobytes(), page_count=pages)
    return convert


# ---------------------------------------------------------------------------------------------- DB fixtures

@pytest.fixture()
def accounts():
    """Two users, each with a chat. Removed afterwards (chats and document rows cascade)."""
    db = SessionLocal()
    made = []
    try:
        for name in ("owner", "other"):
            user = User(email=f"preview_{name}_{uuid.uuid4().hex[:10]}@example.com", name=name,
                        password_hash=hash_password("PreviewTest123!"), is_admin=False, role="consultant")
            db.add(user)
            db.commit()
            chat = Chat(user_id=user.id, title=f"{name} chat")
            db.add(chat)
            db.commit()
            made.append(SimpleNamespace(id=user.id, chat_id=chat.id, is_admin=False))
    finally:
        db.close()
    yield SimpleNamespace(owner=made[0], other=made[1])
    db = SessionLocal()
    try:
        db.query(User).filter(User.id.in_([account.id for account in made])).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()
    app.dependency_overrides.pop(get_current_user, None)


def _answer(account, content: str) -> str:
    db = SessionLocal()
    try:
        message = Message(chat_id=account.chat_id, role="assistant", content=content, source_type="sprint")
        db.add(message)
        db.commit()
        gd.register_message(db, account.id, message)
        return message.id
    finally:
        db.close()


def _row(file_id: str) -> GeneratedDocument:
    db = SessionLocal()
    try:
        return db.get(GeneratedDocument, file_id)
    finally:
        db.close()


def _client(account) -> TestClient:
    app.dependency_overrides[get_current_user] = lambda: account
    return TestClient(app)


# ---------------------------------------------------------------------------------------------- DOCX export

def test_docx_generation_produces_a_word_document_with_the_content():
    message, files = dg.create_documents("u1", MD, ["docx"], request_title="proposal")
    assert [item.fmt for item in files] == ["docx"]
    path, meta = dg.load_file("u1", files[0].id)
    with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as archive:
        body = archive.read("word/document.xml").decode("utf-8")
    assert "Subscription Order Management" in body and "Licences" in body
    assert meta["filename"].endswith(".docx") and gd.file_ids_in(message) == [files[0].id]


def test_file_ids_are_read_only_from_generated_links():
    first, second = "a" * 32, "b" * 32
    content = f"[x.docx](/generated-files/{first}) [y](/generated-files/{second}) [z](/generated-files/{first}) " \
              f"[evil](https://example.com/generated-files/{'c' * 32}) /generated-files/{'d' * 32}"
    assert gd.file_ids_in(content) == [first, second]


# ---------------------------------------------------------------------------------------------- conversion

def test_conversion_runs_the_converter_isolated_and_cleans_up(fake_converter, store, tmp_path, monkeypatch):
    log = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_SOFFICE_LOG", str(log))
    _, files = dg.create_documents("u1", MD, ["docx"])
    source, _ = dg.load_file("u1", files[0].id)

    result = dp.convert_to_pdf(source, "docx")

    assert result.data.startswith(b"%PDF-") and result.page_count == 3
    import json
    called = json.loads(log.read_text())
    args = called["args"]
    assert "--headless" in args and args[args.index("--convert-to") + 1] == "pdf"
    assert args[-1].endswith("document.docx")  # the stored .bin is copied with its real extension
    profile = next(arg for arg in args if arg.startswith("-env:UserInstallation=file:"))
    assert "revclyra-preview-" in profile  # a throwaway profile inside the conversion directory
    assert called["home"] and "revclyra-preview-" in called["home"]
    assert list(store.iterdir()) == []  # the conversion directory is gone
    assert source.read_bytes()[:2] == b"PK"  # the original is untouched


def test_multi_page_documents_keep_every_page(fake_converter, monkeypatch):
    monkeypatch.setenv("FAKE_SOFFICE_PAGES", "12")
    _, files = dg.create_documents("u1", MD, ["docx"])
    result = dp.convert_to_pdf(dg.load_file("u1", files[0].id)[0], "docx")
    assert result.page_count == 12 and dp.pdf_page_count(result.data) == 12


@pytest.mark.parametrize("mode, code, retryable", [
    ("fail", dp.CONVERSION_FAILED, True),
    ("garbage", dp.INVALID_OUTPUT, True),
])
def test_conversion_failures_are_classified_and_cleaned_up(fake_converter, store, monkeypatch, mode, code, retryable):
    monkeypatch.setenv("FAKE_SOFFICE_MODE", mode)
    _, files = dg.create_documents("u1", MD, ["docx"])
    with pytest.raises(dp.PreviewError) as caught:
        dp.convert_to_pdf(dg.load_file("u1", files[0].id)[0], "docx")
    assert caught.value.code == code and caught.value.retryable is retryable
    assert list(store.iterdir()) == []


def test_a_hung_converter_is_killed_at_the_timeout(fake_converter, store, monkeypatch):
    monkeypatch.setenv("FAKE_SOFFICE_MODE", "sleep")
    _, files = dg.create_documents("u1", MD, ["docx"])
    started = time.monotonic()
    with pytest.raises(dp.PreviewError) as caught:
        dp.convert_to_pdf(dg.load_file("u1", files[0].id)[0], "docx", timeout=2)
    assert caught.value.code == dp.CONVERSION_TIMEOUT and caught.value.retryable
    assert time.monotonic() - started < 30
    assert list(store.iterdir()) == []


def test_missing_converter_is_a_permanent_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(dp, "converter_command", lambda: None)
    with pytest.raises(dp.PreviewError) as caught:
        dp.convert_to_pdf(tmp_path / "x.bin", "docx")
    assert caught.value.code == dp.CONVERTER_UNAVAILABLE and not caught.value.retryable


def test_converter_discovery_prefers_the_configured_path(monkeypatch, tmp_path):
    fake = tmp_path / "soffice-custom"
    fake.write_text("")
    monkeypatch.setattr(settings, "LIBREOFFICE_PATH", str(fake))
    assert dp.find_converter() == str(fake)
    monkeypatch.setattr(settings, "LIBREOFFICE_PATH", str(tmp_path / "missing"))
    monkeypatch.setattr(dp.shutil, "which", lambda name: None)
    assert dp.find_converter() is None


@pytest.mark.skipif(dp.find_converter() is None, reason="LibreOffice is not installed on this host")
def test_real_libreoffice_converts_a_generated_word_document(store):
    long_md = MD + "\n".join(f"\n## Section {n}\n\n" + ("Billing detail paragraph. " * 60) for n in range(12))
    _, files = dg.create_documents("u1", long_md, ["docx"])
    result = dp.convert_to_pdf(dg.load_file("u1", files[0].id)[0], "docx")
    assert result.data.startswith(b"%PDF-") and result.page_count > 1
    assert list(store.iterdir()) == []


# ---------------------------------------------------------------------------------------------- worker

def test_word_document_is_registered_converted_and_marked_ready(accounts, worker):
    owner = accounts.owner
    message, files = dg.create_documents(owner.id, MD, ["docx", "xlsx"])
    message_id = _answer(owner, message)
    docx, xlsx = files

    row = _row(docx.id)
    assert (row.chat_id, row.message_id, row.preview_status) == (owner.chat_id, message_id, PREVIEW_PENDING)
    assert _row(xlsx.id).preview_status == PREVIEW_NOT_APPLICABLE
    assert worker.pending_count() == 1

    worker._convert = _ok_convert(pages=5)
    worker.run_until_idle()

    row = _row(docx.id)
    assert row.preview_status == PREVIEW_READY and row.preview_page_count == 5 and row.preview_attempts == 1
    assert dp.preview_path(docx.id).read_bytes().startswith(b"%PDF-")
    assert dg.load_file(owner.id, docx.id)[0].read_bytes()[:2] == b"PK"  # original preserved


def test_transient_failures_are_retried_then_succeed(accounts, worker):
    owner = accounts.owner
    message, files = dg.create_documents(owner.id, MD, ["docx"])
    _answer(owner, message)
    calls = []

    def flaky(path, fmt):
        calls.append(1)
        if len(calls) < 3:
            raise dp.PreviewError(dp.CONVERSION_TIMEOUT, retryable=True)
        return _ok_convert(2)(path, fmt)

    worker._convert = flaky
    worker.run_until_idle()
    row = _row(files[0].id)
    assert len(calls) == 3 and row.preview_status == PREVIEW_READY and row.preview_error is None


def test_failures_stop_after_the_attempt_limit_and_can_be_retried(accounts, worker):
    owner = accounts.owner
    message, files = dg.create_documents(owner.id, MD, ["docx"])
    _answer(owner, message)
    calls = []

    def broken(path, fmt):
        calls.append(1)
        raise RuntimeError("converter crashed with /secret/path in the message")

    worker._convert = broken
    worker.run_until_idle()
    row = _row(files[0].id)
    assert len(calls) == 3 and row.preview_status == PREVIEW_FAILED and row.preview_error == dp.CONVERSION_FAILED
    assert not dp.preview_path(files[0].id).exists()

    client = _client(owner)
    state = client.get(f"/api/generated-documents/{files[0].id}").json()
    assert state["preview"]["status"] == "failed" and state["preview"]["can_retry"] is True
    assert "secret" not in str(state) and state["preview"]["error"] == dp.ERROR_MESSAGES[dp.CONVERSION_FAILED]

    retried = client.post(f"/api/generated-documents/{files[0].id}/preview/retry")
    assert retried.status_code == 200 and retried.json()["preview"]["status"] == "pending"
    worker._convert = _ok_convert(3)
    worker.run_until_idle()
    assert client.get(f"/api/generated-documents/{files[0].id}").json()["preview"] == {
        "status": "ready", "page_count": 3, "error": None, "can_retry": False}


def test_permanent_failure_is_not_retried(accounts, worker, monkeypatch):
    owner = accounts.owner
    message, files = dg.create_documents(owner.id, MD, ["docx"])
    _answer(owner, message)
    monkeypatch.setattr(dp, "converter_command", lambda: None)
    worker.run_until_idle()
    row = _row(files[0].id)
    assert row.preview_status == PREVIEW_FAILED and row.preview_attempts == 1
    assert row.preview_error == dp.CONVERTER_UNAVAILABLE


def test_restart_recovers_pending_and_abandoned_conversions(accounts, worker):
    owner = accounts.owner
    message, files = dg.create_documents(owner.id, MD + "\n\n# Second\n\ntext", ["docx"])
    _answer(owner, message)
    second_message, second_files = dg.create_documents(owner.id, "# Annex\n\nMore text", ["docx"])
    _answer(owner, second_message)
    # A process crashed mid-conversion (lease expired) and another stopped before converting.
    db = SessionLocal()
    try:
        crashed = db.get(GeneratedDocument, files[0].id)
        crashed.preview_status = PREVIEW_PROCESSING
        crashed.preview_lease_until = dpw._now() - timedelta(seconds=5)
        db.commit()
    finally:
        db.close()

    fresh = dpw.DocumentPreviewWorker(autostart=False, convert=_ok_convert(2))
    assert fresh.recover() >= 2
    fresh.run_until_idle()
    assert _row(files[0].id).preview_status == PREVIEW_READY
    assert _row(second_files[0].id).preview_status == PREVIEW_READY


def _aged_dir(path: Path, age_seconds: float) -> Path:
    (path / "profile").mkdir(parents=True)
    (path / "document.docx").write_bytes(b"PK")
    past = time.time() - age_seconds
    for item in (path / "document.docx", path / "profile", path):
        os.utime(item, (past, past))
    return path


def test_stale_work_dirs_of_a_killed_conversion_are_removed(store):
    # A SIGKILL (OOM kill, docker kill) skips TemporaryDirectory cleanup; a container restart keeps /tmp.
    crashed = _aged_dir(store / f"{dp.WORK_DIR_PREFIX}crashed", 3600)
    running = _aged_dir(store / f"{dp.WORK_DIR_PREFIX}running", 5)
    unrelated = _aged_dir(store / "another-program-dir", 3600)
    stray_file = store / f"{dp.WORK_DIR_PREFIX}not-a-dir"
    stray_file.write_text("x")
    os.utime(stray_file, (time.time() - 3600,) * 2)

    assert dp.sweep_stale_work_dirs(max_age_seconds=180) == 1
    assert not crashed.exists()
    assert running.exists() and unrelated.exists() and stray_file.exists()


def test_worker_startup_sweeps_stale_work_dirs_even_without_the_database(store, monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENT_PREVIEW_TIMEOUT_SECONDS", 120)
    old = _aged_dir(store / f"{dp.WORK_DIR_PREFIX}old", 120 + dpw.LEASE_GRACE_SECONDS + 30)
    young = _aged_dir(store / f"{dp.WORK_DIR_PREFIX}young", 120)  # could still be a live conversion

    def unreachable_db():
        raise RuntimeError("database down")

    dpw.DocumentPreviewWorker(session_factory=unreachable_db, autostart=False)._safe_recover()
    assert not old.exists() and young.exists()


def test_each_conversion_attempt_also_sweeps_stale_work_dirs(accounts, worker, store, monkeypatch):
    # After a crash the restarted process sees a young folder; it is removed by a later attempt once it is old.
    monkeypatch.setattr(settings, "DOCUMENT_PREVIEW_TIMEOUT_SECONDS", 120)
    old = _aged_dir(store / f"{dp.WORK_DIR_PREFIX}abandoned", 120 + dpw.LEASE_GRACE_SECONDS + 30)
    message, files = dg.create_documents(accounts.owner.id, MD, ["docx"])
    _answer(accounts.owner, message)

    worker._convert = _ok_convert(2)
    worker.run_until_idle()
    assert _row(files[0].id).preview_status == PREVIEW_READY
    assert not old.exists()


def test_a_document_is_claimed_by_only_one_worker(accounts, worker):
    owner = accounts.owner
    message, files = dg.create_documents(owner.id, MD, ["docx"])
    _answer(owner, message)
    db = SessionLocal()
    try:
        assert worker._claim(db, files[0].id) is not None
        assert worker._claim(db, files[0].id) is None  # live lease: a second worker gets nothing
    finally:
        db.close()


# ---------------------------------------------------------------------------------------------- API

def test_chat_documents_preview_and_downloads_for_the_owner(accounts, worker):
    owner = accounts.owner
    message, files = dg.create_documents(owner.id, MD, ["docx"])
    _answer(owner, message)
    second, second_files = dg.create_documents(owner.id, "# Annex\n\nAnnex text", ["docx", "pdf"])
    _answer(owner, second)
    client = _client(owner)

    pending = client.get(f"/api/generated-documents/{files[0].id}/preview")
    assert pending.status_code == 409 and pending.json()["detail"]["status"] == "pending"

    worker._convert = _ok_convert(6)
    worker.run_until_idle()

    listed = client.get(f"/api/chats/{owner.chat_id}/documents")
    assert listed.status_code == 200
    documents = listed.json()["documents"]
    assert [item["id"] for item in documents] == [files[0].id, second_files[0].id, second_files[1].id]
    assert [item["preview"]["status"] for item in documents] == ["ready", "ready", "ready"]
    assert documents[2]["format"] == "pdf"
    assert all(item["available"] and item["chat_id"] == owner.chat_id for item in documents)
    text = listed.text
    assert str(settings.GENERATED_FILES_DIR) not in text and ".bin" not in text and "preview.pdf" not in text

    preview = client.get(f"/api/generated-documents/{files[0].id}/preview")
    assert preview.status_code == 200 and preview.content.startswith(b"%PDF-")
    assert preview.headers["content-type"] == "application/pdf"
    assert preview.headers["content-disposition"].startswith("inline")
    assert "no-store" in preview.headers["cache-control"] and preview.headers["x-content-type-options"] == "nosniff"
    assert dp.pdf_page_count(preview.content) == 6

    as_file = client.get(f"/api/generated-documents/{files[0].id}/preview?download=1")
    assert as_file.headers["content-disposition"].startswith("attachment") and ".pdf" in as_file.headers["content-disposition"]

    original = client.get(f"/api/files/{files[0].id}")
    assert original.status_code == 200 and original.content[:2] == b"PK"
    assert ".docx" in original.headers["content-disposition"]

    native_pdf = client.get(f"/api/generated-documents/{second_files[1].id}/preview")
    assert native_pdf.status_code == 200 and native_pdf.content == dg.load_file(owner.id, second_files[1].id)[0].read_bytes()


def test_other_users_get_404_for_every_document_route(accounts, worker):
    owner, other = accounts.owner, accounts.other
    message, files = dg.create_documents(owner.id, MD, ["docx"])
    _answer(owner, message)
    worker._convert = _ok_convert(1)
    worker.run_until_idle()
    client = _client(SimpleNamespace(id=other.id, is_admin=True))  # not even an admin
    file_id = files[0].id
    assert client.get(f"/api/chats/{owner.chat_id}/documents").status_code == 404
    assert client.get(f"/api/generated-documents/{file_id}").status_code == 404
    assert client.get(f"/api/generated-documents/{file_id}/preview").status_code == 404
    assert client.get(f"/api/generated-documents/{file_id}/preview?download=1").status_code == 404
    assert client.post(f"/api/generated-documents/{file_id}/preview/retry").status_code == 404
    assert client.get(f"/api/files/{file_id}").status_code == 404
    assert client.get("/api/generated-documents/not-a-valid-id").status_code == 404


def test_a_link_to_someone_elses_file_is_not_adopted(accounts, worker):
    owner, other = accounts.owner, accounts.other
    message, files = dg.create_documents(owner.id, MD, ["docx"])
    _answer(other, message)  # the other user's chat contains a copy of the link
    client = _client(other)
    assert client.get(f"/api/chats/{other.chat_id}/documents").json()["documents"] == []
    assert _row(files[0].id) is None


def test_document_routes_require_login():
    app.dependency_overrides.pop(get_current_user, None)
    client = TestClient(app)
    assert client.get(f"/api/generated-documents/{'0' * 32}").status_code in (401, 403)
    assert client.get(f"/api/generated-documents/{'0' * 32}/preview").status_code in (401, 403)
    assert client.get(f"/api/chats/{uuid.uuid4()}/documents").status_code in (401, 403)


def test_reopening_an_older_conversation_restores_its_documents(accounts, worker):
    owner = accounts.owner
    message, files = dg.create_documents(owner.id, MD, ["docx", "xlsx"])
    db = SessionLocal()
    try:  # an answer saved before documents were recorded: no rows exist
        saved = Message(chat_id=owner.chat_id, role="assistant", content=message, source_type="rfp_generation")
        db.add(saved)
        db.commit()
        saved_id = saved.id
    finally:
        db.close()
    assert _row(files[0].id) is None

    documents = _client(owner).get(f"/api/chats/{owner.chat_id}/documents").json()["documents"]
    assert [(item["id"], item["message_id"]) for item in documents] == [(files[0].id, saved_id), (files[1].id, saved_id)]
    assert documents[0]["preview"]["status"] == "pending" and worker.pending_count() == 1
    # Listing again neither duplicates nor re-queues.
    again = _client(owner).get(f"/api/chats/{owner.chat_id}/documents").json()["documents"]
    assert len(again) == 2 and worker.pending_count() == 1


def test_expired_documents_are_listed_as_unavailable(accounts, worker):
    owner = accounts.owner
    message, files = dg.create_documents(owner.id, MD, ["docx"])
    _answer(owner, message)
    worker._convert = _ok_convert(1)
    worker.run_until_idle()
    import json
    meta_path = settings.GENERATED_FILES_DIR / f"{files[0].id}.json"
    meta = json.loads(meta_path.read_text())
    meta["created"] = time.time() - 15 * 86400
    meta_path.write_text(json.dumps(meta))
    client = _client(owner)
    assert client.get(f"/api/chats/{owner.chat_id}/documents").json()["documents"][0]["available"] is False
    assert client.get(f"/api/generated-documents/{files[0].id}/preview").status_code == 404


def test_account_file_purge_removes_previews(worker):
    _, files = dg.create_documents("u1", MD, ["docx"])
    dp.store_preview(files[0].id, b"%PDF-1.4 test")
    assert dg.delete_owner_files("u1") == 1
    assert not dp.preview_path(files[0].id).exists()


def test_registration_never_breaks_an_answer(monkeypatch):
    class Broken:
        def query(self, *a, **k):
            raise RuntimeError("database gone")

        def rollback(self):
            pass

    message = SimpleNamespace(content=f"[a.docx](/generated-files/{'a' * 32})", chat_id="c", id="m")
    assert gd.register_message(Broken(), "u1", message) == []
    assert gd.register_message(Broken(), None, message) == []
