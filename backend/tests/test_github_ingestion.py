"""GitHub knowledge ingestion: URL handling, content conversion, the recursive crawler against a fake GitHub
(no network), incremental sync, job control and the admin API.

The fake repository mirrors SAP-samples/abap-cheat-sheets: a README on `main` linking the branches `v757` and
`rap` (absolute and root-relative), relative documentation links, a link back to `main` (a cycle), identical files
on two branches, an approved SAP Help page that links further pages, another repository, and out-of-scope links.
"""
import hashlib
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.ingestion import task_queue as tq
from backend.app.ingestion.worker import drain_job_inline
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.models.github_ingestion import (DiscoveredLink, GithubCrawlSettings, GithubDocument,
                                                 GithubIngestionJob, GithubIngestionLog, GithubRepository,
                                                 IngestionRelationship)
from backend.app.security.safe_http import SafeHttpError
from backend.app.services import document_processing_service as dps
from backend.app.services.github_ingest import content, crawler, urls
from backend.app.services.github_ingest.github_api import BranchTree, GithubError, TreeEntry

REPO = "SAP-samples/abap-cheat-sheets"
OTHER = "SAP-samples/other-repo"
GH = "https://github.com"
HELP = "https://help.sap.com/docs/abap"

GUIDE = b"# Guide\n\nSee the [README](../README.md) and the [data](data.json).\n\nABAP SELECT statements.\n"
MAIN_README = (
    "# ABAP cheat sheets\n\n"
    "| Branch | |\n|---|---|\n"
    f"| [v757]({GH}/{REPO}/tree/v757) | ABAP 7.57 |\n"
    f"| [rap](/{REPO}/tree/rap) | RAP BDL cheat sheets |\n\n"
    "Read the [guide](docs/guide.md).\n"
    f"See [ABAP keyword docs]({HELP}/page1.html).\n"
    f"Report problems in [issues]({GH}/{REPO}/issues/1).\n"
    "![logo](img/logo.png)\n"
    f"Related: [other repo]({GH}/{OTHER}).\n"
    "Background: https://en.wikipedia.org/wiki/ABAP\n"
).encode()


