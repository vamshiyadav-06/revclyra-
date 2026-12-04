"""Subprocess boundaries and fail-closed settings; Linux policy tested in the image."""
import os
import sys
from types import SimpleNamespace

import pytest

from backend.app.config import settings
from backend.app.services import document_extractor as extractor


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "PARSER_PROCESS_ISOLATION", True)
    # Windows supports process/time/RSS containment; kernel sandbox requires Linux.
    monkeypatch.setattr(settings, "PARSER_REQUIRE_OS_SANDBOX", os.name != "nt")
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("TMP", str(tmp_path))
    monkeypatch.setenv("PRIVATE_PARSER_TEST_SECRET", "must-not-be-inherited")


def test_plain_text_subprocess_preserves_output_and_no_secret_material(isolated):
    result = extractor.extract_document("synthetic.txt", b"SAP BRIM uses Convergent Invoicing.")
    assert result["text"] == "SAP BRIM uses Convergent Invoicing."
    assert "must-not-be-inherited" not in str(result)


def test_child_environment_is_scrubbed_and_cannot_load_dotenv(isolated, monkeypatch):
    from backend.app.services import parser_isolation
    real_popen = parser_isolation.subprocess.Popen
    observed = []
    def launch(*args, **kwargs):
        observed.append(kwargs['env'])
        return real_popen(*args, **kwargs)
    monkeypatch.setattr(parser_isolation.subprocess, 'Popen', launch)
    extractor.extract_document('synthetic.txt', b'Safe synthetic text')
    assert len(observed) == 1
    assert not {'DATABASE_URL', 'JWT_SECRET', 'MFA_ENCRYPTION_KEY', 'GROQ_API_KEY', 'PRIVATE_PARSER_TEST_SECRET'} & observed[0].keys()
    assert observed[0]['REVCLYRA_PARSER_CHILD'] == '1'


def test_vision_preprocessing_runs_inside_child(isolated):
    import io
    from PIL import Image
    from backend.app.services.image_vision_service import _prepare_image
    stream = io.BytesIO()
    Image.new('RGB', (16, 24), 'white').save(stream, format='PNG')
    uri, width, height = _prepare_image(stream.getvalue())
    assert uri.startswith('data:image/png;base64,') and (width, height) == (16, 24)


def test_office_zip_parser_preserves_text_in_child(isolated):
    import io
    from docx import Document
    document = Document()
    document.add_paragraph('Synthetic Convergent Invoicing requirements.')
    stream = io.BytesIO()
    document.save(stream)
    result = extractor.extract_document('synthetic.docx', stream.getvalue())
    assert 'Synthetic Convergent Invoicing requirements.' in result['text']


def test_ocr_engine_bounds_native_threads_and_reuses_its_instance(monkeypatch):
    calls = []
    engine = object()
    monkeypatch.setitem(sys.modules, 'rapidocr', SimpleNamespace(RapidOCR=lambda **options: calls.append(options) or engine))
    extractor._get_ocr_engine.cache_clear()
    try:
        assert extractor._get_ocr_engine() is extractor._get_ocr_engine() is engine
        assert calls == [{'params': {'EngineConfig.onnxruntime.intra_op_num_threads': 1,
                                     'EngineConfig.onnxruntime.inter_op_num_threads': 1}}]
    finally:
        extractor._get_ocr_engine.cache_clear()


@pytest.mark.skipif(os.getenv('RUN_CACHED_OCR_TESTS') != '1', reason='requires the image-baked OCR models')
def test_cached_native_ocr_operates_inside_the_kernel_sandbox(isolated):
    import io
    from PIL import Image, ImageDraw, ImageFont
    stream = io.BytesIO()
    image = Image.new('RGB', (800, 160), 'white')
    ImageDraw.Draw(image).text((30, 30), 'SAP BRIM', fill='black', font=ImageFont.load_default(size=48))
    image.save(stream, format='PNG')
    result = extractor.extract_document('synthetic.png', stream.getvalue())
    assert 'SAPBRIM' in result['text'].replace(' ', '').upper()


def test_pdf_pages_and_count_in_disposable_children(isolated, tmp_path):
    import pymupdf
    path = tmp_path / "synthetic.pdf"
    document = pymupdf.open()
    document.new_page().insert_text((70, 70), "Synthetic Convergent Invoicing")
    document.save(path)
    document.close()
    assert extractor.pdf_page_count(path) == 1
    pages = extractor.extract_knowledge_pdf_pages(path, 1, 1)
    assert pages[0]["page"] == 1 and "Convergent Invoicing" in pages[0]["text"]


def test_required_kernel_sandbox_does_not_silently_degrade_on_windows(isolated, monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows-specific fail-closed check")
    monkeypatch.setattr(settings, "PARSER_REQUIRE_OS_SANDBOX", True)
    with pytest.raises(ValueError, match="isolated parser"):
        extractor.extract_document("synthetic.txt", b"Safe test")


def test_page_limit_error_is_preserved_across_process_boundary(isolated, monkeypatch, tmp_path):
    import pymupdf
    path = tmp_path / "two.pdf"
    document = pymupdf.open()
    document.new_page()
    document.new_page()
    document.save(path)
    document.close()
    monkeypatch.setattr(settings, "MAX_PDF_PAGES", 1)
    with pytest.raises(extractor.PDFPageLimitError):
        extractor.pdf_page_count(path)
