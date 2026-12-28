"""Final public text boundary, independent of model instructions.

Admin source records remain intact. Ordinary answers and SSE tokens are filtered
using the same source records. Hold tokens until done so a split filename cannot
escape before its citation metadata is available.
"""

import json
import re

from backend.app.core.product_identity import enforce_product_identity
from backend.app.services.answer_publication import clean_client_answer
from backend.app.services.evidence_markers import strip_markers


def public_answer(text: str, sources=(), *, keep_markers=False) -> str:
    text = (text or "") if keep_markers else strip_markers(clean_client_answer(text or ""))
    for source in sources or ():
        if source.get("source_type", "knowledge_base") in (
            "web",
            "github_repo",
            "attached_document",
        ):
            continue
        for key in (
            "document_name",
            "document",
            "filename",
            "file_path",
            "storage_path",
            "document_id",
            "chunk_id",
        ):
            value = str(source.get(key) or "")
            if key in ("document_name", "document") and not re.search(
                r"\.[a-z0-9]{1,10}$|^[a-z]:[\\/]|^/", value, re.I
            ):
                continue  # A topic title such as SAP BRIM or S/4HANA is not a private filename.
            if len(value) > 3:
                text = text.replace(value, "SAP BRIM reference")
    # Only first-person identity claims; technical discussion of other AI products stays intact.
    text = enforce_product_identity(text)
    text = re.sub(
        r"(?i)(?<!\w)(?:[A-Z]:[\\/]|/(?:app|srv|home|var|knowledge_base)/)[^\s`<>]+",
        "[private location]",
        text,
    )
    text = re.sub(
        r"(?i)\b(?:knowledge[ -]base|internal (?:corpus|inventory))\s+(?:contains|has|includes|holds)\s+[\d,]+\s+(?:documents?|files?|chunks?|vectors?)",
        "The knowledge base contains curated SAP BRIM information",
        text,
    )
    return text


def public_reference(source, reference):
    """Keep public web verification; internal provenance remains in admin source rows."""
    if source.get("source_type") == "web" or source.get("url"):
        return dict(source)
    return {
        "document": f"SAP BRIM reference {reference}",
        "reference_id": reference,
        "ref": source.get("ref"),
    }


def citation_sources(db, message_ids):
    """Bulk lookup only after the caller has authorized the messages or share snapshots."""
    from backend.app.models.citation import Citation

    sources = {}
    if message_ids:
        for row in (
            db.query(Citation).filter(Citation.message_id.in_(message_ids)).all()
        ):
            sources.setdefault(row.message_id, []).append(
                {"document": row.document_name, "source_type": row.source_type}
            )
    return sources


def _public_sse_events(events):
    """Filter non-admin SSE at the last outbound boundary, including tokens and done."""
    pending = []
    for frame in events:
        if not isinstance(frame, str) or not frame.startswith("data: "):
            yield frame
            continue
        event = json.loads(frame[6:])
        if event.get("type") == "token":
            pending.append(event.get("content", ""))
            continue
        if event.get("type") == "done":
            from backend.app.services.public_payload import public_done_event

            sources = event.get("citations", [])
            answer = public_answer(event.get("answer", "".join(pending)), sources)
            event = public_done_event({**event, "answer": answer})
            for start in range(0, len(answer), 96):
                yield f"data: {json.dumps({'type': 'token', 'content': answer[start : start + 96]})}\n\n"
            pending.clear()
        elif event.get("type") == "status":
            stage = event.get("stage")
            allowed_stages = {
                "thinking",
                "retrieval",
                "retrieving",
                "reranking",
                "grounding",
                "generating",
                "verifying",
                "web_search",
                "planning",
                "evidence_quality",
                "corrective",
                "generation",
                "verification",
                "hop",
            }
            event = {
                "type": "status",
                "stage": stage if stage in allowed_stages else "thinking",
                "message": "Generating response..."
                if stage == "generating"
                else "Thinking...",
            }
        elif event.get("type") in ("stream", "user_message", "usage"):
            key = {
                "stream": "stream_id",
                "user_message": "message_id",
                "usage": "tokens",
            }[event["type"]]
            event = {"type": event["type"], key: event.get(key)}
        elif event.get("type") == "error":
            event = {
                "type": "error",
                "message": public_answer(
                    event.get("message", "Generation interrupted. Please try again.")
                ),
            }
        else:
            continue
        yield f"data: {json.dumps(event)}\n\n"


def public_sse(events):
    try:
        yield from _public_sse_events(events)
    finally:
        close = getattr(events, "close", None)
        if close is not None:
            close()
