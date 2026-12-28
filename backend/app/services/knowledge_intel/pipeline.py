"""Detected item -> update record -> (approval) -> ingestion -> validation -> atomic publication -> rollback.

Approved content becomes an ordinary Document, ingested by the existing persistent queue (parent-child chunking,
MiniLM vectors and the active dense profile's vectors, e.g. BGE-M3 1024-d, for the new chunks only). The document
is 'staged' (documents.kb_state) and therefore invisible to every retrieval path until validation passes; publishing
is one transaction that flips it to 'active' and adds a KnowledgeVersion, which every process's retrieval cache
notices. Rollback flips it back out and restores what it replaced. Nothing is deleted."""
from __future__ import annotations

import hashlib
import logging
import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.chunk import DocumentChunk
from backend.app.models.chunk_embedding import ChunkEmbedding
from backend.app.models.document import Document
from backend.app.models.ingestion import IngestionTask, TASK_CANCELLED, TASK_COMPLETED, TASK_FAILED, utcnow
from backend.app.models.knowledge_update import (KnowledgeMonitorState, KnowledgeSource, KnowledgeUpdate,
                                                 KnowledgeVersion)
from backend.app.services import audit_log
from backend.app.services.knowledge_intel import analysis as an
from backend.app.services.knowledge_intel import notify, sources, states
from backend.app.services.knowledge_intel import retrieval_eval, staging
from backend.app.services.kb_visibility import KB_ACTIVE, KI_UPLOAD_FOLDER, in_production

logger = logging.getLogger("knowledge_intel")
STAGED = staging.STAGED
ACTIVE = KB_ACTIVE
SUPERSEDED_DOC = "superseded"
ROLLED_BACK_DOC = "rolled_back"
UPLOAD_FOLDER = KI_UPLOAD_FOLDER
_STUCK_MINUTES = 15


class PipelineError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def staging_dir() -> Path:
    configured = settings.KI_STAGING_DIR.strip()
    return Path(configured) if configured else Path(settings.DOCUMENTS_DIR).parent / "ki-staging"


def monitor_row(db: Session, lock: bool = False) -> KnowledgeMonitorState:
    row = db.get(KnowledgeMonitorState, 1, with_for_update=lock or None, populate_existing=True)
    if row is None:
        try:
            with db.begin_nested():
                db.add(KnowledgeMonitorState(id=1, paused=False))
        except IntegrityError:
            pass
        row = db.get(KnowledgeMonitorState, 1, with_for_update=lock or None, populate_existing=True)
    return row


def _next_ref(db: Session) -> str:
    monitor_row(db, lock=True)  # serialises reference numbers across processes
    refs = [r for (r,) in db.query(KnowledgeUpdate.ref).all()]
    numbers = [int(r.rsplit("-", 1)[-1]) for r in refs if r.rsplit("-", 1)[-1].isdigit()]
    return f"BRIM-UPD-{(max(numbers) if numbers else 0) + 1:04d}"


def _extract_text(filename: str, data: bytes) -> str:
    from backend.app.services.document_extractor import extract_document
    try:
        result = extract_document(filename, data)
    except Exception as exc:
        logger.warning("[KI] Could not read detected content (%s)", type(exc).__name__)
        raise PipelineError("CONTENT_UNREADABLE") from None
    return str(result.get("text") or "")


def _identifier_set(update: Optional[KnowledgeUpdate]) -> set:
    if update is None:
        return set()
    return {i["identifier"] for i in (update.analysis or {}).get("identifiers", [])}


