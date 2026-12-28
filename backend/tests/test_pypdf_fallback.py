"""The pypdf fallback (used when PyMuPDF cannot read a PDF) against the real locked pypdf, not a stand-in."""
import pymupdf
import pypdf
import pytest
from packaging.version import Version

from backend.app.services import document_extractor, parser_isolation


def _pdf_bytes() -> bytes:
    doc = pymupdf.open()
    for text in ("FKKBIX_S executes individual billing.", "FKKINV_S executes individual invoicing."):
        doc.new_page().insert_text((72, 72), text)
    doc.set_metadata({"title": "BRIM billing guide", "author": "RevClyra test"})
    data = doc.tobytes()
    doc.close()
    return data


PDF = _pdf_bytes()  # built before any test disables PyMuPDF


@pytest.fixture
def pymupdf_fails(monkeypatch):
    monkeypatch.setattr(parser_isolation, "enabled", lambda: False)
    monkeypatch.setattr(pymupdf, "open", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("fitz unavailable")))


def test_locked_pypdf_has_the_cve_2026_150312_fix():
    assert Version(pypdf.__version__) >= Version("7.2.0")


def test_pypdf_fallback_extracts_pages_text_and_metadata(tmp_path, pymupdf_fails):
    data = PDF
    result = document_extractor.extract_from_pdf("guide.pdf", data)
    assert [page["page"] for page in result["pages"]] == [1, 2]
    assert "FKKBIX_S" in result["pages"][0]["text"] and "FKKINV_S" in result["pages"][1]["text"]
    assert result["pdf_metadata"]["title"] == "BRIM billing guide"

    path = tmp_path / "guide.pdf"
    path.write_bytes(data)
    assert document_extractor.pdf_page_count(path) == 2
    pages = document_extractor.extract_pdf_pages(path, 2, 5)
    assert [page["page"] for page in pages] == [2] and "FKKINV_S" in pages[0]["text"]
    with document_extractor.PDFPageReader(path) as reader:
        assert reader.page_count == 2
        assert "FKKBIX_S" in reader.extract_pages(1, 1)[0]["text"]


def test_malformed_pdf_fails_with_value_error_through_pypdf(tmp_path, pymupdf_fails):
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"%PDF-1.7\nnot a real pdf body")
    with pytest.raises(ValueError):
        document_extractor.extract_from_pdf("broken.pdf", path.read_bytes())
    with pytest.raises(ValueError):
        document_extractor.pdf_page_count(path)
