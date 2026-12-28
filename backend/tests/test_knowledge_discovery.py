"""Automatic discovery in front of Knowledge Intelligence: providers, merge and deduplication, discovery history,
change detection, and the hand-over to the unchanged approval and ingestion workflow.

Same fixtures as test_knowledge_intelligence.py (throwaway PostgreSQL database, stub embeddings). The SAP sites and
the search provider are in-memory fakes; nothing here contacts an external service.
"""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.models.ingestion import utcnow
from backend.app.models.knowledge_update import KnowledgeDiscoveredDocument, KnowledgeSource, KnowledgeUpdate
from backend.app.security.safe_http import SafeHttpError
from backend.app.services.knowledge_intel import monitor, sources, states
from backend.app.services.knowledge_intel.discovery import engine, extracted_text, help_search
from backend.app.services.knowledge_intel.discovery.base import make_document
from backend.app.services.search.base import SearchHit, SearchProviderError
from backend.app.services.search.tavily_provider import TavilySearchProvider
from backend.tests.test_knowledge_intelligence import (BRIM_TEXT, _approve, _found, _marker, _process, _user,
                                                       ki)  # noqa: F401  (ki is a fixture)

PAGE = "https://developers.sap.com/topics/brim.html"
A, B, C, D = ("a" * 32, "b" * 32, "c" * 32, "d" * 32)
HELP = "https://help.sap.com/docs"
ALLOW = "User-agent: *\nDisallow:\n"
DENY = "User-agent: *\nDisallow: /\n\nUser-agent: Googlebot\nAllow: /\n"


class FakeSite:
    """SafeHttpClient stand-in: URL -> text. Serves ETags and answers conditional requests with 304."""

    def __init__(self, pages, robots=ALLOW):
        self.pages = dict(pages)
        self.robots = robots  # text, or an int/None for an HTTP error / no connection
        self.requests = []

    def _body(self, url):
        if url.endswith("/robots.txt"):
            if not isinstance(self.robots, str):
                raise SafeHttpError("no robots", status_code=self.robots)
            return self.robots
        self.requests.append(url)
        if url not in self.pages:
            raise SafeHttpError("missing", status_code=404)
        return self.pages[url]

    def get_bytes(self, url, **kwargs):
        return url, {"content-type": "text/html"}, self._body(url).encode("utf-8")

    @contextmanager
    def stream(self, method, url, *, headers=None, **kwargs):
        body = self._body(url)
        etag = f'"{uuid.uuid5(uuid.NAMESPACE_URL, body)}"'
        same = (headers or {}).get("If-None-Match") == etag
        yield SimpleNamespace(status_code=304 if same else 200,
                              headers={"content-type": "text/html", "etag": etag},
                              iter_bytes=lambda: iter([] if same else [body.encode("utf-8")]))


class FakeSearch:
    is_available = True

    def __init__(self, hits=(), texts=None):
        self.hits = list(hits)
        self.texts = dict(texts or {})
        self.queries = []
        self.extracted = []
        self.fail_search = self.fail_extract = False

    def search(self, query, **kwargs):
        assert kwargs["include_domains"] == ["help.sap.com"]
        self.queries.append(query)
        if self.fail_search:
            raise SearchProviderError("down")
        return list(self.hits)

    def extract(self, urls):
        self.extracted.append(list(urls))
        if self.fail_extract:
            raise SearchProviderError("down")
        return {u: self.texts[u] for u in urls if u in self.texts}


def _hit(url, title="Convergent Invoicing | SAP Help Portal", published=None):
    return SearchHit(title=title, url=url, snippet="", published_date=published)


def _html(marker):
    return "<html><body>" + "".join(f"<p>{p}</p>\n" for p in BRIM_TEXT.format(marker=marker).split("\n\n")) + "</body></html>"


def _portal(body, stamp="1797399934611"):
    """The markdown shape the extract provider really returns for help.sap.com (observed 2026-12-16)."""
    return ("This site uses cookies and related technologies.\n\n*   [Home](https://help.sap.com/docs/)\n\n"
            "# Convergent Invoicing\n\nProvide feedback on our search\n\n"
            f"[Log On](https://help.sap.com/http.svc/login?time={stamp}&url=%2Fdocs)\n\nPDF\n\nFavorite\n\nShare\n\n"
            "## Table of Contents\n\nLoading Table of Contents… \n\n# Convergent Invoicing\n\n"
            f"{body}\n\nSee [Extend Your System](https://help.sap.com/docs/X/{C}.html?version=2608.500 \"Tip\").\n")


