"""Persistent in-app notifications for the signed-in user. Administrators also receive knowledge-update
notifications; regular users only see sanitized announcements (no document titles, sources or URLs)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.database import get_db
from backend.app.models.user import User
from backend.app.security.auth import get_current_user
from backend.app.services.knowledge_intel import notify

router = APIRouter(prefix="/notifications", tags=["Notifications"])


@router.get("")
def list_notifications(limit: int = Query(50, ge=1, le=100), user: User = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    return notify.list_for(db, user, limit=limit)


class SnoozeBody(BaseModel):
    minutes: int = Field(1440, ge=5, le=7 * 1440)


def _mark(db: Session, notification_id: str, user: User, action: str, minutes: int = 0):
    if not notify.mark(db, notification_id, user, action, minutes):
        raise HTTPException(status_code=404, detail="NOTIFICATION_NOT_FOUND")
    return {"ok": True}


@router.post("/{notification_id}/read")
def mark_read(notification_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _mark(db, notification_id, user, "read")


@router.post("/{notification_id}/dismiss")
def dismiss(notification_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _mark(db, notification_id, user, "dismiss")


@router.post("/{notification_id}/snooze")
def snooze(notification_id: str, body: SnoozeBody, user: User = Depends(get_current_user),
           db: Session = Depends(get_db)):
    return _mark(db, notification_id, user, "snooze", body.minutes)


@router.post("/read-all")
def read_all(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"marked": notify.mark_all_read(db, user)}
