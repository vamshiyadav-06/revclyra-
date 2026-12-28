"""Content handling for crawled resources: which files are ingested, conversion into a file the existing
ingestion pipeline accepts, link discovery inside the content, titles and keyword categories.

Downloaded code, SQL and scripts are only ever read as text: nothing here executes or imports them.
"""
from __future__ import annotations

import io
import json
import posixpath
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from backend.app.services.github_ingest import urls

# Stored unchanged (the ingestion pipeline reads them natively; identical files dedupe by content hash).
NATIVE = {".md", ".markdown", ".txt", ".csv", ".pdf", ".docx"}
# Converted to Markdown text with a source header.
TEXT_CONVERTED = {".json", ".sql", ".xml", ".html", ".htm", ".yaml", ".yml", ".rst", ".adoc"}
# Source code, only when the include_source_code crawl setting is on (also converted to Markdown).
SOURCE_CODE = {".abap", ".asddls", ".cds", ".bdef", ".py", ".java", ".js", ".ts", ".go", ".cs", ".kt", ".scala",
               ".rb", ".php", ".sh", ".ps1", ".c", ".cpp", ".h"}
_SKIP_NAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "composer.lock", "cargo.lock",
               ".gitignore", ".gitattributes", ".npmrc", ".env", ".env.example", "license", "license.md",
               "license.txt", "notice", "code_of_conduct.md"}
_SKIP_DIRS = {"node_modules", "dist", "build", "target", ".git", ".github", "vendor", "__pycache__", ".idea",
              ".vscode", "coverage", "bin", "obj", ".venv", "venv"}
_ABAPGIT_OBJECT = re.compile(
    r"\.(clas|intf|prog|fugr|tabl|ddls|dcls|ddlx|bdef|srvd|srvb|devc|dtel|doma|ttyp|enqu|msag|tran|xslt|sicf|"
    r"shlp|view|nrob|susc|suso|sush|smim|w3mi|sxci|enho|nont|sajc|sajt|chkc|chko|chkv|aifc|wapa|uiad|cds|ddlx)"
    r"(\.[\w-]+)?\.(xml|abap|asddls|asdcls|asbdef|srvdsrv|json|acds)$")
_SECRET_HINTS = re.compile(r"(^|/)(\.env|.*secret.*|.*credential.*|id_rsa.*|.*\.pem|.*\.key)$", re.I)

CATEGORIES = [
    ("SAP BRIM", r"\bBRIM\b|billing and revenue innovation"),
    ("Subscription Order Management", r"subscription order management|\bSOM\b|subscription order"),
    ("Convergent Charging", r"convergent charging|\bSAP CC\b|charging plan|rating"),
    ("Convergent Invoicing", r"convergent invoicing|\bSAP CI\b|billable item|billing document"),
    ("SAP FI-CA", r"\bFI-?CA\b|contract accounting|contract account"),
    ("Revenue Accounting", r"revenue accounting|\bRAR\b|IFRS ?15|performance obligation"),
    ("Billing", r"\bbilling\b"),
    ("Invoicing", r"\binvoic(e|ing)\b"),
    ("RAP", r"\bRAP\b|restful application programming|behavior definition|\bBDEF\b|\bEML\b"),
    ("ABAP", r"\bABAP\b|\bCLASS\b.+\bDEFINITION\b|\bDATA\(|\bSELECT\b.+\bINTO\b"),
    ("SAP HANA", r"\bHANA\b|\bAMDP\b|\bCDS\b"),
    ("SQL", r"\bSELECT\b.+\bFROM\b|\bCREATE TABLE\b|\bJOIN\b"),
]


@dataclass
class Prepared:
    """A resource ready for registration: the file name and bytes given to the ingestion pipeline."""
    filename: str
    data: bytes
    content_type: str
    title: str
    text_for_links: str
    link_kind: str  # markdown | html | text
    category: str = "Other"
    links: List[str] = field(default_factory=list)