@pytest.fixture
def env(ki, monkeypatch):  # noqa: F811
    site, search = FakeSite({}), FakeSearch()
    monkeypatch.setattr(sources, "safe_http", lambda policy: site)
    monkeypatch.setattr(help_search, "search_backend", lambda: search)
    monkeypatch.setattr(extracted_text, "search_backend", lambda: search)
    monkeypatch.setattr(settings, "KI_DISCOVERY_EXTRACT_ENABLED", False)
    monkeypatch.setattr(settings, "KI_DISCOVERY_MAX_DOCUMENTS", 20)

    def make_source(page=PAGE, keywords=("BRIM",)):
        with SessionLocal() as db:
            source = KnowledgeSource(
                key=f"auto-{uuid.uuid4().hex[:8]}", name="SAP BRIM discovery",
                product_category="SAP Convergent Invoicing", access_mechanism=sources.AUTO_DISCOVERY,
                authorization_status=sources.AUTHORIZED, may_discover=True, may_collect=True, may_store=True,
                may_embed=True, may_redistribute=True, enabled=True, sync_interval_hours=24, allowed_groups=["all"],
                official_location=page, config={"keywords": list(keywords)}, fetch_state={})
            sources.validate_source(source)
            db.add(source)
            db.commit()
            return source.id

    return SimpleNamespace(ki=ki, site=site, search=search, make_source=make_source)


def _scan(source_id):
    with SessionLocal() as db:
        return monitor.sync_source(db, db.get(KnowledgeSource, source_id))


def _rows(source_id):
    with SessionLocal() as db:
        rows = db.query(KnowledgeDiscoveredDocument).filter(
            KnowledgeDiscoveredDocument.source_id == source_id).order_by(KnowledgeDiscoveredDocument.url).all()
        db.expunge_all()
        return rows


def _updates(source_id):
    with SessionLocal() as db:
        rows = db.query(KnowledgeUpdate).filter(KnowledgeUpdate.source_id == source_id).order_by(
            KnowledgeUpdate.detected_at).all()
        db.expunge_all()
        return rows


def _source(source_id):
    with SessionLocal() as db:
        source = db.get(KnowledgeSource, source_id)
        db.expunge(source)
        return source


# ---------------------------------------------------------------------------------------------------- whole workflow

def test_a_document_linked_on_the_official_page_is_discovered_approved_and_published(env):
    marker = _marker()
    env.site.pages = {PAGE: '<nav><a href="/about">About</a></nav><main><a href="guide.html">CI update guide</a></main>',
                      "https://developers.sap.com/topics/guide.html": _html(marker)}
    source_id = env.make_source()
    summary = _scan(source_id)
    assert summary["proposed"] == 1 and summary["discovery"]["new"] == 1
    update = _updates(source_id)[0]
    assert update.state == states.PENDING_APPROVAL and update.title == "CI update guide"
    assert update.canonical_url == "https://developers.sap.com/topics/guide.html"
    row = _rows(source_id)[0]
    assert (row.status, row.last_outcome, row.update_id) == ("checked", "proposed", update.id)
    assert _found(marker) == set()  # nothing is published without approval
    _approve(env.ki, update.id)
    assert _process(update.id).state == states.PUBLISHED
    assert _found(marker)


def test_a_search_result_becomes_a_pending_update_from_provider_text(env, monkeypatch):
    monkeypatch.setattr(settings, "KI_DISCOVERY_EXTRACT_ENABLED", True)
    env.site.robots = DENY
    url, marker = f"{HELP}/SAP_CI/{A}/{B}.html", _marker()
    env.search.hits, env.search.texts = [_hit(url)], {url: _portal(BRIM_TEXT.format(marker=marker))}
    source_id = env.make_source(page=None, keywords=("FI-CA", "SAP BRIM"))
    assert _scan(source_id)["proposed"] == 1
    assert env.search.queries == ["SAP FI-CA", "SAP BRIM"]
    assert env.site.requests == []  # robots.txt excludes us: nothing was read from the site directly
    update = _updates(source_id)[0]
    assert update.title == "Convergent Invoicing" and update.filename == "Convergent_Invoicing.md"
    _approve(env.ki, update.id)
    assert _process(update.id).state == states.PUBLISHED
    assert _found(marker)


