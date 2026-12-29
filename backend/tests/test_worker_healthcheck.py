from datetime import datetime, timedelta, timezone
import uuid

import pytest

from backend.app.database import SessionLocal
from backend.app.ingestion.healthcheck import healthy
from backend.app.models.ingestion import IngestionWorkerHeartbeat


@pytest.mark.parametrize('age,pid,host,expected', [(0, 1, 'probe', True), (46, 1, 'probe', False),
                                              (0, 2, 'probe', False), (0, 1, 'other', False)])
def test_worker_health_requires_recent_heartbeat_for_this_container(age, pid, host, expected):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    row = IngestionWorkerHeartbeat(id='health-test-' + uuid.uuid4().hex, hostname=host, pid=pid, mode='external',
                                   last_seen_at=now - timedelta(seconds=age))
    with SessionLocal() as db:
        db.add(row)
        db.commit()
        try:
            assert healthy(db, hostname='probe', now=now) is expected
        finally:
            db.delete(row)
            db.commit()


def test_the_worker_is_found_under_the_image_entrypoint(monkeypatch):
    # tini is PID 1 in the image and the worker its child; PID 99 stands for a worker started with `docker exec`.
    from types import SimpleNamespace

    from backend.app.ingestion import healthcheck

    asked = []
    monkeypatch.setattr(healthcheck.psutil, 'Process', lambda pid: asked.append(pid) or SimpleNamespace(
        children=lambda: [SimpleNamespace(pid=7)]))
    pids = healthcheck.command_pids()
    assert asked == [1] and pids == [1, 7]
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with SessionLocal() as db:
        for pid, expected in ((99, False), (7, True)):
            row = IngestionWorkerHeartbeat(id='health-test-' + uuid.uuid4().hex, hostname='probe-tini', pid=pid,
                                           mode='external', last_seen_at=now)
            db.add(row)
            db.commit()
            try:
                assert healthy(db, hostname='probe-tini', now=now, pids=pids) is expected
            finally:
                db.delete(row)
                db.commit()
