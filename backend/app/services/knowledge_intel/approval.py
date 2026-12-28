"""The one approval engine. Dashboard and email decisions both call decide(), which locks the update row, checks
the actor, the revision, the expiry and the current state, and moves the state once. Two simultaneous approvals
serialise on the row lock: the first moves PENDING_APPROVAL -> APPROVED, the second finds it already approved and
changes nothing, so exactly one processing run follows. Approval covers one update and one revision only."""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

from sqlalchemy.orm import Session

from backend.app.models.ingestion import utcnow
from backend.app.models.knowledge_update import (EmailInbound, KnowledgeApprovalToken, KnowledgeSource,
                                                 KnowledgeUpdate)
from backend.app.models.user import User
from backend.app.services import audit_log
from backend.app.services.knowledge_intel import analysis, email_replies, notify, sources, staging, states
from backend.app.services.knowledge_intel.email_transport import message_id_hash

APPROVE = "approve"
REJECT = "reject"
HOLD = "hold"
RESUME = "resume"  # ON_HOLD -> PENDING_APPROVAL
EXPERT_CONFIRM = "expert_confirm"  # QUARANTINED (expert review only) -> APPROVED: a clean staging attempt
RETRY = "retry"  # FAILED -> APPROVED, same approved revision
ARCHIVE = "archive"  # see _can_archive: hidden from the default list, nothing is deleted
DECISIONS = (APPROVE, REJECT, HOLD, RESUME, EXPERT_CONFIRM, RETRY, ARCHIVE)


class DecisionError(ValueError):
    def __init__(self, code: str, status: int = 409, missing: Optional[List[str]] = None):
        super().__init__(code)
        self.code = code
        self.status = status
        # The code plus what is missing, e.g. "SOURCE_NOT_READY: NO_EMBED_PERMISSION"
        self.detail = f"{code}: {', '.join(missing)}" if missing else code


@dataclass
class DecisionResult:
    update: KnowledgeUpdate
    changed: bool


def _check_actor(user: Optional[User]) -> User:
    if user is None or not user.is_admin or not user.is_active:
        raise DecisionError("NOT_AUTHORIZED", 403)
    return user


def _can_archive(update: KnowledgeUpdate) -> bool:
    """Failed updates, and findings that are never offered for approval (duplicate or irrelevant)."""
    return update.state == states.FAILED or (
        update.state == states.DISCOVERED and update.classification in analysis.NOT_PROPOSED)


def _expire_if_due(db: Session, update: KnowledgeUpdate) -> bool:
    if update.state in states.AWAITING_DECISION and update.expires_at and update.expires_at <= utcnow():
        states.transition(db, update, states.EXPIRED, detail={"reason": "approval window ended"})
        return True
    return False


