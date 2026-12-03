# Project context

Post-merge remediation (2026-12-03): feature branch `feature/revclyra-identity-improvements` retains merge `17a40ba` (local `98f858d`, main `7832213`) and backup branch. Exact 61-failure reproduction was predominantly local test settings/profile fixtures and external prerequisites. Fixed actual incremental sidecar key/provenance checking and an additional organisation invalid-unlock response inconsistency. CI security defaults and explicit baseline-vector fixtures isolate tests without changing production flags/BGE. Final standard backend 2,431 passed / 6 skipped / 8 deselected; final focused 279 passed; frontend 467 passed. Real HTTP security/six identity transports and real RFP discovery/approval continuity passed. Tavily/corpus live RAG and eligible OpenRouter models remain unavailable. Separate test-only database container uses loopback 15439; the externally stopped shared owner database was not restarted. See the remediation report/latest handover for native Windows run limits, remaining prerequisites and exact commit instructions. Remediation is uncommitted; historical Phase 1/2 uncommitted notes below predate their integration into the merge.

RevClyra Phase 2 (2026-12-03) supersedes the static-complex-answer behavior below: 29 public information slots and bounded latest-subject context choose relevant facts; simple names/developers remain local, while explanations use the existing metered provider completion with validated public-profile fallback. Unknown public ownership/dates/version/credits stay unknown. Product turns skip embeddings/immediate summaries; generated work remains charged. All six transports, 94-question outage coverage, live Groq/Gemini and actual RFP interruption/approval were tested. Latest broad backend: 2,383 passed with the same two baseline corpus/permission failures; final draft-guard refinement verified by 233 focused tests; frontend 466 passed. Real unfamiliar semantic resolution passed with an existing supported classifier option set only in the isolated process; the owner's default model was rate-limited. OpenRouter, default-classifier availability, all-language linguistic review, target load/browser and corpus-grounded export remain unverified. See the Phase 2 report and latest handover; owner configuration and running application were not changed.

RevClyra identity (2026-12-03): public product/company facts now live in `backend/app/core/product_identity.py`, with offline summaries for all 24 supported languages. Pure identity turns bypass providers, retrieval, embeddings and immediate summaries after existing request checks; unfamiliar paraphrases can use the existing semantic analyzer, and mixed requests preserve the technical pipeline. Document/RFP capability copy follows existing flags. Public text filtering covers SSE/JSON/history/shares and RFP references; non-admin answer tokens wait for the final privacy check, so interrupted drafts are withheld. See `docs/REVCLYRA_IDENTITY_IMPLEMENTATION.md` for verification, scope and rollout limits. No migration or re-embedding is required.

First-question titles (2026-12-02): the server derives short topic titles for new workspace and project chats from the first accepted prompt. Local rules handle common question shapes. Existing conversations and manually named chats are preserved. See `NEXT_SESSION.md`.

Resizable workspace sidebar (2026-12-02): on desktop, the separator between Chats/Projects and the main content supports pointer dragging from 220 to 420 px and keyboard resizing with Left/Right/Home/End. The width defaults to 260 px and is saved per user in browser storage. At 900 px and below, the sidebar uses the mobile drawer. The frontend suite and mocked Chrome interaction checks passed. See `NEXT_SESSION.md`.

CI remediation (2026-12-01): ordinary CI explicitly excludes authorized `external_corpus` evidence-availability checks while retaining dataset schema assertions. See `docs/QUALITY_EVIDENCE_VALIDATION.md` for the independent command and limitations. Identifier index hashes canonical LF bytes (including final newline); all 638 entries retained. Frontend router security floor is 7.18.5. Verification and open environment limits are in `docs/CI_REMEDIATION_2026-12-01.md` and `NEXT_SESSION.md`.

Adaptive RFP Builder (2026-12-01): keep the approved `DocumentQuestionnaire` popup styling intact. Discovery is opt-in; the LLM provider fallback supplies structured questions/options, while Pydantic and deterministic provenance/completion rules prevent assumptions from becoming confirmed customer requirements. Approved requirements are stored as an immutable digest-checked snapshot; migration `0023_rfp_generation_state` adds generation state. Phase 6/7 uses section-scoped calls to existing Scholar RAG and document export, plus bounded verification/correction and traceability. Live provider planning passed synthetic telecom/utility/subscription checks; live retrieval and export remain unverified against a real corpus. See `NEXT_SESSION.md` and `docs/DOCUMENT_DISCOVERY.md`.

