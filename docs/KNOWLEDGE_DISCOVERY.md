# Automatic knowledge discovery

Finds new SAP BRIM documents for Knowledge Intelligence. An administrator configures one official page and a list of search keywords; documents found become pending Knowledge Updates. Approval, ingestion, retrieval and the chatbot are unchanged.

This is not the RFP questionnaire described in `DOCUMENT_DISCOVERY.md`.

## Before you enable it: help.sap.com limits (checked 2026-12-16)

| Finding | Effect |
|---|---|
| `https://help.sap.com/docs/BRIM` is a JavaScript application. Its HTML is 1,160 bytes and contains no document links. | Reading the page directly finds nothing. |
| `https://help.sap.com/robots.txt` has `User-agent: *` / `Disallow: /`. Only named crawlers are allowed. | RevClyra does not crawl help.sap.com. The page provider reports `ROBOTS_DISALLOWED`. |
| Search through Tavily, restricted to help.sap.com, returns document URLs with SAP document IDs. | Keyword search does discover help.sap.com documents. |
| Tavily search rarely includes the page text (2 of 10 results). Its extract endpoint in `advanced` mode returned full text for 3 of 3 pages. | Text needs `KI_DISCOVERY_EXTRACT_ENABLED=True`. |

**Decision for the owner.** `KI_DISCOVERY_EXTRACT_ENABLED` is off by default. While it is off, help.sap.com documents are listed as "found but not readable" and **never become pending updates**. Turning it on obtains SAP text through a third party although SAP's robots.txt excludes RevClyra itself. Confirm first that your organisation's agreement with SAP covers this.

The older "Listed official documents" mechanism has the same limit: listing a help.sap.com page stores only the empty shell.

## Setup

1. Set `WEB_SEARCH_API_KEY` (Tavily).
2. Decide on `KI_DISCOVERY_EXTRACT_ENABLED` (above), then restart the backend.
3. In Admin > Knowledge Intelligence > Manage, set the access mechanism to **Automatic discovery**, enter the official page and the keywords, grant the permissions you hold, and enable the source.
4. Select **Sync**, or wait for the scheduler.

| Setting | Default | Meaning |
|---|---|---|
| `KI_DISCOVERY_EXTRACT_ENABLED` | `False` | Get text from the search provider when direct reading is not allowed |
| `KI_DISCOVERY_MAX_DOCUMENTS` | `20` | Documents read per scan; the rest wait for the next scan |
| `KI_DISCOVERY_RESULTS_PER_KEYWORD` | `20` | Search results per keyword (provider maximum 20) |
| `KI_DISCOVERY_RECHECK_DAYS` | `30` | How often documents without an ETag or Last-Modified are read again |

Each scan makes one search request per keyword, plus one extract request per five documents read. Check the cost against your Tavily plan.

## Architecture

```
monitor.sync_source  (existing scheduler, Sync button, lease, backoff)
        |
        |  access_mechanism = auto_discovery
        v
discovery/engine.scan
   1. providers     official_page.py  |  help_search.py      which documents exist?
   2. merge         SAP document ID / canonical URL / metadata hash
   3. compare       knowledge_discovered_documents           new? newer version or timestamp?
   4. read          sources.fetch_http_document (existing)   if robots.txt allows
                    extracted_text.py                        otherwise, if enabled
        |
        v
pipeline.register_item  (existing, unchanged)
   relevance classification -> pending update -> approval -> ingestion -> knowledge base
```

| Module (`backend/app/services/knowledge_intel/discovery/`) | Responsibility |
|---|---|
| `base.py` | `DiscoveryProvider` interface, URL rules, document identity |
| `official_page.py` | Document links on the configured page |
| `help_search.py` | Keyword search through the existing Tavily adapter |
| `site.py` | robots.txt and page reading through the SSRF-safe client |
| `extracted_text.py` | Text from the search provider, without portal menus and links |
| `engine.py` | Merge, history, choice of what to read, scan report |

**Adding a provider** (official API, licensed feed, RSS, email): implement `name`, `configured()` and `discover()`, then add it to `engine.PROVIDERS`. Everything after it is shared.

**Database.** Migration `0027_knowledge_discovery` is additive: table `knowledge_discovered_documents` (the history) and column `knowledge_sources.last_scan` (the report of the last scan).

**API.** `GET /api/admin/knowledge-intel/sources/{id}/discovered` lists the history. Source objects gain a `discovery` field.

## Behaviour

**Duplicates.** The SAP document ID is used first. It ignores the product name and the version, so one topic under two product names is one document, and a new version is a change of the same document. Other sites use the canonical URL. The metadata hash needs title, version and timestamp together: many SAP pages share a title, and merging on the title would lose documents. Identical content that still gets through is caught by the existing `DUPLICATE` classification.

**Changes.** A document is read again when its stated version is newer, its stated timestamp differs, or a re-check is due. Documents with an ETag or Last-Modified are re-checked every scan with a conditional request. An approval request is created only when the document text itself changed.

**Errors.**
- Providers fail independently. The source is "unavailable", with the existing backoff, only when all of them fail.
- A page without links and a failed search are errors, never "no changes".
- An unreadable robots.txt means the site is not read.
- A failed document is retried in five scans, then at the re-check interval.
- A scan stops after half the scheduler lease and continues in the next one.

## Known limits

- **Search is ranked, not complete.** A new document appears only if it ranks in the top results for a keyword. Specific keywords work better than broad ones. Only an official SAP feed or API can guarantee completeness.
- Keyword results include unrelated SAP pages. The existing relevance check drops them after their text is read, so they use part of the per-scan limit.
- What is published is the exact text that was approved. If the source changes between approval and processing, the next scan proposes the newer revision; "Listed official documents" re-checks before processing, discovery does not.
- robots.txt is checked for the document URL, not again after a redirect of that document.

## Design choices

| Choice | Reason |
|---|---|
| New source mechanism instead of a new subsystem | Reuses permissions, scheduler, lease, backoff, audit and the admin page |
| `pipeline.py` unchanged | Discovery only produces `FetchedItem`s, the input it already accepts |
| Separate history table | `fetch_state` holds HTTP validators only, and nothing for documents not read yet |
| No override for robots.txt | It would not help: a direct read of help.sap.com returns the empty page |