def decide(db: Session, update_id: str, decision: str, *, user: Optional[User], channel: str,
           fingerprint: Optional[str], note: Optional[str] = None) -> DecisionResult:
    """Commits on success. Raises DecisionError (nothing changed) otherwise."""
    if decision not in DECISIONS:
        raise DecisionError("UNKNOWN_DECISION", 400)
    actor = _check_actor(user)
    update = states.lock_update(db, update_id)
    if update is None:
        db.rollback()
        raise DecisionError("UPDATE_NOT_FOUND", 404)
    if _expire_if_due(db, update):
        db.commit()
        raise DecisionError("APPROVAL_EXPIRED")
    # The decision is about the revision the administrator saw. If the source changed meanwhile, it does not apply.
    if fingerprint != update.fingerprint:
        db.rollback()
        raise DecisionError("REVISION_CHANGED")

    target = None
    if decision == APPROVE:
        if update.state == states.APPROVED or update.state in states.IN_FLIGHT or update.state == states.PUBLISHED:
            already = update.approved_fingerprint == update.fingerprint
            db.rollback()
            if already:
                return DecisionResult(update, changed=False)  # the other channel was first; nothing to do
            raise DecisionError("ALREADY_DECIDED")
        if update.state not in states.AWAITING_DECISION:
            db.rollback()
            raise DecisionError("NOT_AWAITING_APPROVAL")
        # Processing would stop on these at once, so the administrator hears it before the approval is spent.
        missing = sources.readiness(db.get(KnowledgeSource, update.source_id))["missing"]
        if missing:
            db.rollback()
            raise DecisionError("SOURCE_NOT_READY", missing=missing)
        target = states.APPROVED
    elif decision == REJECT:
        if update.state not in (*states.AWAITING_DECISION, states.FAILED, states.QUARANTINED):
            db.rollback()
            raise DecisionError("CANNOT_REJECT_IN_THIS_STATE")
        target = states.REJECTED
    elif decision == HOLD:
        if update.state == states.ON_HOLD:
            db.rollback()
            return DecisionResult(update, changed=False)
        if update.state != states.PENDING_APPROVAL:
            db.rollback()
            raise DecisionError("NOT_AWAITING_APPROVAL")
        target = states.ON_HOLD
    elif decision == RESUME:
        if update.state != states.ON_HOLD:
            db.rollback()
            raise DecisionError("NOT_ON_HOLD")
        target = states.PENDING_APPROVAL
    elif decision == EXPERT_CONFIRM:
        if update.state != states.QUARANTINED or (update.evaluation or {}).get("quarantine_reason") != \
                "EXPERT_REVIEW_REQUIRED":
            # Contradictions with verified knowledge are never waved through; only unverified identifiers are.
            db.rollback()
            raise DecisionError("EXPERT_CONFIRMATION_NOT_APPLICABLE")
        target = states.APPROVED
    elif decision == RETRY:
        if update.state != states.FAILED or update.approved_fingerprint != update.fingerprint:
            db.rollback()
            raise DecisionError("CANNOT_RETRY")
        target = states.APPROVED
    elif decision == ARCHIVE:
        if update.state == states.ARCHIVED:
            db.rollback()
            return DecisionResult(update, changed=False)
        if not _can_archive(update):
            db.rollback()
            # The code is older than the rule (it also covers duplicates and failures); clients know it by this name.
            raise DecisionError("ONLY_IRRELEVANT_CAN_BE_ARCHIVED")
        target = states.ARCHIVED

    states.transition(db, update, target, actor_type="user" if channel == "dashboard" else "email",
                      actor_id=actor.id, channel=channel, detail={"decision": decision, "note": (note or "")[:300]})
    now = utcnow()
    if decision == APPROVE:
        update.approved_by = actor.id
        update.approved_via = channel
        update.approved_at = now
        update.approved_fingerprint = update.fingerprint
        update.progress = 0
    elif decision == EXPERT_CONFIRM:
        evaluation = dict(update.evaluation or {})
        evaluation["expert_confirmed_by"] = actor.id
        evaluation["expert_confirmed_at"] = now.isoformat()
        update.evaluation = evaluation
        update.error_code = None
        update.progress = 0
    elif decision == RETRY:
        update.attempts = int(update.attempts or 0) + 1
        update.error_code = None
        update.progress = 0
    elif decision == REJECT:
        source = db.get(KnowledgeSource, update.source_id)
        notify.announce_outcome(db, update, source, "rejected", f"Rejected via {channel}.")
    if decision in (APPROVE, REJECT, HOLD):
        # The emailed reply references for this update are spent once a decision is taken.
        db.query(KnowledgeApprovalToken).filter(KnowledgeApprovalToken.update_id == update.id,
                                                KnowledgeApprovalToken.used_at.is_(None)).update(
            {KnowledgeApprovalToken.used_at: now}, synchronize_session=False)
    db.commit()
    audit_log.record("knowledge_update_decision", actor_id=actor.id, actor_type="user", target=update.ref,
                     details={"decision": decision, "update_id": update.id, "channel": channel,
                              "state": update.state})
    if decision in (REJECT, ARCHIVE, RETRY, EXPERT_CONFIRM):
        # Nothing unpublished keeps staging resources; a retry or expert confirmation starts from a clean slate.
        staging.discard(db, update_id, decision)
        update = db.get(KnowledgeUpdate, update_id)
    return DecisionResult(update, changed=True)


# ---- email replies ------------------------------------------------------------------------------------------------

@dataclass
class InboundOutcome:
    outcome: str  # applied | answered | rejected | ignored | duplicate | not_a_reply
    reason: Optional[str] = None
    update_id: Optional[str] = None


def _admin_user(db: Session, address: str) -> Optional[User]:
    user = db.query(User).filter(User.email == address).first()
    if user is None or not user.is_admin or not user.is_active:
        return None
    return user


