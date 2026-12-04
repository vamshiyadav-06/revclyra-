import asyncio
import io
import threading
from types import SimpleNamespace

import pytest

from backend.app.config import settings
from backend.app.security.uploads import UploadLimitError, UploadScanError, scan_upload, spool_limited_upload
from backend.app.services.document_extractor import PDFPageLimitError, extract_from_pdf
from backend.app.services.document_processing_service import allowed_upload_extensions, validate_upload_signature


def test_slow_upload_registration_does_not_block_other_event_loop_work(monkeypatch):
    from fastapi import UploadFile
    from starlette.requests import Request
    from backend.app.api import documents

    entered, release = threading.Event(), threading.Event()
    released_while_running = []

    def register(**kwargs):
        entered.set()
        released_while_running.append(release.wait(timeout=1))
        assert not kwargs["file_bytes"].closed
        return {"id": "synthetic-document", "filename": "test.pdf"}

    monkeypatch.setattr(documents.document_processing_service, "register_uploaded_file", register)
    monkeypatch.setattr(documents.rate_limiter, "allow", lambda *a: True)
    monkeypatch.setattr(documents.audit_log, "record", lambda *a, **k: None)

    async def scenario():
        async def other_request():
            for _ in range(200):
                if entered.is_set():
                    release.set()
                    return
                await asyncio.sleep(.005)

        upload = UploadFile(io.BytesIO(b"%PDF-1.7\nsynthetic"), filename="test.pdf")
        request = Request({"type": "http", "method": "POST", "path": "/api/documents/upload", "headers": []})
        monitor = asyncio.create_task(other_request())
        result = await documents.upload_documents(request, [upload], None, object(), SimpleNamespace(id="operator"))
        await monitor
        assert result["registered_count"] == 1
        assert upload.file.closed

    asyncio.run(scenario())
    assert released_while_running == [True], "synchronous registration blocked the event loop"


class FakeUpload:
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.read_count = 0

    async def read(self, _size):
        self.read_count += 1
        return next(self.chunks, b"")


def test_upload_spools_chunks_and_tracks_size_and_signature_prefix():
    upload = FakeUpload([b"hello", b" world"])
    spool, size, prefix = asyncio.run(spool_limited_upload(
        upload, max_file_bytes=32, remaining_total_bytes=32, chunk_size=8
    ))
    try:
        assert size == 11
        assert prefix == b"hello world"
        assert spool.read() == b"hello world"
        assert upload.read_count == 3
    finally:
        spool.close()


def test_upload_spool_enforces_per_file_and_batch_caps():
    with pytest.raises(UploadLimitError, match="per-file"):
        asyncio.run(spool_limited_upload(FakeUpload([b"1234"]), max_file_bytes=3, remaining_total_bytes=100))
    with pytest.raises(UploadLimitError, match="total size"):
        asyncio.run(spool_limited_upload(FakeUpload([b"1234"]), max_file_bytes=10, remaining_total_bytes=3))


def test_signature_validation_rejects_extension_mismatch():
    validate_upload_signature("readme.txt", b"SAP BRIM guide")
    validate_upload_signature("scan.pdf", b"%PDF-1.7\n")
    with pytest.raises(ValueError, match="does not match"):
        validate_upload_signature("scan.pdf", b"not a PDF")
    with pytest.raises(ValueError, match="does not match"):
        validate_upload_signature("screen.png", b"plain text")


def test_risky_document_extensions_are_opt_in(monkeypatch):
    monkeypatch.setattr(settings, "ALLOW_EXTENDED_UPLOAD_TYPES", False)
    assert ".json" not in allowed_upload_extensions()
    assert ".sql" not in allowed_upload_extensions()
    monkeypatch.setattr(settings, "ALLOW_EXTENDED_UPLOAD_TYPES", True)
    assert {".json", ".sql", ".xml", ".yaml", ".yml"}.issubset(allowed_upload_extensions())


def test_pdf_extraction_rejects_page_count_over_configured_cap(monkeypatch):
    import pymupdf as fitz

    class FakeDocument:
        def __len__(self):
            return 3

        def close(self):
            self.closed = True

    monkeypatch.setattr(settings, "MAX_PDF_PAGES", 2)
    monkeypatch.setattr(fitz, "open", lambda **_kwargs: FakeDocument())
    with pytest.raises(PDFPageLimitError, match="2-page limit"):
        extract_from_pdf("many.pdf", b"%PDF-1.7")


def test_malware_scan_accepts_clean_stream(monkeypatch):
    class CleanConnection:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def sendall(self, _data): pass
        def recv(self, _size): return b"stream: OK\n"

    monkeypatch.setattr(settings, "MALWARE_SCAN_ENABLED", True)
    monkeypatch.setattr("backend.app.security.uploads.socket.create_connection", lambda *_a, **_k: CleanConnection())
    scan_upload(__import__("io").BytesIO(b"clean"), "clean.txt")


def test_malware_scan_quarantines_detection(monkeypatch, tmp_path):
    class InfectedConnection:
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def sendall(self, _data): pass
        def recv(self, _size): return b"stream: Eicar-Test-Signature FOUND\n"

    monkeypatch.setattr(settings, "MALWARE_SCAN_ENABLED", True)
    monkeypatch.setattr(settings, "MALWARE_QUARANTINE_DIR", tmp_path)
    monkeypatch.setattr("backend.app.security.uploads.socket.create_connection", lambda *_a, **_k: InfectedConnection())
    with pytest.raises(UploadScanError, match="malware scanning"):
        scan_upload(__import__("io").BytesIO(b"dummy"), "bad.txt")
    assert list(tmp_path.glob("*.quarantine"))


def test_malware_scan_is_fail_closed_when_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "MALWARE_SCAN_ENABLED", True)
    monkeypatch.setattr(settings, "MALWARE_QUARANTINE_DIR", tmp_path)
    monkeypatch.setattr("backend.app.security.uploads.socket.create_connection", lambda *_a, **_k: (_ for _ in ()).throw(ConnectionError()))
    with pytest.raises(UploadScanError, match="unavailable"):
        scan_upload(__import__("io").BytesIO(b"unknown"), "unknown.txt")
    assert list(tmp_path.glob("*.quarantine"))
