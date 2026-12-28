"""Discovery provider 1: the documentation links on the one official page an administrator configured."""
from __future__ import annotations

from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from backend.app.models.knowledge_update import KnowledgeSource
from backend.app.services.knowledge_intel.discovery.base import (Deadline, DiscoveredDocument, DiscoveryError,
                                                                 ProviderResult, clean_url, make_document)

MAX_LINKS = 500
_CHROME = {"nav", "header", "footer", "script", "style", "noscript"}


class _LinkParser(HTMLParser):
    """(href, text) of every link outside the page's navigation, header and footer."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: List[Tuple[str, str]] = []
        self._skip = 0
        self._href: Optional[str] = None
        self._text: List[str] = []

    def _finish(self) -> None:
        if self._href:
            self.links.append((self._href, " ".join("".join(self._text).split())))
        self._href, self._text = None, []

    def handle_starttag(self, tag, attrs):
        if tag in _CHROME:
            self._skip += 1
        elif tag == "a" and not self._skip:
            self._finish()
            self._href = dict(attrs).get("href")

    def handle_endtag(self, tag):
        if tag in _CHROME:
            self._skip = max(0, self._skip - 1)
        elif tag == "a":
            self._finish()

    def handle_data(self, data):
        if self._href and not self._skip:
            self._text.append(data)


class OfficialPageProvider:
    name = "official_page"

    def configured(self, source: KnowledgeSource) -> bool:
        return bool(source.official_location)

    def discover(self, source: KnowledgeSource, site, deadline: Deadline) -> ProviderResult:
        page_url, html = site.page(source.official_location)
        parser = _LinkParser()
        parser.feed(html)
        parser.close()
        host, own_url = urlsplit(page_url).hostname, clean_url(page_url)
        found: Dict[str, DiscoveredDocument] = {}
        for href, text in parser.links:
            document = make_document(href, text, self.name, base=page_url)
            if document is None or document.url == own_url or urlsplit(document.url).hostname != host:
                continue
            found.setdefault(document.key, document)
            if len(found) >= MAX_LINKS:
                break
        if not found:
            # Typically a page that builds its content with JavaScript: say so instead of reporting "no changes".
            raise DiscoveryError("NO_DOCUMENT_LINKS_FOUND")
        return ProviderResult(list(found.values()))