def handle_email_reply(db: Session, raw: bytes) -> InboundOutcome:
    parsed = email_replies.parse(raw)
    if parsed is None:
        return InboundOutcome("ignored", "MALFORMED")
    key = message_id_hash(parsed.message_id)
    if db.query(EmailInbound.id).filter(EmailInbound.message_id_hash == key).first():
        return InboundOutcome("duplicate", "ALREADY_PROCESSED")
    ref_hashes = [message_id_hash(r) for r in parsed.references]
    token = (db.query(KnowledgeApprovalToken).filter(KnowledgeApprovalToken.message_id_hash.in_(ref_hashes))
             .order_by(KnowledgeApprovalToken.created_at.desc()).first()) if ref_hashes else None
    if token is None:
        # Not a reply to an approval email (an official notification email is handled by discovery instead).
        return InboundOutcome("not_a_reply")

    def finish(outcome: str, reason: Optional[str], command: Optional[str] = None, answer: Optional[str] = None,
               update: Optional[KnowledgeUpdate] = None) -> InboundOutcome:
        db.add(EmailInbound(message_id_hash=key, sender=parsed.sender[:320], update_id=token.update_id,
                            command=command, outcome=outcome if outcome != "answered" else "answered", reason=reason))
        if answer is not None and parsed.sender in notify.admin_recipients():
            notify.reply_email(db, recipient=parsed.sender, update=update, subject=parsed.subject, text=answer,
                               in_reply_to=parsed.message_id, dedupe_key=f"reply:{key}")
        db.commit()
        audit_log.record("knowledge_email_reply", outcome if outcome in ("applied", "answered") else "failure",
                         actor_type="email", target=token.update_id,
                         details={"command": command, "reason": reason})
        return InboundOutcome(outcome, reason, token.update_id)

    if parsed.auto_reply:
        return finish("ignored", "AUTO_REPLY")  # never answer an auto-reply (mail loops)
    help_text = ("RevClyra could not accept this reply ({reason}). No change was made. Reply with one command on the "
                 "first line, or decide in RevClyra: Admin > Knowledge Intelligence.\n\n" + notify.COMMANDS_HELP)
    if parsed.sender != token.recipient:
        return finish("rejected", "SENDER_NOT_ADDRESSEE")
    if parsed.sender not in notify.admin_recipients():
        return finish("rejected", "SENDER_NOT_AUTHORIZED")
    user = _admin_user(db, parsed.sender)
    if user is None:
        return finish("rejected", "SENDER_NOT_ACTIVE_ADMIN")
    if not parsed.authenticated:
        return finish("rejected", parsed.auth_reason,
                      answer=help_text.format(reason="the sender could not be authenticated"))
    update = db.get(KnowledgeUpdate, token.update_id)
    if update is None or parsed.update_refs != [update.ref]:
        return finish("rejected", "REFERENCE_MISMATCH", answer=help_text.format(reason="the update reference is missing"))
    if parsed.command is None:
        return finish("rejected", parsed.command_problem, update=update,
                      answer=help_text.format(reason="the reply is not exactly one command"))
    source = db.get(KnowledgeSource, update.source_id)
    if parsed.command in (email_replies.STATUS, email_replies.DETAILS):
        return finish("answered", None, parsed.command, update=update,
                      answer=notify.status_text(update, source, details=parsed.command == email_replies.DETAILS))
    if token.used_at is not None:
        return finish("rejected", "REFERENCE_ALREADY_USED", parsed.command, update=update,
                      answer=help_text.format(reason="this approval email was already answered"))
    if token.expires_at <= utcnow():
        return finish("rejected", "REFERENCE_EXPIRED", parsed.command, update=update,
                      answer=help_text.format(reason="the approval window has ended"))
    if token.fingerprint != update.fingerprint:
        return finish("rejected", "REVISION_CHANGED", parsed.command, update=update,
                      answer=help_text.format(reason="the source changed after this email was sent"))
    token_id, command = token.id, parsed.command
    # decide() takes the row lock and commits; the inbound record is written afterwards in its own transaction.
    try:
        result = decide(db, update.id, command, user=user, channel="email", fingerprint=token.fingerprint)
    except DecisionError as exc:
        db.rollback()
        token = db.get(KnowledgeApprovalToken, token_id)
        return finish("rejected", exc.code, command, update=update,
                      answer=help_text.format(reason=exc.detail.replace("_", " ").lower()))
    token = db.get(KnowledgeApprovalToken, token_id)
    update = result.update
    word = {"approve": "approved", "reject": "rejected", "hold": "put on hold"}[command]
    text = (f"{update.ref} was {word}." if result.changed else f"{update.ref} was already approved; nothing changed.")
    if command == "approve":
        text += " RevClyra is now processing it and will email you when it is published or if validation fails."
    return finish("applied", None if result.changed else "ALREADY_APPROVED", command, update=update,
                  answer=text + "\n\n" + notify.status_text(update, source, details=False))