def sha(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


class FakeGithub:
    """GithubClient stand-in: repositories as {full_name: {branch: {path: bytes}}}."""

    def __init__(self, repos):
        self.repos = repos
        self.token = ""
        self.api_calls = 0
        self.downloads = []
        self.fail = {}  # method name -> exception to raise once

    def _maybe_fail(self, name):
        if name in self.fail:
            raise self.fail.pop(name)

    def repository(self, full_name):
        self.api_calls += 1
        self._maybe_fail("repository")
        if full_name not in self.repos:
            raise GithubError("not_found", "Not found.", 404)
        return {"full_name": full_name, "default_branch": "main", "private": False, "license": "Apache-2.0",
                "description": "test", "archived": False}

    def branches(self, full_name, limit=100):
        self.api_calls += 1
        return list(self.repos[full_name])[:limit]

    def branch_tree(self, full_name, branch):
        self.api_calls += 2
        files = self.repos[full_name][branch]
        folders = sorted({p.rsplit("/", 1)[0] for p in files if "/" in p})
        entries = [TreeEntry(p, "blob", sha(d), len(d)) for p, d in files.items()]
        entries += [TreeEntry(f, "tree", sha(f.encode())) for f in folders]
        return BranchTree(branch, sha(repr(sorted(files.items())).encode()), entries)

    def check_access(self, full_name):
        try:
            return "accessible", self.repository(full_name)
        except GithubError as exc:
            return exc.kind, None

    def file_bytes(self, full_name, branch, path, private, max_bytes):
        self.downloads.append((full_name, branch, path))
        return self.repos[full_name][branch][path]


class FakeWeb:
    def __init__(self, pages):
        self.pages = pages
        self.fetched = []
        self.robots = {}  # host -> robots.txt text (none: 404)

    def get_bytes(self, url, headers=None, max_bytes=None, allowed_content_types=None):
        if url.endswith("/robots.txt"):
            host = url.split("/")[2]
            if host in self.robots:
                return url, {"content-type": "text/plain"}, self.robots[host].encode()
            raise SafeHttpError("Outbound HTTP returned status 404.", status_code=404)
        self.fetched.append(url)
        if url not in self.pages:
            raise SafeHttpError("Outbound HTTP returned status 404.", status_code=404)
        return url, {"content-type": "text/html; charset=utf-8"}, self.pages[url]


def page(title, body, *links):
    anchors = "".join(f'<a href="{href}">{href}</a>' for href in links)
    return (f"<html><head><title>{title}</title><script>x()</script></head><body><nav>menu</nav><main>"
            f"<h1>{title}</h1><p>{body}</p>{anchors}</main></body></html>").encode()


def fake_repos():
    return {
        REPO: {
            "main": {"README.md": MAIN_README, "docs/guide.md": GUIDE, "docs/data.json": b'{"table": "DFKKOP"}',
                     "img/logo.png": b"\x89PNG....", "src/zcl_demo.abap": b"CLASS zcl_demo DEFINITION.",
                     "node_modules/x/readme.md": b"# vendored"},
            "v757": {"README.md": f"# ABAP 7.57\n\nBack to [main]({GH}/{REPO}/tree/main).\n".encode(),
                     "docs/guide.md": GUIDE},
            "rap": {"README.md": b"# RAP BDL cheat sheet\n\nBehavior definition language (BDEF) and EML.\n"},
            "feature/x": {"README.md": b"# unlinked feature branch"},
        },
        OTHER: {"main": {"README.md": b"# Other repository\n\nConvergent Invoicing billable items.\n"}},
    }


def fake_web():
    return FakeWeb({
        f"{HELP}/page1.html": page("ABAP Keyword Documentation", "Open SQL SELECT in ABAP " * 5, "page2.html",
                                   f"{HELP}/page1.html"),
        f"{HELP}/page2.html": page("ABAP SQL Joins", "INNER JOIN and LEFT OUTER JOIN in ABAP SQL " * 5, "page3.html"),
        f"{HELP}/page3.html": page("Too deep", "never fetched " * 5),
    })


def _wipe(db):
    for model in (GithubIngestionLog, IngestionRelationship, DiscoveredLink, GithubDocument, GithubIngestionJob,
                  GithubRepository, GithubCrawlSettings):
        db.query(model).delete(synchronize_session=False)
    ids = [d for (d,) in db.query(Document.id).filter(
        Document.source_path.like("github/%") | Document.source_path.like("web/%")).all()]
    if ids:
        db.query(DocumentChunk).filter(DocumentChunk.document_id.in_(ids)).delete(synchronize_session=False)
        db.query(Document).filter(Document.id.in_(ids)).delete(synchronize_session=False)
    db.commit()


def _cancel_ingestion_jobs():
    with SessionLocal() as db:
        while tq.active_job(db) is not None:
            tq.cancel_job(db)


@pytest.fixture
def gh(tmp_path, monkeypatch):
    docs = tmp_path / "documents"
    docs.mkdir()
    monkeypatch.setattr(settings, "DOCUMENTS_DIR", docs)
    monkeypatch.setattr(settings, "INGESTION_WORKER_MODE", "external")  # tests drain the queue themselves
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    monkeypatch.setattr(settings, "MALWARE_SCAN_ENABLED", False)
    monkeypatch.setattr(settings, "SSRF_ALLOWED_DOMAINS",
                        "help.sap.com,learning.sap.com,github.com,api.github.com,raw.githubusercontent.com")
    unit = [1.0] + [0.0] * (settings.EMBEDDING_DIM - 1)
    monkeypatch.setattr(dps.embedding_service, "embed_batch", lambda texts, **kw: [list(unit) for _ in texts])
    monkeypatch.setattr(dps.embedding_service, "embed_text", lambda text: list(unit))
    monkeypatch.setattr(dps.embedding_service, "embed_profile_batch",
                        lambda key, texts, **kw: [list(unit) for _ in texts])
    from backend.app.services import knowledge_classification_worker as kcw
    monkeypatch.setattr(kcw.classification_worker, "enqueue", lambda document_id: True)
    _cancel_ingestion_jobs()
    with SessionLocal() as db:
        _wipe(db)
        row = crawler.crawl_settings(db)
        row.request_delay_ms = 0
        db.commit()
    github, web = FakeGithub(fake_repos()), fake_web()
    worker = crawler.Crawler(SessionLocal, client=github, external_http=web, sleep=lambda s: None)
    yield SimpleNamespace(github=github, web=web, worker=worker, docs=docs)
    _cancel_ingestion_jobs()
    with SessionLocal() as db:
        _wipe(db)


def add_repo(url=f"{GH}/{REPO}"):
    with SessionLocal() as db:
        repo, _ = crawler.register_repository(db, url, None)
        return repo.id


def start(mode="sync"):
    with SessionLocal() as db:
        return crawler.start_job(db, None, mode).id


def run(worker, limit=500):
    steps = 0
    while steps < limit:
        with SessionLocal() as db:
            link_id = crawler.claim(db, "test-owner")
        if link_id is None:
            return steps
        worker.process(link_id, "test-owner")
        steps += 1
    raise AssertionError("crawl did not finish")


def links_of(job_id):
    with SessionLocal() as db:
        return {l.url: l for l in db.query(DiscoveredLink).filter(DiscoveredLink.job_id == job_id)}


def resource(url):
    with SessionLocal() as db:
        return db.query(GithubDocument).filter(GithubDocument.source_url == url).one()


# ============================================================================== URL handling (no database)

@pytest.mark.parametrize("url, kind, rest", [
    (f"{GH}/{REPO}", "repo", ()),
    (f"{GH}/{REPO}.git", "repo", ()),
    (f"{GH}/{REPO}/tree/v757", "tree", ("v757",)),
    (f"{GH}/{REPO}/blob/main/docs/guide.md#intro", "blob", ("main", "docs", "guide.md")),
    (f"https://raw.githubusercontent.com/{REPO}/main/README.md", "blob", ("main", "README.md")),
    (f"{GH}/{REPO}/issues/1", "skip", ()),
])
def test_github_urls_are_classified(url, kind, rest):
    ref = urls.parse_github(url)
    assert (ref.kind, ref.rest, ref.full_name) == (kind, rest, REPO)


def test_non_repository_github_pages_are_not_repositories():
    assert urls.parse_github(f"{GH}/orgs/SAP-samples") is None
    assert urls.parse_github("https://example.com/a/b") is None


def test_branch_names_with_slashes_split_on_the_longest_known_branch():
    assert urls.split_branch(("feature", "x", "docs", "a.md"), ["main", "feature/x"]) == ("feature/x", "docs/a.md")
    assert urls.split_branch(("main", "docs", "a.md"), ["main"]) == ("main", "docs/a.md")


def test_relative_links_resolve_like_github_renders_them():
    base = f"{GH}/{REPO}/blob/main/docs/guide.md"
    assert urls.resolve("../README.md", base) == f"{GH}/{REPO}/blob/main/README.md"
    assert urls.resolve("data.json#x", base) == f"{GH}/{REPO}/blob/main/docs/data.json"
    assert urls.resolve(f"/{REPO}/tree/rap", base) == f"{GH}/{REPO}/tree/rap"
    assert urls.resolve("page2.html", f"{HELP}/page1.html") == f"{HELP}/page2.html"
    for href in ("#top", "mailto:a@b.c", "javascript:alert(1)", "ftp://x/y"):
        assert urls.resolve(href, base) is None


def test_links_are_extracted_from_markdown_and_html_without_images():
    found = urls.extract_links(MAIN_README.decode(), f"{GH}/{REPO}/blob/main/README.md")
    assert f"{GH}/{REPO}/tree/v757" in found and f"{GH}/{REPO}/tree/rap" in found
    assert f"{GH}/{REPO}/blob/main/docs/guide.md" in found
    assert f"{HELP}/page1.html" in found and "https://en.wikipedia.org/wiki/ABAP" in found
    assert not any(u.endswith("logo.png") for u in found)
    html = urls.extract_links('<a href="b.html">b</a><img src="x.png">', f"{HELP}/a.html", "html")
    assert html == [f"{HELP}/b.html"]


# ============================================================================== content

@pytest.mark.parametrize("path, size, include_code, expected", [
    ("README.md", 10, False, (True, None)),
    ("docs/manual.pdf", 10, False, (True, None)),
    ("db/schema.sql", 10, False, (True, None)),
    ("src/zcl_demo.abap", 10, False, (False, "source_code_disabled")),
    ("src/zcl_demo.abap", 10, True, (True, None)),
    ("node_modules/x/readme.md", 10, False, (False, "excluded_folder")),
    ("package-lock.json", 10, False, (False, "excluded_file")),
    ("config/.env", 10, False, (False, "excluded_file")),
    ("img/logo.png", 10, False, (False, "unsupported_type")),
    ("big.md", 10_000_000, False, (False, "too_large")),
    # Found live in SAP-samples/abap-cheat-sheets: abapGit metadata and object files are not documentation.
    (".abapgit.xml", 10, False, (False, "excluded_file")),
    (".reuse/dep5.txt", 10, False, (False, "excluded_folder")),
    ("src/zcl_demo_abap_aux.clas.xml", 10, False, (False, "source_code_disabled")),
    ("src/zcl_demo_abap_aux.clas.testclasses.abap", 10, False, (False, "source_code_disabled")),
    ("src/zdemo_abap_rap_ro_m.ddls.asddls", 10, False, (False, "source_code_disabled")),
    ("src/package.devc.xml", 10, False, (False, "source_code_disabled")),
    ("src/zcl_demo_abap_aux.clas.xml", 10, True, (True, None)),
    ("docs/release.notes.xml", 10, False, (True, None)),
])
def test_eligible_files(path, size, include_code, expected):
    assert content.eligible_path(path, size, 5 * 1024 * 1024, include_code) == expected


def test_html_becomes_markdown_with_its_source_and_without_scripts():
    prepared = content.prepare(f"{HELP}/page1.html", "page1.html",
                               page("ABAP Keyword Documentation", "Open SQL " * 10, "page2.html"), "text/html")
    text = prepared.data.decode()
    assert text.startswith("# ABAP Keyword Documentation\n\nSource: https://help.sap.com/docs/abap/page1.html")
    assert "x()" not in text and "menu" not in text
    assert prepared.filename.endswith(".md")


def test_sql_and_json_are_stored_as_text_never_executed():
    prepared = content.prepare(f"{GH}/{REPO}/blob/main/db/a.sql", "db/a.sql", b"DROP TABLE users;")
    assert prepared.filename == "a.md" and b"```sql\nDROP TABLE users;\n```" in prepared.data
    with pytest.raises(ValueError):
        content.prepare("u", "x.pdf", b"not a pdf")
    with pytest.raises(ValueError):
        content.prepare("u", "x.txt", b"\x00\x01binary")


@pytest.mark.parametrize("name", ["images/place_holder.txt", "notes.md", "data.json"])
def test_whitespace_only_files_are_skipped_not_sent_to_the_pipeline(name):
    with pytest.raises(ValueError, match="no_readable_text"):
        content.prepare(f"{GH}/{REPO}/blob/main/{name}", name, b"\n \r\n")


def test_categories_do_not_discard_unmatched_content():
    assert content.categorize("Convergent Invoicing creates billing documents from billable items") == \
        "Convergent Invoicing"
    assert content.categorize("RAP behavior definition with EML") == "RAP"
    assert content.categorize("nothing relevant") == "Other"


# ============================================================================== crawler

def test_adding_twenty_urls_only_stores_them(gh):
    with SessionLocal() as db:
        for n in range(20):
            crawler.register_repository(db, f"{GH}/owner{n}/repo{n}", None)
        assert db.query(GithubRepository).count() == 20
        assert db.query(GithubIngestionJob).count() == 0
        assert db.query(DiscoveredLink).count() == 0
    assert gh.github.api_calls == 0 and gh.github.downloads == [] and gh.web.fetched == []


def test_start_crawls_branches_nested_links_and_approved_external_pages(gh):
    add_repo()
    job_id = start()
    run(gh.worker)
    found = links_of(job_id)

    # Level 2-3: default branch tree, then every eligible file of it.
    assert found[f"{GH}/{REPO}/tree/main"].kind == "branch"
    for path in ("README.md", "docs/guide.md", "docs/data.json"):
        assert found[f"{GH}/{REPO}/blob/main/{path}"].status == "done"
    assert f"{GH}/{REPO}/blob/main/src/zcl_demo.abap" not in found  # source code off by default
    assert f"{GH}/{REPO}/blob/main/node_modules/x/readme.md" not in found
    # Level 4-6: branches linked from the README (absolute and root-relative) are crawled; unlinked are not.
    assert found[f"{GH}/{REPO}/tree/v757"].status == "done" and found[f"{GH}/{REPO}/tree/rap"].status == "done"
    assert f"{GH}/{REPO}/tree/feature/x" not in found
    assert ("SAP-samples/abap-cheat-sheets", "rap", "README.md") in gh.github.downloads
    # The cycle (v757 README -> tree/main) and repeated links are fetched once.
    assert len(gh.github.downloads) == len(set(gh.github.downloads))
    assert found[f"{GH}/{REPO}/tree/main"].depth == 0
    # Approved external documentation, recursively, within max_external_depth (2).
    assert gh.web.fetched == [f"{HELP}/page1.html", f"{HELP}/page2.html"]
    assert found[f"{HELP}/page3.html"].skip_reason == "max_external_depth"
    # Linked repository followed; out-of-scope links recorded with a reason.
    assert found[f"{GH}/{OTHER}"].status == "done"
    assert found[f"{GH}/{REPO}/issues/1"].skip_reason == "github_issues"
    assert found["https://en.wikipedia.org/wiki/ABAP"].skip_reason == "domain_not_approved"

    with SessionLocal() as db:
        job = db.get(GithubIngestionJob, job_id)
        assert job.status == "completed" and job.failed == 0
        assert job.branches_discovered == 4  # main, v757, rap, other-repo main
        assert job.external_processed == 2 and job.linked_repositories == 1
        assert job.duplicates == 1  # v757 docs/guide.md has the same bytes as main's
        readme = db.query(GithubDocument).filter(
            GithubDocument.source_url == f"{GH}/{REPO}/blob/main/README.md").one()
        assert readme.parent_url == f"{GH}/{REPO}/tree/main" and readme.branch == "main"
        assert readme.commit_sha and readme.title == "ABAP cheat sheets"
        document = db.get(Document, readme.document_id)
        assert document.source_path == "github/SAP-samples/abap-cheat-sheets/main/README.md"
        assert document.source_tier == "unreviewed" and document.file_hash == hashlib.sha256(MAIN_README).hexdigest()
        main_guide = resource_in(db, f"{GH}/{REPO}/blob/main/docs/guide.md")
        v757_guide = resource_in(db, f"{GH}/{REPO}/blob/v757/docs/guide.md")
        assert v757_guide.status == "duplicate" and v757_guide.document_id == main_guide.document_id
        help_page = resource_in(db, f"{HELP}/page2.html")
        assert help_page.parent_url == f"{HELP}/page1.html"
        assert db.get(Document, help_page.document_id).source_path.startswith("web/help.sap.com/docs/abap/")
        edges = {(e.parent_url, e.child_url, e.relation) for e in db.query(IngestionRelationship)
                 .filter(IngestionRelationship.job_id == job_id)}
        assert (f"{GH}/{REPO}/blob/main/README.md", f"{GH}/{REPO}/tree/v757", "links_to") in edges
        assert (f"{GH}/{REPO}/tree/main", f"{GH}/{REPO}/blob/main/README.md", "contains") in edges


def resource_in(db, url):
    return db.query(GithubDocument).filter(GithubDocument.source_url == url).one()


def test_ingested_content_is_chunked_into_the_existing_knowledge_base(gh):
    add_repo()
    start()
    run(gh.worker)
    with SessionLocal() as db:
        ingestion_job = tq.active_job(db)
        assert ingestion_job is not None
        job_id = ingestion_job.id
    drain_job_inline(job_id)
    with SessionLocal() as db:
        readme = resource_in(db, f"{GH}/{REPO}/blob/main/README.md")
        document = db.get(Document, readme.document_id)
        assert document.status == "completed"
        chunks = db.query(DocumentChunk).filter(DocumentChunk.document_id == document.id).all()
        assert chunks and any("ABAP cheat sheets" in c.chunk_text for c in chunks)
        # Admin citations of this chunk keep the original GitHub URL (citations store no chunk id).
        from backend.app.api.messages import source_rows
        from backend.app.services.github_ingest.status import source_links
        url = f"{GH}/{REPO}/blob/main/README.md"
        assert source_links(db, [chunks[0].id, "not-a-chunk", None]) == {chunks[0].id: url}
        rows = source_rows(None, [{"document": "README.md", "chunk_id": chunks[0].id, "page": 1, "score": 0.8,
                                   "snippet": "x"},
                                  {"document": "upload.pdf", "chunk_id": "other", "page": 1, "score": 0.5,
                                   "snippet": "y"}], [], [], db=db)
        assert [r.source_url for r in rows] == [url, None] and rows[0].chunk_id == "chunk-ref"


def test_a_second_run_skips_unchanged_files_and_applies_changes_and_deletions(gh):
    add_repo()
    first = start()
    run(gh.worker)
    with SessionLocal() as db:
        old_readme_doc = resource_in(db, f"{GH}/{REPO}/blob/main/README.md").document_id
        data_doc = resource_in(db, f"{GH}/{REPO}/blob/main/docs/data.json").document_id
    gh.github.repos[REPO]["main"]["README.md"] = MAIN_README + b"\nNew section about EML.\n"
    del gh.github.repos[REPO]["main"]["docs/data.json"]
    gh.github.downloads.clear()
    gh.web.fetched.clear()
    second = start()
    run(gh.worker)
    downloaded = {(b, p) for _, b, p in gh.github.downloads}
    assert ("main", "README.md") in downloaded
    assert ("main", "docs/guide.md") not in downloaded and ("v757", "README.md") not in downloaded
    with SessionLocal() as db:
        job = db.get(GithubIngestionJob, second)
        assert job.files_unchanged >= 4 and job.documents_removed == 1
        readme = resource_in(db, f"{GH}/{REPO}/blob/main/README.md")
        assert readme.document_id != old_readme_doc and db.get(Document, old_readme_doc) is None
        assert resource_in(db, f"{GH}/{REPO}/blob/main/docs/data.json").status == "removed"
        assert db.get(Document, data_doc) is None
        # Links of unchanged files are still followed: v757 and rap stay in the crawl.
        assert db.query(DiscoveredLink).filter(DiscoveredLink.job_id == second,
                                               DiscoveredLink.url == f"{GH}/{REPO}/tree/v757").one().status == "done"
    assert first != second


def test_full_mode_reprocesses_unchanged_files(gh):
    add_repo()
    start()
    run(gh.worker)
    gh.github.downloads.clear()
    job_id = start("full")
    run(gh.worker)
    assert ("SAP-samples/abap-cheat-sheets", "main", "docs/guide.md") in gh.github.downloads
    with SessionLocal() as db:
        assert resource_in(db, f"{GH}/{REPO}/blob/main/README.md").status == "registered"
        assert db.get(GithubIngestionJob, job_id).duplicates == 1  # only the real cross-branch duplicate


def test_limits_stop_uncontrolled_crawling(gh):
    with SessionLocal() as db:
        crawler.update_settings(db, {"max_depth": 0, "follow_linked_repositories": False}, None)
    add_repo()
    job_id = start()
    run(gh.worker)
    found = links_of(job_id)
    assert found[f"{GH}/{REPO}/tree/v757"].skip_reason == "max_depth"
    assert f"{GH}/{OTHER}" not in found or found[f"{GH}/{OTHER}"].status == "skipped"
    assert gh.web.fetched == []


def test_url_limit_is_enforced(gh):
    with SessionLocal() as db:
        crawler.update_settings(db, {"max_urls_per_job": 3}, None)
    add_repo()
    job_id = start()
    run(gh.worker)
    with SessionLocal() as db:
        fetchable = db.query(DiscoveredLink).filter(DiscoveredLink.job_id == job_id,
                                                    DiscoveredLink.kind != "ignored").count()
        assert fetchable == 3 and db.get(GithubIngestionJob, job_id).limit_reached


def test_url_limit_holds_when_two_workers_insert_at_once(gh):
    """Live regression: two concurrent branch listings each saw only their own uncommitted links and together
    admitted more links than max_urls_per_job."""
    import threading
    with SessionLocal() as db:
        crawler.update_settings(db, {"max_urls_per_job": 3}, None)
    add_repo()
    job_id = start()  # 1 fetchable link: the repository
    base = f"{GH}/{REPO}/blob/main"
    with SessionLocal() as db_a, SessionLocal() as db_b:
        job_a, job_b = db_a.get(GithubIngestionJob, job_id), db_b.get(GithubIngestionJob, job_id)
        for name in ("a1.md", "a2.md"):
            crawler._insert_link(db_a, job_a, f"{base}/{name}", "blob", depth=0, external_depth=0)
        errors = []

        def worker_b():
            try:
                for name in ("b1.md", "b2.md"):
                    crawler._insert_link(db_b, job_b, f"{base}/{name}", "blob", depth=0, external_depth=0)
                db_b.commit()
            except Exception as exc:  # pragma: no cover
                errors.append(exc)
                db_b.rollback()

        thread = threading.Thread(target=worker_b)
        thread.start()
        thread.join(1.0)  # B is waiting for A's frontier lock
        db_a.commit()
        thread.join(15)
    assert not errors
    with SessionLocal() as db:
        kinds = {link.url.rsplit("/", 1)[-1]: link.kind for link in
                 db.query(DiscoveredLink).filter(DiscoveredLink.job_id == job_id)}
    assert sum(1 for kind in kinds.values() if kind != "ignored") == 3
    assert kinds["b1.md"] == kinds["b2.md"] == "ignored"


def test_robots_disallowed_pages_are_recorded_but_never_admitted_or_fetched(gh):
    """Live: help.sap.com's robots.txt disallows every crawler but search engines; its 276 links had used up the
    URL limit before being skipped, crowding out developers.sap.com and community.sap.com links."""
    gh.web.robots["help.sap.com"] = "User-agent: *\nDisallow: /\n\nUser-agent: Googlebot\nAllow: /\n"
    add_repo()
    job_id = start()
    run(gh.worker)
    page1 = links_of(job_id)[f"{HELP}/page1.html"]
    assert page1.kind == "ignored" and page1.skip_reason == "robots_txt"
    assert not any("help.sap.com" in url for url in gh.web.fetched)


def test_only_approved_domains_that_the_deployment_allows_are_followed(gh, monkeypatch):
    monkeypatch.setattr(settings, "SSRF_ALLOWED_DOMAINS", "github.com,api.github.com,raw.githubusercontent.com")
    assert crawler.effective_external_domains("help.sap.com,learning.sap.com") == []
    monkeypatch.setattr(settings, "SSRF_ALLOWED_DOMAINS", "help.sap.com")
    assert crawler.effective_external_domains("help.sap.com, evil.example.com, github.com") == ["help.sap.com"]
    with pytest.raises(crawler.JobError):
        crawler.normalise_domains("not a domain")


def test_pause_resume_stop_and_retry_failed(gh):
    add_repo()
    job_id = start()
    with SessionLocal() as db:
        crawler.pause_job(db, job_id)
    with SessionLocal() as db:
        assert crawler.claim(db, "w") is None  # paused jobs are not worked
        crawler.resume_job(db, job_id)
    gh.github.fail["repository"] = GithubError("no_access", "Access denied.", 403)
    run(gh.worker)
    with SessionLocal() as db:
        job = db.get(GithubIngestionJob, job_id)
        assert job.status == "completed" and job.failed == 1
        assert db.query(GithubRepository).one().access_status == "no_access"
        job, count = crawler.retry_failed(db, job_id)
        assert count == 1 and job.status == "running"
    run(gh.worker)
    with SessionLocal() as db:
        job = db.get(GithubIngestionJob, job_id)
        assert job.status == "completed" and job.failed == 0 and job.documents_registered > 0
    second = start()
    with SessionLocal() as db:
        crawler.stop_job(db, second)
        assert crawler.claim(db, "w") is None
        assert db.query(DiscoveredLink).filter(DiscoveredLink.job_id == second).one().status == "cancelled"


def test_rate_limit_defers_api_calls_without_failing(gh):
    add_repo()
    job_id = start()
    gh.github.fail["repository"] = GithubError("rate_limited", "limit", 403)
    with SessionLocal() as db:
        link_id = crawler.claim(db, "w")
    gh.worker.process(link_id, "w")
    with SessionLocal() as db:
        link = db.get(DiscoveredLink, link_id)
        job = db.get(GithubIngestionJob, job_id)
        assert link.status == "queued" and link.next_attempt_at is not None and link.attempts == 0
        assert job.api_blocked_until is not None and job.failed == 0
        assert crawler.claim(db, "w") is None  # API links wait for the reset; the job stays open
        assert db.get(GithubIngestionJob, job_id).status == "running"


def test_only_one_job_at_a_time_and_none_without_repositories(gh):
    with pytest.raises(crawler.JobError):
        start()
    add_repo()
    start()
    with pytest.raises(crawler.JobError):
        start()


def test_two_workers_never_claim_the_same_link(gh):
    add_repo()
    add_repo(f"{GH}/{OTHER}")
    start()
    with SessionLocal() as db1, SessionLocal() as db2:
        first, second = crawler.claim(db1, "a"), crawler.claim(db2, "b")
    assert first and second and first != second


def test_workers_sharing_a_link_and_the_job_row_do_not_deadlock(gh):
    """Live regression: worker B updated the job row and then waited on a link worker A had inserted, while A
    waited on the job row (Postgres "deadlock detected"). Job-row writes now happen once, at commit."""
    import threading
    from sqlalchemy import text
    add_repo()
    job_id = start()
    url = f"{GH}/{REPO}/blob/main/shared.md"
    with SessionLocal() as db_a, SessionLocal() as db_b:
        for db in (db_a, db_b):
            db.execute(text("SET lock_timeout = '10s'"))
        job_a, job_b = db_a.get(GithubIngestionJob, job_id), db_b.get(GithubIngestionJob, job_id)
        assert crawler._insert_link(db_a, job_a, url, "blob", depth=0, external_depth=0)
        errors, inserted = [], []

        def worker_b():
            try:
                crawler._bump(db_b, job_id, files_discovered=1)
                inserted.append(crawler._insert_link(db_b, job_b, url, "blob", depth=0, external_depth=0))
                db_b.commit()
            except Exception as exc:  # pragma: no cover - the failure being guarded against
                errors.append(exc)
                db_b.rollback()

        thread = threading.Thread(target=worker_b)
        thread.start()
        thread.join(1.5)  # B now waits on A's uncommitted insert
        crawler._bump(db_a, job_id, files_discovered=2)
        db_a.commit()  # before the fix: blocked on B's job-row lock -> deadlock
        thread.join(15)
    assert not errors and inserted == [False]
    with SessionLocal() as db:
        job = db.get(GithubIngestionJob, job_id)
        assert job.files_discovered == 3 and job.links_discovered == 2  # the repo link and shared.md


def test_job_counter_writes_apply_at_commit_and_are_dropped_on_rollback(gh):
    add_repo()
    job_id = start()
    with SessionLocal() as db:
        crawler._bump(db, job_id, failed=5)
        db.rollback()
        crawler._bump(db, job_id, failed=1)
        crawler._set_job(db, job_id, limit_reached=True)
        db.commit()
        crawler._bump(db, job_id, failed=1)
        db.commit()
    with SessionLocal() as db:
        job = db.get(GithubIngestionJob, job_id)
        assert job.failed == 2 and job.limit_reached is True


def test_upload_file_parsing():
    data = b"url\nhttps://github.com/a/b\nhttps://github.com/c/d, note\nhttps://github.com/a/b\n"
    assert crawler.parse_url_file(data) == ["https://github.com/a/b", "https://github.com/c/d"]


# ============================================================================== admin API

@pytest.fixture
def api(gh, monkeypatch):
    from backend.app.main import app
    from backend.app.security.auth import get_current_admin_user
    from backend.app.services import audit_log
    from backend.app.api import github_ingestion as module
    admin = SimpleNamespace(id=str(uuid.uuid4()), email="admin@example.com", is_admin=True)
    app.dependency_overrides[get_current_admin_user] = lambda: admin
    monkeypatch.setattr(audit_log, "record", lambda *a, **k: None)
    monkeypatch.setattr(module.runner, "ensure_running", lambda: 0)
    monkeypatch.setattr(module, "GithubClient", lambda: gh.github)
    monkeypatch.setattr(settings, "GITHUB_TOKEN", "ghp_secret_token_value_123456")
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_api_adds_and_uploads_urls_without_processing(api, gh):
    prefix = f"{settings.API_V1_STR}/admin/github-ingestion"
    r = api.post(f"{prefix}/repositories", json={"urls": [f"{GH}/{REPO}", "https://example.com/x", f"{GH}/{REPO}/"]})
    assert r.status_code == 200
    body = r.json()
    assert len(body["added"]) == 1 and len(body["existing"]) == 1 and len(body["invalid"]) == 1
    urls_file = "\n".join(f"{GH}/org{n}/repo{n}" for n in range(20)).encode()
    r = api.post(f"{prefix}/repositories/upload", files={"file": ("repos.txt", urls_file, "text/plain")})
    assert r.status_code == 200 and len(r.json()["added"]) == 20
    overview = api.get(f"{prefix}/overview").json()
    assert len(overview["repositories"]) == 21 and overview["job"] is None
    assert overview["token_configured"] is True and "ghp_secret" not in str(overview)
    assert gh.github.api_calls == 0 and gh.github.downloads == []


def test_api_validate_start_and_control(api, gh):
    prefix = f"{settings.API_V1_STR}/admin/github-ingestion"
    repo_id = api.post(f"{prefix}/repositories", json={"urls": [f"{GH}/{REPO}"]}).json()["added"][0]["id"]
    api.post(f"{prefix}/repositories", json={"urls": [f"{GH}/missing/repo"]})
    validated = api.post(f"{prefix}/repositories/validate", json={}).json()["repositories"]
    assert {r["full_name"]: r["access_status"] for r in validated} == {REPO: "accessible", "missing/repo": "not_found"}
    assert api.patch(f"{prefix}/repositories/{validated[1]['id']}", json={"enabled": False}).json()["enabled"] is False
    job = api.post(f"{prefix}/jobs", json={"mode": "sync"}).json()
    assert job["status"] == "running" and job["repositories_total"] == 1
    assert api.post(f"{prefix}/jobs", json={}).status_code == 409
    assert api.delete(f"{prefix}/repositories/{repo_id}").status_code == 409  # not while a job runs
    assert api.post(f"{prefix}/jobs/{job['id']}/pause").json()["status"] == "paused"
    assert api.post(f"{prefix}/jobs/{job['id']}/resume").json()["status"] == "running"
    run(gh.worker)
    progress = api.get(f"{prefix}/jobs/{job['id']}").json()
    assert progress["status"] == "completed" and progress["progress_percent"] == 100.0
    assert progress["records"]["resources"] > 0 and progress["files_extracted"] > 0
    links = api.get(f"{prefix}/jobs/{job['id']}/links", params={"status": "skipped"}).json()
    assert any(item["skip_reason"] == "domain_not_approved" for item in links["items"])
    assert api.get(f"{prefix}/jobs").json()["jobs"][0]["id"] == job["id"]
    assert any(e["event"] == "job_completed" for e in api.get(f"{prefix}/jobs/{job['id']}/logs").json()["logs"])
    resources = api.get(f"{prefix}/resources", params={"search": "README"}).json()
    assert resources["total"] >= 3 and all(r["source_url"] for r in resources["items"])
    assert api.put(f"{prefix}/settings", json={"max_depth": 99}).status_code == 400


def test_api_starts_nothing_while_the_feature_is_disabled(api, gh, monkeypatch):
    prefix = f"{settings.API_V1_STR}/admin/github-ingestion"
    api.post(f"{prefix}/repositories", json={"urls": [f"{GH}/{REPO}"]})
    job_id = api.post(f"{prefix}/jobs", json={"mode": "sync"}).json()["id"]
    assert api.post(f"{prefix}/jobs/{job_id}/pause").status_code == 200

    monkeypatch.setattr(settings, "GITHUB_INGESTION_ENABLED", False)
    # Without a crawler such a job would stay "running" for ever.
    for path in ("jobs", f"jobs/{job_id}/resume", f"jobs/{job_id}/retry-failed"):
        response = api.post(f"{prefix}/{path}", json={})
        assert response.status_code == 409 and "GITHUB_INGESTION_ENABLED" in response.json()["detail"]
    assert api.get(f"{prefix}/overview").json()["enabled"] is False
    assert api.get(f"{prefix}/jobs/{job_id}").json()["status"] == "paused"
    assert api.post(f"{prefix}/jobs/{job_id}/stop").json()["status"] == "stopped"  # an old job can still be ended
    assert gh.github.downloads == []


def test_no_crawler_thread_starts_while_the_feature_is_disabled(monkeypatch):
    from backend.app.services.github_ingest import runner
    monkeypatch.setattr(settings, "GITHUB_INGESTION_ENABLED", False)
    assert runner.ensure_running() == 0 and runner._threads == []


def test_api_requires_an_administrator():
    from backend.app.main import app
    client = TestClient(app)
    assert client.get(f"{settings.API_V1_STR}/admin/github-ingestion/overview").status_code in (401, 403)
    assert client.post(f"{settings.API_V1_STR}/admin/github-ingestion/jobs", json={}).status_code in (401, 403)


def test_a_file_link_found_before_its_branch_is_listed_is_still_downloaded(gh):
    # main's README links one file of the rap branch directly; the rap tree is listed only afterwards.
    gh.github.repos[REPO]["rap"]["docs/eml.md"] = b"# EML\n\nEntity manipulation language.\n"
    gh.github.repos[REPO]["main"]["README.md"] = MAIN_README.replace(
        f"[rap](/{REPO}/tree/rap)".encode(), f"[EML]({GH}/{REPO}/blob/rap/docs/eml.md)".encode())
    add_repo()
    job_id = start()
    run(gh.worker)
    assert (REPO, "rap", "docs/eml.md") in gh.github.downloads
    found = links_of(job_id)
    assert found[f"{GH}/{REPO}/blob/rap/docs/eml.md"].kind == "blob"
    assert found[f"{GH}/{REPO}/tree/rap"].kind == "branch"
    with SessionLocal() as db:
        assert db.get(GithubIngestionJob, job_id).status == "completed"


def test_safe_http_errors_carry_status_and_rate_limit_headers_only():
    from backend.app.services.github_ingest.github_api import classify
    error = SafeHttpError("Outbound HTTP returned status 403.", status_code=403,
                          rate_limit={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1999999999"})
    result = classify(error)
    assert result.kind == "rate_limited" and result.retry_at is not None
    assert classify(SafeHttpError("x", status_code=403)).kind == "no_access"
    assert classify(SafeHttpError("x", status_code=404)).kind == "not_found"
    assert classify(SafeHttpError("x", status_code=502)).kind == "transient"
    assert str(SafeHttpError("Outbound HTTP returned status 404.")) == "Outbound HTTP returned status 404."