## Brand colors

Use the company logo palette in user-facing UI: Clyptus orange `#FF6600` as the primary accent, white for light surfaces and wordmark contrast, and black or charcoal for dark surfaces. Slate grays work for secondary text and borders. Keep orange as a focused highlight and avoid introducing a competing accent color such as teal. The primary orange was sampled from `frontend/src/assets/company-logo.png`. The chat welcome page uses the local SAP 72 font family with Regular, Semibold, and Bold weights; the font assets and Apache 2.0 license are in `frontend/src/assets/fonts/`.

Colour system (2026-11-01): Tailwind `orange`, `brand` and `sap` all use one ramp built on `#FF6600` (`frontend/tailwind.config.js`; 50 `#fff4eb` … 500 `#ff6600`, 600 `#d95700`, 700 `#b34700` … 950). CSS tokens are on `:root` and `.dark` in `index.css` (`--orange`, `--orange-dark`, `--orange-text`, `--on-orange`, `--ink`, `--text`, `--muted`, `--faint`, `--line`, `--surface`, `--raised`, `--band`). Contrast rules: white on `#FF6600` is 2.9:1 and fails AA, so primary buttons use charcoal text (`--on-orange`, 6.1:1); small orange text uses 700 `#b34700` on light and 400 `#ff8a38` on dark. Neutrals are slate; error reds and the amber/emerald status colours are intentionally separate. Light is the default theme (`public/theme-init.js`, the HTML shell, workspace and Settings); existing browsers are switched to Light once via clyptus-light-default-v1, and later explicit Dark/System choices remain supported (2026-11-03). Admin pages and previously fixed-dark dialogs now include light styles as well. Unlayered rules in `index.css` (for example `h1,h2,h3,p{margin-top:0}`) override Tailwind utilities, so use padding or a wrapper when a utility margin on those elements has no effect.

Public copy must match the implementation: no cross-encoder (reranking is multi-signal over reciprocal rank fusion), no "zero hallucination" or "100%" claims, and no promise that users see citations (they are admin-only).

Audit remediation follow-up (2026-10-29): untrusted evidence prompt delimiters and output Markdown URL/image filtering are in place; the frontend renderer also suppresses images. See `NEXT_SESSION.md` for exact scope, test results, and remaining phase work.

LLM egress follow-up: Groq, Gemini, and OpenRouter are allowlisted in tier order by default at the user's request; explicitly blanking the allowlist disables cloud text calls. Prompts are redacted before text calls; screenshot vision egress remains off by default. Logs redact common identifiers and use short hashes for query/document references.

Document handling follow-up (2026-10-29): uploads have chunked size limits and signature checks; `documents.source_tier` is persisted and defaults to the lowest document tier, with an admin classification route. Hostname authority checks reject lookalike domains. Alembic revision 0004 adds the source-tier column; self-authored documents are excluded before ranking unless explicitly enabled or admin-classified. Authenticated users can export/delete their accounts; attachment text has a configurable retention cleanup command.

Privacy and error handling follow-up: browser-local profile/project/pin/archive data is namespaced by authenticated user ID and cleared on logout. Document upload, delete, and processing failures expose stable generic error codes; detailed exception information remains in server logs.

Embedding provenance follow-up (Phase 4, F-07): configured model/version metadata is stored with document and message vectors. The synthetic hash fallback was removed; incompatible vectors are excluded from dense scoring until an owner-approved reindex, while lexical/identifier retrieval remains available. See `HUMAN_ACTIONS.md` before deployment.

Last reviewed: 2026-11-05

