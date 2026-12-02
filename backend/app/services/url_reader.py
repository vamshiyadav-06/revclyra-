"""
Reads a web page or online file a user links to, so a chat question can be answered from it.

The server fetches the URL on the user's behalf, so this is the classic SSRF surface and is locked down:
  * http/https only, no credentials in the URL, ports 80/443/8080/8443 only;
  * the host must resolve ONLY to public addresses (no loopback, private, link-local, cloud-metadata or
    reserved ranges), checked again on every redirect (at most 5, followed manually);
  * the connection is pinned to the address that was checked (no second DNS lookup between check and
    connect, so DNS rebinding cannot swap it), with the original host kept for TLS and the Host header;
  * hard caps on size (10 MB), time (15 s) and redirects. Cookies and credentials are never sent.
The fetched content goes through the same extractors as uploads and is treated as untrusted data.
"""

import logging
import mimetypes
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlsplit

import httpx

from backend.app.config import settings
from backend.app.security.safe_http import SafeHttpError, safe_http
from backend.app.security.ssrf_protection import OutboundPolicy
from backend.app.security.url_policy import UrlPolicyError, validate_url as validate_destination

from backend.app.services.document_extractor import (
    TRUNCATION_MARKER,
    MAX_CHARACTERS_PER_DOCUMENT,
    clean_extracted_text,
    extract_document,
    html_to_text,
)

logger = logging.getLogger(__name__)

MAX_URL_BYTES = 10 * 1024 * 1024
URL_TIMEOUT_SECONDS = 15.0
MAX_REDIRECTS = 5
ALLOWED_PORTS = {80, 443, 8080, 8443}
USER_AGENT = "Clyptus-LinkReader/1.0 (+reads a page the user linked in a chat)"

URL_PATTERN = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)

# Content types that are not a file extension in the URL.
_TYPE_EXTENSIONS = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.oasis.opendocument.text": "odt",
    "application/vnd.oasis.opendocument.presentation": "odp",
    "application/vnd.oasis.opendocument.spreadsheet": "ods",
    "application/rtf": "rtf",
    "text/rtf": "rtf",
    "text/csv": "csv",
    "application/json": "json",
    "application/xml": "xml",
    "text/xml": "xml",
    "text/plain": "txt",
    "text/markdown": "md",
    "application/zip": "zip",
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/bmp": "bmp",
    "image/gif": "gif",
}


class UrlReadError(ValueError):
    """The link cannot be read; the message is safe to show to the user."""


def extract_urls(text: str, limit: int = 3) -> List[str]:
    """http(s) links in a message, in order, without trailing punctuation and without duplicates."""
    found: List[str] = []
    for match in URL_PATTERN.findall(text or ""):
        url = match.rstrip(".,;:!?)]}>'\"")
        if url not in found:
            found.append(url)
        if len(found) >= limit:
            break
    return found


def validate_url(url: str) -> Tuple[str, str, int, str]:
    """(normalised url, host, port, pinned IP) for a link the server may open; UrlReadError otherwise."""
    try:
        policy = OutboundPolicy(
            "user_link",
            tuple(x.strip() for x in settings.ALLOWED_LINK_HOSTS.split(",") if x.strip()),
            MAX_URL_BYTES,
            URL_TIMEOUT_SECONDS,
        )
        validated = validate_destination(url, allowed_domains=policy.allowed_domains)
        return validated.url, validated.hostname, validated.port, validated.pinned_address
    except (UrlPolicyError, IndexError) as exc:
        raise UrlReadError(str(exc) or "Enter a valid HTTPS web link.") from exc


def _fetch(url: str) -> Tuple[str, str, bytes, Optional[str]]:
    """Fetch through the centralized SSRF-safe client with bounded streaming."""
    policy = OutboundPolicy(
        "user_link",
        tuple(x.strip() for x in settings.ALLOWED_LINK_HOSTS.split(",") if x.strip()),
        MAX_URL_BYTES,
        URL_TIMEOUT_SECONDS,
    )
    try:
        final_url, headers, body = safe_http(policy, max_redirects=MAX_REDIRECTS).get_bytes(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/pdf,text/plain,*/*;q=0.5",
                "Accept-Encoding": "gzip, deflate",
            },
            max_bytes=MAX_URL_BYTES,
        )
        disposition = headers.get("content-disposition", "")
        match = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disposition, re.IGNORECASE)
        return final_url, headers.get("content-type", "").split(";")[0].strip().lower(), body, unquote(match.group(1)) if match else None
    except SafeHttpError as exc:
        raise UrlReadError(str(exc)) from exc


def _filename_for(url: str, content_type: str, disposition_name: Optional[str]) -> str:
    name = disposition_name or unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    name = re.sub(r"[\\/:*?\"<>|]+", "-", name).strip(" .-")
    ext = _TYPE_EXTENSIONS.get(content_type) or (mimetypes.guess_extension(content_type) or "").lstrip(".")
    if "." not in name and ext:
        name = f"{name or 'page'}.{ext}"
    return name or "page.html"


def read_url(url: str) -> Dict[str, Any]:
    """The extraction result (same shape as an uploaded file) for a web page or online file."""
    final_url, content_type, body, disposition_name = _fetch(url)
    if not body:
        raise UrlReadError("The link returned no content.")
    host = urlsplit(final_url).hostname or "link"
    is_page = content_type in ("text/html", "application/xhtml+xml", "") or (
        content_type not in _TYPE_EXTENSIONS and content_type.startswith("text/html")
    )
    try:
        if is_page:
            html = body.decode("utf-8", errors="replace")
            title, text = html_to_text(html)
            display = title or host
            extracted: Dict[str, Any] = {"page_count": 1}
        else:
            filename = _filename_for(final_url, content_type, disposition_name)
            extracted = extract_document(filename, body)
            text, display = extracted["text"], filename
    except UrlReadError:
        raise
    except ValueError as exc:
        raise UrlReadError(str(exc)) from exc
    text = clean_extracted_text(text)
    if not text.strip():
        raise UrlReadError("No readable text was found at that link (the page may need JavaScript or a login).")
    text = f"Source URL: {final_url}\nTitle: {display}\n\n{text}"
    if len(text) > MAX_CHARACTERS_PER_DOCUMENT:
        text = text[:MAX_CHARACTERS_PER_DOCUMENT - len(TRUNCATION_MARKER)] + TRUNCATION_MARKER
    name = re.sub(r"[\\/]+", "-", display).strip()[:200] or host
    return {
        "filename": name,
        "file_type": "url",
        "size_bytes": len(body),
        "page_count": extracted.get("page_count") or 1,
        "char_count": len(text),
        "preview": text[:300].strip() + ("..." if len(text) > 300 else ""),
        "text": text,
        "pages": [],
    }
