"""In-app notifications and queued emails for knowledge updates.

Notifications are persisted with a dedupe key, so an event raises one notification however often the scheduler
looks at it; per-user receipts record read, dismissed and "remind me later". Emails go to a persistent outbox
(dedupe key, retries) and the scheduler delivers them; nothing here talks to a mail server. Texts carry only
administrator-safe facts: no document content, credentials or protected source URLs."""
from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.ingestion import utcnow
from backend.app.models.knowledge_update import (EmailOutbox, KnowledgeApprovalToken, KnowledgeSource,
                                                 KnowledgeUpdate, Notification, NotificationReceipt)
from backend.app.services.knowledge_intel.email_transport import get_provider, message_id_hash

IMMEDIATE_KINDS = ("approval_request", "reply", "test")
ADMINS = "admins"
ALL = "all"
COMMANDS_HELP = ("Reply with exactly one of these words as the first line of your reply:\n"
                 "  OK CONTINUE (or OK / APPROVE) - approve and process this update\n"
                 "  REJECT - reject the update\n"
                 "  HOLD - postpone the decision\n"
                 "  DETAILS - receive more information\n"
                 "  STATUS - receive the current status\n"
                 "Anything else is not treated as approval. The decision applies to this update and this revision only.")


def admin_recipients() -> List[str]:
    return sorted({a.strip().lower() for a in settings.KI_EMAIL_ADMIN_RECIPIENTS.split(",") if a.strip()})


def notify(db: Session, *, dedupe_key: str, audience: str, kind: str, title: str, body: str,
           update_id: Optional[str] = None) -> Optional[Notification]:
    """Adds a notification once per dedupe key (inside a savepoint; a repeat is ignored)."""
    if db.query(Notification.id).filter(Notification.dedupe_key == dedupe_key).first():
        return None
    row = Notification(dedupe_key=dedupe_key[:200], audience=audience, kind=kind, title=title[:200], body=body,
                       update_id=update_id)
    try:
        with db.begin_nested():
            db.add(row)
    except IntegrityError:
        return None
    return row


def queue_email(db: Session, *, dedupe_key: str, kind: str, recipient: str, subject: str, body: str,
                update_id: Optional[str] = None, in_reply_to: Optional[str] = None) -> Optional[EmailOutbox]:
    if get_provider().name == "disabled" or not recipient:
        return None
    if db.query(EmailOutbox.id).filter(EmailOutbox.dedupe_key == dedupe_key).first():
        return None
    domain = (settings.KI_EMAIL_FROM.rsplit("@", 1)[-1] or "revclyra.invalid").strip(">").strip()
    # Daily mode collects outcome notices and reminders into one digest; approval requests and replies always go
    # out on their own (each approval email carries its own reply reference).
    held = settings.KI_EMAIL_MODE == "daily" and kind not in IMMEDIATE_KINDS
    row = EmailOutbox(dedupe_key=dedupe_key[:200], kind=kind, update_id=update_id, recipient=recipient,
                      subject=subject[:300], body=body, message_id=f"<ki.{secrets.token_urlsafe(24)}@{domain}>",
                      in_reply_to=in_reply_to, status="digest" if held else "queued", attempts=0,
                      next_attempt_at=utcnow())
    try:
        with db.begin_nested():
            db.add(row)
    except IntegrityError:
        return None
    return row


def release_digests(db: Session) -> int:
    """Daily mode: one email per recipient with everything held since the last digest."""
    held = db.query(EmailOutbox).filter(EmailOutbox.status == "digest").order_by(EmailOutbox.created_at).all()
    by_recipient: Dict[str, List[EmailOutbox]] = {}
    for row in held:
        by_recipient.setdefault(row.recipient, []).append(row)
    day = utcnow().strftime("%Y-%m-%d")
    for recipient, rows in by_recipient.items():
        body = "\n\n".join(f"== {r.subject} ==\n{r.body}" for r in rows)
        queued = queue_email(db, dedupe_key=f"digest:{day}:{recipient}:{rows[-1].id}", kind="digest",
                             recipient=recipient, subject=f"[RevClyra] Knowledge Intelligence daily summary {day}",
                             body=body)
        if queued is not None:
            queued.status = "queued"
        for r in rows:
            r.status = "digested"
    db.commit()
    return len(by_recipient)


def _link(update: KnowledgeUpdate) -> str:
    base = settings.KI_PUBLIC_APP_URL.rstrip("/")
    return f"{base}/admin/knowledge?update={update.ref}" if base else "(open Admin > Knowledge Intelligence)"


