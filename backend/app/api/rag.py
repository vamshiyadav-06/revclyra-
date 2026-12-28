import json
import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse, JSONResponse
from backend.app.services.llm_resources.streaming import scope_bound
from sqlalchemy.orm import Session
from datetime import datetime, timezone

from backend.app.database import get_db
from backend.app.schemas.rag import RAGQueryRequest, RAGQueryResponse
from backend.app.services.rag_service import rag_service
from backend.app.services.identity_service import is_local_identity
from backend.app.services.product_intelligence import PRODUCT_SOURCE_TYPES
from backend.app.services.answer_privacy import public_answer, public_sse
from backend.app.services.conversation_memory_service import conversation_memory_service
from backend.app.models.user import User
from backend.app.models.message import Message
from backend.app.security.auth import get_current_user
from backend.app.services import token_meter
from backend.app.services.evidence_markers import StreamingMarkerStripper
from backend.app.services.public_payload import public_done_event
from backend.app.services.retrieval_notice import label_degraded_result
from backend.app.observability.metrics import record_answer
from backend.app.services.retrieval_service import (
    RetrievalModeTracker, lexical_fallback_on_embedding_error, with_lexical_fallback,
)
from backend.app.services.llm_service import (
    RequestDeadline, current_deadline, deadline_scope, generation_context, with_generation_context,
)
from backend.app.config import settings
from backend.app.services.capacity import answer_capacity
# The chat endpoints own the answer rules (ownership, token wallet, source persistence); the direct RAG
# endpoints use the same functions so the three answer pipelines cannot drift (audit API-01/05/06). They are
# looked up on the module at call time, so tests that patch messages._charge_tokens cover these routes too.
from backend.app.api import messages as messages_api
from backend.app.api.chats import verify_chat_ownership


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/rag", tags=["RAG"])


def _public_result(result: dict, is_admin: bool) -> dict:
    """Strip evidence, scoring and comparison internals from regular-user payloads."""
    if is_admin:
        return result
    safe = dict(result)
    for key in ("citations", "web_sources", "source_scores", "comparison_audit", "kb_score", "web_score",
                "winning_score", "internal_evidence_confidence", "selected_evidence_quality",
                "selected_source", "selection_summary"):
        safe.pop(key, None)
    safe["answer"] = public_answer(safe.get("answer", ""), result.get("citations", []))
    return safe


def _start_turn(request: RAGQueryRequest, current_user: User, db: Session):
    """Ownership, the token wallet and the user's message: the same preamble as the chat endpoints."""
    chat = verify_chat_ownership(request.chat_id, current_user.id, db) if request.chat_id else None
    messages_api._require_tokens(db, current_user)

    chat_history = conversation_memory_service.get_recent_messages(db, chat.id, limit=20) if chat else []
    user_message = None
    if chat:
        user_message = Message(
            chat_id=chat.id,
            role="user",
            content=request.query,
            embedding=None if is_local_identity(request.query, chat_history) else conversation_memory_service.embed_message_content(request.query)
        )
        db.add(user_message)
        db.commit()
        db.refresh(user_message)

    return chat, chat_history


def _save_answer(db: Session, chat, query: str, answer: str, result: Dict[str, Any], llm_info: Dict[str, Any],
                 token_usage) -> str:
    """Stores the assistant answer with its sources, model and token usage, as the chat endpoints do."""
    used_provider, used_model = messages_api._answering_llm(result, llm_info)
    assistant_message = Message(
        chat_id=chat.id,
        role="assistant",
        content=answer,
        source_type=result.get("source_type", "knowledge_base"),
        grounding_score=result.get("grounding_score", 0.0),
        llm_provider=used_provider,
        llm_model=used_model,
        tokens_used=token_usage["used"] if token_usage else None,
        tokens_baseline=token_usage["baseline"] if token_usage else None,
        tokens_charged=token_usage["cost"] if token_usage else None,
        embedding=None if result.get("source_type") in PRODUCT_SOURCE_TYPES else conversation_memory_service.embed_message_content(answer)
    )
    db.add(assistant_message)
    chat.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(assistant_message)

    rows = messages_api.source_rows(
        assistant_message.id, result.get("citations", []), result.get("web_sources", []), result.get("images")
    )
    if rows:
        db.add_all(rows)
        db.commit()

    try:
        if result.get("source_type") not in PRODUCT_SOURCE_TYPES:
            conversation_memory_service.update_rolling_summary(db, chat.id, query, answer)
    except Exception as exc:  # the answer is already saved; a lost summary step is logged, not raised
        logger.warning("Failed to update rolling summary for chat %s (%s)", chat.id, type(exc).__name__)
    return assistant_message.id