def register_item(db: Session, source: KnowledgeSource, item: sources.FetchedItem,
                  actor_id: Optional[str] = None) -> Tuple[Optional[KnowledgeUpdate], str]:
    """Records one detected item. Returns (update, outcome): outcome "unchanged" (this exact revision is already
    known: no new record, notification or embedding), "duplicate", "irrelevant" or "proposed". Commits."""
    if not sources.may(source, "discover"):
        raise PipelineError("SOURCE_NOT_AUTHORIZED")
    if len(item.data) == 0:
        raise PipelineError("EMPTY_CONTENT")
    if len(item.data) > settings.KI_MAX_CONTENT_BYTES:
        raise PipelineError("CONTENT_TOO_LARGE")
    text = _extract_text(item.filename, item.data)
    if not an.normalised_text(text):
        raise PipelineError("EMPTY_CONTENT")
    fingerprint = an.fingerprint_of(text)
    sources.remember_fetch(source, item, fingerprint)
    known = db.query(KnowledgeUpdate).filter(KnowledgeUpdate.source_id == source.id,
                                             KnowledgeUpdate.item_key == item.item_key,
                                             KnowledgeUpdate.fingerprint == fingerprint).first()
    if known is not None:
        db.commit()
        return known, "unchanged"

    # HTML is stored as its extracted text (the ingestion pipeline reads text, not markup); other formats as-is.
    stored_name, stored = item.filename, item.data
    if item.filename.lower().endswith((".html", ".htm")):
        stored_name, stored = item.filename.rsplit(".", 1)[0] + ".txt", text.encode("utf-8")
    content_sha = hashlib.sha256(stored).hexdigest()
    duplicate = (db.query(Document.id).filter(Document.file_hash == content_sha).first() is not None
                 or db.query(KnowledgeUpdate.id).filter(KnowledgeUpdate.fingerprint == fingerprint).first() is not None)
    previous = (db.query(KnowledgeUpdate).filter(KnowledgeUpdate.source_id == source.id,
                                                 KnowledgeUpdate.item_key == item.item_key)
                .order_by(KnowledgeUpdate.detected_at.desc()).first())
    result = an.analyse(text, item.filename, item.title, source_product=source.product_category,
                        source_release=item.release)
    classification = an.classify(result, duplicate_of_existing=duplicate, has_previous_revision=previous is not None,
                                 relevance_min=settings.KI_RELEVANCE_MIN)
    changed_ids = sorted(_identifier_set_from(result) - _identifier_set(previous)) if previous else []
    findings = result.to_json()
    findings["release_source"] = "source" if item.release else ("detected" if result.release else None)
    findings["fetch"] = {k: v for k, v in (item.meta or {}).items() if k in ("last_modified", "content_type")}
    findings["changed_identifiers"] = changed_ids
    now = utcnow()
    proposed = classification not in an.NOT_PROPOSED
    update = KnowledgeUpdate(
        ref=_next_ref(db), source_id=source.id, item_key=item.item_key[:1000], fingerprint=fingerprint,
        content_sha256=content_sha, filename=stored_name[:255], title=(item.title or stored_name)[:500],
        canonical_url=item.canonical_url, published_at=item.published_at, detected_at=now,
        sap_product=source.product_category, sap_modules=result.modules, sap_release=result.release,
        classification=classification, relevance=result.relevance, analysis=findings,
        summary=an.summarise(result, classification, title=item.title or stored_name,
                             previous_title=previous.title if previous else None, changed_identifiers=changed_ids),
        requires_expert=result.requires_expert,
        state=states.PENDING_APPROVAL if proposed else states.DISCOVERED, state_changed_at=now,
        expires_at=now + timedelta(hours=max(1, settings.KI_APPROVAL_EXPIRY_HOURS)) if proposed else None,
        previous_update_id=previous.id if previous else None, evaluation={}, progress=0, attempts=0)
    try:
        with db.begin_nested():
            db.add(update)
            db.flush()
    except IntegrityError:
        db.rollback()  # another process recorded the same revision a moment ago
        return None, "unchanged"
    folder = staging_dir() / update.id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / Path(stored_name).name
    path.write_bytes(stored)
    update.content_path = str(path)
    states.record_initial(db, update, {"classification": classification, "actor": actor_id})
    if proposed and previous is not None and previous.state in (*states.AWAITING_DECISION, *states.IN_FLIGHT):
        # A newer revision replaces a proposal that was not published yet: the old approval does not carry over.
        states.transition(db, previous, states.SUPERSEDED, detail={"replaced_by": update.ref})
        previous.superseded_by_id = update.id
        notify.announce_outcome(db, previous, source, "superseded",
                                f"The source changed; {update.ref} needs its own approval.")
    if proposed:
        notify.announce_pending(db, update, source)
    source.last_change_at = now
    db.commit()
    outcome = "proposed" if proposed else classification.lower()
    logger.info("[KI] %s recorded from source %s: %s", update.ref, source.key, outcome)
    return update, outcome


def _identifier_set_from(result: an.Analysis) -> set:
    return {i["identifier"] for i in result.identifiers}


# ---- processing ---------------------------------------------------------------------------------------------------