def _facts(update: KnowledgeUpdate, source: KnowledgeSource) -> str:
    published = update.published_at.strftime("%Y-%m-%d") if update.published_at else "not stated by the source"
    return (f"Update ID: {update.ref}\n"
            f"Product: {update.sap_product or source.product_category}\n"
            f"Modules: {', '.join(update.sap_modules or []) or 'none detected'}\n"
            f"Release: {update.sap_release or 'not stated by the source'}\n"
            f"Source: {source.name} ({source.authorization_status})\n"
            f"Official publication date: {published}\n"
            f"Detected by RevClyra: {update.detected_at.strftime('%Y-%m-%d %H:%M')} UTC\n"
            f"Classification: {update.classification}\n")


def announce_pending(db: Session, update: KnowledgeUpdate, source: KnowledgeSource) -> None:
    """Admin notification plus one approval email per configured recipient (each with its own reply reference)."""
    notify(db, dedupe_key=f"pending:{update.id}:{update.fingerprint}", audience=ADMINS, kind="update_pending",
           update_id=update.id, title=f"New SAP BRIM update available: {update.ref}",
           body=f"{update.sap_product or source.product_category} - {update.classification}. Review and approve to "
                f"add it to the knowledge base.")
    expires = update.expires_at.strftime("%Y-%m-%d %H:%M UTC") if update.expires_at else "never"
    for recipient in admin_recipients():
        email = queue_email(
            db, dedupe_key=f"pending:{update.id}:{update.fingerprint}:{recipient}", kind="approval_request",
            recipient=recipient, update_id=update.id,
            subject=f"[RevClyra] {update.ref} New SAP BRIM update available",
            body=("RevClyra has detected a new update from an authorized SAP source.\n\n" + _facts(update, source)
                  + f"\nSummary:\n{update.summary}\n\nExpected impact: new or revised passages in the knowledge base "
                    f"after validation. Approval authorizes processing; publication still requires the automated "
                    f"quality checks to pass.\nApproval expires: {expires}\n\n{COMMANDS_HELP}\n\n"
                    f"Details: {_link(update)}\n"))
        if email is not None:
            # The email's Message-ID is the reply reference: only a reply in this thread can decide.
            db.add(KnowledgeApprovalToken(update_id=update.id, message_id_hash=message_id_hash(email.message_id),
                                          recipient=recipient, fingerprint=update.fingerprint,
                                          expires_at=update.expires_at or utcnow() + timedelta(
                                              hours=max(1, settings.KI_APPROVAL_EXPIRY_HOURS))))


def announce_outcome(db: Session, update: KnowledgeUpdate, source: KnowledgeSource, outcome: str,
                     detail: str = "") -> None:
    """outcome: published | failed | quarantined | rolled_back | rejected | expired | superseded."""
    titles = {
        "published": f"Knowledge update published: {update.ref}",
        "failed": f"Knowledge update failed: {update.ref}",
        "quarantined": f"Knowledge update needs expert review: {update.ref}",
        "rolled_back": f"Knowledge update rolled back: {update.ref}",
        "rejected": f"Knowledge update rejected: {update.ref}",
        "expired": f"Knowledge update approval expired: {update.ref}",
        "superseded": f"Knowledge update replaced by a newer revision: {update.ref}",
    }
    key = f"{outcome}:{update.id}:{update.attempts}"
    notify(db, dedupe_key=key, audience=ADMINS, kind=f"update_{outcome}", update_id=update.id,
           title=titles[outcome], body=detail or titles[outcome])
    if outcome == "published":
        # Regular users learn that knowledge changed, never which document or source.
        modules = ", ".join(update.sap_modules or []) or (update.sap_product or "SAP BRIM")
        notify(db, dedupe_key=f"announce:{update.id}", audience=ALL, kind="knowledge_refreshed",
               title="SAP BRIM knowledge updated",
               body=f"RevClyra's knowledge was updated for {modules}"
                    + (f" (release {update.sap_release})." if update.sap_release else "."))
    if outcome in ("published", "failed", "quarantined", "rolled_back"):
        for recipient in admin_recipients():
            queue_email(db, dedupe_key=f"{key}:{recipient}", kind=f"update_{outcome}", recipient=recipient,
                        update_id=update.id, subject=f"[RevClyra] {titles[outcome]}",
                        body=f"{titles[outcome]}\n\n{_facts(update, source)}\n{detail}\n\nDetails: {_link(update)}\n")