@router.post("/query", response_model=RAGQueryResponse)
@answer_capacity
def query_rag(
    request: RAGQueryRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    chat, chat_history = _start_turn(request, current_user, db)

    meter = token_meter.TokenMeter()
    llm_info: Dict[str, Any] = {}

    def run_query():
        # When the embedding model fails, the answer is built from keyword search and says so (Phase 2).
        with generation_context(0, llm_info), lexical_fallback_on_embedding_error() as retrieval_tracker:
            result = token_meter.metered_call(
                meter, rag_service.process_query,
                db,
                request.query,
                chat_history=chat_history,
                user=current_user,
                chat_id=chat.id if chat else None
            )
        labelled = label_degraded_result(result, retrieval_tracker)
        record_answer("rag", "scholar", labelled)
        return labelled

    try:
        if current_deadline() is None:
            seconds = max(1.0, float(getattr(settings, "LLM_REQUEST_DEADLINE_SECONDS", 120)))
            with deadline_scope(RequestDeadline(seconds=seconds)):
                result = run_query()
        else:
            result = run_query()

    except Exception:
        db.rollback()

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while processing the SAP query."
        )

    token_usage = messages_api._answer_token_usage(
        meter, result.get("source_type"), request.query, result["answer"], messages_api._history_chars(chat_history),
    )

    assistant_message_id = None
    if chat:
        assistant_message_id = _save_answer(db, chat, request.query, result["answer"], result, llm_info, token_usage)
    if token_usage is not None:
        messages_api._charge_tokens(db, current_user, token_usage)

    is_admin = bool(getattr(current_user, "is_admin", False))
    if not is_admin:
        # The same public contract as the chat stream's done event (services/public_payload.py): source type,
        # grounding score and the external-search flag are retrieval internals, so the legacy keys stay with
        # neutral values, and a verification status is given only when no answer could be produced
        # (2026-12-24 audit: this endpoint returned them to every user).
        public = public_done_event(result)
        content = {
            "answer": _public_result(result, False)["answer"],
            "source_type": None,
            "grounding_score": None,
            "external_search_used": False,
            "follow_up_questions": public["follow_up_questions"],
            "chat_id": chat.id if chat else None,
            "message_id": assistant_message_id,
        }
        if "verification_status" in public:
            content["verification_status"] = public["verification_status"]
        return JSONResponse(content=content)
    result = _public_result(result, True)
    return RAGQueryResponse(
        answer=result["answer"],
        source_type=result["source_type"],
        grounding_score=result["grounding_score"],
        is_in_rag_pipeline=result.get("is_in_rag_pipeline"),
        kb_score=result.get("kb_score"),
        web_score=result.get("web_score"),
        winning_score=result.get("winning_score"),
        source_scores=result.get("source_scores", {}),
        comparison_audit=result.get("comparison_audit"),
        selected_source=result.get("selected_source"),
        verification_status=result.get("verification_status", "verified"),
        internal_evidence_confidence=result.get("internal_evidence_confidence"),
        selected_evidence_quality=result.get("selected_evidence_quality"),
        external_search_used=result.get("external_search_used", False),
        citations=result.get("citations", []),
        web_sources=result.get("web_sources", []),
        images=result.get("images", []),
        follow_up_questions=result.get("follow_up_questions", []),
        selection_summary=result.get("selection_summary"),
        retrieval_mode=result.get("retrieval_mode"),
        chat_id=chat.id if chat else None,
        message_id=assistant_message_id
    )


@router.post("/query/stream")
@answer_capacity
def query_rag_stream(
    request: RAGQueryRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    chat, chat_history = _start_turn(request, current_user, db)

    def event_stream():
        accumulated_text = ""
        meter = token_meter.TokenMeter()
        llm_info: Dict[str, Any] = {}
        # Markers can be split across tokens; the shared stripper holds a possible marker back
        # until it is complete, so none ever reaches a regular user (AUDIT_REPORT F-38).
        stripper = None if getattr(current_user, "is_admin", False) else StreamingMarkerStripper()
        retrieval_tracker = RetrievalModeTracker()  # keyword-only answers are labelled (Phase 2)
        events = with_generation_context(with_lexical_fallback(rag_service.stream_query(
            db, request.query, chat_history=chat_history, user=current_user, chat_id=chat.id if chat else None
        ), retrieval_tracker), 0, llm_info)
        for event in token_meter.metered(events, meter):
            if event.get("type") == "done":
                label_degraded_result(event, retrieval_tracker)
                record_answer("rag_stream", "scholar", event)
            if event.get("type") == "token":
                token_text = event.get("content", "")
                accumulated_text += token_text
                if stripper is not None:
                    event["content"] = stripper.feed(token_text)
                    if not event["content"]:
                        continue
            elif event.get("type") == "done" and stripper is not None:
                leftover = stripper.flush()
                if leftover:
                    yield f"data: {json.dumps({'type': 'token', 'content': leftover})}\n\n"
            if event.get("type") == "done":
                full_answer = event.get("answer", accumulated_text)
                token_usage = messages_api._answer_token_usage(
                    meter, event.get("source_type"), request.query, full_answer,
                    messages_api._history_chars(chat_history),
                )
                if chat:
                    event["message_id"] = _save_answer(
                        db, chat, request.query, full_answer, event, llm_info, token_usage
                    )
                if token_usage is not None:
                    event["token_usage"] = token_usage
                    balance = messages_api._charge_tokens(db, current_user, token_usage)
                    if balance is not None:
                        event["token_balance"] = balance
            if event.get("type") == "done" and not getattr(current_user, "is_admin", False):
                # Allowlist: diagnostics, model names, scores and audits stay admin-only.
                event = public_done_event(event)

            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        # One thread, the user's resource scope: provider calls made while streaming are attributed to them.
        scope_bound(event_stream() if current_user.is_admin else public_sse(event_stream())),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )
