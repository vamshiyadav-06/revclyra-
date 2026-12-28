"""Which documents belong to the production knowledge base, shared by Documents, Ingestion, retrieval statistics and
Knowledge Intelligence.

Only documents with kb_state 'active' are production knowledge. Every other state belongs to Knowledge Intelligence:
'staged' is a private staging resource of an update that is still being processed or validated, 'superseded' and
'rolled_back' are retired published revisions kept for rollback. None of them is listed, processed, edited or counted
by the Documents and Ingestion workflow; publication (pipeline._publish) is the one place that makes a document
'active'. Knowledge Intelligence stores its files under KI_UPLOAD_FOLDER, which the disk scan never registers."""
from __future__ import annotations

from backend.app.models.document import Document

KB_ACTIVE = "active"
KI_UPLOAD_FOLDER = "knowledge-updates"
# Ingestion jobs created by Knowledge Intelligence. They run on the shared workers but are private: never the
# "active job" of the Ingestion page, never paused, resumed or cancelled from it, never extended by its uploads.
KI_JOB_CREATOR = "knowledge-intel"


def in_production():
    """SQL condition: the document is part of the production knowledge base."""
    return Document.kb_state == KB_ACTIVE


def is_production(document) -> bool:
    return document is not None and (document.kb_state or KB_ACTIVE) == KB_ACTIVE


def is_ki_managed_path(relative_path: str) -> bool:
    """A path (relative to DOCUMENTS_DIR) inside the folder Knowledge Intelligence manages itself."""
    first = (relative_path or "").replace("\\", "/").lstrip("/").split("/", 1)[0]
    return first == KI_UPLOAD_FOLDER
