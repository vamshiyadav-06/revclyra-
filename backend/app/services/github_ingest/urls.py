"""URL handling for the GitHub crawler: canonical forms, GitHub URL parsing, relative-link resolution and link
extraction from Markdown, HTML and plain text. Pure functions (no network)."""
from __future__ import annotations

import hashlib
import posixpath
import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple
from urllib.parse import quote, unquote, urldefrag, urljoin, urlsplit, urlunsplit

GITHUB_HOSTS = {"github.com", "www.github.com"}
RAW_HOST = "raw.githubusercontent.com"
_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
# github.com/<owner>/<x> paths that are not repositories.
_RESERVED_OWNERS = {"orgs", "settings", "marketplace", "features", "topics", "collections", "sponsors", "login",
                    "logout", "join", "about", "pricing", "explore", "search", "notifications", "new", "apps",
                    "enterprise", "site", "security", "customer-stories", "readme", "trending", "events", "codespaces"}
# Repository sub-pages that carry no ingestible content.
_SKIPPED_REPO_PAGES = {"issues", "pulls", "pull", "actions", "projects", "security", "pulse", "graphs", "network",
                       "stargazers", "watchers", "forks", "settings", "releases", "tags", "compare", "commits",
                       "commit", "discussions", "wiki", "milestones", "labels", "branches", "activity", "deployments",
                       "packages", "contributors", "search", "archive", "network", "edit", "new", "delete", "find",
                       "blame", "invitations", "community"}
_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".bmp", ".mp4", ".mov", ".webm", ".mp3"}


def url_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def canonical(url: str) -> Optional[str]:
    """https only, lower-case host, no fragment, no default port, no trailing slash on paths (except root).
    None for anything that is not an http(s) URL."""
    try:
        url, _ = urldefrag((url or "").strip())
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    host = parts.hostname.lower().rstrip(".")
    if parts.port not in (None, 443, 80):
        return None
    if parts.username or parts.password:
        return None
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if len(path) > 1:
        path = path.rstrip("/")
    return urlunsplit(("https", host, path, parts.query, ""))


@dataclass(frozen=True)
class GithubRef:
    """A parsed github.com / raw.githubusercontent.com URL."""
    owner: str
    repo: str
    kind: str  # repo | tree | blob | skip
    rest: Tuple[str, ...] = ()  # path segments after tree/ or blob/ (branch and path, not yet split)
    reason: Optional[str] = None

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"

    @property
    def repo_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}"


def parse_github(url: str) -> Optional[GithubRef]:
    """None when the URL is not a GitHub repository URL at all."""
    canon = canonical(url)
    if not canon:
        return None
    parts = urlsplit(canon)
    segments = [unquote(s) for s in parts.path.split("/") if s]
    if parts.hostname == RAW_HOST:
        if len(segments) < 4:
            return None
        owner, repo = segments[0], segments[1]
        rest = segments[2:]
        if rest[0] == "refs" and len(rest) > 3 and rest[1] == "heads":
            rest = rest[2:]
        return GithubRef(owner, repo, "blob", tuple(rest)) if _valid(owner, repo) else None
    if parts.hostname not in GITHUB_HOSTS or len(segments) < 2:
        return None
    owner, repo = segments[0], segments[1]
    if owner.lower() in _RESERVED_OWNERS or not _valid(owner, repo):
        return None
    if repo.endswith(".git"):
        repo = repo[:-4]
    if len(segments) == 2:
        return GithubRef(owner, repo, "repo")
    page = segments[2]
    if page in ("tree", "blob", "raw") and len(segments) >= 4:
        return GithubRef(owner, repo, "tree" if page == "tree" else "blob", tuple(segments[3:]))
    if page in _SKIPPED_REPO_PAGES:
        return GithubRef(owner, repo, "skip", reason=f"github_{page}")
    return GithubRef(owner, repo, "skip", reason="github_other")


def _valid(owner: str, repo: str) -> bool:
    return bool(_NAME.match(owner) and _NAME.match(repo)) and owner not in (".", "..") and repo not in (".", "..")


def repository_url(url: str) -> Optional[str]:
    """Canonical https://github.com/owner/name for any URL inside a repository; None otherwise."""
    ref = parse_github(url)
    return ref.repo_url if ref else None


