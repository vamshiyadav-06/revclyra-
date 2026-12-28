"""The update state machine. Every change of KnowledgeUpdate.state goes through transition(), which refuses moves
that are not listed here and records an event in the caller's transaction. Callers lock the
update row first (lock_update), so two channels can never move the same update at once."""
from __future__ import annotations

from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.app.models.ingestion import utcnow
from backend.app.models.knowledge_update import KnowledgeUpdate, KnowledgeUpdateEvent

DISCOVERED = "DISCOVERED"
PENDING_APPROVAL = "PENDING_APPROVAL"
APPROVED = "APPROVED"
REJECTED = "REJECTED"
ON_HOLD = "ON_HOLD"
PROCESSING = "PROCESSING"
VALIDATING = "VALIDATING"
PUBLISHED = "PUBLISHED"
FAILED = "FAILED"
QUARANTINED = "QUARANTINED"
EXPIRED = "EXPIRED"
SUPERSEDED = "SUPERSEDED"
ROLLED_BACK = "ROLLED_BACK"
ARCHIVED = "ARCHIVED"

ALL_STATES = (DISCOVERED, PENDING_APPROVAL, APPROVED, REJECTED, ON_HOLD, PROCESSING, VALIDATING, PUBLISHED, FAILED,
              QUARANTINED, EXPIRED, SUPERSEDED, ROLLED_BACK, ARCHIVED)

TRANSITIONS: Dict[str, frozenset] = {
    # DISCOVERED is terminal only for DUPLICATE / IRRELEVANT findings, which never ask for approval. An
    # administrator may archive them (approval.decide checks the classification).
    DISCOVERED: frozenset({PENDING_APPROVAL, SUPERSEDED, ARCHIVED}),
    PENDING_APPROVAL: frozenset({APPROVED, REJECTED, ON_HOLD, EXPIRED, SUPERSEDED}),
    ON_HOLD: frozenset({PENDING_APPROVAL, APPROVED, REJECTED, EXPIRED, SUPERSEDED}),
    APPROVED: frozenset({PROCESSING, FAILED, SUPERSEDED}),
    # SUPERSEDED here = the source changed after approval; the new revision needs its own approval.
    PROCESSING: frozenset({VALIDATING, FAILED, SUPERSEDED}),
    VALIDATING: frozenset({PUBLISHED, QUARANTINED, FAILED, SUPERSEDED}),
    # A failed update can be retried (same approved revision), given up or archived.
    FAILED: frozenset({APPROVED, REJECTED, SUPERSEDED, ARCHIVED}),
    # Quarantine ends with an administrator decision: expert-confirmed or rejected. Its staging was removed, so an
    # expert confirmation processes the approved content again (APPROVED) and validates the new staging attempt.
    QUARANTINED: frozenset({APPROVED, REJECTED, SUPERSEDED}),
    PUBLISHED: frozenset({ROLLED_BACK, SUPERSEDED}),
    REJECTED: frozenset(),
    EXPIRED: frozenset({PENDING_APPROVAL}),  # an administrator may reopen an expired proposal
    # Only by rollback: when the revision that replaced a published one is rolled back, the replaced revision's
    # document is active again, and so is its update (pipeline.rollback).
    SUPERSEDED: frozenset({PUBLISHED}),
    ROLLED_BACK: frozenset(),
    ARCHIVED: frozenset(),
}

# States in which the update still waits for a person.
AWAITING_DECISION = (PENDING_APPROVAL, ON_HOLD)
# States in which the scheduler is still working on it.
IN_FLIGHT = (APPROVED, PROCESSING, VALIDATING)


class TransitionError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def lock_update(db: Session, update_id: str) -> Optional[KnowledgeUpdate]:
    """The update row, locked for the rest of the transaction and read fresh from the database."""
    return db.get(KnowledgeUpdate, update_id, with_for_update=True, populate_existing=True)


def transition(db: Session, update: KnowledgeUpdate, to_state: str, *, actor_type: str = "system",
               actor_id: Optional[str] = None, channel: str = "system",
               detail: Optional[Dict[str, Any]] = None) -> None:
    if to_state not in ALL_STATES:
        raise TransitionError("UNKNOWN_STATE")
    from_state = update.state
    if to_state not in TRANSITIONS.get(from_state, frozenset()):
        raise TransitionError(f"INVALID_TRANSITION_{from_state}_TO_{to_state}")
    now = utcnow()
    update.state = to_state
    update.state_changed_at = now
    update.updated_at = now
    # Part of the caller's transaction: the event exists exactly when the move does. (audit_log commits on its
    # own, so people's decisions are written there by the caller after the commit.)
    db.add(KnowledgeUpdateEvent(update_id=update.id, from_state=from_state, to_state=to_state, actor_type=actor_type,
                                actor_id=actor_id, channel=channel, detail=dict(detail or {}), created_at=now))


def record_initial(db: Session, update: KnowledgeUpdate, detail: Optional[Dict[str, Any]] = None) -> None:
    db.add(KnowledgeUpdateEvent(update_id=update.id, from_state=None, to_state=update.state, actor_type="system",
                                channel="system", detail=dict(detail or {}), created_at=utcnow()))
