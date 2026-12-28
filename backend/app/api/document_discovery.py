import json
import logging
import hashlib
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from backend.app.services.llm_resources.streaming import scope_bound
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.models.document_discovery import DocumentDiscoverySession
from backend.app.models.message import Message
from backend.app.models.user import User
from backend.app.models.uploaded_attachment import UploadedAttachment
from backend.app.schemas.document_discovery import (DiscoveryAnswerBatch, DiscoveryGenerateRequest,
    DiscoveryRegenerateSectionRequest, DiscoverySessionView, DiscoveryStart, RfpIntentCheck, RfpIntentResult)
from backend.app.security.auth import get_current_user
from backend.app.api.chats import verify_chat_ownership
from backend.app.services import document_discovery as discovery
from backend.app.services.capacity import answer_capacity
from backend.app.services.chat_titles import name_chat_from_first_question
from backend.app.services import rfp_generation_service, rfp_intent_classifier, rfp_source, token_wallet

router = APIRouter(prefix="/document-discovery", tags=["Document discovery"])
logger = logging.getLogger(__name__)


def _require_enabled():
    if not settings.DOCUMENT_DISCOVERY_ENABLED:
        raise HTTPException(status_code=404, detail="Document discovery is not available")


def _requirements(row):
    raw = json.loads(row.requirements_json or "{}")
    values = raw.get("values", raw)
    if "timeline" in values and not discovery.supported_timeline(values["timeline"]):
        values = {key: value for key, value in values.items() if key != "timeline"}
    return discovery.validate_requirements(values), raw.get("metadata", {})


def _answers(row):
    raw = json.loads(row.answers_json or "{}")
    return raw.get("values", raw), raw.get("asked_questions", [])


