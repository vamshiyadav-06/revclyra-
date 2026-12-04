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
