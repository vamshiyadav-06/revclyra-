"""PDF previews of generated Word documents, converted by LibreOffice headless.

The original file is never changed: the preview is a separate derivative stored next to it in the generated-file
store as ``<id>.preview.pdf``, so the store's expiry purge and account deletion remove it with the original.
Conversion runs on the background worker (document_preview_worker.py), never in a chat request.

Each conversion runs in its own temporary directory that also holds a throwaway LibreOffice profile, so
concurrent conversions never share a profile lock and nothing is left behind: the directory is removed whether
the conversion succeeds, fails or times out, and a timed-out converter is killed with its child processes.

Failures are reported as short codes (ERROR_MESSAGES) that are safe to show users; command lines, paths and
converter output stay in the server log at debug level only.
"""

from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from backend.app.config import settings

logger = logging.getLogger(__name__)

# Formats converted to a PDF preview, and formats that are their own preview.
CONVERTIBLE_FORMATS = {"docx"}
NATIVE_PDF_FORMATS = {"pdf"}
PREVIEW_SUFFIX = ".preview.pdf"
MAX_PREVIEW_BYTES = 50 * 1024 * 1024
WORK_DIR_PREFIX = "revclyra-preview-"

# Failure codes stored on the row and shown (as the message) to the user.
CONVERTER_UNAVAILABLE = "converter_unavailable"
CONVERSION_TIMEOUT = "conversion_timeout"
CONVERSION_FAILED = "conversion_failed"
INVALID_OUTPUT = "invalid_output"
SOURCE_MISSING = "source_missing"

ERROR_MESSAGES = {
    CONVERTER_UNAVAILABLE: "Preview is not available on this server. You can still download the document.",
    CONVERSION_TIMEOUT: "Creating the preview took too long. Try again or download the document.",
    CONVERSION_FAILED: "The preview could not be created. Try again or download the document.",
    INVALID_OUTPUT: "The preview could not be created. Try again or download the document.",
    SOURCE_MISSING: "This document is no longer available. Ask for it again to get a new copy.",
}


class PreviewError(Exception):
    """A conversion failure. ``retryable`` says whether trying again later can help."""

    def __init__(self, code: str, retryable: bool):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


@dataclass
class PreviewResult:
    data: bytes
    page_count: int


def is_previewable(file_format: str) -> bool:
    fmt = (file_format or "").lower()
    return fmt in NATIVE_PDF_FORMATS or (fmt in CONVERTIBLE_FORMATS and settings.DOCUMENT_PREVIEW_ENABLED)


def needs_conversion(file_format: str) -> bool:
    return (file_format or "").lower() in CONVERTIBLE_FORMATS and settings.DOCUMENT_PREVIEW_ENABLED


def preview_path(file_id: str) -> Path:
    """Where a converted preview is stored (the generated-file store; the id is validated by the caller)."""
    return Path(settings.GENERATED_FILES_DIR) / f"{file_id}{PREVIEW_SUFFIX}"


def pdf_page_count(data: bytes) -> int:
    """Pages in a PDF; raises PreviewError(INVALID_OUTPUT) when it is not a readable PDF."""
    if not data.startswith(b"%PDF-"):
        raise PreviewError(INVALID_OUTPUT, retryable=True)
    try:
        import pymupdf as fitz

        with fitz.open(stream=data, filetype="pdf") as document:
            pages = document.page_count
    except Exception as exc:
        logger.debug("Preview PDF could not be read (%s)", type(exc).__name__)
        raise PreviewError(INVALID_OUTPUT, retryable=True) from None
    if pages < 1:
        raise PreviewError(INVALID_OUTPUT, retryable=True)
    return pages


# ----------------------------------------------------------------------------------------- converter discovery

_WINDOWS_CANDIDATES = (
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
)
_MAC_CANDIDATES = ("/Applications/LibreOffice.app/Contents/MacOS/soffice",)


def find_converter() -> Optional[str]:
    """The LibreOffice executable: LIBREOFFICE_PATH when set, else soffice/libreoffice on PATH or a standard
    install folder. None when there is none (previews are then reported unavailable)."""
    configured = (settings.LIBREOFFICE_PATH or "").strip()
    if configured:
        return configured if Path(configured).is_file() else shutil.which(configured)
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    candidates = _WINDOWS_CANDIDATES if sys.platform == "win32" else _MAC_CANDIDATES if sys.platform == "darwin" else ()
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return None