def _fail(db: Session, update: KnowledgeUpdate, code: str, detail: str = "",
          recorded: Optional[Dict[str, Any]] = None) -> None:
    """`recorded` goes into the FAILED event: what the failure details need after the staging is removed."""
    update.error_code = code
    states.transition(db, update, states.FAILED, detail={"error": code, **(recorded or {})})
    source = db.get(KnowledgeSource, update.source_id)
    notify.announce_outcome(db, update, source, "failed",
                            detail or f"Processing stopped ({code}). The active knowledge base is unchanged.")


def _stored_bytes(update: KnowledgeUpdate) -> bytes:
    path = Path(update.content_path or "")
    if not update.content_path or not path.is_file():
        raise PipelineError("STAGED_CONTENT_MISSING")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != update.content_sha256:
        raise PipelineError("INTEGRITY_CHECK_FAILED")
    return data


def start_processing(db: Session, update_id: str) -> str:
    """APPROVED -> PROCESSING: revalidates the source and the revision, registers the staged document and queues it
    for the existing ingestion worker. Returns the resulting state. Commits."""
    update = states.lock_update(db, update_id)
    if update is None or update.state != states.APPROVED:
        db.rollback()
        return update.state if update else "missing"
    source = db.get(KnowledgeSource, update.source_id)
    blockers = sources.processing_blockers(source)
    if blockers:
        _fail(db, update, blockers[0])
        db.commit()
        return update.state
    if update.approved_fingerprint != update.fingerprint:
        _fail(db, update, "APPROVAL_NOT_FOR_THIS_REVISION")
        db.commit()
        return update.state
    if source.access_mechanism == sources.HTTP_DOCUMENT and update.canonical_url:
        # The administrator approved one revision: confirm the source still serves exactly that revision.
        try:
            current = sources.fetch_http_document(source, update.canonical_url, conditional=False)
        except Exception:
            current = None
        if current is None:
            update.attempts = int(update.attempts or 0) + 1
            if update.attempts >= 5:
                _fail(db, update, "SOURCE_UNAVAILABLE")
            else:
                update.error_code = "SOURCE_UNAVAILABLE_RETRYING"
            db.commit()
            return update.state
        current_fp = an.fingerprint_of(_extract_text(current.filename, current.data))
        if current_fp != update.approved_fingerprint:
            update_id_ = update.id
            states.transition(db, update, states.SUPERSEDED, detail={"reason": "source changed after approval"})
            notify.announce_outcome(db, update, source, "superseded",
                                    "The source changed after approval. The new revision needs a fresh approval.")
            db.commit()
            register_item(db, source, current)
            return db.get(KnowledgeUpdate, update_id_).state
    try:
        data = _stored_bytes(update)
    except PipelineError as exc:
        _fail(db, update, exc.code)
        db.commit()
        return update.state
    states.transition(db, update, states.PROCESSING, detail={"step": "registering document"})
    update.progress = 10
    update.error_code = None
    db.commit()  # claimed: a restart from here resumes in advance_processing()
    return _register_document(db, update.id, data)


def _register_document(db: Session, update_id: str, data: bytes) -> str:
    from backend.app.ingestion import task_queue
    from backend.app.services.document_processing_service import document_processing_service
    update = db.get(KnowledgeUpdate, update_id)
    source = db.get(KnowledgeSource, update.source_id)
    try:
        info = document_processing_service.register_uploaded_file(
            filename=update.filename, file_bytes=data, db=db,
            relative_path=f"{UPLOAD_FOLDER}/{update.ref}/{update.filename}")  # folder = all but the file name
    except Exception as exc:
        db.rollback()
        update = states.lock_update(db, update_id)
        _fail(db, update, "DOCUMENT_REGISTRATION_FAILED", f"Registration failed ({type(exc).__name__}).")
        db.commit()
        return update.state
    update = states.lock_update(db, update_id)
    document = db.get(Document, info["id"])
    if info.get("result") in ("duplicate", "requeued") and not (document.source_path or "").startswith(
            f"{UPLOAD_FOLDER}/{update.ref}/"):
        _fail(db, update, "DUPLICATE_CONTENT", "The same content is already in the knowledge base.")
        db.commit()
        return update.state
    document.kb_state = STAGED
    document.allowed_groups = sources.document_groups(source)
    document.source_tier = "official_sap" if sources.authorized(source) else "unreviewed"
    update.document_id = document.id
    update.progress = 20
    db.commit()
    # A private job of its own: the Ingestion page never shows, pauses or cancels it, and no upload joins it.
    task_queue.enqueue(db, [document.id], private=True)
    _wake_ingestion()
    return states.PROCESSING