Document processing concurrency fix (2026-11-09): the already-running branch no longer re-enters the non-reentrant progress lock; SSE queues are updated on their owning asyncio loop via `call_soon_threadsafe`, with bounded/coalesced snapshots, and lock-taking endpoint calls are offloaded. Focused tests: 7 passed. BullMQ is not present and was not added: current backend is Python/FastAPI and document processing is Python; a Node worker bridge and explicit asynchronous workflow would need separate design. See `NEXT_SESSION.md`.

SAP BRIM RAG quality follow-up (2026-11-09): traced a CI-to-FI-CA question offline. Corrected answer-style intent classification and widened retrieval/reranking/evidence budgets only for component-handoff questions. Added 12-page-referenced source-checked (not SME-validated) dataset rows. The approved local evidence does not establish the queried DFKKKO/DFKKOP role or ERDK-to-posting document table mapping; report those as gaps. Focused suites passed 72 + 14 + 10 tests. The trace did not use an LLM or DB; stage timings are local subset-only. `test_ai_reliability.py` could not collect because `httpx2` is not installed. See root `RAG_QUALITY_AUDIT_REPORT.md` and latest `NEXT_SESSION.md`.

Chat mode update (2026-11-09): new chats default to Scholar, the RAG Pipeline. The High toggle selects Sprint, the direct configured-LLM route. Explanatory text names both behaviors; backend route implementations and mode identifiers remain unchanged. See the latest handoff and `frontend/src/components/chat/WelcomeScreen.test.tsx`.

Security audit follow-up (2026-11-09): registration had drifted open in `Settings`, the production template, and the production Compose frontend build fallback despite earlier notes saying it was closed by default. Defaults are now false, including the frontend Docker build argument; explicit operator opt-in remains possible. See root `SECURITY_AUDIT_REPORT.md`, `SECURITY_REMEDIATION.md`, `SECURITY_TEST_RESULTS.md`, and `SECURITY_DEPLOYMENT_CHECKLIST.md`. Historical credential rotation and deployment verification remain owner actions.

Authentication controls (2026-11-09): the Super Admin dashboard controls public registration at runtime. Five failed passwords lock the account persistently; admin issues a one-use key expiring in 15 minutes, and user must submit that key with the correct password. Migration 0016 is required. The key is returned once to the admin UI and only its hash is stored; pass it to the user through a private channel. Frontend build, focused UI tests, 31 auth tests, and one production template test passed; see `NEXT_SESSION.md`.

RAG latency follow-up (2026-11-09): warm retrieval cache count validation is now amortized to 30 seconds (document API updates still invalidate immediately); unnecessary rolling-summary reads are skipped until history/memory recall needs them. Offline focused latency and reliability suites passed; no live timing measurement was taken.

RAG quality/performance audit (2026-11-09): dense retrieval now uses partial selection for the same top candidate count instead of sorting every corpus score; BM25 likewise selects only its top candidate set. RRF, per-channel candidate limits, final scoring and access filtering are unchanged. Focused hot-path + Scholar latency tests passed (23). A report is in `RAG_QUALITY_AUDIT_REPORT.md`; broad scenario fan-out (up to 11 sequential retrievals), full-history recall scans, synchronous Scholar message embeddings and live provider latency remain items for measurement/scale testing.

Registration UX follow-up (2026-11-09): the registration toggle is now in the Super Admin dashboard top bar so it is visible on every admin tab. Enabled users see Create Account and enter the chatbot immediately after sign-up; disabled users cannot see the option, and the API continues to reject registration.

Security updates 2026-11-05: guest/demo identity was disabled; public registration defaults off in backend and frontend builds; staging gates every route except `/health` behind Caddy Basic auth and binds to loopback until explicitly opened. Access and rotating refresh tokens are server-backed; frontend refresh is deduplicated and temporary backend/network failures retain the cached session. Direct RAG output removes citation and internal scoring/comparison fields for non-admins. Document extraction requires a signed-in user. Review `NEXT_SESSION.md` for incomplete remediation and deployment assumptions.

Setup documentation: `SETUP.md` (repository root) is the single setup, deployment and troubleshooting guide; `README.md` describes the application, architecture and API; `docker.md` covers database access and backups. `docker-setup/README.md` only points to `SETUP.md`. None of them contain real credentials.