# ---------------------------------------------------------------------------------------------------- merge

def test_merge_matches_sap_id_url_and_metadata_but_never_title_alone():
    def doc(url, title="Convergent Invoicing", provider="p", updated=None):
        return make_document(url, title, provider, updated=updated)
    merged = engine.merge([
        doc(f"{HELP}/PRODUCT_A/{A}/{B}.html?version=2608.500&locale=en-US", provider="page"),
        doc(f"{HELP}/product_b/{A}/{B}.html?q=KP34", provider="search"),  # same SAP document, other alias
        doc(f"{HELP}/PRODUCT_A/{A}/{C}.html"),  # same title, different document
        doc("https://developers.sap.com/Guide/?utm_source=x#top"), doc("https://developers.sap.com/guide"),
    ])
    assert len(merged) == 3
    assert merged[0].found_by == ("page", "search") and merged[0].version == "2608.500"
    assert merged[0].url == f"{HELP}/PRODUCT_A/{A}/{B}.html"
    same = [doc(f"https://help.sap.com/doc/{x}/2.0/en-US/guide.pdf", updated="2026-12-01") for x in (A, D)]
    assert same[0].key != same[1].key and len(engine.merge(same)) == 1  # title + version + timestamp agree


def test_files_of_one_published_deliverable_stay_separate_and_a_newer_version_is_the_same_document(env):
    """Observed live: /doc/<deliverable>/... holds many pages; only the file path tells them apart."""
    def doc(version, path):
        return f"https://help.sap.com/doc/{A}/{version}/en-US/{path}"
    env.search.hits = [_hit(doc("4.1", "core/Welcome.html"), "Welcome"), _hit(doc("4.1", "core/Fees.html"), "Fees")]
    source_id = env.make_source(page=None)
    assert _scan(source_id)["discovery"]["new"] == 2
    env.search.hits = [_hit(doc("2025.2", "core/Welcome.html"), "Welcome")]
    counts = _scan(source_id)["discovery"]
    assert (counts["new"], counts["updated"]) == (0, 1)
    env.search.hits = [_hit(doc("4.1", "core/Welcome.html"), "Welcome")]  # search ranks the old version again
    assert _scan(source_id)["discovery"]["updated"] == 0
    assert {r.title: (r.version, r.url) for r in _rows(source_id)} == {
        "Welcome": ("2025.2", doc("2025.2", "core/Welcome.html")), "Fees": ("4.1", doc("4.1", "core/Fees.html"))}


def test_a_result_without_a_title_takes_it_from_the_document(env, monkeypatch):
    monkeypatch.setattr(settings, "KI_DISCOVERY_EXTRACT_ENABLED", True)
    env.site.robots = DENY
    url = f"{HELP}/P/{A}/{B}.html"
    env.search.hits, env.search.texts = [_hit(url, title=url)], {url: _portal(BRIM_TEXT.format(marker=_marker()))}
    source_id = env.make_source(page=None)
    _scan(source_id)
    assert _updates(source_id)[0].title == _rows(source_id)[0].title == "Convergent Invoicing"


def test_newest_stated_version_wins_whatever_the_order():
    docs = [make_document(f"{HELP}/P/{A}/{B}.html?version={v}", "T", "p") for v in ("2608.500", "2608.1000")]
    assert engine.merge(docs)[0].version == engine.merge(docs[::-1])[0].version == "2608.1000"


@pytest.mark.parametrize("url", [
    "http://help.sap.com/docs/P/" + A, "https://evil.example/docs/" + A, "https://help.sap.com.evil.example/docs/" + A,
    f"{HELP}/SAP_S4HANA_CLOUD", "https://help.sap.com/http.svc/login?x=" + A, "javascript:alert(1)",
    "https://developers.sap.com/app.js", "https://developers.sap.com:8443/x.html", "https://developers.sap.com/",
    "https://developers.sap.com/" + "x" * 1000,
])
def test_only_documents_on_approved_sap_domains_are_accepted(url):
    assert make_document(url, "T", "p") is None