def _wake_ingestion() -> None:
    try:
        from backend.app.ingestion.worker import ensure_embedded_worker
        if settings.INGESTION_WORKER_MODE == "embedded":
            worker = ensure_embedded_worker()
            if worker is not None:
                worker.wake()
    except Exception:
        pass  # the external worker polls the queue on its own


def advance_processing(db: Session) -> List[str]:
    """Moves PROCESSING updates on as their ingestion tasks finish. Returns the refs that reached VALIDATING."""
    from backend.app.ingestion import task_queue
    ready, failed = [], []
    for (update_id,) in db.query(KnowledgeUpdate.id).filter(KnowledgeUpdate.state == states.PROCESSING).all():
        update = states.lock_update(db, update_id)
        if update is None or update.state != states.PROCESSING:
            db.rollback()
            continue
        if update.document_id is None:
            # Interrupted between claiming and registering the document (restart): finish that step now.
            if update.state_changed_at < utcnow() - timedelta(minutes=1):
                db.commit()
                try:
                    _register_document(db, update.id, _stored_bytes(update))
                except PipelineError as exc:
                    update = states.lock_update(db, update_id)
                    _fail(db, update, exc.code)
                    db.commit()
            else:
                db.rollback()
            continue
        task = (db.query(IngestionTask).filter(IngestionTask.document_id == update.document_id)
                .order_by(IngestionTask.enqueued_at.desc()).first())
        document = db.get(Document, update.document_id)
        if task is None:
            db.commit()
            task_queue.enqueue(db, [update.document_id], private=True)
            continue
        if task.status == TASK_COMPLETED and document is not None and document.status == "completed":
            states.transition(db, update, states.VALIDATING, detail={"chunks": task.chunks_indexed})
            update.progress = 75
            _prepare_evaluation(db, update)
            ready.append(update.ref)
        elif task.status in (TASK_FAILED, TASK_CANCELLED):
            _fail(db, update, f"INGESTION_{task.status.upper()}",
                  f"Ingestion ended with status {task.status} ({task.error_code or 'no code'}).",
                  recorded={"ingestion_error_code": task.error_code})
            failed.append(update.id)
        else:
            update.progress = 20 + int(0.5 * min(100, task_queue._pct(task)))
        db.commit()
    for update_id in failed:
        staging.discard(db, update_id, "ingestion_failed")
    return ready


def _prepare_evaluation(db: Session, update: KnowledgeUpdate) -> None:
    """Right after chunking: the document's profile and evaluation questions, stored for the administrator. A failure
    here only loses the early preview; validation builds them again."""
    try:
        with db.begin_nested():
            retrieval_eval.prepare(db, update)
    except Exception as exc:
        logger.warning("[KI] Evaluation questions of %s could not be prepared (%s)", update.ref, type(exc).__name__)


# ---- validation ---------------------------------------------------------------------------------------------------

def _check(name: str, passed: Optional[bool], mandatory: bool, detail: Any = None) -> Dict[str, Any]:
    return {"name": name, "passed": passed, "mandatory": mandatory, "detail": detail}


def _profile_key() -> str:
    return settings.RAG_DENSE_EMBEDDING_PROFILE


def _vector_check(db: Session, chunk_ids: List[str]) -> Dict[str, Any]:
    from backend.app.services.embedding_profiles import get_profile
    from backend.app.services.embedding_service import embedding_service
    profile = get_profile(_profile_key())
    total = len(chunk_ids)
    base_ok = db.query(func.count(DocumentChunk.id)).filter(
        DocumentChunk.id.in_(chunk_ids), DocumentChunk.embedding_version == embedding_service.embedding_version).scalar()
    profile_ok = total if profile.key == "minilm" else db.query(func.count(ChunkEmbedding.id)).filter(
        ChunkEmbedding.chunk_id.in_(chunk_ids), ChunkEmbedding.embedding_key == profile.key,
        ChunkEmbedding.model_name == profile.model, ChunkEmbedding.dimensions == profile.dimensions,
        ChunkEmbedding.embedding_version == profile.version).scalar()
    return _check("vector_compatibility", total > 0 and base_ok == total and profile_ok == total, True,
                  {"chunks": total, "base_vectors": int(base_ok or 0), "profile": profile.key,
                   "profile_model": profile.model, "profile_dimensions": profile.dimensions,
                   "profile_vectors": int(profile_ok or 0)})