def converter_command() -> Optional[List[str]]:
    """The command prefix that runs LibreOffice (a separate function so tests can substitute a fake converter)."""
    found = find_converter()
    return [found] if found else None


# ----------------------------------------------------------------------------------------- conversion

def _kill_tree(process: subprocess.Popen) -> None:
    """Stop the converter and anything it started (soffice launches soffice.bin as a child)."""
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, timeout=15, check=False)
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except Exception:
        pass
    try:
        process.kill()
    except Exception:
        pass
    try:
        process.wait(timeout=10)
    except Exception:
        pass


def convert_to_pdf(source: Path, source_format: str, timeout: Optional[float] = None) -> PreviewResult:
    """Convert ``source`` (a stored generated file) to PDF in an isolated temporary directory."""
    command = converter_command()
    if not command:
        raise PreviewError(CONVERTER_UNAVAILABLE, retryable=False)
    if not source.is_file():
        raise PreviewError(SOURCE_MISSING, retryable=False)
    timeout = float(timeout if timeout is not None else max(10, settings.DOCUMENT_PREVIEW_TIMEOUT_SECONDS))
    extension = (source_format or "docx").lower()

    with tempfile.TemporaryDirectory(prefix=WORK_DIR_PREFIX, ignore_cleanup_errors=True) as work_dir:
        work = Path(work_dir)
        # LibreOffice picks the import filter from the extension; stored files end in .bin.
        input_path = work / f"document.{extension}"
        shutil.copyfile(source, input_path)
        out_dir = work / "out"
        out_dir.mkdir()
        profile = work / "profile"
        args = command + [
            f"-env:UserInstallation={profile.resolve().as_uri()}",
            "--headless", "--invisible", "--nologo", "--nodefault", "--nofirststartwizard",
            "--nolockcheck", "--norestore",
            "--convert-to", "pdf", "--outdir", str(out_dir), str(input_path),
        ]
        env = {**os.environ, "HOME": str(work), "TMPDIR": str(work), "TMP": str(work), "TEMP": str(work)}
        popen_kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "stdin": subprocess.DEVNULL,
                        "cwd": str(work), "env": env}
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kwargs["start_new_session"] = True
        try:
            process = subprocess.Popen(args, **popen_kwargs)
        except OSError as exc:
            logger.warning("Preview converter could not be started (%s)", type(exc).__name__)
            raise PreviewError(CONVERTER_UNAVAILABLE, retryable=False) from None
        try:
            _stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(process)
            logger.warning("Preview conversion timed out after %.0f s", timeout)
            raise PreviewError(CONVERSION_TIMEOUT, retryable=True) from None
        output = out_dir / "document.pdf"
        if process.returncode != 0 or not output.is_file():
            logger.warning("Preview conversion failed (exit code %s)", process.returncode)
            logger.debug("Converter stderr: %s", (stderr or b"")[-2000:].decode("utf-8", "replace"))
            raise PreviewError(CONVERSION_FAILED, retryable=True)
        size = output.stat().st_size
        if size == 0 or size > MAX_PREVIEW_BYTES:
            raise PreviewError(INVALID_OUTPUT, retryable=False if size > MAX_PREVIEW_BYTES else True)
        data = output.read_bytes()
    return PreviewResult(data=data, page_count=pdf_page_count(data))


def sweep_stale_work_dirs(max_age_seconds: float) -> int:
    """Remove conversion work directories a killed process left behind; returns how many were removed.

    A SIGKILL (out-of-memory kill, ``docker kill``) skips the TemporaryDirectory cleanup, and a container restart
    keeps /tmp, so each such crash would otherwise leave the copied document and a LibreOffice profile behind.
    Only directories older than ``max_age_seconds`` (longer than any live conversion) are touched; symlinks and
    plain files are left alone.
    """
    cutoff = time.time() - max_age_seconds
    removed = 0
    for path in Path(tempfile.gettempdir()).glob(f"{WORK_DIR_PREFIX}*"):
        try:
            if path.is_symlink() or not path.is_dir() or path.stat().st_mtime > cutoff:
                continue
        except OSError:
            continue
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            removed += 1
    return removed


def store_preview(file_id: str, data: bytes) -> Path:
    """Write the preview atomically, so a reader never sees a half-written PDF."""
    target = preview_path(file_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f"{file_id}.preview.partial")
    partial.write_bytes(data)
    os.replace(partial, target)
    return target


def delete_preview(file_id: str) -> None:
    for path in (preview_path(file_id), preview_path(file_id).with_name(f"{file_id}.preview.partial")):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