# ---------------------------------------------------------------------------------------------------- change detection

def test_unchanged_documents_are_not_downloaded_or_proposed_again_and_only_new_ones_continue(env):
    first, second = "https://developers.sap.com/topics/one.html", "https://developers.sap.com/topics/two.html"
    env.site.pages = {PAGE: f'<a href="{first}">One</a>', first: _html(_marker())}
    source_id = env.make_source(keywords=())
    assert _scan(source_id)["proposed"] == 1
    again = _scan(source_id)
    assert again["proposed"] == 0 and again["unchanged"] == 1  # 304 from the stored ETag
    assert again["discovery"]["new"] == again["discovery"]["updated"] == 0
    env.site.pages.update({PAGE: f'<a href="{first}">One</a><a href="{second}">Two</a>', second: _html(_marker())})
    third = _scan(source_id)
    assert third["proposed"] == 1 and third["discovery"]["new"] == 1
    assert [u.title for u in _updates(source_id)] == ["One", "Two"]


def test_a_changed_document_supersedes_its_pending_proposal(env):
    url = "https://developers.sap.com/topics/one.html"
    env.site.pages = {PAGE: f'<a href="{url}">One</a>', url: _html(_marker())}
    source_id = env.make_source(keywords=())
    _scan(source_id)
    env.site.pages[url] = _html(_marker())
    assert _scan(source_id)["proposed"] == 1
    assert [u.state for u in _updates(source_id)] == [states.SUPERSEDED, states.PENDING_APPROVAL]


def test_provider_text_is_read_again_only_for_a_new_version_or_after_the_recheck_period(env, monkeypatch):
    monkeypatch.setattr(settings, "KI_DISCOVERY_EXTRACT_ENABLED", True)
    env.site.robots = DENY
    url, body = f"{HELP}/P/{A}/{B}.html", BRIM_TEXT.format(marker=_marker())
    env.search.hits, env.search.texts = [_hit(url + "?version=2608.1")], {url: _portal(body)}
    source_id = env.make_source(page=None)
    assert _scan(source_id)["proposed"] == 1
    _scan(source_id)
    env.search.hits = [_hit(url)]  # the version is merely not stated this time
    assert _scan(source_id)["discovery"]["updated"] == 0
    assert len(env.search.extracted) == 1

    env.search.hits = [_hit(url + "?version=2608.2")]
    env.search.texts[url] = _portal(body, stamp="1999999999999")  # only the portal's login link differs
    summary = _scan(source_id)
    assert summary["discovery"]["updated"] == 1 and len(env.search.extracted) == 2
    assert summary["proposed"] == 0 and len(_updates(source_id)) == 1  # same document text: no new approval request

    with SessionLocal() as db:
        db.query(KnowledgeDiscoveredDocument).update({"last_checked_at": utcnow() - timedelta(days=31)})
        db.commit()
    _scan(source_id)
    assert len(env.search.extracted) == 3


def test_clean_text_keeps_the_document_and_drops_portal_chrome():
    text = extracted_text.clean(_portal("Billing text.\n\n\ue034Download\n\n\ue249Clear all\n\n| A | B |\n| --- | --- |\n|  |  |\n| [x](https://y/z) | 2 |"))
    assert text.startswith("# Convergent Invoicing\n\nBilling text.")
    assert "| x | 2 |" in text and "See Extend Your System." in text
    for noise in ("cookies", "Log On", "http", "Favorite", "Download", "Clear all", "Table of Contents", "|  |  |"):
        assert noise not in text
    assert extracted_text.clean("Plain text without any heading.") == "Plain text without any heading."


# ---------------------------------------------------------------------------------------------------- access and errors

