"""Container health requires this worker's recent durable heartbeat, not just PID 1."""
import socket
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from backend.app.database import SessionLocal
from backend.app.models.ingestion import IngestionWorkerHeartbeat


def healthy(db, hostname=None, now=None):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    row = db.execute(select(IngestionWorkerHeartbeat.id).where(
        IngestionWorkerHeartbeat.hostname == (hostname or socket.gethostname()),
        IngestionWorkerHeartbeat.pid == 1,
        IngestionWorkerHeartbeat.mode == 'external',
        IngestionWorkerHeartbeat.last_seen_at >= now - timedelta(seconds=45),
    ).limit(1)).first()
    return row is not None


if __name__ == '__main__':
    try:
        with SessionLocal() as session:
            result = healthy(session)
    except Exception:
        result = False
    raise SystemExit(0 if result else 1)
