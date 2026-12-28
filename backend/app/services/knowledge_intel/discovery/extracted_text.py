"""Document text from the search provider, for sites this application may not read directly.

help.sap.com builds its pages with JavaScript and its robots.txt excludes unlisted clients, so a direct download is
neither allowed nor useful. Off unless KI_DISCOVERY_EXTRACT_ENABLED is set: the operator decides whether the
organisation's agreement with SAP covers obtaining the text through a third party."""
from __future__ import annotations

import re
from typing import Dict, List

from backend.app.config import settings
from backend.app.services.knowledge_intel.discovery.base import DiscoveryError
from backend.app.services.knowledge_intel.discovery.help_search import search_backend

BATCH = 5
MIN_TEXT = 80
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^\s)]*(?:\s+\"[^\"]*\")?\)")
_ICONS = re.compile("[\ue000-\uf8ff]")  # icon-font glyphs (Unicode private use area)
_CONTENTS = re.compile(r"^.*Loading Table of Contents.*$", re.MULTILINE)
_HEADING = re.compile(r"^# ", re.MULTILINE)
_PORTAL_LINE = re.compile(r"^(?:Download|Clear all|Columns:\s*\d+ selected|Page size:|\d{1,3}|Favorite|Share|PDF|"
                          r"Showing \d+.\d+ of \d+|\|.*Filter:\[No selection\].*\||\|[\s|]*\|)$")


def enabled() -> bool:
    return settings.KI_DISCOVERY_EXTRACT_ENABLED


def clean(text: str) -> str:
    """The document without portal chrome and link targets. Needed for correct change detection: the portal's login
    link carries a timestamp, so raw text differs on every read and would look like a new revision each time."""
    text = _ICONS.sub("", text)
    marker = _CONTENTS.search(text)
    body = text[marker.end():] if marker else text
    heading = _HEADING.search(body)
    if heading:
        body = body[heading.start():]  # drops the cookie notice and menus above the title
    body = _LINK.sub(r"\1", _IMAGE.sub("", body))
    lines = [line.rstrip() for line in body.splitlines() if not _PORTAL_LINE.match(line.strip())]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def read(urls: List[str]) -> Dict[str, str]:
    """{url: clean text} for the URLs whose text is available."""
    backend = search_backend()
    if not backend.is_available:
        raise DiscoveryError("TEXT_PROVIDER_NOT_AVAILABLE")
    try:
        raw = backend.extract(urls)
    except Exception:
        raise DiscoveryError("TEXT_PROVIDER_FAILED") from None
    texts = {url: clean(text) for url, text in raw.items()}
    return {url: text for url, text in texts.items() if len(text) >= MIN_TEXT}
