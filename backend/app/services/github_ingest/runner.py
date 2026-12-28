"""Background crawler threads. They only ever work on a job an admin started (START INGESTION); with no running
job they poll the database every few seconds and do nothing else. Started by the backend lifespan when
INGESTION_WORKER_MODE=embedded, and by the ingestion worker process (python -m backend.app.ingestion.worker)
otherwise, so crawling runs where documents are processed."""
from __future__ import annotations

import logging
import os
import socket
import threading
from typing import List, Optional

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.services.github_ingest import crawler

logger = logging.getLogger("github_ingest")

IDLE_SECONDS = 3.0
_threads: List[threading.Thread] = []
_stop = threading.Event()
_wake = threading.Event()
_lock = threading.Lock()


def _owner(index: int) -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{index}"


def _loop(index: int) -> None:
    owner = _owner(index)
    worker = crawler.Crawler(SessionLocal)
    reap_every = 0
    while not _stop.is_set():
        link_id: Optional[str] = None
        try:
            db = SessionLocal()
            try:
                reap_every = (reap_every + 1) % 20
                if reap_every == 0:
                    crawler.reap_expired(db)
                link_id = crawler.claim(db, owner)
            finally:
                db.close()
            if link_id:
                worker.process(link_id, owner)
                continue
        except Exception as exc:
            logger.warning("[GITHUB] crawler loop error (%s)", type(exc).__name__)
        _wake.wait(IDLE_SECONDS)
        _wake.clear()


def ensure_running() -> int:
    """Starts the crawler threads once per process. Returns how many run."""
    if not settings.GITHUB_INGESTION_ENABLED:
        return 0
    with _lock:
        alive = [t for t in _threads if t.is_alive()]
        if alive:
            return len(alive)
        _stop.clear()
        _threads.clear()
        for index in range(max(1, int(settings.GITHUB_INGESTION_WORKERS))):
            thread = threading.Thread(target=_loop, args=(index,), name=f"github-crawler-{index}", daemon=True)
            thread.start()
            _threads.append(thread)
        logger.info("[GITHUB] %d crawler threads started", len(_threads))
        return len(_threads)


def wake() -> None:
    _wake.set()


def stop(timeout: float = 10.0) -> None:
    _stop.set()
    _wake.set()
    for thread in list(_threads):
        thread.join(timeout=timeout / max(1, len(_threads)))
    _threads.clear()