Configuration (2026-11-02): the project has one settings file, the repository-root `.env` (template `.env.example`). Docker Compose reads it for `docker-compose.yml` substitution and `backend/app/config.py` reads it for the backend. `backend/.env` and `backend/.env.example` no longer exist and are not read.

Deployment readiness follow-up (2026-11-05): staging templates/scripts and an isolated local fake-provider E2E stack are in `docs/STAGING_DEPLOYMENT.md`; Docker-dependent rollout, fresh-volume creation, browser, load, and recovery evidence remains pending when Docker Engine is unavailable. See the readiness audit for actual test counts and blockers.

## Purpose and architecture

Clyptus.AI / SAP_BRIM_Ai is an SAP BRIM-focused assistant. The frontend is React 19 + TypeScript + Vite under `frontend/`; the backend is FastAPI + SQLAlchemy under `backend/app/`. PostgreSQL with pgvector is the only configured persistence layer. Optional external SAP web search uses Tavily; Docker Compose runs PostgreSQL only.

Main user workflow: authenticate, create/select a chat, post a message or stream it, persist the user and assistant messages, and present an answer. Admin-only APIs manage documents and retrieval inspection. Regular-user responses have citations and internal audit details stripped in `backend/app/api/messages.py`.

## Main paths

* API entry: `backend/app/main.py`; routers are under `backend/app/api/`.
* Chat messages: `messages.py` validates chat ownership, persists message/citations, and offers synchronous and SSE flows.
* RAG execution: `RAGService.process_query` / `stream_query` in `services/rag_service.py`.
* Core retrieval: `retrieval_service.py` combines in-memory dense similarity and lexical signals; `reranking_service.py` selects/ranks candidates; RAG then performs evidence packing, generation, grounding, and response serialization.
* LLM: `llm_service.py` tries approved Groq, Gemini, and OpenRouter providers in tier order. In Scholar, if all three fail, approved SAP web results become a linked, unverified answer. Only when that also fails does the user get `ALL_METHODS_UNAVAILABLE_RESPONSE`. Retrieved knowledge-base excerpts are never returned as an answer. An answer that fails the grounding gate is published with a notice after unconfirmed claims are removed, never as verified (see `DECISIONS.md` 2026-11-02 and `RAG_FAILURE_DIAGNOSIS.md`). Direct greeting/simple-definition paths use separate direct-response helpers.
* Regenerate (2026-11-03, from main): re-asking the same question (the Regenerate button edits the prompt with the same text, a resend of the latest question, `is_regeneration`, or rewriting the question of a thumbs-down answer) gives regeneration N = the replaced answer's stored `regeneration_count` + 1. N > 0 rotates the provider order (preferred provider last, allowlist only) and each provider's models. `messages.llm_provider`/`llm_model` store what actually answered (NULL when no LLM did) and are admin-only; the "Regeneration #N" badge count is public. The pipeline's own admin diagnostic is `repair_count`. Streaming code must bind per-request context with `llm_service.with_generation_context` (and `token_meter.metered`): Starlette runs each stream step in a fresh context. Schema: Alembic `0007_message_llm_tracking`.
* Ingestion: `ingestion/ingest.py` recursively processes PDF/TXT/Markdown from the canonical knowledge-base location, hashes documents, chunks them, embeds batches, and persists chunks.
* Adaptive RFP Builder (2026-12-01, opt-in): `api/document_discovery.py`, `services/document_discovery.py`, `services/rfp_generation_service.py`, `models/document_discovery.py`, migrations `0022_document_discovery` and `0023_rfp_generation_state`; the approved questionnaire panel remains in `frontend/src/components/chat/DocumentQuestionnaire.tsx`, mounted by `ChatPage.tsx`. Approved snapshot generation reuses Scholar `rag_service.process_query` section by section and `document_generator.py` for DOCX export. Set `DOCUMENT_DISCOVERY_ENABLED=true` to enable; limitations and API routes are in `docs/DOCUMENT_DISCOVERY.md`.

## Query routing and memory