def reply_email(db: Session, *, recipient: str, update: Optional[KnowledgeUpdate], subject: str, text: str,
                in_reply_to: Optional[str], dedupe_key: str) -> None:
    queue_email(db, dedupe_key=dedupe_key, kind="reply", recipient=recipient,
                update_id=update.id if update else None, in_reply_to=in_reply_to,
                subject=subject if subject.lower().startswith("re:") else f"Re: {subject}", body=text)


def status_text(update: KnowledgeUpdate, source: KnowledgeSource, details: bool) -> str:
    text = f"{_facts(update, source)}Current state: {update.state}\nProgress: {update.progress}%\n"
    if details:
        text += f"\nSummary:\n{update.summary}\n"
        if update.evaluation:
            failed = [c["name"] for c in update.evaluation.get("checks", []) if not c.get("passed")]
            text += f"\nQuality checks failed: {', '.join(failed) or 'none'}\n"
    return text + f"\nDetails: {_link(update)}\n"


# ---- per-user view ------------------------------------------------------------------------------------------------

def _visible(query, user):
    audiences = [ALL, ADMINS] if getattr(user, "is_admin", False) else [ALL]
    return query.filter(Notification.audience.in_(audiences))


def list_for(db: Session, user, limit: int = 50) -> Dict[str, Any]:
    now = utcnow()
    rows = (_visible(db.query(Notification, NotificationReceipt), user)
            .outerjoin(NotificationReceipt, and_(NotificationReceipt.notification_id == Notification.id,
                                                 NotificationReceipt.user_id == user.id))
            .filter(or_(NotificationReceipt.dismissed_at.is_(None), NotificationReceipt.notification_id.is_(None)))
            .order_by(Notification.created_at.desc()).limit(limit).all())
    pending_states = {}
    update_ids = [n.update_id for n, _ in rows if n.update_id and n.kind == "update_pending"]
    if update_ids:
        pending_states = dict(db.query(KnowledgeUpdate.id, KnowledgeUpdate.state)
                              .filter(KnowledgeUpdate.id.in_(update_ids)).all())
    items = []
    for note, receipt in rows:
        snoozed = bool(receipt and receipt.snoozed_until and receipt.snoozed_until > now)
        item = {"id": note.id, "kind": note.kind, "title": note.title, "body": note.body,
                "created_at": note.created_at.isoformat() + "Z", "read": bool(receipt and receipt.read_at),
                "snoozed": snoozed}
        if getattr(user, "is_admin", False) and note.update_id:
            item["update_id"] = note.update_id
            if note.kind == "update_pending":
                # Approval only while the update still waits; email decisions show up here on the next poll.
                item["actionable"] = pending_states.get(note.update_id) in ("PENDING_APPROVAL", "ON_HOLD")
        items.append(item)
    return {"items": items, "unread": sum(1 for i in items if not i["read"])}


def _receipt(db: Session, notification_id: str, user) -> Optional[NotificationReceipt]:
    note = _visible(db.query(Notification), user).filter(Notification.id == notification_id).first()
    if note is None:
        return None
    receipt = db.get(NotificationReceipt, (notification_id, user.id))
    if receipt is None:
        receipt = NotificationReceipt(notification_id=notification_id, user_id=user.id)
        db.add(receipt)
    return receipt


def mark(db: Session, notification_id: str, user, action: str, minutes: int = 0) -> bool:
    receipt = _receipt(db, notification_id, user)
    if receipt is None:
        return False
    now = utcnow()
    if action == "read":
        receipt.read_at = receipt.read_at or now
    elif action == "dismiss":
        receipt.read_at = receipt.read_at or now
        receipt.dismissed_at = now
    elif action == "snooze":
        receipt.snoozed_until = now + timedelta(minutes=max(5, min(minutes or 1440, 7 * 1440)))
    db.commit()
    return True


def mark_all_read(db: Session, user) -> int:
    count = 0
    for note in _visible(db.query(Notification), user).order_by(Notification.created_at.desc()).limit(200).all():
        receipt = db.get(NotificationReceipt, (note.id, user.id))
        if receipt is None:
            db.add(NotificationReceipt(notification_id=note.id, user_id=user.id, read_at=utcnow()))
            count += 1
        elif receipt.read_at is None:
            receipt.read_at = utcnow()
            count += 1
    db.commit()
    return count
