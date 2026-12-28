"""Tavily search provider adapter."""

import logging
import math
import time
from urllib.parse import urlsplit
from typing import List, Optional, Dict, Any

from backend.app.config import settings
from backend.app.services import provider_clients
from backend.app.services.search.base import (
    SearchHit,
    ImageHit,
    SearchProviderError,
    SearchProviderUnavailableError,
)

logger = logging.getLogger(__name__)


class TavilySearchProvider:
    """Adapter wrapping TavilyClient into SearchProviderInterface."""

    _FAILURE_THRESHOLD = 3
    _OPEN_SECONDS = 60.0

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key if api_key is not None else settings.WEB_SEARCH_API_KEY
        self._client = None
        self._consecutive_failures = 0
        self._open_until = 0.0
        # An explicit sentinel makes offline test/staging environments fail closed even when .env
        # values would otherwise be inherited. Empty env values can be ignored by BaseSettings.
        if self.api_key and self.api_key.strip().lower() not in {"disabled", "none", "off"}:
            try:
                self._client = provider_clients.tavily_client(self.api_key)
            except Exception as exc:
                logger.warning("[Tavily] Failed to initialize TavilyClient: %s", exc)
                self._client = None

    @property
    def is_available(self) -> bool:
        return self._client is not None and time.monotonic() >= self._open_until

    def _check_circuit(self) -> None:
        if self._client is None:
            raise SearchProviderUnavailableError("Tavily API key is not configured or client unavailable")
        if time.monotonic() < self._open_until:
            raise SearchProviderUnavailableError("Tavily provider is temporarily unavailable")

    def _record_success(self) -> None:
        self._consecutive_failures = 0

    def _record_failure(self) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._FAILURE_THRESHOLD:
            self._open_until = time.monotonic() + self._OPEN_SECONDS
            logger.warning("[Tavily] Circuit opened after repeated provider failures")

    def search(
        self,
        query: str,
        *,
        max_results: int = 5,
        search_depth: str = "basic",
        topic: str = "general",
        time_range: Optional[str] = None,
        include_domains: Optional[List[str]] = None,
        exclude_domains: Optional[List[str]] = None,
        include_raw_content: bool = True,
        include_images: bool = False,
    ) -> List[SearchHit]:
        self._check_circuit()

        try:
            max_results = max(1, min(int(max_results), 20))
            kwargs: Dict[str, Any] = {
                "query": query,
                "search_depth": search_depth,
                "max_results": max_results,
                "include_raw_content": include_raw_content,
                "include_images": include_images,
                "include_answer": False,
            }
            if include_domains:
                kwargs["include_domains"] = include_domains
            if exclude_domains:
                kwargs["exclude_domains"] = exclude_domains

            # An explicit, short timeout: the SDK default is 60 s, which would hold a user request that long.
            kwargs["timeout"] = int(settings.WEB_SEARCH_TIMEOUT_SECONDS)
            response = self._client.search(**kwargs)
            if not isinstance(response, dict):
                raise ValueError("invalid response shape")
            results = response.get("results", [])
            if not isinstance(results, list):
                raise ValueError("invalid results shape")

            hits: List[SearchHit] = []
            for item in results:
                if not isinstance(item, dict):
                    continue
                url = item.get("url", "")
                if not isinstance(url, str) or not url.strip():
                    continue
                url = url.strip()
                parsed = urlsplit(url)
                if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
                    continue
                try:
                    score = float(item.get("score") or 0.0)
                except (TypeError, ValueError):
                    score = 0.0
                if not math.isfinite(score):
                    score = 0.0
                hits.append(SearchHit(
                    title=item.get("title") or "Tavily Result",
                    url=url,
                    snippet=item.get("content") or "",
                    raw_content=item.get("raw_content"),
                    score=score,
                    published_date=item.get("published_date"),
                    engine="tavily",
                ))
            self._record_success()
            return hits
        except Exception as exc:
            self._record_failure()
            raise SearchProviderError("Tavily search failed") from exc

    def extract(self, urls: List[str]) -> Dict[str, str]:
        """Full text (markdown) of the given pages, {url: text}. Pages without text are left out."""
        self._check_circuit()
        try:
            # "advanced" renders JavaScript pages; "basic" fails on help.sap.com.
            response = self._client.extract(urls=urls, extract_depth="advanced", timeout=30)
            texts = {item["url"]: item["raw_content"] for item in response.get("results", [])
                     if item.get("url") and item.get("raw_content")}
            self._record_success()
            return texts
        except Exception as exc:
            self._record_failure()
            raise SearchProviderError("Tavily extract failed") from exc

    def search_images(
        self,
        query: str,
        *,
        max_images: int = 4,
        include_domains: Optional[List[str]] = None,
    ) -> List[ImageHit]:
        try:
            self._check_circuit()
        except SearchProviderUnavailableError:
            return []

        try:
            max_images = max(1, min(int(max_images), 8))
            search_kwargs = dict(
                query=query,
                search_depth="basic",
                max_results=max_images * 2,
                include_images=True,
                include_image_descriptions=True,
                include_raw_content=False,
                include_answer=False,
            )
            if include_domains:
                search_kwargs["include_domains"] = include_domains
            search_kwargs["timeout"] = int(settings.WEB_SEARCH_TIMEOUT_SECONDS)
            response = self._client.search(**search_kwargs)
            if not isinstance(response, dict):
                raise ValueError("invalid response shape")
            candidates = [(image, {}) for image in response.get("images") or response.get("image_results") or []]
            for result in response.get("results") or []:
                if isinstance(result, dict):
                    candidates.extend((image, result) for image in result.get("images") or result.get("image_results") or [])
            hits: List[ImageHit] = []
            seen = set()
            for image, parent in candidates:
                image = {"url": image} if isinstance(image, str) else image
                if not isinstance(image, dict):
                    continue
                url = image.get("url") or image.get("image_url") or image.get("src")
                if not isinstance(url, str) or not url.lower().startswith(("https://", "http://")) or url in seen:
                    continue
                seen.add(url)
                hits.append(ImageHit(
                    url=url,
                    source_url=image.get("source_url") or image.get("source") or image.get("page_url") or parent.get("url"),
                    source_title=image.get("source_title") or image.get("title") or parent.get("title"),
                    description=image.get("description") or image.get("image_description") or image.get("alt") or parent.get("content"),
                    alt_text=image.get("alt_text") or image.get("alt") or "Technical visual",
                ))
                if len(hits) >= max_images:
                    break
            self._record_success()
            return hits
        except Exception as exc:
            self._record_failure()
            logger.warning("[Tavily] Image search failed: %s", type(exc).__name__)
            return []
