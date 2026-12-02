"""Bounded upload spooling and optional fail-closed malware scanning."""

import shutil
import socket
import struct
import uuid
import io
from pathlib import Path
from tempfile import SpooledTemporaryFile
from typing import BinaryIO, Tuple

from backend.app.config import settings


class UploadLimitError(ValueError):
    pass


class UploadScanError(ValueError):
    pass


async def spool_limited_upload(
    upload,
    *,
    max_file_bytes: int,
    remaining_total_bytes: int,
    chunk_size: int = 64 * 1024,
) -> Tuple[BinaryIO, int, bytes]:
    """Copy an UploadFile incrementally into a bounded in-memory/disk spool."""
    spool = SpooledTemporaryFile(max_size=min(max_file_bytes, 8 * 1024 * 1024), mode="w+b")
    size = 0
    prefix = bytearray()
    try:
        while True:
            chunk = await upload.read(chunk_size)
            if not chunk:
                break
            size += len(chunk)
            if size > max_file_bytes:
                raise UploadLimitError(f"File exceeds the {max_file_bytes}-byte per-file limit.")
            if size > remaining_total_bytes:
                raise UploadLimitError("Upload batch exceeds the configured total size limit.")
            if len(prefix) < 2048:
                prefix.extend(chunk[:2048 - len(prefix)])
            spool.write(chunk)
        if size == 0:
            raise UploadLimitError("Uploaded file is empty.")
        spool.seek(0)
        return spool, size, bytes(prefix)
    except Exception:
        spool.close()
        raise


def _quarantine(source, filename: str, reason: str) -> None:
    directory = Path(settings.MALWARE_QUARANTINE_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{uuid.uuid4().hex}.quarantine"
    source.seek(0)
    with target.open("wb") as destination:
        shutil.copyfileobj(source, destination, length=64 * 1024)
    source.seek(0)


def scan_upload(source, filename: str) -> None:
    """Scan an upload through ClamAV's standard INSTREAM protocol when enabled.

    Scanning is deliberately fail-closed: an unavailable scanner is not treated as a clean result.
    Suspicious or unscannable content is copied to a non-user-served quarantine directory and rejected.
    """
    if not settings.MALWARE_SCAN_ENABLED:
        return
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(source)
    try:
        source.seek(0)
        with socket.create_connection(
            (settings.CLAMAV_HOST, settings.CLAMAV_PORT), timeout=settings.CLAMAV_TIMEOUT_SECONDS
        ) as connection:
            connection.sendall(b"zINSTREAM\0")
            while True:
                block = source.read(64 * 1024)
                if not block:
                    break
                connection.sendall(struct.pack("!I", len(block)))
                connection.sendall(block)
            connection.sendall(struct.pack("!I", 0))
            result = connection.recv(4096).decode("utf-8", errors="replace").strip()
        source.seek(0)
        if not result.endswith("OK"):
            _quarantine(source, filename, result or "malware detected")
            raise UploadScanError("Upload rejected by malware scanning.")
    except UploadScanError:
        raise
    except Exception as exc:
        try:
            _quarantine(source, filename, "scanner unavailable")
        except Exception:
            pass
        raise UploadScanError("Upload malware scanning is unavailable.") from exc