def validate(db: Session, update_id: str) -> str:
    """VALIDATING -> PUBLISHED | QUARANTINED | FAILED. Every mandatory check must pass to publish. Commits."""
    update = db.get(KnowledgeUpdate, update_id)
    if update is None or update.state != states.VALIDATING:
        return update.state if update else "missing"
    source = db.get(KnowledgeSource, update.source_id)
    document = db.get(Document, update.document_id) if update.document_id else None
    findings = update.analysis or {}
    checks = []
    blockers = sources.processing_blockers(source)
    checks.append(_check("source_authorization", not blockers, True, blockers or "authorized"))
    checks.append(_check("content_integrity", bool(document and document.file_hash == update.content_sha256), True))
    # Publication must not add a second production copy (e.g. the same file uploaded to Documents meanwhile).
    in_kb = (db.query(Document.id).filter(Document.file_hash == update.content_sha256, in_production(),
                                          Document.id != update.document_id).count() if document else 0)
    checks.append(_check("not_in_production", in_kb == 0, True, {"production_copies": in_kb}))
    checks.append(_check("brim_relevance", update.relevance >= settings.KI_RELEVANCE_MIN, True,
                         round(update.relevance, 3)))
    chunks = retrieval_eval.runner.chunk_views(db, update.document_id) if document else []
    chunk_ids = [c.id for c in chunks]
    checks.append(_check("chunks_indexed", bool(chunk_ids), True, len(chunk_ids)))
    checks.append(_vector_check(db, chunk_ids) if chunk_ids else _check("vector_compatibility", False, True))
    expected_groups = sorted(sources.document_groups(source))
    checks.append(_check("access_control", bool(document and document.kb_state == STAGED
                                                and sorted(document.allowed_groups or []) == expected_groups), True,
                         {"groups": expected_groups}))
    conflicts = findings.get("conflicts") or []
    checks.append(_check("knowledge_conflicts", not conflicts, True, conflicts[:10]))
    unverified = findings.get("unverified_identifiers") or []
    expert_ok = not unverified or bool((update.evaluation or {}).get("expert_confirmed_by"))
    checks.append(_check("technical_identifiers", expert_ok, True,
                         {"unverified": unverified[:20], "expert_confirmed": bool(
                             (update.evaluation or {}).get("expert_confirmed_by"))}))
    report = None
    if chunk_ids and all(c["passed"] for c in checks):
        try:
            check, report = retrieval_eval.evaluate(db, update, chunks)
            checks.append(check)
        except Exception as exc:
            logger.warning("[KI] Retrieval evaluation of %s failed to run (%s)", update.ref, type(exc).__name__)
            checks.append(_check(retrieval_eval.CHECK_NAME, False, True, f"could not run ({type(exc).__name__})"))

    evaluation = dict(update.evaluation or {})
    evaluation.update({"checks": checks, "validated_at": utcnow().isoformat()})
    if report is not None:
        evaluation[retrieval_eval.REPORT_KEY] = report
    failed = [c["name"] for c in checks if c["mandatory"] and c["passed"] is not True]
    update = states.lock_update(db, update_id)
    if update.state != states.VALIDATING:
        db.rollback()
        return update.state
    update.evaluation = evaluation
    if not failed:
        return _publish(db, update, source, document, len(chunk_ids))
    if failed == ["knowledge_conflicts"] or failed == ["technical_identifiers"] or set(failed) == {
            "knowledge_conflicts", "technical_identifiers"}:
        evaluation["quarantine_reason"] = ("CONFLICT_WITH_VERIFIED_KNOWLEDGE" if "knowledge_conflicts" in failed
                                           else "EXPERT_REVIEW_REQUIRED")
        update.evaluation = evaluation
        states.transition(db, update, states.QUARANTINED, detail={"failed": failed})
        update.progress = 100
        notify.announce_outcome(db, update, source, "quarantined",
                                f"Not published: {evaluation['quarantine_reason'].replace('_', ' ').lower()}. "
                                f"The active knowledge base is unchanged.")
    else:
        update.error_code = "VALIDATION_FAILED"
        states.transition(db, update, states.FAILED, detail={"failed": failed})
        update.progress = 100
        notify.announce_outcome(db, update, source, "failed",
                                f"Not published: quality checks failed ({', '.join(failed)}). "
                                f"The active knowledge base is unchanged.")
    db.commit()
    outcome = update.state
    # Not published: the staging document, passages and vectors go; the update and its evaluation stay.
    staging.discard(db, update_id, "quarantined" if outcome == states.QUARANTINED else "validation_failed")
    return outcome