def eligible_path(path: str, size: Optional[int], max_bytes: int, include_source: bool) -> Tuple[bool, Optional[str]]:
    """(ingest?, skip reason) for a repository file."""
    lower = path.lower()
    name = posixpath.basename(lower)
    parts = lower.split("/")
    if any(part in _SKIP_DIRS for part in parts[:-1]):
        return False, "excluded_folder"
    if any(part.startswith(".") for part in parts[:-1]):
        return False, "excluded_folder"  # hidden folders (.reuse, .pipeline, ...): tooling, not documentation
    if name in _SKIP_NAMES or name.startswith(".") or _SECRET_HINTS.search(lower):
        return False, "excluded_file"
    ext = posixpath.splitext(name)[1]
    if _ABAPGIT_OBJECT.search(name) and not include_source:
        # abapGit serialises every ABAP object as <name>.<type>[.<part>].<ext> (zcl_x.clas.xml, zcl_x.clas.abap,
        # zi_x.ddls.asddls): repository objects, not documentation, so they follow the source-code switch.
        return False, "source_code_disabled"
    if name.endswith((".min.js", ".min.css", ".map")):
        return False, "excluded_file"
    allowed = NATIVE | TEXT_CONVERTED | (SOURCE_CODE if include_source else set())
    if ext not in allowed:
        return False, "unsupported_type" if ext not in SOURCE_CODE else "source_code_disabled"
    if size is not None and size > max_bytes:
        return False, "too_large"
    if size == 0:
        return False, "empty"
    return True, None


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def _looks_binary(data: bytes) -> bool:
    sample = data[:4096]
    return b"\x00" in sample


def _md_title(text: str, fallback: str) -> str:
    for line in text.splitlines()[:80]:
        match = re.match(r"^\s{0,3}#{1,3}\s+(.+?)\s*#*\s*$", line)
        if match:
            return re.sub(r"[`*_]|<[^>]+>", "", match.group(1)).strip()[:300] or fallback
    return fallback


