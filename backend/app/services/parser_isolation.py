"""Bounded parser subprocess calls shared by chat and ingestion."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import psutil

from backend.app.config import settings

_slots = threading.BoundedSemaphore(2)
_OUTPUT_LIMIT = 20 * 1024 * 1024


def enabled():
    return settings.PARSER_PROCESS_ISOLATION and os.getenv("REVCLYRA_PARSER_CHILD") != "1"


def parse(operation: str, *, filename="document", data=None, path=None, **options):
    if not _slots.acquire(timeout=2):
        raise ValueError("Document parser capacity is busy. Please retry shortly.")
    try:
        return _parse(operation, filename, data, path, options)
    finally:
        _slots.release()


def _parse(operation, filename, data, path, options):
    with tempfile.TemporaryDirectory(prefix="revclyra-parser-") as folder:
        work = Path(folder)
        if data is not None:
            if len(data) > settings.MAX_UPLOAD_BYTES:
                raise ValueError("Document exceeds the parser size limit.")
            (work / "input.dat").write_bytes(data)
        else:
            source = Path(path)
            if source.stat().st_size > settings.MAX_UPLOAD_BYTES:
                raise ValueError("Document exceeds the parser size limit.")
            with source.open("rb") as reader, (work / "input.dat").open("wb") as writer:
                shutil.copyfileobj(reader, writer, 64 * 1024)
        request = dict(operation=operation, filename=Path(filename).name,
                       require_sandbox=settings.PARSER_REQUIRE_OS_SANDBOX,
                       memory_mb=settings.PARSER_MEMORY_MB, cpu_seconds=settings.PARSER_CPU_SECONDS, **options)
        (work / "request.json").write_text(json.dumps(request), encoding="utf-8")
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
        env.update(REVCLYRA_PARSER_CHILD="1", PYTHONDONTWRITEBYTECODE="1", DEBUG="false",
                   PATH=str(Path(sys.executable).parent) + os.pathsep + os.defpath,
                   TEMP=folder, TMP=folder, TMPDIR=folder, HOME=folder,
                   OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", HF_HUB_OFFLINE="1",
                   MAX_PDF_PAGES=str(settings.MAX_PDF_PAGES), PARSER_PROCESS_ISOLATION="false")
        worker = Path(__file__).with_name("parser_worker.py")
        process = subprocess.Popen([sys.executable, "-I", str(worker)], cwd=work, env=env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   close_fds=True, start_new_session=os.name != "nt")
        result = work / "result.json"
        deadline = time.monotonic() + settings.PARSER_TIMEOUT_SECONDS
        try:
            while process.poll() is None:
                if time.monotonic() >= deadline:
                    raise ValueError("Document parser exceeded its time limit.")
                try:
                    memory = psutil.Process(process.pid).memory_info().rss
                except psutil.NoSuchProcess:
                    break
                if memory > settings.PARSER_MEMORY_MB * 1024 * 1024:
                    raise ValueError("Document parser exceeded its memory limit.")
                if result.exists() and result.stat().st_size > _OUTPUT_LIMIT:
                    raise ValueError("Document parser output exceeds the size limit.")
                time.sleep(.02)
            process.wait(timeout=2)
            if process.returncode != 0 or not result.is_file() or result.stat().st_size > _OUTPUT_LIMIT:
                raise ValueError("Document could not be processed by the isolated parser.")
            payload = json.loads(result.read_text(encoding="utf-8"))
            if not payload.get("ok"):
                if payload.get("kind") == "PDFPageLimitError":
                    from backend.app.services.document_extractor import PDFPageLimitError
                    raise PDFPageLimitError("PDF exceeds the configured page limit.")
                raise ValueError("Document could not be processed by the isolated parser.")
            return payload["result"]
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
