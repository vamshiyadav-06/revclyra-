"""Discovery provider 2: SAP Help documents matching the configured keywords.

It reuses the application's existing web-search integration (Tavily) restricted to help.sap.com, because no public
SAP Help search API is assumed. Only the keywords are sent."""
from __future__ import annotations

from typing import List, Optional

from backend.app.config import settings
from backend.app.models.knowledge_update import KnowledgeSource
from backend.app.services.knowledge_intel import sources
from backend.app.services.knowledge_intel.discovery.base import (SAP_HELP_HOST, Deadline, DiscoveredDocument,
                                                                 DiscoveryError, ProviderResult, make_document)


def search_backend():
    # Not UnifiedSearchService.search(): that returns [] on failure, which would look like "nothing published".
    from backend.app.services.search import unified_search_service
    return unified_search_service.tavily


class SapHelpSearchProvider:
    name = "sap_help_search"

    def configured(self, source: KnowledgeSource) -> bool:
        return bool(sources.keywords(source))

    def discover(self, source: KnowledgeSource, site, deadline: Deadline) -> ProviderResult:
        backend = search_backend()
        if not backend.is_available:
            raise DiscoveryError("SEARCH_NOT_AVAILABLE")
        documents: List[DiscoveredDocument] = []
        error: Optional[str] = None
        completed = 0
        for keyword in sources.keywords(source):
            if deadline.passed:
                error = "SCAN_TIME_LIMIT"
                break
            query = keyword if keyword.lower().startswith("sap") else f"SAP {keyword}"
            try:
                hits = backend.search(query, max_results=settings.KI_DISCOVERY_RESULTS_PER_KEYWORD,
                                      include_domains=[SAP_HELP_HOST], include_raw_content=False)
            except Exception:  # one failed keyword does not lose the others
                error = "SEARCH_PARTLY_FAILED"
                continue
            completed += 1
            for hit in hits:
                document = make_document(hit.url, hit.title, self.name, updated=hit.published_date)
                if document is not None and document.document_id:  # SAP Help only, whatever the provider returned
                    documents.append(document)
        if not completed:
            raise DiscoveryError("SCAN_TIME_LIMIT" if error == "SCAN_TIME_LIMIT" else "SEARCH_FAILED")
        return ProviderResult(documents, error)