def _answer_submission_key(version: int, answers: dict) -> str:
    canonical = json.dumps(answers, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"{version}:{digest}"


def _question_batch_id(session_id: str, round_number: int, questions: list[dict]) -> str:
    question_ids = [str(item.get("id", "")) for item in questions]
    digest = hashlib.sha256(json.dumps(question_ids, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
    return f"{session_id}:{round_number}:{digest}" if questions else ""


def _view(row: DocumentDiscoverySession) -> dict:
    requirements, metadata = _requirements(row)
    answers_envelope = json.loads(row.answers_json or "{}")
    answers, _ = _answers(row)
    generation = json.loads(getattr(row, "generation_json", "{}") or "{}")
    progress = generation.get("progress") or None
    if progress:
        progress = {key: progress.get(key) for key in ("stage", "completed", "total", "active_section_id", "message") if key in progress}
    safe_sections = [{"id": section.get("id"), "title": section.get("title"), "status": section.get("status"),
                      "technical": section.get("technical", False), "requirement_ids": section.get("requirement_ids", [])}
                     for section in generation.get("sections", {}).values()]
    report = generation.get("quality_report")
    safe_report = None
    if report:
        safe_report = {name: {key: report[name][key] for key in keys if key in report[name]}
                       for name, keys in {
                           "technical_evidence": ("status", "technical_sections", "verified_sections"),
                           "requirement_coverage": ("status", "counts", "total", "detailed"),
                           "requirement_preservation": ("status", "recorded"),
                           "citation_validity": ("status", "references"),
                           "mandatory_sections": ("status", "missing"),
                           "internal_consistency": ("status",),
                           "readability": ("status",),
                           "formatting": ("status",),
                           "export": ("status", "word", "workbook"),
                           "procurement_matrices": ("status", "requirements", "acceptance_entries", "proposed_evaluation_total"),
                       }.items() if isinstance(report.get(name), dict)}
        if "document_status" in report:
            safe_report["document_status"] = report["document_status"]
    traceability = [{key: row[key] for key in ("requirement_id", "approved_requirement", "document_section",
                    "section_id", "coverage_status", "relevant_content", "remaining_gap", "detailed_requirement_ids",
                    "acceptance_ids", "procurement_coverage", "vendor_response") if key in row}
                    for row in generation.get("traceability_matrix", [])]
    blocked = discovery.unresolved_critical(requirements) + [
        item["requirement_key"] for item in metadata.get("ambiguities", [])
        if item.get("requirement_key") in discovery.REQUIREMENT_CATALOG
        and discovery.REQUIREMENT_CATALOG[item["requirement_key"]][1]
    ]
    return DiscoverySessionView(
        id=row.id, chat_id=row.chat_id, document_type=row.document_type, initial_request=row.initial_request, status=row.status,
        message_id=getattr(row, "message_id", None), requirements=requirements,
        assumptions=metadata.get("assumptions", []), ambiguities=metadata.get("ambiguities", []),
        conflicts=metadata.get("conflicts", []), questions=json.loads(row.questions_json or "[]"), answers=answers,
        active_question_batch_id=answers_envelope.get("active_question_batch_id") or None,
        completed_question_batch_ids=answers_envelope.get("completed_question_batch_ids", []),
        unresolved_critical=list(dict.fromkeys(blocked)), version=row.version,
        approved_at=row.approved_at.isoformat() if row.approved_at else None,
        generation_status=generation.get("state"), generation_progress=progress, generation_sections=safe_sections,
        traceability_matrix=traceability, quality_report=safe_report,
        generated_message_id=generation.get("generated_message_id"),
    ).model_dump()


def _owned(session_id: str, user: User, db: Session, lock: bool = False) -> DocumentDiscoverySession:
    query = db.query(DocumentDiscoverySession).filter(
        DocumentDiscoverySession.id == session_id, DocumentDiscoverySession.user_id == user.id
    )
    if lock:
        query = query.with_for_update()
    row = query.first()
    if row is None:
        raise HTTPException(status_code=404, detail="Discovery session not found")
    return row


def _context(db: Session, chat_id: str):
    messages = db.query(Message).filter(Message.chat_id == chat_id).order_by(Message.created_at.desc()).limit(20).all()
    messages.reverse()
    history = []
    for message in messages:
        if message.role not in ("user", "assistant"):
            continue
        history.append({"role": message.role, "content": (message.content or "")[:6000]})
    return history, _chat_documents(db, chat_id)


def _chat_documents(db: Session, chat_id: str) -> list:
    """Every document attached in this chat, whole, however many answer rounds followed it: the RFP is built from all
    of it (rfp_source, discovery.analyze)."""
    documents, seen = [], set()
    rows = (db.query(UploadedAttachment).join(Message, UploadedAttachment.message_id == Message.id)
            .filter(Message.chat_id == chat_id, Message.role == "user").order_by(Message.created_at).all())
    for attachment in rows:
        key = (attachment.name, attachment.extracted_text)
        if attachment.extracted_text and key not in seen:
            seen.add(key)
            documents.append({"name": attachment.name[:200], "text": attachment.extracted_text,
                              "file_type": attachment.file_type})
    return documents


METADATA_KEYS = ("assumptions", "ambiguities", "conflicts", "analysed_documents")


def _metadata(result: dict) -> dict:
    return {key: result.get(key, []) for key in METADATA_KEYS}


def _answer_text(value):
    if value is None or value == "Skip":
        return "Skipped"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    if isinstance(value, dict):
        return "; ".join(f"{key}: {item}" for key, item in value.items())
    return str(value)


def _run_analysis(row, db, requirements, values, metadata, asked, attachments=None):
    history, context_attachments = _context(db, row.chat_id)
    direct_attachments = [
        {"name": item.name[:200], "text": item.text, "file_type": getattr(item, "file_type", None)}
        for item in (attachments or [])
        if item.text.strip()
    ]
    combined_attachments = list(context_attachments)
    seen = {(item["name"], item["text"]) for item in combined_attachments}
    for item in direct_attachments:
        key = (item["name"], item["text"])
        if key not in seen:
            combined_attachments.append(item)
            seen.add(key)
    try:
        reqs, result = discovery.analyze(row.initial_request, history=history, attachments=combined_attachments,
            requirements=requirements, values=values, metadata=metadata, asked=asked, session_id=row.id)
    except discovery.DiscoveryAnalysisError as exc:
        raise HTTPException(status_code=503, detail="RFP analysis is temporarily unavailable. Your answers were not saved; please retry.") from exc
    return reqs, result


@router.post("/intent", response_model=RfpIntentResult)
def check_rfp_intent(body: RfpIntentCheck, current_user: User = Depends(get_current_user)):
    """Whether a message the chat page's rules could not decide asks for a new RFP; the same decision as below."""
    if not settings.DOCUMENT_DISCOVERY_ENABLED:
        return RfpIntentResult(start_rfp=False)  # the message is answered in the chat, as before
    return RfpIntentResult(start_rfp=rfp_intent_classifier.is_new_rfp_request(body.text))


@router.post("", response_model=DiscoverySessionView, status_code=status.HTTP_201_CREATED)
def start_discovery(body: DiscoveryStart, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_enabled()
    chat = verify_chat_ownership(body.chat_id, current_user.id, db)
    # Before the chat row is locked: the decision may need the LLM (cached from the chat page's /intent check).
    if not rfp_intent_classifier.is_new_rfp_request(body.initial_request):
        raise HTTPException(status_code=422, detail="This request does not clearly ask to create an RFP")
    from backend.app.models.chat import Chat
    db.query(Chat).filter(Chat.id == body.chat_id, Chat.user_id == current_user.id).with_for_update().first()
    existing = db.query(DocumentDiscoverySession).filter(
        DocumentDiscoverySession.chat_id == body.chat_id, DocumentDiscoverySession.user_id == current_user.id,
        DocumentDiscoverySession.status.notin_(["cancelled", "completed"]),
    ).order_by(DocumentDiscoverySession.created_at.desc()).first()
    if existing:
        if body.attachments:
            initial_message = db.query(Message).filter(
                Message.chat_id == body.chat_id,
                Message.role == "user",
                Message.content == body.initial_request,
            ).order_by(Message.created_at.desc()).first()
            if initial_message is not None:
                existing_names = {
                    (item.name, item.extracted_text)
                    for item in getattr(initial_message, "uploaded_attachments", []) or []
                }
                for item in body.attachments:
                    if item.text.strip() and (item.name, item.text) not in existing_names:
                        initial_message.uploaded_attachments.append(UploadedAttachment(
                            name=item.name,
                            file_type=item.file_type or "txt",
                            page_count=item.page_count,
                            extracted_text=item.text,
                        ))
                db.flush()
            requirements, metadata = _requirements(existing)
            values, asked = _answers(existing)
            requirements, result = _run_analysis(
                existing, db, requirements, values, metadata, asked, body.attachments,
            )
            existing.requirements_json = discovery.json_dump({
                "values": requirements,
                "metadata": _metadata(result),
            })
            existing.questions_json = discovery.json_dump(result["questions"])
            answer_envelope = json.loads(existing.answers_json or "{}")
            existing.answers_json = discovery.json_dump({
                **answer_envelope,
                "active_question_batch_id": _question_batch_id(existing.id, answer_envelope.get("round", 1), result["questions"]),
                "asked_questions": list({q.get("id"): q for q in (asked + result["questions"]) if q.get("id")}.values()),
                "round": answer_envelope.get("round", 1),
            })
            existing.status = "awaiting_user_input" if result["questions"] else "requirements_review"
            existing.version += 1
            db.commit()
            db.refresh(existing)
        return _view(existing)
    name_chat_from_first_question(db, chat, body.initial_request)
    row = DocumentDiscoverySession(user_id=current_user.id, chat_id=body.chat_id,
        initial_request=body.initial_request, status="analyzing")
    db.add(row)
    db.flush()
    user_message = Message(chat_id=body.chat_id, role="user", content=body.initial_request)
    user_message.uploaded_attachments = [
        UploadedAttachment(
            name=item.name,
            file_type=item.file_type or "txt",
            page_count=item.page_count,
            extracted_text=item.text,
        )
        for item in (body.attachments or [])
        if item.text.strip()
    ]
    db.add(user_message)
    try:
        requirements, result = _run_analysis(row, db, {}, {}, {}, [], body.attachments)
    except Exception:
        db.rollback()
        raise
    row.requirements_json = discovery.json_dump({"values": requirements, "metadata": _metadata(result)})
    row.questions_json = discovery.json_dump(result["questions"])
    row.answers_json = discovery.json_dump({"values": {}, "asked_questions": result["questions"], "round": 1,
        "active_question_batch_id": _question_batch_id(row.id, 1, result["questions"]), "completed_question_batch_ids": []})
    row.status = "awaiting_user_input" if result["questions"] else "requirements_review"
    logger.info("RFP discovery session started session=%s state=%s questions=%d", row.id, row.status, len(result["questions"]))
    db.commit()
    db.refresh(row)
    view = _view(row)
    view["message_id"] = user_message.id
    return view


@router.get("/{session_id}", response_model=DiscoverySessionView)
def get_discovery(session_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_enabled()
    return _view(_owned(session_id, current_user, db))


@router.get("/{session_id}/verification")
def get_internal_verification(session_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_enabled()
    row = _owned(session_id, current_user, db)
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Internal verification requires administrator access.")
    generation = json.loads(row.generation_json or "{}")
    if not generation.get("quality_report"):
        raise HTTPException(status_code=404, detail="No verification report is available.")
    return {"quality_report": generation["quality_report"], "traceability": generation.get("traceability_matrix", []),
            "procurement": generation.get("procurement")}


@router.get("/chat/{chat_id}/active", response_model=DiscoverySessionView | None)
def get_active_discovery(chat_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_enabled()
    verify_chat_ownership(chat_id, current_user.id, db)
    row = db.query(DocumentDiscoverySession).filter(
        DocumentDiscoverySession.chat_id == chat_id, DocumentDiscoverySession.user_id == current_user.id,
        DocumentDiscoverySession.status != "cancelled",
    ).order_by(DocumentDiscoverySession.created_at.desc()).first()
    return _view(row) if row else None


@router.post("/{session_id}/answers", response_model=DiscoverySessionView)
def submit_answers(session_id: str, body: DiscoveryAnswerBatch, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_enabled()
    row = _owned(session_id, current_user, db, lock=True)
    submission_key = _answer_submission_key(body.version, body.answers)
    answer_envelope = json.loads(row.answers_json or "{}")
    receipt = (answer_envelope.get("submission_receipts") or {}).get(submission_key)
    if row.version != body.version and receipt:
        view = _view(row)
        view["answer_message_id"] = receipt.get("message_id")
        view["answer_message_content"] = receipt.get("message_content")
        return view
    if row.status not in ("awaiting_user_input", "requirements_review"):
        raise HTTPException(status_code=409, detail="This discovery session is not accepting answers")
    if row.version != body.version:
        raise HTTPException(status_code=409, detail="This questionnaire changed. Reload the latest session before submitting.")
    requirements, metadata = _requirements(row)
    prior_values, asked = _answers(row)
    try:
        new_requirements = discovery.apply_answers(requirements, body.answers)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    values = dict(prior_values)
    values.update(body.answers)
    next_round = answer_envelope.get("round", 1) + 1
    history_questions = asked + json.loads(row.questions_json or "[]")
    history_questions = list({q.get("id"): q for q in history_questions if q.get("id")}.values())
    # Include the incoming answers in context without committing them until analysis succeeds.
    consolidated = "RFP questionnaire answers:\n" + "\n".join(
        f"- {discovery.REQUIREMENT_CATALOG[key][0]}: {_answer_text(value)}"
        for key, value in body.answers.items()
    )
    row.status = "analyzing"
    db.flush()
    answer_message = Message(chat_id=row.chat_id, role="user", content=consolidated)
    db.add(answer_message)
    # Make this pending message visible to context assembly; rollback removes it on errors.
    db.flush()
    try:
        history, attachments = _context(db, row.chat_id)
        new_requirements, result = discovery.analyze(row.initial_request,
            history=history, attachments=attachments,
            requirements=new_requirements, values=values, metadata=metadata, asked=history_questions,
            session_id=row.id)
    except discovery.DiscoveryAnalysisError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail="RFP analysis is temporarily unavailable. Your answers were not saved; please retry.") from exc
    except Exception:
        db.rollback()
        raise
    blocking_findings = any(discovery.REQUIREMENT_CATALOG.get(item.get("requirement_key"), ("", False))[1]
                            for item in result["ambiguities"] + result["conflicts"])
    optional_batch_submitted = any(not discovery.REQUIREMENT_CATALOG[key][1] for key in body.answers)
    if (optional_batch_submitted and not discovery.unresolved_critical(new_requirements) and not blocking_findings):
        if result["questions"]:
            result["assumptions"].append("Unanswered optional details are deferred for vendor response and will be marked TBD.")
        result["questions"] = []
    elif (next_round > discovery.MAX_OPTIONAL_CLARIFICATION_ROUNDS
          and not discovery.unresolved_critical(new_requirements) and not blocking_findings):
        if result["questions"]:
            result["assumptions"].append("Remaining optional details are deferred for vendor response and will be marked TBD.")
        result["questions"] = []
    new_requirements = discovery.validate_requirements(new_requirements)
    follow_up = discovery.targeted_questions(new_requirements, history_questions)
    result["questions"] = (follow_up + [question for question in result["questions"]
        if question["requirement_key"] not in {item["requirement_key"] for item in follow_up}])[:discovery.MAX_QUESTIONS_PER_ROUND]
    new_metadata = {**_metadata(result), "analysed_documents": result.get("analysed_documents",
                                                                          metadata.get("analysed_documents", []))}
    row.requirements_json = discovery.json_dump({"values": new_requirements, "metadata": new_metadata})
    receipts = answer_envelope.get("submission_receipts") or {}
    receipts[submission_key] = {"result_version": row.version + 1, "message_id": answer_message.id,
                                "message_content": consolidated}
    # Keep only the most recent receipts to make the JSON envelope bounded.
    receipts = dict(list(receipts.items())[-5:])
    completed_batches = list(dict.fromkeys(answer_envelope.get("completed_question_batch_ids", [])
        + ([answer_envelope["active_question_batch_id"]] if answer_envelope.get("active_question_batch_id") else [])))
    active_batch = _question_batch_id(row.id, next_round, result["questions"])
    row.answers_json = discovery.json_dump({**answer_envelope, "values": values, "asked_questions": history_questions + result["questions"],
                                            "round": next_round, "active_question_batch_id": active_batch or None,
                                            "completed_question_batch_ids": completed_batches,
                                            "submission_receipts": receipts})
    row.questions_json = discovery.json_dump(result["questions"])
    row.status = "awaiting_user_input" if result["questions"] else "requirements_review"
    row.version += 1
    row.updated_at = datetime.now(timezone.utc)
    db.commit()
    logger.info("RFP discovery answers processed session=%s round=%d state=%s answered_keys=%d next_questions=%d",
                row.id, next_round, row.status,
                len(body.answers), len(result["questions"]))
    db.refresh(row)
    view = _view(row)
    view["answer_message_id"] = answer_message.id
    view["answer_message_content"] = consolidated
    return view


@router.post("/{session_id}/approve", response_model=DiscoverySessionView)
def approve_requirements(session_id: str, version: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_enabled()
    row = _owned(session_id, current_user, db, lock=True)
    if row.version != version:
        raise HTTPException(status_code=409, detail="Requirements changed. Review the latest version before approval.")
    requirements, metadata = _requirements(row)
    missing = discovery.unresolved_critical(requirements)
    blocking_ambiguities = [item.get("requirement_key") for item in metadata.get("ambiguities", [])
                            if item.get("requirement_key") in discovery.REQUIREMENT_CATALOG
                            and discovery.REQUIREMENT_CATALOG[item["requirement_key"]][1]]
    if missing or metadata.get("conflicts") or blocking_ambiguities:
        raise HTTPException(status_code=409, detail={"message": "Resolve critical requirements and conflicts before approval", "requirements": missing})
    if row.status not in ("requirements_review", "awaiting_approval"):
        raise HTTPException(status_code=409, detail="Requirements are not ready for approval")
    if row.approved_snapshot_json:
        if rfp_generation_service.snapshot_digest(row.approved_snapshot_json) != row.approved_snapshot_sha256:
            raise HTTPException(status_code=409, detail="The approved requirements snapshot failed its integrity check")
        return _view(row)
    # The customer's documents, whole and in their wording, are the RFP's requirements baseline (Workflow 2).
    register = rfp_source.build_register(_chat_documents(db, row.chat_id))
    snapshot = {
        "schema_version": 3,
        "review_version": version,
        "approved_at": datetime.now(timezone.utc).isoformat(),
        "approved_by": current_user.id,
        "initial_request": row.initial_request,
        "requirements": {key: {**(item if isinstance(item, dict) else {"value": item}),
                                "approval_status": ("approved" if isinstance(item, dict) and
                                    item.get("confirmation") in {"explicit", "user_confirmed"} else "not_approved")}
                         for key, item in requirements.items()},
        "assumptions": metadata.get("assumptions", []),
        "ambiguities": metadata.get("ambiguities", []),
        "conflicts": metadata.get("conflicts", []),
    }
    if register["documents"]:
        snapshot["source_documents"] = register
    revision_of = json.loads(row.answers_json or "{}").get("revision_of")
    if revision_of:
        snapshot["revision_of"] = revision_of
    row.approved_snapshot_json = rfp_generation_service.canonical_json(snapshot)
    row.approved_snapshot_sha256 = rfp_generation_service.snapshot_digest(row.approved_snapshot_json)
    row.generation_json = discovery.json_dump({"state": "approved", "sections": {}, "progress": {"stage": "approved", "completed": 0, "total": 0, "message": "Approved requirements are ready for RFP generation."}})
    row.status = "awaiting_approval"
    row.approved_at = datetime.now(timezone.utc)
    row.version += 1
    row.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(row)
    return _view(row)


@router.post("/{session_id}/revise", response_model=DiscoverySessionView, status_code=status.HTTP_201_CREATED)
def revise_requirements(session_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_enabled()
    source = _owned(session_id, current_user, db, lock=True)
    if source.status not in {"awaiting_approval", "completed", "generation_failed"} or not source.approved_snapshot_json:
        raise HTTPException(status_code=409, detail="Only approved requirements can start a new revision.")
    digest = rfp_generation_service.snapshot_digest(source.approved_snapshot_json)
    if digest != source.approved_snapshot_sha256:
        raise HTTPException(status_code=409, detail="The approved requirements snapshot failed its integrity check.")
    from backend.app.models.chat import Chat
    db.query(Chat).filter(Chat.id == source.chat_id, Chat.user_id == current_user.id).with_for_update().first()
    active = db.query(DocumentDiscoverySession).filter(
        DocumentDiscoverySession.chat_id == source.chat_id, DocumentDiscoverySession.user_id == current_user.id,
        DocumentDiscoverySession.id != source.id,
        DocumentDiscoverySession.status.notin_(["cancelled", "completed"]),
    ).first()
    if active:
        if json.loads(active.answers_json or "{}").get("revision_of", {}).get("session_id") == source.id:
            return _view(active)
        raise HTTPException(status_code=409, detail="This chat already has an active RFP review.")
    original = json.loads(source.approved_snapshot_json)
    snapshot_values = original.get("requirements", {})
    source_answers, asked = _answers(source)
    revision = DocumentDiscoverySession(user_id=current_user.id, chat_id=source.chat_id, initial_request=source.initial_request,
        status="requirements_review", version=source.version + 1,
        requirements_json=discovery.json_dump({"values": snapshot_values,
            "metadata": {key: original.get(key, []) for key in ("assumptions", "ambiguities")}}),
        answers_json=discovery.json_dump({"values": source_answers, "asked_questions": asked,
            "revision_of": {"session_id": source.id, "snapshot_sha256": digest}}))
    db.add(revision)
    db.commit()
    db.refresh(revision)
    return _view(revision)


def _begin_generation(row, version: int, current_user: User, db: Session, section_id: Optional[str] = None):
    if row.version != version:
        raise HTTPException(status_code=409, detail="Requirements changed. Reload the latest session before generation.")
    if not row.approved_snapshot_json or rfp_generation_service.snapshot_digest(row.approved_snapshot_json) != row.approved_snapshot_sha256:
        raise HTTPException(status_code=409, detail="Approve the requirements before generation.")
    generation = json.loads(row.generation_json or "{}")
    if generation.get("state") in ("planning", "generating"):
        raise HTTPException(status_code=409, detail="RFP generation is already in progress.")
    if section_id:
        if row.status != "completed" or section_id not in generation.get("sections", {}):
            raise HTTPException(status_code=409, detail="This RFP section cannot be regenerated.")
        assistant = db.query(Message).filter(Message.id == generation.get("generated_message_id"),
            Message.chat_id == row.chat_id, Message.role == "assistant").first()
        if assistant is None:
            raise HTTPException(status_code=404, detail="Generated RFP message not found")
        prompt = f"Regenerate the approved RFP section: {generation['sections'][section_id].get('title', section_id)}"
    else:
        export_failed = row.status == "completed" and generation.get("quality_report", {}).get("export", {}).get("status") in {"failed", "partial"}
        if row.status not in ("awaiting_approval", "generation_failed") and not export_failed:
            raise HTTPException(status_code=409, detail="Approve the requirements before generation.")
        prompt = "Generate the SAP BRIM RFP from the approved requirements."
        assistant_id = generation.get("active_assistant_id")
        assistant = (db.query(Message).filter(Message.id == assistant_id, Message.chat_id == row.chat_id,
                     Message.role == "assistant").first() if assistant_id else None)
        if assistant is None:
            assistant = Message(chat_id=row.chat_id, role="assistant", content="Starting RFP generation…", source_type="rfp_generation")
            db.add(assistant)
    prior_user_id = generation.get("generation_user_message_id") if not section_id and row.status in {"generation_failed", "completed"} else None
    user_message = (db.query(Message).filter(Message.id == prior_user_id, Message.chat_id == row.chat_id,
                    Message.role == "user").first() if prior_user_id else None)
    if user_message is None:
        user_message = Message(chat_id=row.chat_id, role="user", content=prompt)
        db.add(user_message)
    db.flush()
    generation["state"] = "generating"
    generation["generation_user_message_id"] = user_message.id
    generation["active_assistant_id"] = assistant.id
    generation["progress"] = {"stage": "queued", "completed": 0, "total": len(generation.get("sections", {})),
                               "message": "Starting RFP generation…"}
    row.generation_json = rfp_generation_service.canonical_json(generation)
    row.status = "generating"
    row.version += 1
    row.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(user_message)
    db.refresh(assistant)
    return user_message, assistant


def _generation_stream(session_id: str, chat_id: str, owner_id: str, user_message_id: str, assistant_id: str,
                       section_id: Optional[str] = None):
    from backend.app.database import SessionLocal
    from backend.app.services.token_meter import TokenMeter, metered
    from backend.app.api.messages import _charge_tokens

    meter = TokenMeter()
    with SessionLocal() as db:
        session = db.query(DocumentDiscoverySession).filter(DocumentDiscoverySession.id == session_id,
            DocumentDiscoverySession.user_id == owner_id).first()
        snapshot = json.loads(session.approved_snapshot_json or "{}") if session else {}
    yield f"data: {json.dumps({'type': 'user_message', 'message_id': user_message_id})}\n\n"
    yield f"data: {json.dumps({'type': 'status', 'stage': 'generating', 'message': 'Starting section-wise Scholar retrieval…'})}\n\n"
    try:
        events = rfp_generation_service.run_generation(session_id, owner_id, chat_id, assistant_id, section_id)
        for event in metered(events, meter):
            if event.get("type") == "done":
                usage = meter.summary(question="Generate the approved SAP BRIM RFP", answer=event.get("answer", ""),
                                      conversation_chars=len(row_snapshot(snapshot)))
                with SessionLocal() as charge_db:
                    assistant = charge_db.query(Message).filter(Message.id == assistant_id, Message.chat_id == chat_id).first()
                    account = charge_db.query(User).filter(User.id == owner_id).first()
                    if assistant:
                        usage["cost"] = token_wallet.random_cost() if usage["used"] > 0 else 0
                        assistant.tokens_used = usage["used"]
                        assistant.tokens_baseline = usage["baseline"]
                        assistant.tokens_charged = usage["cost"]
                        if account:
                            _charge_tokens(charge_db, account, usage)
                        charge_db.commit()
                event["token_usage"] = usage
                event["token_balance"] = None
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
    except Exception:
        yield f"data: {json.dumps({'type': 'error', 'message': 'RFP generation could not be completed.'})}\n\n"


def row_snapshot(snapshot: dict) -> str:
    return json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))


@router.post("/{session_id}/generate")
@answer_capacity
def generate_approved_rfp(session_id: str, body: DiscoveryGenerateRequest,
                          current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_enabled()
    row = _owned(session_id, current_user, db, lock=True)
    verify_chat_ownership(row.chat_id, current_user.id, db)
    user_message, assistant = _begin_generation(row, body.version, current_user, db)
    return StreamingResponse(scope_bound(_generation_stream(session_id, row.chat_id, current_user.id, user_message.id, assistant.id)),
        media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/{session_id}/generate/sections/{section_id}")
@answer_capacity
def regenerate_rfp_section(session_id: str, section_id: str, body: DiscoveryRegenerateSectionRequest,
                           current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_enabled()
    row = _owned(session_id, current_user, db, lock=True)
    verify_chat_ownership(row.chat_id, current_user.id, db)
    user_message, assistant = _begin_generation(row, body.version, current_user, db, section_id=section_id)
    return StreamingResponse(scope_bound(_generation_stream(session_id, row.chat_id, current_user.id, user_message.id,
        assistant.id, section_id=section_id)), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/{session_id}/cancel", response_model=DiscoverySessionView)
def cancel_discovery(session_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _require_enabled()
    row = _owned(session_id, current_user, db, lock=True)
    if row.status != "completed":
        row.status = "cancelled"
        row.version += 1
        row.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(row)
    return _view(row)
