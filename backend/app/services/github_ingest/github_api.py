"""Minimal GitHub client over the existing SSRF-safe HTTP client (security/safe_http.py, "github" policy).

API calls (api.github.com, rate limited: 60/h without a token, 5,000/h with GITHUB_TOKEN) are used only for
repository metadata, branches and the recursive git tree (one call lists every file of a branch). File contents
come from raw.githubusercontent.com, which is not counted against the API limit; private repositories use the
contents API with the token. The token is sent only to api.github.com, and safe_http drops Authorization on a
cross-origin redirect.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from backend.app.config import settings
from backend.app.security.safe_http import SafeHttpError, safe_http
from backend.app.services.github_ingest import urls

API = "https://api.github.com"


class GithubError(RuntimeError):
    """kind: not_found | no_access | rate_limited | transient | invalid | too_large"""

    def __init__(self, kind: str, message: str = "", status: Optional[int] = None,
                 retry_at: Optional[datetime] = None):
        super().__init__(message or kind)
        self.kind = kind
        self.status = status
        self.retry_at = retry_at


def _retry_at(error: SafeHttpError) -> Optional[datetime]:
    limits = getattr(error, "rate_limit", {}) or {}
    now = time.time()
    if limits.get("retry-after", "").isdigit():
        return datetime.fromtimestamp(now + int(limits["retry-after"]), tz=timezone.utc).replace(tzinfo=None)
    if limits.get("x-ratelimit-remaining") == "0" and limits.get("x-ratelimit-reset", "").isdigit():
        return datetime.fromtimestamp(int(limits["x-ratelimit-reset"]) + 1, tz=timezone.utc).replace(tzinfo=None)
    return None


def classify(error: Exception) -> GithubError:
    if isinstance(error, GithubError):
        return error
    if isinstance(error, SafeHttpError):
        status = getattr(error, "status_code", None)
        message = str(error)
        if status == 404:
            return GithubError("not_found", "Not found (or private without an authorized token).", status)
        if status in (403, 429):
            retry = _retry_at(error)
            limits = getattr(error, "rate_limit", {}) or {}
            if retry is not None or status == 429 or limits.get("x-ratelimit-remaining") == "0":
                return GithubError("rate_limited", "GitHub rate limit reached.", status, retry)
            return GithubError("no_access", "Access denied.", status)
        if status == 401:
            return GithubError("no_access", "The GitHub token was rejected.", status)
        if status is not None and status >= 500:
            return GithubError("transient", f"GitHub returned {status}.", status)
        if status is not None:
            return GithubError("invalid", f"HTTP {status}.", status)
        if "size limit" in message:
            return GithubError("too_large", "The file exceeds the size limit.")
        if "not approved" in message or "IP-literal" in message or "redirect" in message.lower():
            return GithubError("invalid", message[:200])
        return GithubError("transient", message[:200])
    return GithubError("transient", type(error).__name__)


@dataclass
class TreeEntry:
    path: str
    type: str  # blob | tree
    sha: str
    size: Optional[int] = None


@dataclass
class BranchTree:
    branch: str
    commit_sha: str
    entries: List[TreeEntry] = field(default_factory=list)
    truncated: bool = False


class GithubClient:
    def __init__(self, token: Optional[str] = None, http=None):
        self.token = (token if token is not None else settings.GITHUB_TOKEN or "").strip()
        self._http = http or safe_http("github")
        self.api_calls = 0

    def _api_headers(self, raw: bool = False) -> Dict[str, str]:
        headers = {"Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "Revclyra-Knowledge-Ingestion"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _api_json(self, path: str) -> Any:
        self.api_calls += 1
        try:
            _, _, body = self._http.get_bytes(API + path, headers=self._api_headers(), max_bytes=50 * 1024 * 1024)
        except Exception as exc:
            raise classify(exc) from None
        try:
            return json.loads(body.decode("utf-8"))
        except ValueError:
            raise GithubError("transient", "GitHub returned invalid JSON.") from None

    def repository(self, full_name: str) -> Dict[str, Any]:
        data = self._api_json(f"/repos/{full_name}")
        return {
            "full_name": data.get("full_name") or full_name,
            "default_branch": data.get("default_branch") or "main",
            "private": bool(data.get("private")),
            "license": ((data.get("license") or {}).get("spdx_id") or None),
            "description": (data.get("description") or "")[:1000] or None,
            "archived": bool(data.get("archived")),
        }

    def branches(self, full_name: str, limit: int = 100) -> List[str]:
        names: List[str] = []
        page = 1
        while len(names) < limit and page <= 10:
            data = self._api_json(f"/repos/{full_name}/branches?per_page=100&page={page}")
            if not isinstance(data, list) or not data:
                break
            names.extend(str(item.get("name")) for item in data if item.get("name"))
            if len(data) < 100:
                break
            page += 1
        return names[:limit]

    def branch_tree(self, full_name: str, branch: str) -> BranchTree:
        commit = self._api_json(f"/repos/{full_name}/commits/{quote(branch, safe='')}")
        commit_sha = commit.get("sha")
        tree_sha = ((commit.get("commit") or {}).get("tree") or {}).get("sha")
        if not commit_sha or not tree_sha:
            raise GithubError("not_found", "Branch not found.")
        tree = self._api_json(f"/repos/{full_name}/git/trees/{tree_sha}?recursive=1")
        entries = [TreeEntry(e.get("path", ""), e.get("type", ""), e.get("sha", ""), e.get("size"))
                   for e in tree.get("tree", []) if e.get("type") in ("blob", "tree") and e.get("path")]
        return BranchTree(branch, commit_sha, entries, bool(tree.get("truncated")))

    def file_bytes(self, full_name: str, branch: str, path: str, private: bool, max_bytes: int) -> bytes:
        try:
            if private:
                if not self.token:
                    raise GithubError("no_access", "A private repository needs GITHUB_TOKEN.")
                self.api_calls += 1
                url = f"{API}/repos/{full_name}/contents/{quote(path, safe='/')}?ref={quote(branch, safe='')}"
                _, _, body = self._http.get_bytes(url, headers=self._api_headers(raw=True), max_bytes=max_bytes)
            else:
                _, _, body = self._http.get_bytes(urls.raw_url(full_name, branch, path),
                                                  headers={"User-Agent": "Revclyra-Knowledge-Ingestion"},
                                                  max_bytes=max_bytes)
            return body
        except GithubError:
            raise
        except Exception as exc:
            raise classify(exc) from None

    def check_access(self, full_name: str) -> Tuple[str, Optional[Dict[str, Any]]]:
        """(access_status, repository metadata or None) for the dashboard's Validate action (1 API call)."""
        try:
            return "accessible", self.repository(full_name)
        except GithubError as exc:
            return {"not_found": "not_found", "no_access": "no_access",
                    "rate_limited": "rate_limited"}.get(exc.kind, "error"), None