def _publish(db: Session, update: KnowledgeUpdate, source: KnowledgeSource, document: Document,
             chunk_count: int) -> str:
    monitor_row(db, lock=True)  # one publication or rollback at a time, across processes
    retired = None
    previous = db.get(KnowledgeUpdate, update.previous_update_id) if update.previous_update_id else None
    if previous is not None and previous.state == states.PUBLISHED and previous.document_id:
        old_doc = db.get(Document, previous.document_id)
        # Same item, same release (or both unknown): the new revision replaces the old one. A different release is
        # kept side by side, so questions about older SAP environments still find their instructions.
        if old_doc is not None and old_doc.kb_state == ACTIVE and (old_doc.sap_release or None) == (
                (update.sap_release if (update.analysis or {}).get("release_source") == "source"
                 else document.sap_release) or None):
            old_doc.kb_state = SUPERSEDED_DOC
            retired = old_doc
            states.transition(db, previous, states.SUPERSEDED, detail={"replaced_by": update.ref})
            previous.superseded_by_id = update.id
    if (update.analysis or {}).get("release_source") == "source" and update.sap_release:
        document.sap_release = update.sap_release  # the source's statement beats text detection
    document.kb_state = ACTIVE
    number = (db.query(func.max(KnowledgeVersion.number)).scalar() or 0) + 1
    version = KnowledgeVersion(
        number=number, kind="publish", update_id=update.id, document_id=document.id,
        retired_document_id=retired.id if retired else None, source_revision=update.fingerprint,
        sap_modules=list(update.sap_modules or []), approved_by=update.approved_by, approved_via=update.approved_via,
        created_by="system", chunks_added=chunk_count,
        chunks_retired=(db.query(func.count(DocumentChunk.id)).filter(DocumentChunk.document_id == retired.id).scalar()
                        if retired else 0),
        evaluation=update.evaluation)
    db.add(version)
    db.flush()
    update.version_id = version.id
    update.progress = 100
    states.transition(db, update, states.PUBLISHED, detail={"version": number})
    notify.announce_outcome(db, update, source, "published",
                            f"Published as knowledge version {number}: {chunk_count} passages added"
                            + (f", previous revision {previous.ref} retired." if retired else "."))
    db.commit()
    _refresh_retrieval()
    logger.info("[KI] %s published as knowledge version %d", update.ref, number)
    return states.PUBLISHED


def _refresh_retrieval() -> None:
    try:
        from backend.app.services.retrieval_service import retrieval_service
        retrieval_service.invalidate_cache(rewarm_delay=0.0)
    except Exception as exc:
        logger.warning("[KI] Retrieval cache refresh failed (%s); it refreshes on its next check", type(exc).__name__)