def test_robots_exclusion_is_respected_and_reported_while_search_still_discovers(env, monkeypatch):
    env.site.robots = DENY
    url = f"{HELP}/P/{A}/{B}.html"
    env.search.hits, env.search.texts = [_hit(url)], {url: _portal(BRIM_TEXT.format(marker=_marker()))}
    source_id = env.make_source(page="https://help.sap.com/docs/BRIM")
    summary = _scan(source_id)
    assert env.site.requests == [] and env.search.extracted == []
    assert summary["discovery"]["providers"]["official_page"] == {"found": 0, "error": "ROBOTS_DISALLOWED"}
    assert summary["discovery"]["providers"]["sap_help_search"] == {"found": 1, "error": None}
    source, row = _source(source_id), _rows(source_id)[0]
    assert source.status == "ok" and source.last_error_code == "ROBOTS_DISALLOWED"
    assert (row.status, row.last_outcome) == ("no_access", "ROBOTS_DISALLOWED") and _updates(source_id) == []
    # The operator allows provider text: the document already found continues in the next scan.
    monkeypatch.setattr(settings, "KI_DISCOVERY_EXTRACT_ENABLED", True)
    assert _scan(source_id)["proposed"] == 1 and _rows(source_id)[0].status == "checked"


@pytest.mark.parametrize("robots, error", [(None, "ROBOTS_UNAVAILABLE"), (503, "ROBOTS_UNAVAILABLE"),
                                           (404, "NO_DOCUMENT_LINKS_FOUND")])
def test_robots_rules_fail_closed_and_a_page_without_links_is_an_error_not_no_changes(env, robots, error):
    env.site.robots = robots
    env.site.pages = {PAGE: '<html><body><script src="/app.js"></script></body></html>'}  # a JavaScript shell
    source_id = env.make_source(keywords=())
    _scan(source_id)
    source = _source(source_id)
    assert source.last_error_code == error and source.status == "unavailable"
    assert source.consecutive_failures == 1
    assert source.next_check_at - utcnow() <= timedelta(minutes=settings.KI_RETRY_BASE_MINUTES)  # existing backoff


def test_search_outage_is_a_failure_and_one_failed_document_does_not_stop_the_others(env):
    env.search.fail_search = True
    good, gone = "https://developers.sap.com/topics/good.html", "https://developers.sap.com/topics/gone.html"
    env.site.pages = {PAGE: f'<a href="{gone}">Gone</a><a href="{good}">Good</a>', good: _html(_marker())}
    source_id = env.make_source()
    summary = _scan(source_id)
    assert summary["proposed"] == 1 and summary["discovery"]["providers"]["sap_help_search"]["error"] == "SEARCH_FAILED"
    assert {r.url: r.status for r in _rows(source_id)} == {gone: "failed", good: "checked"}
    assert _source(source_id).status == "changed"  # the page still worked


def test_text_provider_outage_leaves_documents_waiting(env, monkeypatch):
    monkeypatch.setattr(settings, "KI_DISCOVERY_EXTRACT_ENABLED", True)
    env.site.robots = DENY
    url = f"{HELP}/P/{A}/{B}.html"
    env.search.hits, env.search.texts = [_hit(url)], {url: _portal(BRIM_TEXT.format(marker=_marker()))}
    env.search.fail_extract = True
    source_id = env.make_source(page=None)
    assert _scan(source_id)["discovery"]["text_error"] == "TEXT_PROVIDER_FAILED"
    assert _rows(source_id)[0].status == "pending"
    env.search.fail_extract = False
    assert _scan(source_id)["proposed"] == 1


def test_a_large_first_scan_is_spread_over_several_scans(env, monkeypatch):
    monkeypatch.setattr(settings, "KI_DISCOVERY_MAX_DOCUMENTS", 2)
    urls = [f"https://developers.sap.com/topics/doc{i}.html" for i in range(5)]
    env.site.pages = {PAGE: "".join(f'<a href="{u}">{u[-9:]}</a>' for u in urls), **{u: _html(_marker()) for u in urls}}
    source_id = env.make_source(keywords=())
    assert [_scan(source_id)["proposed"] for _ in range(4)] == [2, 2, 1, 0]


def test_revoked_authorization_stops_discovery(env):
    source_id = env.make_source()
    with SessionLocal() as db:
        db.get(KnowledgeSource, source_id).authorization_status = "revoked"
        db.commit()
    _scan(source_id)
    assert env.search.queries == [] and env.site.requests == [] and _source(source_id).status == "not_authorized"


# ---------------------------------------------------------------------------------------------------- configuration, API

