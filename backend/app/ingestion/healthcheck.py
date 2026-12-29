"""Container health requires this worker's recent durable heartbeat, not just PID 1."""
import socket
from datetime import datetime, timedelta, timezone

import psutil
from sqlalchemy import select

from backend.app.database import SessionLocal
from backend.app.models.ingestion import IngestionWorkerHeartbeat


def command_pids():
    """PID 1 and its direct children. The image starts the worker under tini, so tini is PID 1 and the worker its
    child. A second worker started with `docker exec` has another parent and cannot vouch for this container."""
    return [1, *(child.pid for child in psutil.Process(1).children())]


def healthy(db, hostname=None, now=None, pids=(1,)):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    row = db.execute(select(IngestionWorkerHeartbeat.id).where(
        IngestionWorkerHeartbeat.hostname == (hostname or socket.gethostname()),
        IngestionWorkerHeartbeat.pid.in_(pids),
        IngestionWorkerHeartbeat.mode == 'external',
        IngestionWorkerHeartbeat.last_seen_at >= now - timedelta(seconds=45),
    ).limit(1)).first()
    return row is not None


if __name__ == '__main__':
    try:
        with SessionLocal() as session:
            result = healthy(session, pids=command_pids())
    except Exception:
        result = False
    raise SystemExit(0 if result else 1)