def html_to_markdown(html: str) -> Tuple[str, str]:
    """(title, readable Markdown) of an HTML page: headings, paragraphs, lists, tables and code kept; scripts,
    styles, navigation, headers and footers removed."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html or "", "html.parser")
    title = (soup.title.get_text(" ", strip=True) if soup.title else "")[:300]
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer", "form", "iframe", "svg", "button"]):
        tag.decompose()
    root = soup.find("main") or soup.find("article") or soup.body or soup
    lines: List[str] = []
    for node in root.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "pre", "table", "blockquote", "dt", "dd"]):
        if node.find_parent(["table", "pre"]) is not None and node.name not in ("table", "pre"):
            continue
        if node.name in ("p", "li", "dd", "dt", "blockquote") and node.find_parent("li") is not None and node.name != "li":
            continue
        if node.name.startswith("h"):
            text = node.get_text(" ", strip=True)
            if text:
                lines.append(f"{'#' * int(node.name[1])} {text}")
        elif node.name == "pre":
            lines.append("```\n" + node.get_text("\n").strip("\n") + "\n```")
        elif node.name == "table":
            rows = []
            for tr in node.find_all("tr"):
                cells = [c.get_text(" ", strip=True).replace("|", "\\|") for c in tr.find_all(["th", "td"])]
                if cells:
                    rows.append("| " + " | ".join(cells) + " |")
            if rows:
                width = rows[0].count("|") - 1
                lines.append("\n".join([rows[0], "|" + " --- |" * max(1, width)] + rows[1:]))
        elif node.name == "li":
            text = node.get_text(" ", strip=True)
            if text:
                lines.append(f"- {text}")
        else:
            text = node.get_text(" ", strip=True)
            if text:
                lines.append(text)
    body = "\n\n".join(lines).strip()
    if not title:
        h1 = soup.find("h1")
        title = h1.get_text(" ", strip=True)[:300] if h1 else ""
    return title, body


def categorize(text: str) -> str:
    """Most frequent keyword category in the text ("Other" when none applies; content is never discarded)."""
    sample = (text or "")[:200_000]
    best, best_hits = "Other", 0
    for name, pattern in CATEGORIES:
        hits = len(re.findall(pattern, sample, flags=re.I))
        if hits > best_hits:
            best, best_hits = name, hits
    return best


def _safe_name(path_or_name: str, ext: str) -> str:
    stem = posixpath.splitext(posixpath.basename(path_or_name))[0] or "page"
    stem = re.sub(r"[^\w\-. ]", "_", stem).strip(" .")[:150] or "page"
    return stem + ext


def _converted(source_url: str, title: str, body: str, filename_hint: str) -> bytes:
    header = f"# {title}\n\nSource: {source_url}\n\n"
    return (header + body.strip() + "\n").encode("utf-8")


def prepare(source_url: str, path_or_name: str, data: bytes, content_type: str = "") -> Prepared:
    """Turn downloaded bytes into what the ingestion pipeline stores. Raises ValueError for unusable content."""
    if not data:
        raise ValueError("empty")
    name = posixpath.basename(path_or_name) or "page"
    ext = posixpath.splitext(name.lower())[1]
    ctype = (content_type or "").split(";")[0].strip().lower()
    if not ext or ext not in NATIVE | TEXT_CONVERTED | SOURCE_CODE:
        ext = {"text/html": ".html", "application/xhtml+xml": ".html", "application/pdf": ".pdf",
               "text/markdown": ".md", "text/plain": ".txt", "application/json": ".json",
               "text/csv": ".csv", "application/xml": ".xml", "text/xml": ".xml"}.get(ctype, ext)
    if ext == ".pdf":
        if not data.startswith(b"%PDF"):
            raise ValueError("not_a_pdf")
        return Prepared(_safe_name(name, ".pdf"), data, "application/pdf", posixpath.splitext(name)[0], "", "text")
    if ext == ".docx":
        if not data.startswith(b"PK\x03\x04"):
            raise ValueError("not_a_docx")
        return Prepared(_safe_name(name, ".docx"), data,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        posixpath.splitext(name)[0], "", "text")
    if _looks_binary(data):
        raise ValueError("binary_content")
    text = _decode(data)
    if not text.strip():
        # e.g. "place_holder.txt" (a single newline) that keeps an images/ folder in git: the ingestion
        # pipeline would mark it failed (seen live in SAP-samples/abap-platform-rap100).
        raise ValueError("no_readable_text")
    if ext in (".md", ".markdown", ".txt", ".csv"):
        title = _md_title(text, posixpath.splitext(name)[0]) if ext in (".md", ".markdown") else posixpath.splitext(name)[0]
        kind = "markdown" if ext in (".md", ".markdown") else "text"
        return Prepared(_safe_name(name, ext if ext != ".markdown" else ".md"), data,
                        {"csv": "text/csv"}.get(ext[1:], "text/markdown" if kind == "markdown" else "text/plain"),
                        title, text, kind, categorize(text))
    if ext in (".html", ".htm"):
        title, body = html_to_markdown(text)
        if len(body) < 40:
            raise ValueError("no_readable_text")  # e.g. a page rendered only by JavaScript
        title = title or posixpath.splitext(name)[0]
        return Prepared(_safe_name(title if title else name, ".md"), _converted(source_url, title, body, name),
                        "text/html", title, text, "html", categorize(body))
    if ext == ".json":
        try:
            text = json.dumps(json.loads(text), indent=2, ensure_ascii=False)[:2_000_000]
        except ValueError:
            pass
    language = ext.lstrip(".")
    title = posixpath.basename(path_or_name)
    body = f"```{language}\n{text.rstrip()}\n```"
    return Prepared(_safe_name(name, ".md"), _converted(source_url, title, body, name), ctype or "text/plain",
                    title, text, "text", categorize(text))


def pdf_text(data: bytes) -> str:
    """Text of a PDF for link discovery, through the isolated document parser (never parsed in-process when
    parser isolation is enabled). Empty on failure."""
    try:
        from backend.app.services.document_extractor import extract_document
        result = extract_document("linked.pdf", data)
        return (result or {}).get("text", "") if isinstance(result, dict) else ""
    except Exception:
        return ""


def discover(prepared: Prepared, source_url: str) -> List[str]:
    """Fill prepared.links (and the category of PDF/DOCX, whose text is only known after extraction)."""
    text = prepared.text_for_links
    if prepared.content_type == "application/pdf":
        text = pdf_text(prepared.data)
        prepared.category = categorize(text)
    elif prepared.filename.endswith(".docx"):
        text = docx_text(prepared.data)
    prepared.links = urls.extract_links(text, source_url, prepared.link_kind)
    return prepared.links


def docx_text(data: bytes) -> str:
    """Hyperlink targets and text of a .docx (relationships part), without running anything."""
    try:
        import zipfile
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            rels = archive.read("word/_rels/document.xml.rels").decode("utf-8", "replace") if \
                "word/_rels/document.xml.rels" in archive.namelist() else ""
        return " ".join(re.findall(r'Target="(https?://[^"]+)"', rels))
    except Exception:
        return ""