@pytest.mark.parametrize("changes, code", [
    ({}, "NO_PAGE_OR_KEYWORDS_CONFIGURED"),
    ({"official_location": "https://evil.example/docs"}, "URL_NOT_ON_APPROVED_SAP_DOMAIN"),
    ({"config": {"keywords": ["x" * 81]}}, "INVALID_KEYWORDS"),
    ({"config": {"keywords": [f"k{i}" for i in range(31)]}}, "INVALID_KEYWORDS"),
    ({"config": {"keywords": ["BRIM"]}, "may_collect": False}, "POLLING_REQUIRES_COLLECT_PERMISSION"),
    ({"config": {"keywords": ["BRIM"]}}, None), ({"official_location": PAGE}, None),
])
def test_discovery_source_validation(changes, code):
    source = KnowledgeSource(key="auto", name="Auto", product_category="SAP BRIM", config={},
                             access_mechanism=sources.AUTO_DISCOVERY, authorization_status=sources.AUTHORIZED,
                             may_discover=True, may_collect=True, may_train=False, enabled=True,
                             sync_interval_hours=24)
    for key, value in changes.items():
        setattr(source, key, value)
    if code is None:
        sources.validate_source(source)
        return
    with pytest.raises(sources.SourceError) as exc:
        sources.validate_source(source)
    assert exc.value.code == code


def test_administrators_configure_only_a_page_and_keywords(env):
    from backend.app.main import app
    from backend.app.security.auth import get_current_admin_user, get_current_user
    app.dependency_overrides[get_current_admin_user] = lambda: _user(env.ki.ids.admin)
    client, base = TestClient(app), "/api/admin/knowledge-intel"
    env.site.pages = {PAGE: '<a href="guide.html">Guide</a>', "https://developers.sap.com/topics/guide.html": _html(_marker())}
    saved = client.patch(f"{base}/sources/{env.ki.ids.source}", json={
        "access_mechanism": "auto_discovery", "official_location": PAGE, "keywords": ["BRIM", " brim ", "FI-CA", ""]})
    assert saved.status_code == 200, saved.text
    with SessionLocal() as db:
        assert sources.keywords(db.get(KnowledgeSource, env.ki.ids.source)) == ["BRIM", "FI-CA"]
    assert client.post(f"{base}/sources/{env.ki.ids.source}/sync").json()["proposed"] == 1
    listed = client.get(f"{base}/sources/{env.ki.ids.source}/discovered").json()
    assert [(d["title"], d["status"], d["found_by"]) for d in listed] == [("Guide", "checked", ["official_page"])]
    assert listed[0]["update_ref"].startswith("BRIM-UPD-")
    shown = {s["id"]: s for s in client.get(f"{base}/status").json()["sources"]}
    assert shown[env.ki.ids.source]["discovery"]["documents"]["checked"] == 1
    assert all(s["discovery"] is None for key, s in shown.items() if key != env.ki.ids.source)
    del app.dependency_overrides[get_current_admin_user]
    app.dependency_overrides[get_current_user] = lambda: _user(env.ki.ids.regular)
    assert client.get(f"{base}/sources/{env.ki.ids.source}/discovered").status_code == 403


def test_the_scheduler_polls_due_discovery_sources(env):
    env.site.pages = {PAGE: '<a href="guide.html">Guide</a>', "https://developers.sap.com/topics/guide.html": _html(_marker())}
    source_id = env.make_source()
    with SessionLocal() as db:
        assert [s["proposed"] for s in monitor.poll_due_sources(db)] == [1]
        assert monitor.poll_due_sources(db) == []
    assert _source(source_id).next_check_at > utcnow() + timedelta(hours=23)


def test_tavily_extract_returns_text_by_url_and_reports_failures():
    provider = TavilySearchProvider(api_key="disabled")
    calls = []
    provider._client = SimpleNamespace(extract=lambda **kw: calls.append(kw) or {
        "results": [{"url": "u1", "raw_content": "text"}, {"url": "u2", "raw_content": None}], "failed_results": []})
    assert provider.extract(["u1", "u2"]) == {"u1": "text"}
    assert calls[0]["extract_depth"] == "advanced"
    provider._client = SimpleNamespace(extract=lambda **kw: 1 / 0)
    with pytest.raises(SearchProviderError):
        provider.extract(["u1"])