def rollback(db: Session, version_id: str, user) -> KnowledgeVersion:
    """Takes a published update out of retrieval and restores the document it replaced. Commits."""
    if user is None or not user.is_admin or not user.is_active:
        raise PipelineError("NOT_AUTHORIZED")
    monitor_row(db, lock=True)
    version = db.get(KnowledgeVersion, version_id, with_for_update=True, populate_existing=True)
    if version is None or version.kind != "publish":
        db.rollback()
        raise PipelineError("VERSION_NOT_FOUND")
    if version.rolled_back_at is not None:
        db.rollback()
        raise PipelineError("ALREADY_ROLLED_BACK")
    update = states.lock_update(db, version.update_id) if version.update_id else None
    if update is None or update.state != states.PUBLISHED:
        db.rollback()
        raise PipelineError("UPDATE_NOT_PUBLISHED")
    document = db.get(Document, version.document_id)
    if document is not None:
        document.kb_state = ROLLED_BACK_DOC
    restored = db.get(Document, version.retired_document_id) if version.retired_document_id else None
    if restored is not None and restored.kb_state == SUPERSEDED_DOC:
        restored.kb_state = ACTIVE
        # The update that published the restored document is published again (it was superseded by this one).
        previous = (db.query(KnowledgeUpdate).filter(KnowledgeUpdate.document_id == restored.id,
                                                     KnowledgeUpdate.state == states.SUPERSEDED,
                                                     KnowledgeUpdate.superseded_by_id == update.id)
                    .with_for_update().first())
        if previous is not None:
            states.transition(db, previous, states.PUBLISHED, actor_type="user", actor_id=user.id,
                              channel="dashboard", detail={"restored_by_rollback_of": update.ref})
            previous.superseded_by_id = None
    elif restored is not None and restored.kb_state != ACTIVE:
        restored = None  # not a retired revision of this one: nothing is restored
    now = utcnow()
    version.rolled_back_at = now
    number = (db.query(func.max(KnowledgeVersion.number)).scalar() or 0) + 1
    entry = KnowledgeVersion(number=number, kind="rollback", update_id=update.id,
                             document_id=restored.id if restored else None,
                             retired_document_id=document.id if document else None,
                             source_revision=update.fingerprint, sap_modules=list(update.sap_modules or []),
                             created_by=user.id, chunks_added=0, chunks_retired=version.chunks_added,
                             evaluation={"rolled_back_version": version.number})
    db.add(entry)
    states.transition(db, update, states.ROLLED_BACK, actor_type="user", actor_id=user.id, channel="dashboard",
                      detail={"version": version.number})
    source = db.get(KnowledgeSource, update.source_id)
    notify.announce_outcome(db, update, source, "rolled_back",
                            f"Knowledge version {version.number} was rolled back (now version {number})."
                            + (" The previous revision is active again." if restored is not None else ""))
    db.commit()
    _refresh_retrieval()
    audit_log.record("knowledge_rollback", actor_id=user.id, actor_type="user", target=update.ref,
                     details={"version": version.number, "new_version": number})
    return entry


# ---- housekeeping -------------------------------------------------------------------------------------------------

def expire_and_remind(db: Session) -> None:
    now = utcnow()
    for update in db.query(KnowledgeUpdate).filter(KnowledgeUpdate.state.in_(states.AWAITING_DECISION)).all():
        locked = states.lock_update(db, update.id)
        if locked is None or locked.state not in states.AWAITING_DECISION:
            db.rollback()
            continue
        source = db.get(KnowledgeSource, locked.source_id)
        if locked.expires_at and locked.expires_at <= now:
            states.transition(db, locked, states.EXPIRED, detail={"reason": "approval window ended"})
            notify.announce_outcome(db, locked, source, "expired", "No decision was taken in time; nothing changed.")
        elif settings.KI_REMINDER_HOURS > 0 and locked.state == states.PENDING_APPROVAL:
            last = locked.last_reminded_at or locked.detected_at
            if last <= now - timedelta(hours=settings.KI_REMINDER_HOURS):
                slot = int((now - locked.detected_at).total_seconds() // (3600 * settings.KI_REMINDER_HOURS))
                for recipient in notify.admin_recipients():
                    notify.queue_email(db, dedupe_key=f"remind:{locked.id}:{slot}:{recipient}", kind="reminder",
                                       recipient=recipient, update_id=locked.id,
                                       subject=f"[RevClyra] Reminder: {locked.ref} awaits your decision",
                                       body=notify.status_text(locked, source, details=True)
                                       + "\nTo decide by email, reply to the original approval email.\n")
                locked.last_reminded_at = now
        db.commit()


def recover_stuck(db: Session) -> None:
    """VALIDATING rows left by a crash are validated again (validation is repeatable, publication is guarded by
    the state check under the row lock, so a second run can never publish twice)."""
    cutoff = utcnow() - timedelta(minutes=_STUCK_MINUTES)
    for (update_id,) in db.query(KnowledgeUpdate.id).filter(KnowledgeUpdate.state == states.VALIDATING,
                                                           KnowledgeUpdate.updated_at < cutoff).all():
        validate(db, update_id)


def discard_staging_copy(update: KnowledgeUpdate) -> None:
    if update.content_path:
        shutil.rmtree(Path(update.content_path).parent, ignore_errors=True)