**PARTIALLY VERIFIED** — `services/query_router.py` routes explicit history recall, emotional/casual messages, simple definitions, complex SAP questions, mixed emotional/technical questions, and out-of-domain messages. Greetings are stripped before classifying the underlying SAP question. SAP component comparisons now route to full RAG rather than the direct-definition path.

**PARTIALLY VERIFIED** — `conversation_memory_service.py` provides a 20-message chronological window, first/last user-message lookups, user-scoped semantic/lexical history lookup, message embeddings, and a bounded text summary on `Chat`. `rag_service.py` uses history, recalled memory, and summary in prompts. The summary processes rows outside the latest 20 in `(created_at, id)` order and tracks progress with a timestamp/id watermark protected by a per-chat row lock. It is lossy and capped at 4,000 characters; full-message recall remains separate.

Recent-message window and long-term semantic recall are distinct application-level mechanisms. No verified token-budget enforcement exists for the combined prompt beyond RAG context-packing settings.

## Database and safety

**PARTIALLY VERIFIED** - `database.init_db()` applies Alembic revisions 0001 through 0016 when `AUTO_MIGRATE=true` (verified on a scratch database 2026-11-09: clean upgrade, 0016 downgrade/re-upgrade, no model/migration column drift; `0001_baseline` cannot be downgraded by design). Summary-watermark columns are covered by the baseline migration. `messages.embedding` uses the same configured 384-dimensional vector type as document chunks.

Ownership checks exist in chat and message routes. On 2026-10-27, `/api/rag/query/stream` was aligned with the synchronous route to return 404 when a supplied chat is not owned by the caller.

Do not display secrets from `.env`. Do not run `docker compose down -v`; it deletes the PostgreSQL volume `sap_brim_pgdata`. Treat uploaded attachments and external web content as untrusted data.

## Configuration and commands

Important settings are in `backend/app/config.py`: `DATABASE_URL`, JWT/admin secrets, embedding/reranking thresholds, LLM keys, provider/search configuration, RAG feature flags, `REPO_SOURCE_ENABLED`, and `MULTI_SOURCE_COMPARE_ENABLED` (both default false).

* Backend syntax: `py -3.12 -m compileall -q backend`
* Focused tests: see the exact isolated PostgreSQL command/results in `AUDIT_REPORT.md`.
* Frontend production build: `cd frontend; npm run build`
* Local backend: `python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload`

## Docker status (2026-10-27)

Compose defines only `postgres`, published at `127.0.0.1:5434` and backed by named volume `sap_brim_pgdata`; app database/role are `sap_brim_ai`. Previous read-only checks found databases `postgres`, `sap_assistant`, `sap_brim_ai`, and `sap_brim_ai_test`; the bootstrap role note and pg_isready caveat are historical. Init SQL runs only on an empty data directory. SearXNG and Siftdog have been removed from Compose and the application; old Docker container status was not checked during that code removal.

The active backend settings parse to host `127.0.0.1`, port `5434`, and database/role `sap_brim_ai`; the password field matches root `SAP_BRIM_DB_PASSWORD` (values were not printed). The SQLAlchemy backend connected successfully after Docker recovery.

Docker Desktop initially failed during startup: logs showed Docker data-disk formatting (`mkfs`) failure and inability to detach `docker_data.vhdx`. `wsl --shutdown` followed by `docker desktop start` recovered the engine without deleting or recreating volumes. A later 2026-10-31 diagnostic found no listener on port 5434 and this shell could not access the Docker Engine; current database/container availability is unverified. Earlier backend `/health` returned healthy with 62 documents and 12,406 chunks. No backup was created; take and verify one before any future data-volume reset or recreation.

See [IMPLEMENTATION_MAP.md](IMPLEMENTATION_MAP.md), [AUDIT_REPORT.md](AUDIT_REPORT.md), and [NEXT_SESSION.md](NEXT_SESSION.md).

Projects/pins (2026-11-03): profiles start empty; the old auto-pinned SAP BRIM Architecture sample is no longer generated, and untouched stored copies are hidden. User-created/customised projects remain in per-user browser storage. Workspace components remount on account ID changes to discard prior-account UI state. Projects/pins have no server-side persistence; existing logout cleanup still applies.