def split_branch(rest: Sequence[str], branches: Iterable[str]) -> Tuple[Optional[str], str]:
    """tree/blob segments -> (branch, path). Branch names may contain '/', so the longest known branch that
    prefixes the segments wins; with no known branch, the first segment is the branch."""
    known = set(branches or ())
    for size in range(len(rest), 0, -1):
        candidate = "/".join(rest[:size])
        if candidate in known:
            return candidate, "/".join(rest[size:])
    if not rest:
        return None, ""
    return rest[0], "/".join(rest[1:])


def blob_url(full_name: str, branch: str, path: str) -> str:
    return f"https://github.com/{full_name}/blob/{quote(branch, safe='/')}/{quote(path, safe='/')}"


def tree_url(full_name: str, branch: str, path: str = "") -> str:
    base = f"https://github.com/{full_name}/tree/{quote(branch, safe='/')}"
    return f"{base}/{quote(path, safe='/')}" if path else base


def raw_url(full_name: str, branch: str, path: str) -> str:
    return f"https://{RAW_HOST}/{full_name}/{quote(branch, safe='/')}/{quote(path, safe='/')}"


def resolve(href: str, base_url: str) -> Optional[str]:
    """Absolute canonical URL of a link found in a document at base_url. Relative links in a repository file
    resolve against the file's folder in the same branch, as GitHub renders them; a root-relative '/x' resolves
    against github.com (e.g. '/SAP-samples/abap-cheat-sheets/tree/v757')."""
    href = (href or "").strip().strip("<>").strip()
    if not href or href.startswith(("#", "mailto:", "javascript:", "data:", "tel:", "ftp:")):
        return None
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", href) and not href.lower().startswith(("http:", "https:")):
        return None
    base = parse_github(base_url)
    if base and base.kind in ("blob", "tree") and not re.match(r"^https?://", href, re.I):
        # base_url is canonical blob/tree URL: https://github.com/o/r/blob/<branch>/<path>; resolve the path.
        target, _ = urldefrag(href)
        if not target:
            return None
        if target.startswith("/"):
            return canonical(urljoin("https://github.com", target))
        base_path = urlsplit(base_url).path
        directory = base_path if base.kind == "tree" else posixpath.dirname(base_path)
        resolved = posixpath.normpath(posixpath.join(directory, unquote(target)))
        query = urlsplit(target).query
        absolute = urlunsplit(("https", "github.com", quote(resolved, safe="/"), query, ""))
        # A relative link to a folder renders as tree/, to a file as blob/: GitHub redirects either way, and the
        # crawler parses both alike.
        return canonical(absolute)
    return canonical(urljoin(base_url, href))


def is_probably_image(url: str) -> bool:
    path = urlsplit(url).path.lower()
    return any(path.endswith(ext) for ext in _IMAGE_EXT)


_MD_LINK = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^\"']*[\"'])?\s*\)")
_MD_REF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+[\"'(].*)?$", re.M)
_HTML_HREF = re.compile(r"""<a\s[^>]*?href\s*=\s*["']([^"']+)["']""", re.I)
_BARE_URL = re.compile(r"""https?://[^\s<>"'`)\]}|]+""", re.I)


def extract_links(text: str, base_url: str, kind: str = "markdown", limit: int = 2000) -> List[str]:
    """Unique absolute URLs (document order) from Markdown/HTML/plain text, without images."""
    found: List[str] = []
    seen = set()
    raw: List[str] = []
    if kind == "html":
        raw.extend(_html_links(text))
    else:
        for match in _MD_LINK.finditer(text or ""):
            if match.group(0).startswith("!"):
                continue  # image
            raw.append(match.group(1))
        raw.extend(m.group(1) for m in _MD_REF.finditer(text or ""))
        raw.extend(_HTML_HREF.findall(text or ""))  # Markdown may embed HTML
    raw.extend(m.group(0).rstrip(".,;:!?'\"") for m in _BARE_URL.finditer(text or ""))
    for href in raw:
        url = resolve(href, base_url)
        if not url or url in seen or is_probably_image(url) or url == canonical(base_url):
            continue
        seen.add(url)
        found.append(url)
        if len(found) >= limit:
            break
    return found


def _html_links(html: str) -> List[str]:
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html or "", "html.parser")
        return [a.get("href") for a in soup.find_all("a", href=True)]
    except Exception:
        return _HTML_HREF.findall(html or "")
