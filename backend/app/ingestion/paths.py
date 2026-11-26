"""Where a knowledge-base document lives on disk, and safe handling of uploaded folder paths."""

import re
from pathlib import Path, PurePosixPath
from typing import Optional

from backend.app.config import settings

MAX_FOLDER_DEPTH = 12
MAX_COMPONENT_LENGTH = 100
MAX_FOLDER_PATH_LENGTH = 600
_UNSAFE_CHARS = re.compile(r"[^\w\s\-\.]")


def _clean_component(component: str) -> str:
    cleaned = _UNSAFE_CHARS.sub("_", component).strip().strip(".")
    return cleaned[:MAX_COMPONENT_LENGTH].strip()


def safe_relative_folder(relative_path: Optional[str]) -> str:
    """The folder part of a browser-supplied relative path ("Billing/SOM/guide.pdf" -> "Billing/SOM").

    The client value is untrusted: absolute paths, drive letters, "..", "." and empty components are dropped, each
    component is reduced to word characters, spaces, "-", "_" and ".", and depth and length are capped. The result
    is a POSIX path that always stays inside DOCUMENTS_DIR ("" for the top level).
    """
    if not relative_path:
        return ""
    parts = str(relative_path).replace("\\", "/").split("/")[:-1]  # drop the file name
    cleaned = []
    for part in parts:
        if part in ("", ".", "..") or part.endswith(":"):
            continue
        component = _clean_component(part)
        if component:
            cleaned.append(component)
        if len(cleaned) >= MAX_FOLDER_DEPTH:
            break
    folder = "/".join(cleaned)
    while len(folder) > MAX_FOLDER_PATH_LENGTH and "/" in folder:
        folder = folder.rsplit("/", 1)[0]
    return folder[:MAX_FOLDER_PATH_LENGTH]


def documents_root() -> Path:
    return Path(settings.DOCUMENTS_DIR)


def resolve_inside_root(relative: str) -> Path:
    """DOCUMENTS_DIR/relative, refusing anything that resolves outside DOCUMENTS_DIR."""
    root = documents_root().resolve()
    candidate = (root / PurePosixPath(relative)).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError("Document path is outside the knowledge-base folder.")
    return candidate


def document_file_path(document) -> Path:
    """The source file of a Document row: its source_path, or DOCUMENTS_DIR/filename for older rows."""
    relative = getattr(document, "source_path", None) or document.filename
    return resolve_inside_root(relative)


def folder_of(document) -> str:
    """The document's folder relative to DOCUMENTS_DIR ("" at the top level)."""
    source_path = getattr(document, "source_path", None)
    if not source_path or "/" not in source_path:
        return ""
    return source_path.rsplit("/", 1)[0]
